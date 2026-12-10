"""PV history: real imports (Tier 1) and calibrated Open-Meteo reconstruction (Tier 2).

Tier 1 - measured history. No read-only historical PV endpoint has been found
on the campus hosts (the broker keeps no retained PvEnsam history). A CSV import
is provided for a later export of the campus SQLite history: rows are stored
with ``source = 'imported_real'``.

Tier 2 - reconstruction. For time spans without measured data, from
``pv_backfill_start`` up to the first live MQTT minute (and outages longer than
30 minutes afterwards), the Forge production is estimated from Open-Meteo
irradiance on the plane of the array (tilt 30°, south) and air temperature:

    P(t) = k_eff * G(t)/1000 * (1 - 0.004 * max(0, T_cell(t) - 25)),
    T_cell(t) = T_amb(t) + 0.025 * G(t)

``k_eff`` (kWp-equivalent) is the median ratio between measured live power and
the model for matching daylight quarter-hours. Rows are stored with
``source = 'estimated_openmeteo'`` and never replace measured data.

CLI (from the ``backend`` folder): ``python -m app.pv_backfill status|backfill|recalibrate|rebuild|import-csv FILE``.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import math
import statistics
import sys
import threading
from datetime import date, datetime, timedelta
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from . import pv, store
from .engine import CASA, UTC, parse_time

LOGGER = logging.getLogger(__name__)
LATITUDE, LONGITUDE = 33.8935, -5.5473   # ENSAM Meknès
TILT, AZIMUTH = 30, 0                    # Open-Meteo azimuth 0 = south
ARCHIVE_URL = 'https://archive-api.open-meteo.com/v1/archive'
FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
USER_AGENT = 'forge-energie-pv/1.0'
SLOT = timedelta(seconds=pv.ESTIMATE_SLOT_S)
HOUR = timedelta(hours=1)
MIN_GAP = timedelta(minutes=30)
DAYLIGHT_KW = 0.25
MIN_IRRADIANCE = 150.0
COLD_START_MIN_MINUTES = 10
CALIBRATED_MIN_MINUTES = 60
COLD_START_BOUNDS = (2.0, 6.0)
CALIBRATION_BOUNDS = (0.5, 20.0)
DEFAULT_KWP = 4.0
RUN_LOCK = threading.Lock()


class Busy(RuntimeError):
    pass


# --------------------------------------------------------------- model -----

def cell_temperature(g, t_amb):
    return t_amb + 0.025 * g


def model_factor(g, t_amb):
    """kW produced per kWp-equivalent for irradiance g (W/m²) and ambient temperature (°C)."""
    if g is None or t_amb is None or g <= 0:
        return 0.0
    return g / 1000 * (1 - 0.004 * max(0.0, cell_temperature(g, t_amb) - 25))


def estimate_kw(k_eff, g, t_amb):
    return max(0.0, k_eff * model_factor(g, t_amb))


def robust_median(ratios):
    """Median after Tukey (1.5 IQR) outlier clipping."""
    values = sorted(r for r in ratios if math.isfinite(r))
    if len(values) >= 4:
        q1, _, q3 = statistics.quantiles(values, n=4)
        low, high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        clipped = [v for v in values if low <= v <= high]
        values = clipped or values
    return (statistics.median(values) if values else None), len(values)


# ------------------------------------------------------------ open-meteo ----

def fetch_json(url, params, timeout=30):
    request = Request(url + '?' + urlencode(params), headers={'User-Agent': USER_AGENT})
    with urlopen(request, timeout=timeout) as response:
        data = json.load(response)
    if isinstance(data, dict) and data.get('error'):
        raise ValueError(data.get('reason', 'Open-Meteo a refusé la requête'))
    return data


def _utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def hourly_weather(first: date, last: date, fetch=fetch_json):
    """{hour label (UTC): (irradiance W/m², temperature °C, quality)}.

    Open-Meteo radiation at hour H is the mean over [H-1h, H); temperature is
    instantaneous at H. Archive first (tilted irradiance, else horizontal), then
    the forecast API for hours the archive does not cover yet.
    """
    common = {'latitude': LATITUDE, 'longitude': LONGITUDE, 'start_date': first.isoformat(),
              'end_date': last.isoformat(), 'timezone': 'UTC', 'tilt': TILT, 'azimuth': AZIMUTH}
    hours = {}
    try:
        data = fetch(ARCHIVE_URL, {**common, 'hourly': 'shortwave_radiation,direct_radiation,diffuse_radiation,'
                                                       'global_tilted_irradiance,temperature_2m'})
        h = data['hourly']
        for i, label in enumerate(h['time']):
            temperature = h['temperature_2m'][i]
            tilted = (h.get('global_tilted_irradiance') or [None] * len(h['time']))[i]
            horizontal = h['shortwave_radiation'][i]
            if temperature is None:
                continue
            if tilted is not None:
                hours[_utc(label)] = (tilted, temperature, 'archive_gti')
            elif horizontal is not None:
                hours[_utc(label)] = (horizontal, temperature, 'archive_ghi')
    except (URLError, OSError, ValueError, KeyError) as error:
        LOGGER.warning('Archive Open-Meteo indisponible : %s', error)
    wanted = int(((datetime.combine(last, datetime.min.time()) - datetime.combine(first, datetime.min.time())).days + 1) * 24)
    if len(hours) < wanted and (date.today() - first).days <= 92:
        try:
            data = fetch(FORECAST_URL, {**common, 'hourly': 'global_tilted_irradiance,shortwave_radiation,temperature_2m'})
            h = data['hourly']
            for i, label in enumerate(h['time']):
                instant = _utc(label)
                if instant in hours or h['temperature_2m'][i] is None:
                    continue
                g = h['global_tilted_irradiance'][i]
                if g is not None:
                    hours[instant] = (g, h['temperature_2m'][i], 'forecast_gti')
        except (URLError, OSError, ValueError, KeyError) as error:
            LOGGER.warning('Prévision Open-Meteo indisponible : %s', error)
    return hours


def quarter_weather(first: date, last: date, fetch=fetch_json):
    """15-minute irradiance (mean of the preceding quarter) from the forecast API."""
    data = fetch(FORECAST_URL, {'latitude': LATITUDE, 'longitude': LONGITUDE, 'start_date': first.isoformat(),
                                'end_date': last.isoformat(), 'timezone': 'UTC', 'tilt': TILT, 'azimuth': AZIMUTH,
                                'minutely_15': 'global_tilted_irradiance,temperature_2m'})
    m = data['minutely_15']
    return {_utc(label): (m['global_tilted_irradiance'][i], m['temperature_2m'][i])
            for i, label in enumerate(m['time'])
            if m['global_tilted_irradiance'][i] is not None and m['temperature_2m'][i] is not None}


def current_weather(fetch=fetch_json):
    data = fetch(FORECAST_URL, {'latitude': LATITUDE, 'longitude': LONGITUDE, 'timezone': 'UTC', 'tilt': TILT,
                                'azimuth': AZIMUTH, 'current': 'global_tilted_irradiance,temperature_2m'})
    current = data['current']
    return _utc(current['time']), current['global_tilted_irradiance'], current['temperature_2m']


# ----------------------------------------------------------- calibration ----

def live_quarters(rows):
    """Mean live power per quarter-hour, keyed by the quarter END (Open-Meteo labelling)."""
    quarters = {}
    for row in rows:
        if row['source'] != 'mqtt_live':
            continue
        instant = parse_time(row['timestamp'])
        start = instant.replace(minute=instant.minute - instant.minute % 15, second=0, microsecond=0)
        entry = quarters.setdefault(start + SLOT, [0.0, 0])
        entry[0] += row['forge_pv_kw']
        entry[1] += 1
    return {end: total / count for end, (total, count) in quarters.items() if count >= 10}


def calibrate(*, live_sample=None, fetch=fetch_json, now=None):
    """Compute k_eff from live data; cold start from the current reading when too few."""
    now = now or datetime.now(UTC)
    daylight = pv.daylight_live_minutes(DAYLIGHT_KW)
    previous = pv.get_meta('calibration') or {}
    result = {'computed_at': now.isoformat(), 'daylight_minutes': daylight, 'model':
              'P = k_eff·G/1000·(1 − 0,004·max(0, T_cell − 25)), T_cell = T_amb + 0,025·G',
              'irradiance': f'Open-Meteo, plan incliné {TILT}° plein sud, Meknès ({LATITUDE}, {LONGITUDE})'}
    if daylight >= COLD_START_MIN_MINUTES:
        with store.connect() as con:
            first = con.execute("SELECT MIN(timestamp) FROM pv_readings WHERE source='mqtt_live'").fetchone()[0]
        start = max(parse_time(first), now - timedelta(days=90))
        rows = pv.fetch_rows(start, now)
        quarters = live_quarters(rows)
        weather = quarter_weather(start.date(), now.date(), fetch=fetch) if quarters else {}
        ratios = []
        for end, power in quarters.items():
            g, t = weather.get(end, (None, None))
            if g is None or g < MIN_IRRADIANCE or power <= DAYLIGHT_KW:
                continue
            factor = model_factor(g, t)
            if factor > 0:
                ratios.append(power / factor)
        k_eff, kept = robust_median(ratios)
        if k_eff is not None and len(ratios) >= 3:
            bounded = min(max(k_eff, CALIBRATION_BOUNDS[0]), CALIBRATION_BOUNDS[1])
            result.update({'k_eff_kwp': round(bounded, 4), 'calibration_samples': len(ratios), 'samples_kept': kept,
                           'mode': 'calibrated' if daylight >= CALIBRATED_MIN_MINUTES else 'provisional',
                           'method': 'median_live_quarter_hours', 'weather_source': 'forecast_minutely_15',
                           'ratio_min': round(min(ratios), 4), 'ratio_max': round(max(ratios), 4),
                           'bounded': bounded != k_eff})
            return result
    # Cold start: the live reading captured now against the current irradiance.
    result.update({'mode': 'provisional', 'method': 'cold_start_current_reading', 'calibration_samples': 0})
    if not live_sample or live_sample.get('forge_pv_kw') is None:
        with store.connect() as con:
            recent = con.execute("SELECT forge_pv_kw FROM pv_readings WHERE source='mqtt_live' AND timestamp>=? "
                                 "ORDER BY timestamp DESC LIMIT 1", ((now - timedelta(minutes=10)).isoformat(),)).fetchone()
        live_sample = {'forge_pv_kw': recent[0]} if recent else None
    try:
        at, g, t = current_weather(fetch=fetch)
    except (URLError, OSError, ValueError, KeyError) as error:
        at = g = t = None
        result['weather_error'] = str(error)[:200]
    power = live_sample.get('forge_pv_kw') if live_sample else None
    if power is not None and g is not None and g >= MIN_IRRADIANCE and power > DAYLIGHT_KW:
        raw = power / model_factor(g, t)
        k_eff = min(max(raw, COLD_START_BOUNDS[0]), COLD_START_BOUNDS[1])
        result.update({'k_eff_kwp': round(k_eff, 4), 'calibration_samples': 1, 'cold_start':
                       {'forge_pv_kw': power, 'irradiance_w_m2': g, 'temperature_c': t,
                        'weather_time': at.isoformat() if at else None, 'raw_k_eff': round(raw, 4),
                        'bounded': raw != k_eff}})
    elif previous.get('k_eff_kwp') and previous.get('method') != 'default':
        result.update({k: previous[k] for k in ('k_eff_kwp', 'calibration_samples', 'method', 'cold_start') if k in previous})
        result['note'] = 'Ancienne calibration conservée : pas de mesure de jour exploitable maintenant.'
        result['mode'] = previous.get('mode', 'provisional')
    else:
        result.update({'k_eff_kwp': DEFAULT_KWP, 'method': 'default',
                       'note': 'Nuit, flux hors ligne ou irradiance faible : valeur par défaut 4,0 kWp en attendant des mesures.'})
    return result


# --------------------------------------------------------------- backfill ----

def _floor(instant, step=SLOT):
    seconds = int(step.total_seconds())
    return datetime.fromtimestamp(int(instant.timestamp()) // seconds * seconds, UTC)


def gaps_to_fill(start, end):
    """Spans without measured rows: before the first real row and outages > 30 min."""
    with store.connect() as con:
        real = [(parse_time(ts), interval) for ts, interval in con.execute(
            "SELECT timestamp, interval_s FROM pv_readings WHERE source IN ('mqtt_live','imported_real') "
            "AND timestamp>=? AND timestamp<? ORDER BY timestamp",
            ((start - HOUR).isoformat(), end.isoformat()))]
    gaps, cursor, initial = [], start, True
    for instant, interval in real:
        if instant > cursor and (initial or instant - cursor > MIN_GAP):
            gaps.append((cursor, instant))
        initial = False
        cursor = max(cursor, instant + timedelta(seconds=interval))
    if end > cursor and (initial or end - cursor > MIN_GAP):
        gaps.append((cursor, end))
    return gaps


def run_backfill(*, recalibrate=False, live_sample=None, fetch=fetch_json, now=None, reestimate=False):
    """Idempotent Tier 2 reconstruction from pv_backfill_start; never touches measured rows."""
    if not RUN_LOCK.acquire(blocking=False):
        raise Busy('Une reconstitution PV est déjà en cours.')
    try:
        pv.ensure_schema()
        now = now or datetime.now(UTC)
        settings = pv.get_settings()
        first_day = date.fromisoformat(settings['pv_backfill_start'])
        start = pv.local_day_bounds(first_day)[0]
        calibration = pv.get_meta('calibration')
        if recalibrate or not calibration:
            calibration = calibrate(live_sample=live_sample, fetch=fetch, now=now)
            pv.set_meta('calibration', calibration)
            reestimate = True
        k_eff = calibration['k_eff_kwp']
        with store.LOCK, store.connect() as con:
            removed = con.execute("DELETE FROM pv_readings WHERE source='estimated_openmeteo' AND timestamp<?",
                                  (start.isoformat(),)).rowcount
            if reestimate:
                removed += con.execute("DELETE FROM pv_readings WHERE source='estimated_openmeteo'").rowcount
        end = _floor(now, HOUR)
        gaps = gaps_to_fill(start, end)
        with store.connect() as con:
            existing = {parse_time(ts) for (ts,) in con.execute(
                "SELECT timestamp FROM pv_readings WHERE source='estimated_openmeteo' AND timestamp>=?",
                (start.isoformat(),))}
        slots = []
        for left, right in gaps:
            cursor = _floor(left) if _floor(left) == left else _floor(left) + SLOT
            while cursor + SLOT <= right:
                if cursor not in existing:      # Idempotent: only new slots are estimated.
                    slots.append(cursor)
                cursor += SLOT
        written, weather_error, missing = 0, None, 0
        if slots:
            hours = hourly_weather(slots[0].date(), (slots[-1] + SLOT).date(), fetch=fetch)
            if not hours:
                weather_error = 'Open-Meteo injoignable : aucune donnée météo, reconstitution reportée.'
            rows = []
            for slot in slots:
                label = _floor(slot, HOUR) + HOUR          # Radiation labelled at the end of its hour.
                weather = hours.get(label)
                if weather is None:
                    missing += 1
                    continue
                g, t_end, quality = weather
                t_start = hours.get(label - HOUR, (None, t_end, None))[1]
                t_amb = (t_start + t_end) / 2 if t_start is not None else t_end
                kw = estimate_kw(k_eff, g, t_amb)
                rows.append({'timestamp': slot.isoformat(), 'forge_pv_kw': kw, 'campus_avg_pv_kw': None,
                             'campus_total_pv_kw': None, 'active_inverters': None,
                             'energy_kwh': kw * pv.ESTIMATE_SLOT_S / 3600, 'source': pv.ESTIMATED,
                             'quality': quality, 'interval_s': pv.ESTIMATE_SLOT_S})
            written = pv.write_rows(rows)
        last_day = now.astimezone(CASA).date()
        days = pv.rebuild_days(first_day, last_day)
        totals = pv.summary(start, now, with_pm5110=False, with_series=False)
        first_live = pv.first_real_timestamp()
        report = {'ran_at': now.isoformat(), 'start': start.isoformat(), 'end': end.isoformat(),
                  'backfill_start': settings['pv_backfill_start'], 'days': days,
                  'first_measured_utc': first_live.isoformat() if first_live else None,
                  'gaps': [[a.isoformat(), b.isoformat()] for a, b in gaps][:50], 'gap_count': len(gaps),
                  'slots_planned': len(slots), 'slots_written': written, 'slots_without_weather': missing,
                  'estimated_rows_removed': removed, 'k_eff_kwp': k_eff, 'calibration_mode': calibration.get('mode'),
                  'measured_kwh': totals['measured_kwh'], 'estimated_kwh': totals['estimated_kwh'],
                  'pv_kwh': totals['pv_kwh'], 'weather_error': weather_error,
                  'tier1': 'Aucune source historique réelle accessible en lecture seule; import CSV disponible.'}
        pv.set_meta('backfill', report)
        return report
    finally:
        RUN_LOCK.release()


# ------------------------------------------------------------- CSV import ----

def _parse_instant(text, naive_tz):
    text = text.strip()
    try:
        number = float(text)
    except ValueError:
        value = datetime.fromisoformat(text.replace('Z', '+00:00').replace(' ', 'T', 1))
        if value.tzinfo is None:
            value = value.replace(tzinfo=naive_tz)
        return value.astimezone(UTC)
    if not math.isfinite(number):
        raise ValueError('horodatage invalide')
    return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, UTC)


def import_csv(text: str, *, naive_timezone='Africa/Casablanca', max_rows=500_000):
    """Import real PV history (source = imported_real). Columns: timestamp, forge_pv_kw
    and optionally energy_kwh, interval_s, campus_avg_pv_kw, campus_total_pv_kw, active_inverters."""
    naive_tz = CASA if naive_timezone == 'Africa/Casablanca' else ZoneInfo(naive_timezone)
    sample = text[:4096]
    delimiter = ';' if sample.count(';') > sample.count(',') else ','
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')), delimiter=delimiter)
    fields = {name.strip().lower() for name in (reader.fieldnames or [])}
    if not {'timestamp', 'forge_pv_kw'} <= fields:
        raise ValueError('Colonnes requises : timestamp et forge_pv_kw.')
    parsed = []
    for number, raw in enumerate(reader, start=2):
        if len(parsed) >= max_rows:
            raise ValueError(f'Import limité à {max_rows} lignes.')
        row = {k.strip().lower(): (v or '').strip() for k, v in raw.items() if k}
        try:
            instant = _parse_instant(row['timestamp'], naive_tz).replace(microsecond=0)
            power = float(row['forge_pv_kw'])
            if not math.isfinite(power) or not 0 <= power <= 1000:
                raise ValueError('puissance hors limites')

            def optional(name, kind=float, low=0.0, high=1e6):
                if not row.get(name):
                    return None
                value = kind(float(row[name]))
                if not math.isfinite(value) or not low <= value <= high:
                    raise ValueError(f'{name} hors limites')
                return value
            parsed.append({'instant': instant, 'forge_pv_kw': power, 'energy_kwh': optional('energy_kwh'),
                           'interval_s': optional('interval_s', int, 1, 86400),
                           'campus_avg_pv_kw': optional('campus_avg_pv_kw', high=1000),
                           'campus_total_pv_kw': optional('campus_total_pv_kw', high=10000),
                           'active_inverters': optional('active_inverters', int, 0, 64)})
        except (ValueError, KeyError) as error:
            raise ValueError(f'Ligne {number} invalide : {error}') from None
    parsed.sort(key=lambda item: item['instant'])
    rows = []
    for i, item in enumerate(parsed):
        interval = item['interval_s']
        if interval is None:
            following = parsed[i + 1]['instant'] if i + 1 < len(parsed) else None
            gap = (following - item['instant']).total_seconds() if following else None
            interval = int(gap) if gap and 0 < gap <= 3600 else 60
        energy = item['energy_kwh'] if item['energy_kwh'] is not None else item['forge_pv_kw'] * interval / 3600
        rows.append({'timestamp': item['instant'].isoformat(), 'forge_pv_kw': item['forge_pv_kw'],
                     'campus_avg_pv_kw': item['campus_avg_pv_kw'], 'campus_total_pv_kw': item['campus_total_pv_kw'],
                     'active_inverters': item['active_inverters'], 'energy_kwh': energy, 'source': 'imported_real',
                     'quality': 'imported', 'interval_s': interval})
    written = pv.write_rows(rows)
    if rows:
        pv.rebuild_days(parse_time(rows[0]['timestamp']).astimezone(CASA).date(),
                        parse_time(rows[-1]['timestamp']).astimezone(CASA).date())
    return {'rows': len(rows), 'written': written, 'skipped_existing_real': len(rows) - written,
            'first': rows[0]['timestamp'] if rows else None, 'last': rows[-1]['timestamp'] if rows else None}


# ------------------------------------------------------------ maintenance ----

class Maintenance:
    """Background upkeep: first calibration/backfill at install, then every 6 h."""

    def __init__(self):
        self.stop_event = threading.Event()
        self.thread = None

    def start(self, collector, first_delay=90, interval=6 * 3600):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(collector, first_delay, interval),
                                       name='forge-pv-maintenance', daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _run(self, collector, first_delay, interval):
        if self.stop_event.wait(first_delay):
            return
        while not self.stop_event.is_set():
            try:
                self.tick(collector)
            except Busy:
                pass
            except Exception:
                LOGGER.exception('Maintenance PV en échec; nouvelle tentative plus tard.')
            if self.stop_event.wait(interval):
                return

    @staticmethod
    def tick(collector):
        settings = pv.get_settings()
        if not settings['pv_enabled']:
            return None
        calibration = pv.get_meta('calibration')
        sample = collector.snapshot() if collector else None
        if calibration is None:
            return run_backfill(recalibrate=True, live_sample=sample)
        if (calibration.get('mode') != 'calibrated' and not calibration.get('auto_recalibrated')
                and pv.daylight_live_minutes(DAYLIGHT_KW) >= CALIBRATED_MIN_MINUTES):
            report = run_backfill(recalibrate=True, live_sample=sample)
            updated = pv.get_meta('calibration')
            updated['auto_recalibrated'] = True
            pv.set_meta('calibration', updated)
            return report
        return run_backfill(live_sample=sample)   # Fills new outages > 30 min only.


MAINTENANCE = Maintenance()


# -------------------------------------------------------------------- CLI ----

def main(argv=None):
    parser = argparse.ArgumentParser(description='Historique PV Forge Énergie')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status')
    sub.add_parser('backfill')
    sub.add_parser('recalibrate')
    sub.add_parser('rebuild')
    imp = sub.add_parser('import-csv')
    imp.add_argument('file')
    imp.add_argument('--naive-timezone', default='Africa/Casablanca')
    args = parser.parse_args(argv)
    store.init_db()
    pv.init_db()
    if args.command == 'status':
        out = {'settings': pv.get_settings(), 'calibration': pv.get_meta('calibration'),
               'backfill': pv.get_meta('backfill'), 'first_measured': str(pv.first_real_timestamp())}
    elif args.command == 'backfill':
        out = run_backfill()
    elif args.command == 'recalibrate':
        out = run_backfill(recalibrate=True)
    elif args.command == 'rebuild':
        out = {'days': pv.rebuild_all()}
    else:
        with open(args.file, encoding='utf-8-sig') as handle:
            out = import_csv(handle.read(), naive_timezone=args.naive_timezone)
    json.dump(pv.json_safe(out), sys.stdout, indent=2, ensure_ascii=False, default=str)
    print()


if __name__ == '__main__':
    main()
