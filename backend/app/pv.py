"""Photovoltaic production monitoring, isolated from the PM5110 billing engine.

The Forge Huawei SUN2000 inverter injects upstream of the PM5110: the meter
already measures gross workshop consumption. PV figures are therefore reported
next to the bill (production, upstream coverage ratio, avoided cost, avoided
CO2), never added to or subtracted from PM5110 energy or ONEE totals.

Nothing in this module writes to ``readings``, ``tariff_versions`` or
``invoices``. All PV rows carry an explicit provenance ``source``.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
from bisect import bisect_right
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Iterable, Literal

from pydantic import BaseModel, Field, field_validator

from . import site_defaults, store
from .engine import CASA, UTC, D, charge_line, parse_time, period_at

LOGGER = logging.getLogger(__name__)

SOURCES = ('mqtt_live', 'imported_real', 'estimated_openmeteo')
REAL_SOURCES = ('mqtt_live', 'imported_real')
ESTIMATED = 'estimated_openmeteo'
LIVE_BUCKET_S = 60
ESTIMATE_SLOT_S = 900
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
# Fleet benchmark: Forge more than 15 % below the other inverters for 15 live minutes.
ANOMALY_DEFICIT = 0.15
ANOMALY_MIN_CAMPUS_KW = 0.5
ANOMALY_MIN_MINUTES = 15
INVERTER_NAMES = ('aeee', 'civil', 'mathinfo', 'mecanique', 'materiaux', 'energetique',
                  'bibliotheque', 'scolarite', 'administration', 'forge')
PROVENANCE_NOTE = ('Onduleur Huawei SUN2000 injecté en amont du PM5110 — facturation ONEE inchangée. '
                   'La production PV n’est jamais ajoutée ni soustraite de la consommation PM5110.')
SOURCE_LABELS = {'mqtt_live': 'PV mesuré (MQTT)', 'imported_real': 'PV mesuré (import)',
                 ESTIMATED: 'PV reconstitué (Open-Meteo calibré)'}

_schema_ready: set[str] = set()
_schema_lock = threading.Lock()


# ---------------------------------------------------------------- schema ----

SCHEMA = f'''
CREATE TABLE IF NOT EXISTS pv_readings (
  timestamp TEXT PRIMARY KEY,
  forge_pv_kw REAL NOT NULL CHECK (forge_pv_kw >= 0),
  campus_avg_pv_kw REAL,
  campus_total_pv_kw REAL,
  active_inverters INTEGER,
  energy_kwh REAL NOT NULL CHECK (energy_kwh >= 0),
  source TEXT NOT NULL CHECK (source IN ('mqtt_live','imported_real','estimated_openmeteo')),
  quality TEXT DEFAULT 'ok',
  interval_s INTEGER NOT NULL DEFAULT {LIVE_BUCKET_S} CHECK (interval_s > 0));
CREATE INDEX IF NOT EXISTS ix_pv_source_timestamp ON pv_readings(source, timestamp);
CREATE TABLE IF NOT EXISTS pv_daily_checkpoints (
  day TEXT PRIMARY KEY,
  pv_kwh REAL, pv_peak_kw REAL, avoided_cost_mad REAL, avoided_co2_kg REAL,
  hp_kwh REAL, hpt_kwh REAL, hc_kwh REAL,
  campus_avg_kwh REAL, fleet_ratio_pct REAL,
  measured_ratio REAL, source_summary TEXT,
  measured_kwh REAL, estimated_kwh REAL, detail TEXT,
  updated_at TEXT);
CREATE TABLE IF NOT EXISTS pv_anomalies (
  start TEXT PRIMARY KEY, end TEXT NOT NULL, day TEXT NOT NULL,
  minutes INTEGER NOT NULL, deficit_pct REAL NOT NULL, forge_kw REAL, campus_avg_kw REAL);
CREATE INDEX IF NOT EXISTS ix_pv_anomalies_day ON pv_anomalies(day);
CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pv_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
'''


def init_db():
    """Idempotent, additive migration: new tables only, existing tables untouched."""
    with store.LOCK, store.connect() as con:
        con.executescript(SCHEMA)
        # v1.1: the former PV-only default (0.65) gives way to the single app-wide tariff factor.
        migrated = not con.execute("SELECT 1 FROM pv_meta WHERE key='co2_shared_factor'").fetchone()
        if migrated:
            con.execute("DELETE FROM app_settings WHERE key='pv_co2_factor_kg_kwh' AND value IN ('0.65','null')")
            con.execute("INSERT INTO pv_meta(key,value,updated_at) VALUES('co2_shared_factor','true',?)",
                        (datetime.now(UTC).isoformat(),))
    with _schema_lock:
        _schema_ready.add(str(store.DB))
    if migrated:
        rebuild_all()   # Daily avoided CO2 recomputed once with the shared factor.


def ensure_schema():
    if str(store.DB) not in _schema_ready:
        init_db()


# -------------------------------------------------------------- settings ----

DEFAULT_SETTINGS = {
    'pv_enabled': True,
    # Broker and topic come from the environment (site_defaults); an empty host keeps the collector idle.
    'pv_mqtt_host': site_defaults.MQTT_HOST,
    'pv_mqtt_port': site_defaults.MQTT_PORT,
    'pv_mqtt_topic': site_defaults.PV_TOPIC,
    'pv_parse_mode': 'array_index',
    'pv_array_index': site_defaults.PV_ARRAY_INDEX,
    'pv_json_key': 'kw',
    'pv_co2_factor_kg_kwh': None,   # None: the tariff factor, exactly as for PM5110 consumption.
    'pv_backfill_start': '2026-11-12',
    'pv_include_estimated': True,
}
HOST = re.compile(r'^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$')


class PvSettings(BaseModel):
    pv_enabled: bool = True
    pv_mqtt_host: str = Field(site_defaults.MQTT_HOST, max_length=253)   # '' = not configured (collector idle)
    pv_mqtt_port: int = Field(site_defaults.MQTT_PORT, ge=1, le=65535)
    pv_mqtt_topic: str = Field(site_defaults.PV_TOPIC, min_length=1, max_length=200)
    pv_parse_mode: Literal['array_index', 'float', 'json_key'] = 'array_index'
    pv_array_index: int = Field(site_defaults.PV_ARRAY_INDEX, ge=0, le=63)
    pv_json_key: str = Field('kw', min_length=1, max_length=100)
    pv_co2_factor_kg_kwh: float | None = Field(None, ge=0, le=5)
    pv_backfill_start: date = date(2026, 11, 12)
    pv_include_estimated: bool = True

    @field_validator('pv_mqtt_host')
    @classmethod
    def host(cls, value):
        value = value.strip()
        if value and not HOST.match(value):
            raise ValueError('Nom d’hôte ou adresse IP du broker invalide.')
        return value

    @field_validator('pv_mqtt_topic')
    @classmethod
    def topic(cls, value):
        value = value.strip()
        if not value or any(c in value for c in '#+\x00'):
            raise ValueError('Le topic doit être un nom exact, sans caractère générique (# ou +).')
        return value

    @field_validator('pv_json_key')
    @classmethod
    def key(cls, value):
        value = value.strip()
        if not value or any(not part for part in value.split('.')):
            raise ValueError('Clé JSON invalide : utilisez par exemple « kw » ou « forge.kw ».')
        return value

    @field_validator('pv_backfill_start')
    @classmethod
    def start(cls, value):
        if not date(2020, 1, 1) <= value <= datetime.now(CASA).date():
            raise ValueError('La date de début de l’historique doit être comprise entre 2020 et aujourd’hui.')
        return value


def get_settings() -> dict:
    ensure_schema()
    values = dict(DEFAULT_SETTINGS)
    with store.connect() as con:
        for row in con.execute("SELECT key, value FROM app_settings WHERE key LIKE 'pv\\_%' ESCAPE '\\'"):
            if row['key'] in values:
                try:
                    values[row['key']] = json.loads(row['value'])
                except ValueError:
                    LOGGER.warning('Paramètre PV illisible ignoré : %s', row['key'])
    try:
        return PvSettings.model_validate(values).model_dump(mode='json')
    except ValueError:
        LOGGER.warning('Paramètres PV invalides en base : valeurs par défaut utilisées.')
        return PvSettings.model_validate(DEFAULT_SETTINGS).model_dump(mode='json')


def save_settings(new: PvSettings) -> dict:
    ensure_schema()
    now = datetime.now(UTC).isoformat()
    values = new.model_dump(mode='json')
    with store.LOCK, store.connect() as con:
        con.executemany('INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) '
                        'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                        [(key, json.dumps(value), now) for key, value in values.items()])
    return get_settings()


def get_meta(key, default=None):
    ensure_schema()
    with store.connect() as con:
        row = con.execute('SELECT value FROM pv_meta WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_meta(key, value):
    ensure_schema()
    with store.LOCK, store.connect() as con:
        con.execute('INSERT INTO pv_meta(key, value, updated_at) VALUES(?,?,?) '
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                    (key, json.dumps(value, default=str), datetime.now(UTC).isoformat()))


# --------------------------------------------------------------- parsing ----

def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError('valeur non numérique')
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('valeur non finie')
    return value


def parse_payload(payload: bytes | str, mode: str = 'array_index', index: int = 9, key: str = 'kw'):
    """Return a sample dict, or raise ValueError. Powers in kW, clamped >= 0.

    - ``array_index``: JSON array of inverter powers (campus PV topic); Forge at ``index``,
      the campus benchmark is the mean of every other element.
    - ``float``: a bare number (future ``forge_pv`` topic).
    - ``json_key``: a JSON object, dotted path to the Forge power (e.g. ``campus/pv/forge``).
    """
    text = payload.decode('utf-8') if isinstance(payload, (bytes, bytearray)) else str(payload)
    text = text.strip()
    if not text or len(text) > 8192:
        raise ValueError('message vide ou trop long')
    if mode == 'float':
        forge = _finite(json.loads(text))
        return {'forge_pv_kw': max(0.0, forge), 'campus_avg_pv_kw': None, 'campus_total_pv_kw': None,
                'active_inverters': None}
    data = json.loads(text)
    if mode == 'json_key':
        node = data
        for part in key.split('.'):
            if not isinstance(node, dict) or part not in node:
                raise ValueError(f'clé absente : {key}')
            node = node[part]
        forge = _finite(node)
        return {'forge_pv_kw': max(0.0, forge), 'campus_avg_pv_kw': None, 'campus_total_pv_kw': None,
                'active_inverters': None}
    if mode != 'array_index':
        raise ValueError('mode de lecture inconnu')
    if not isinstance(data, list) or not 0 <= index < len(data):
        raise ValueError(f'tableau sans indice {index}')
    values = [max(0.0, _finite(item)) for item in data]
    forge = values[index]
    others = values[:index] + values[index + 1:]
    return {'forge_pv_kw': forge,
            'campus_avg_pv_kw': sum(others) / len(others) if others else None,
            'campus_total_pv_kw': sum(values),
            'active_inverters': sum(1 for item in values if item > 0.01)}


def fleet_delta_pct(forge, campus_avg):
    if forge is None or campus_avg is None or campus_avg <= 0.05:
        return None
    return (forge - campus_avg) / campus_avg * 100


# ----------------------------------------------------- minute aggregation ----

def _iso(instant: datetime) -> str:
    return instant.astimezone(UTC).replace(microsecond=0).isoformat()


class MinuteAggregator:
    """Downsample ~1 Hz samples into 60-second buckets.

    Energy is the trapezoidal integral of the Forge power between consecutive
    samples, split at minute boundaries by linear interpolation. Gaps longer
    than ``max_gap_s`` are left unintegrated (never filled).
    """

    def __init__(self, max_gap_s=15.0):
        self.max_gap_s = max_gap_s
        self.previous = None        # (epoch seconds, forge kW)
        self.buckets = {}           # minute epoch -> accumulator
        self.flushed_until = 0      # Minutes before this epoch are already persisted.

    def _bucket(self, minute):
        bucket = self.buckets.get(minute)
        if bucket is None:
            bucket = self.buckets[minute] = {'energy_kws': 0.0, 'covered_s': 0.0, 'n': 0,
                                             'forge': 0.0, 'avg': 0.0, 'avg_n': 0, 'total': 0.0,
                                             'total_n': 0, 'active': 0, 'active_n': 0}
        return bucket

    def add(self, epoch: float, sample: dict):
        forge = sample['forge_pv_kw']
        if self.previous is not None and epoch <= self.previous[0]:
            return  # Out-of-order or duplicate delivery: ignore.
        minute = int(epoch // 60) * 60
        if minute < self.flushed_until:
            self.previous = (epoch, forge)
            return  # Late sample for a minute already written: never rewrite it partially.
        bucket = self._bucket(minute)
        bucket['n'] += 1
        bucket['forge'] += forge
        if sample.get('campus_avg_pv_kw') is not None:
            bucket['avg'] += sample['campus_avg_pv_kw']
            bucket['avg_n'] += 1
        if sample.get('campus_total_pv_kw') is not None:
            bucket['total'] += sample['campus_total_pv_kw']
            bucket['total_n'] += 1
        if sample.get('active_inverters') is not None:
            bucket['active'] = max(bucket['active'], sample['active_inverters'])
            bucket['active_n'] += 1
        if self.previous is not None:
            t0, p0 = self.previous
            if epoch - t0 <= self.max_gap_s:
                cursor = t0
                while cursor < epoch:
                    stop = min(epoch, (cursor // 60 + 1) * 60)
                    pa = p0 + (forge - p0) * (cursor - t0) / (epoch - t0)
                    pb = p0 + (forge - p0) * (stop - t0) / (epoch - t0)
                    if int(cursor // 60) * 60 >= self.flushed_until:
                        part = self._bucket(int(cursor // 60) * 60)
                        part['energy_kws'] += (pa + pb) / 2 * (stop - cursor)
                        part['covered_s'] += stop - cursor
                    cursor = stop
        self.previous = (epoch, forge)

    def flush(self, before_epoch: float):
        """Pop finished buckets (minute end <= before_epoch) as pv_readings rows."""
        rows = []
        for minute in sorted(m for m in self.buckets if m + 60 <= before_epoch):
            b = self.buckets.pop(minute)
            self.flushed_until = max(self.flushed_until, minute + 60)
            if not b['n'] and b['covered_s'] < 1:
                continue
            covered = b['covered_s']
            mean_forge = b['energy_kws'] / covered if covered >= 1 else (b['forge'] / b['n'] if b['n'] else 0.0)
            rows.append({
                'timestamp': _iso(datetime.fromtimestamp(minute, UTC)),
                'forge_pv_kw': max(0.0, mean_forge),
                'campus_avg_pv_kw': b['avg'] / b['avg_n'] if b['avg_n'] else None,
                'campus_total_pv_kw': b['total'] / b['total_n'] if b['total_n'] else None,
                'active_inverters': b['active'] if b['active_n'] else None,
                'energy_kwh': max(0.0, b['energy_kws'] / 3600),
                'source': 'mqtt_live',
                'quality': 'ok' if covered >= 50 else 'partial',
                'interval_s': LIVE_BUCKET_S,
            })
        return rows

    def pending_energy_kwh(self):
        return sum(b['energy_kws'] for b in self.buckets.values()) / 3600


def trapezoid_kwh(samples: Iterable[tuple[float, float]], max_gap_s=15.0) -> float:
    """Trapezoidal energy (kWh) of (epoch seconds, kW) samples, skipping long gaps."""
    total, previous = 0.0, None
    for t, p in samples:
        if previous is not None and 0 < t - previous[0] <= max_gap_s:
            total += (previous[1] + p) / 2 * (t - previous[0])
        previous = (t, p)
    return total / 3600


# ------------------------------------------------------------- storage -----

ROW_FIELDS = ('timestamp', 'forge_pv_kw', 'campus_avg_pv_kw', 'campus_total_pv_kw', 'active_inverters',
              'energy_kwh', 'source', 'quality', 'interval_s')


def write_rows(rows: list[dict]) -> int:
    """Insert PV rows under the provenance rule.

    Real rows (``mqtt_live``/``imported_real``) replace any estimated row at the
    same instant and delete estimated slots they overlap; they never replace a
    real row of another source. Estimated rows never replace real data and are
    skipped where any real row overlaps them.
    """
    if not rows:
        return 0
    ensure_schema()
    written = 0
    # Short transactions so that PM5110 ingestion is never held up by a large backfill.
    for offset in range(0, len(rows), 200):
        written += _write_chunk(rows[offset:offset + 200])
    return written


def _write_chunk(rows):
    written = 0
    with store.LOCK, store.connect() as con:
        for row in rows:
            if row['source'] not in SOURCES:
                raise ValueError('source PV inconnue')
            values = tuple(row.get(field) for field in ROW_FIELDS)
            start = parse_time(row['timestamp'])
            end = start + timedelta(seconds=row['interval_s'])
            if row['source'] == ESTIMATED:
                if _real_overlap(con, start, end):
                    continue
                cursor = con.execute(
                    f"INSERT INTO pv_readings({','.join(ROW_FIELDS)}) VALUES(?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(timestamp) DO UPDATE SET "
                    + ','.join(f'{f}=excluded.{f}' for f in ROW_FIELDS[1:])
                    + " WHERE pv_readings.source=?", (*values, ESTIMATED))
            else:
                # Estimated slots overlapping this real interval give way to the measurement.
                con.execute('DELETE FROM pv_readings WHERE source=? AND timestamp<? AND timestamp>?',
                            (ESTIMATED, _iso(end), _iso(start - timedelta(seconds=ESTIMATE_SLOT_S))))
                cursor = con.execute(
                    f"INSERT INTO pv_readings({','.join(ROW_FIELDS)}) VALUES(?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(timestamp) DO UPDATE SET "
                    + ','.join(f'{f}=excluded.{f}' for f in ROW_FIELDS[1:])
                    + " WHERE pv_readings.source=? OR pv_readings.source=excluded.source",
                    (*values, ESTIMATED))
            written += cursor.rowcount > 0
    return written


def _real_overlap(con, start, end):
    for ts, interval in con.execute(
            'SELECT timestamp, interval_s FROM pv_readings WHERE source!=? AND timestamp<? AND timestamp>=?',
            (ESTIMATED, _iso(end), _iso(start - timedelta(hours=1)))):
        if parse_time(ts) + timedelta(seconds=interval) > start:
            return True
    return False


def first_real_timestamp():
    ensure_schema()
    with store.connect() as con:
        row = con.execute("SELECT MIN(timestamp) FROM pv_readings WHERE source IN ('mqtt_live','imported_real')").fetchone()
    return parse_time(row[0]) if row and row[0] else None


def daylight_live_minutes(threshold_kw=0.25):
    ensure_schema()
    with store.connect() as con:
        return con.execute("SELECT COUNT(*) FROM pv_readings WHERE source='mqtt_live' AND forge_pv_kw>?",
                           (threshold_kw,)).fetchone()[0]


# ------------------------------------------------------ tariff (TOU) split ----

class TouContext:
    """Same tariff versions and period lookups as the billing engine (read-only)."""

    def __init__(self, versions=None):
        from .analytics import TariffView  # Read-only reuse of the billing period tables.
        self.versions = versions if versions is not None else store.versions()
        self.effective = [parse_time(v['effective_at']) for v in self.versions]
        self.views = [TariffView(v) for v in self.versions]
        self.by_id = {v['id']: v for v in self.versions}

    def lookup(self, instant):
        index = bisect_right(self.effective, instant) - 1
        if index < 0:
            return None, None
        view = self.views[index]
        local = instant.astimezone(CASA)
        code = view.day_codes(local.month * 100 + local.day)[local.hour * 60 + local.minute]
        if code is None:
            try:
                code = period_at(view.config, instant)
            except ValueError:
                return view.id, None
        return view.id, code

    def split(self, start, seconds, kwh):
        """Energy spread uniformly over [start, start+seconds), per (version, period)."""
        if kwh <= 0:
            return []
        if seconds <= 60 and start.second == 0:
            version, code = self.lookup(start)
            return [(version, code, kwh)]
        parts, cursor, end = {}, start, start + timedelta(seconds=seconds)
        while cursor < end:
            stop = min(end, cursor.replace(second=0, microsecond=0) + MINUTE)
            key = self.lookup(cursor)
            parts[key] = parts.get(key, 0.0) + kwh * (stop - cursor).total_seconds() / seconds
            cursor = stop
        return [(version, code, value) for (version, code), value in parts.items()]

    def avoided_cost(self, energy_by_line):
        """Avoided ONEE energy charges with the billing rounding (HALF_UP per line, TTC)."""
        net = tax = D(0)
        lines = []
        for (version, code), kwh in sorted(energy_by_line.items(), key=lambda item: (item[0][0], item[0][1])):
            config = self.by_id.get(version)
            if config is None or code is None or code not in config['rates'] or kwh <= 0:
                continue
            amount = charge_line(D(round(kwh, 6)), config['rates'][code], config['vat_rate'], config['prices_include_vat'])
            net += amount['net']
            tax += amount['tax']
            lines.append({'version_id': version, 'period': code, 'energy_kwh': kwh,
                          'rate': config['rates'][code], **amount})
        return {'net': net, 'tax': tax, 'total': net + tax, 'lines': lines}

    def synthetic(self):
        return any(v.get('synthetic') for v in self.versions)

    def co2(self, energy_by_line, override=None):
        """Avoided CO2 (kg): each tariff version's factor, as the PM5110 carbon footprint, unless overridden."""
        total = 0.0
        for (version, _), kwh in energy_by_line.items():
            config = self.by_id.get(version)
            factor = override if override is not None else (float(config['co2_kg_per_kwh']) if config else None)
            if factor is not None:
                total += kwh * factor
        return total

    def current_co2_factor(self, override=None, instant=None):
        if override is not None:
            return override
        index = bisect_right(self.effective, instant or datetime.now(UTC)) - 1
        return float(self.versions[index]['co2_kg_per_kwh']) if index >= 0 else None


# ---------------------------------------------------- daily aggregation ----

def local_day_bounds(day: date):
    start = datetime(day.year, day.month, day.day, tzinfo=CASA).astimezone(UTC)
    following = day + DAY
    end = datetime(following.year, following.month, following.day, tzinfo=CASA).astimezone(UTC)
    return start, end


def fetch_rows(start: datetime, end: datetime):
    ensure_schema()
    with store.connect() as con:
        return [dict(row) for row in con.execute(
            f"SELECT {','.join(ROW_FIELDS)} FROM pv_readings WHERE timestamp>=? AND timestamp<? ORDER BY timestamp",
            (_iso(start), _iso(end)))]


def detect_anomalies(rows):
    """Runs of >= 15 consecutive live minutes with Forge > 15 % below the campus mean."""
    events, run = [], []

    def close():
        if len(run) >= ANOMALY_MIN_MINUTES:
            forge = sum(r['forge_pv_kw'] for r in run) / len(run)
            campus = sum(r['campus_avg_pv_kw'] for r in run) / len(run)
            first = parse_time(run[0]['timestamp'])
            events.append({'start': run[0]['timestamp'],
                           'end': _iso(parse_time(run[-1]['timestamp']) + timedelta(seconds=run[-1]['interval_s'])),
                           'day': first.astimezone(CASA).date().isoformat(), 'minutes': len(run),
                           'deficit_pct': (campus - forge) / campus * 100, 'forge_kw': forge, 'campus_avg_kw': campus})
        run.clear()

    previous = None
    for row in rows:
        if row['source'] != 'mqtt_live':
            continue
        instant = parse_time(row['timestamp'])
        campus = row.get('campus_avg_pv_kw')
        bad = (campus is not None and campus > ANOMALY_MIN_CAMPUS_KW
               and row['forge_pv_kw'] < (1 - ANOMALY_DEFICIT) * campus)
        contiguous = previous is not None and instant - previous == MINUTE
        if not bad or (run and not contiguous):
            close()
        if bad:
            run.append(row)
        previous = instant
    close()
    return events


def aggregate(rows, tou: TouContext):
    """Additive statistics of a set of PV rows, split by provenance class."""
    stats = {'measured_kwh': 0.0, 'estimated_kwh': 0.0, 'measured_s': 0.0, 'estimated_s': 0.0,
             'peak_measured_kw': None, 'peak_estimated_kw': None, 'peak_measured_at': None, 'peak_estimated_at': None,
             'campus_avg_kwh': 0.0, 'fleet_forge_kwh': 0.0, 'live_minutes': 0, 'imported_rows': 0,
             'tou': {'measured': {}, 'estimated': {}}}
    for row in rows:
        kind = 'estimated' if row['source'] == ESTIMATED else 'measured'
        kwh = row['energy_kwh'] or 0.0
        stats[kind + '_kwh'] += kwh
        stats[kind + '_s'] += row['interval_s']
        peak_key = 'peak_' + kind + '_kw'
        if stats[peak_key] is None or row['forge_pv_kw'] > stats[peak_key]:
            stats[peak_key] = row['forge_pv_kw']
            stats['peak_' + kind + '_at'] = row['timestamp']
        if row['source'] == 'mqtt_live':
            stats['live_minutes'] += 1
        elif row['source'] == 'imported_real':
            stats['imported_rows'] += 1
        if row['source'] != ESTIMATED and row.get('campus_avg_pv_kw') is not None:
            # Same basis on both sides (mean powers over the bucket), so partial minutes do not bias the ratio.
            stats['campus_avg_kwh'] += row['campus_avg_pv_kw'] * row['interval_s'] / 3600
            stats['fleet_forge_kwh'] += row['forge_pv_kw'] * row['interval_s'] / 3600
        for version, code, part in tou.split(parse_time(row['timestamp']), row['interval_s'], kwh):
            line = f'{version}|{code}'
            stats['tou'][kind][line] = stats['tou'][kind].get(line, 0.0) + part
    return stats


def merge(total, part):
    for key in ('measured_kwh', 'estimated_kwh', 'measured_s', 'estimated_s', 'campus_avg_kwh',
                'fleet_forge_kwh', 'live_minutes', 'imported_rows'):
        total[key] += part.get(key, 0) or 0
    for kind in ('measured', 'estimated'):
        peak = part.get(f'peak_{kind}_kw')
        if peak is not None and (total[f'peak_{kind}_kw'] is None or peak > total[f'peak_{kind}_kw']):
            total[f'peak_{kind}_kw'], total[f'peak_{kind}_at'] = peak, part.get(f'peak_{kind}_at')
        for line, kwh in part['tou'][kind].items():
            total['tou'][kind][line] = total['tou'][kind].get(line, 0.0) + kwh
    return total


def empty_stats():
    return aggregate([], None)


def _lines(tou_maps):
    lines = {}
    for mapping in tou_maps:
        for key, kwh in mapping.items():
            version, code = key.split('|')
            parsed = (int(version) if version not in ('None', '') else None, None if code == 'None' else code)
            lines[parsed] = lines.get(parsed, 0.0) + kwh
    return lines


def period_split(lines):
    """kWh per ONEE period: HC creuses, HPL pleines, HP pointe."""
    split = {'HC': 0.0, 'HPL': 0.0, 'HP': 0.0}
    for (_, code), kwh in lines.items():
        if code in split:
            split[code] += kwh
    return split


def rebuild_day(day: date, tou: TouContext | None = None, settings: dict | None = None):
    """Recompute one civil day's checkpoint and anomaly events from pv_readings."""
    tou = tou or TouContext()
    settings = settings or get_settings()
    start, end = local_day_bounds(day)
    rows = fetch_rows(start, end)
    stats = aggregate(rows, tou)
    events = detect_anomalies(rows)
    key = day.isoformat()
    with store.LOCK, store.connect() as con:
        con.execute('DELETE FROM pv_anomalies WHERE day=?', (key,))
        con.executemany('INSERT OR REPLACE INTO pv_anomalies(start,end,day,minutes,deficit_pct,forge_kw,campus_avg_kw) '
                        'VALUES(:start,:end,:day,:minutes,:deficit_pct,:forge_kw,:campus_avg_kw)', events)
        if not rows:
            con.execute('DELETE FROM pv_daily_checkpoints WHERE day=?', (key,))
            return None
        lines = _lines([stats['tou']['measured'], stats['tou']['estimated']])
        split = period_split(lines)
        cost = tou.avoided_cost(lines)
        total = stats['measured_kwh'] + stats['estimated_kwh']
        covered = stats['measured_s'] + stats['estimated_s']
        measured_ratio = stats['measured_s'] / covered if covered else None
        summary = 'live' if not stats['estimated_s'] else 'estimated' if not stats['measured_s'] else 'mixed'
        peaks = [p for p in (stats['peak_measured_kw'], stats['peak_estimated_kw']) if p is not None]
        fleet = stats['fleet_forge_kwh'] / stats['campus_avg_kwh'] * 100 if stats['campus_avg_kwh'] > 0.05 else None
        con.execute('''INSERT INTO pv_daily_checkpoints(day,pv_kwh,pv_peak_kw,avoided_cost_mad,avoided_co2_kg,
                         hp_kwh,hpt_kwh,hc_kwh,campus_avg_kwh,fleet_ratio_pct,measured_ratio,source_summary,
                         measured_kwh,estimated_kwh,detail,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(day) DO UPDATE SET pv_kwh=excluded.pv_kwh,pv_peak_kw=excluded.pv_peak_kw,
                         avoided_cost_mad=excluded.avoided_cost_mad,avoided_co2_kg=excluded.avoided_co2_kg,
                         hp_kwh=excluded.hp_kwh,hpt_kwh=excluded.hpt_kwh,hc_kwh=excluded.hc_kwh,
                         campus_avg_kwh=excluded.campus_avg_kwh,fleet_ratio_pct=excluded.fleet_ratio_pct,
                         measured_ratio=excluded.measured_ratio,source_summary=excluded.source_summary,
                         measured_kwh=excluded.measured_kwh,estimated_kwh=excluded.estimated_kwh,
                         detail=excluded.detail,updated_at=excluded.updated_at''',
                    (key, total, max(peaks) if peaks else None, float(cost['total']),
                     tou.co2(lines, settings['pv_co2_factor_kg_kwh']),
                     split['HPL'], split['HP'], split['HC'], stats['campus_avg_kwh'], fleet, measured_ratio, summary,
                     stats['measured_kwh'], stats['estimated_kwh'], json.dumps(stats), datetime.now(UTC).isoformat()))
    return stats


def rebuild_days(first: date, last: date):
    tou, settings = TouContext(), get_settings()
    day, count = first, 0
    while day <= last:
        rebuild_day(day, tou, settings)
        day += DAY
        count += 1
    return count


def rebuild_all():
    ensure_schema()
    with store.connect() as con:
        first, last = con.execute('SELECT MIN(timestamp), MAX(timestamp) FROM pv_readings').fetchone()
    if not first:
        with store.LOCK, store.connect() as con:
            con.execute('DELETE FROM pv_daily_checkpoints')
            con.execute('DELETE FROM pv_anomalies')
        return 0
    return rebuild_days(parse_time(first).astimezone(CASA).date(), parse_time(last).astimezone(CASA).date())


def checkpoints(first: date, last: date):
    ensure_schema()
    with store.connect() as con:
        return {row['day']: dict(row) for row in con.execute(
            'SELECT * FROM pv_daily_checkpoints WHERE day>=? AND day<=? ORDER BY day', (first.isoformat(), last.isoformat()))}


# -------------------------------------------------------------- summary ----

def _filter(stats, include_estimated):
    if include_estimated:
        return stats
    filtered = json.loads(json.dumps(stats))
    filtered['estimated_kwh'] = filtered['estimated_s'] = 0.0
    filtered['peak_estimated_kw'] = filtered['peak_estimated_at'] = None
    filtered['tou']['estimated'] = {}
    return filtered


def pm5110_energy(start, end):
    """Known PM5110 energy of the period, reusing a cached billing report when available."""
    from . import analytics
    db = str(store.DB.resolve())
    revision = store.report_revision('live', start, end)
    with analytics.CACHE_LOCK:
        for key in reversed(list(analytics.CACHE)):
            if key[:4] == (db, 'live', start, end) and key[4] == revision and not key[6]:
                return analytics.CACHE[key]['energy_kwh']
    return analytics.report('live', start, end)['energy_kwh']


def series(start, end, rows=None, *, minute=False, include_estimated=True):
    """PV chart points keyed like the billing report series (civil hour/day/minute)."""
    hourly = (end - start) <= timedelta(days=2)
    buckets = {}

    def bucket(key):
        if key not in buckets:
            buckets[key] = {'measured_kwh': 0.0, 'estimated_kwh': 0.0, 'measured_s': 0.0, 'estimated_s': 0.0,
                            'peak_kw': None}
        return buckets[key]

    if minute or hourly:
        rows = rows if rows is not None else fetch_rows(start, end)
        for row in rows:
            if row['source'] == ESTIMATED and not include_estimated:
                continue
            kind = 'estimated' if row['source'] == ESTIMATED else 'measured'
            first = parse_time(row['timestamp'])
            pieces = [(first, row['interval_s'], row['energy_kwh'])]
            if minute and row['interval_s'] > 60:
                count = row['interval_s'] // 60
                pieces = [(first + i * MINUTE, 60, row['energy_kwh'] / count) for i in range(count)]
            for instant, seconds, kwh in pieces:
                local = instant.astimezone(CASA)
                key = (local.replace(second=0, microsecond=0) if minute
                       else local.replace(minute=0, second=0, microsecond=0)).isoformat()
                b = bucket(key)
                b[kind + '_kwh'] += kwh
                b[kind + '_s'] += seconds
                if b['peak_kw'] is None or row['forge_pv_kw'] > b['peak_kw']:
                    b['peak_kw'] = row['forge_pv_kw']
    else:
        first_day, last_day = start.astimezone(CASA).date(), (end - timedelta(microseconds=1)).astimezone(CASA).date()
        for day, row in checkpoints(first_day, last_day).items():
            b = bucket(day)
            stats = json.loads(row['detail'])
            b['measured_kwh'], b['measured_s'] = stats['measured_kwh'], stats['measured_s']
            b['peak_kw'] = stats['peak_measured_kw']
            if include_estimated:
                b['estimated_kwh'], b['estimated_s'] = stats['estimated_kwh'], stats['estimated_s']
                if stats['peak_estimated_kw'] is not None and (b['peak_kw'] is None or stats['peak_estimated_kw'] > b['peak_kw']):
                    b['peak_kw'] = stats['peak_estimated_kw']
    points = []
    for key, b in sorted(buckets.items(), key=lambda kv: parse_time(kv[0]) if 'T' in kv[0] else kv[0]):
        total = b['measured_kwh'] + b['estimated_kwh']
        covered = b['measured_s'] + b['estimated_s']
        if not covered:
            continue
        source = 'live' if not b['estimated_s'] else 'estimated' if not b['measured_s'] else 'mixed'
        points.append({'timestamp': key, 'pv_kwh': total, 'pv_kw': total * 3600 / covered,
                       'measured_kwh': b['measured_kwh'], 'estimated_kwh': b['estimated_kwh'],
                       'peak_kw': b['peak_kw'], 'covered_s': covered, 'source': source})
    return points, ('minute' if minute else 'hour' if hourly else 'day')


def summary(start: datetime, end: datetime, *, include_estimated=True, minute=False, with_pm5110=True,
            with_series=True):
    """Checkpoint-backed PV indicators for [start, end)."""
    ensure_schema()
    settings = get_settings()
    tou = TouContext()
    first_day, last_day = start.astimezone(CASA).date(), (end - timedelta(microseconds=1)).astimezone(CASA).date()
    stored = checkpoints(first_day, last_day)
    total = empty_stats()
    days = []
    day = first_day
    while day <= last_day:
        day_start, day_end = local_day_bounds(day)
        if day_start >= start and day_end <= end:
            row = stored.get(day.isoformat())
            part = json.loads(row['detail']) if row else None
        else:  # Partial civil day (e.g. a frozen invoice ending mid-day): exact rows.
            rows = fetch_rows(max(start, day_start), min(end, day_end))
            part = aggregate(rows, tou) if rows else None
            row = None
        if part is not None:
            part = _filter(part, include_estimated)
            merge(total, part)
            kwh = part['measured_kwh'] + part['estimated_kwh']
            covered = part['measured_s'] + part['estimated_s']
            if covered:
                lines = _lines([part['tou']['measured'], part['tou']['estimated']])
                days.append({'day': day.isoformat(), 'pv_kwh': kwh, 'measured_kwh': part['measured_kwh'],
                             'estimated_kwh': part['estimated_kwh'],
                             'peak_kw': max([p for p in (part['peak_measured_kw'], part['peak_estimated_kw']) if p is not None],
                                            default=None),
                             'measured_ratio': part['measured_s'] / covered,
                             'source_summary': 'live' if not part['estimated_s'] else 'estimated' if not part['measured_s'] else 'mixed',
                             'avoided_cost_mad': float(tou.avoided_cost(lines)['total']),
                             'avoided_co2_kg': tou.co2(lines, settings['pv_co2_factor_kg_kwh']),
                             'fleet_ratio_pct': part['fleet_forge_kwh'] / part['campus_avg_kwh'] * 100
                             if part['campus_avg_kwh'] > 0.05 else None,
                             'live_minutes': part['live_minutes']})
        day += DAY
    pv_kwh = total['measured_kwh'] + total['estimated_kwh']
    measured_lines = _lines([total['tou']['measured']])
    all_lines = _lines([total['tou']['measured'], total['tou']['estimated']])
    cost_all = tou.avoided_cost(all_lines)
    cost_measured = tou.avoided_cost(measured_lines)
    covered = total['measured_s'] + total['estimated_s']
    pm5110 = None
    if with_pm5110:
        try:
            pm5110 = pm5110_energy(start, end)
        except Exception:  # The PV view must stay available even if the report fails.
            LOGGER.exception('Énergie PM5110 indisponible pour le ratio de couverture.')
    coverage = float(D(pv_kwh) / D(pm5110) * 100) if pm5110 is not None and D(pm5110) > 0 else None
    # PV beyond the workshop's own consumption flows upstream to the rest of the campus.
    surplus = max(0.0, pv_kwh - float(pm5110)) if pm5110 is not None else None
    anomalies = anomalies_between(start, end)
    fleet_health = (total['fleet_forge_kwh'] / total['campus_avg_kwh'] * 100) if total['campus_avg_kwh'] > 0.05 else None
    peaks = [(total['peak_measured_kw'], total['peak_measured_at'], 'measured'),
             (total['peak_estimated_kw'], total['peak_estimated_at'], 'estimated')]
    peak = max((p for p in peaks if p[0] is not None), key=lambda p: p[0], default=(None, None, None))
    result = {
        'start': start.isoformat(), 'end': end.isoformat(),
        'start_local': start.astimezone(CASA).isoformat(), 'end_local': end.astimezone(CASA).isoformat(),
        'include_estimated': include_estimated,
        'pv_kwh': pv_kwh, 'measured_kwh': total['measured_kwh'], 'estimated_kwh': total['estimated_kwh'],
        'measured_ratio': total['measured_s'] / covered if covered else None,
        'covered_hours': covered / 3600, 'live_minutes': total['live_minutes'],
        'peak_kw': peak[0], 'peak_at': peak[1], 'peak_source': peak[2],
        'pm5110_kwh': pm5110, 'coverage_percent': coverage, 'surplus_kwh': surplus,
        'net_producer': surplus is not None and surplus > 0,
        'coverage_basis': 'Production PV amont ÷ consommation brute mesurée par le PM5110 sur la même période. '
                          'Indicateur de couverture solaire du bâtiment; aucune correction de la consommation facturée.',
        'avoided_cost_mad': cost_all['total'], 'avoided_cost_net_mad': cost_all['net'],
        'avoided_cost_measured_mad': cost_measured['total'],
        'avoided_by_period_kwh': period_split(all_lines),
        'avoided_cost_basis': ('Énergie PV valorisée au tarif ONEE TTC de chaque plage (HC/HPL/HP) avec le moteur de '
                               'facturation : arrondi HALF_UP par ligne. Estimation du coût évité, hors charges fixes.'),
        'tariff_synthetic': tou.synthetic(),
        'avoided_co2_kg': tou.co2(all_lines, settings['pv_co2_factor_kg_kwh']),
        'avoided_co2_measured_kg': tou.co2(measured_lines, settings['pv_co2_factor_kg_kwh']),
        'co2_factor_kg_kwh': tou.current_co2_factor(settings['pv_co2_factor_kg_kwh'], end),
        'co2_factor_source': 'custom' if settings['pv_co2_factor_kg_kwh'] is not None else 'tariff',
        'co2_basis': ('Facteur PV personnalisé.' if settings['pv_co2_factor_kg_kwh'] is not None else
                      'Même facteur d’émission que l’empreinte carbone PM5110 (version tarifaire de chaque instant).'),
        'fleet': {'forge_kwh': total['fleet_forge_kwh'], 'campus_avg_kwh': total['campus_avg_kwh'],
                  'health_pct': fleet_health,
                  'status': 'unknown' if fleet_health is None else 'warning' if fleet_health < (1 - ANOMALY_DEFICIT) * 100 else 'ok',
                  'basis': 'Énergie Forge ÷ énergie moyenne des autres onduleurs du campus (autres indices du flux PV), minutes mesurées uniquement.'},
        'anomalies': anomalies, 'anomaly_count': len(anomalies),
        'anomaly_rule': (f'Forge plus de {ANOMALY_DEFICIT * 100:g} % sous la moyenne campus (> {ANOMALY_MIN_CAMPUS_KW:g} kW) '
                         f'pendant au moins {ANOMALY_MIN_MINUTES} minutes mesurées consécutives.'),
        'days': days,
        'calibration': get_meta('calibration'),
        'backfill': get_meta('backfill'),
        'provenance': PROVENANCE_NOTE, 'source_labels': SOURCE_LABELS,
        'backfill_start': settings['pv_backfill_start'],
    }
    if with_series:
        result['series'], result['resolution'] = series(start, end, minute=minute, include_estimated=include_estimated)
    return result


def anomalies_between(start, end):
    ensure_schema()
    with store.connect() as con:
        return [dict(row) for row in con.execute(
            'SELECT start,end,day,minutes,deficit_pct,forge_kw,campus_avg_kw FROM pv_anomalies '
            'WHERE start>=? AND start<? ORDER BY start DESC LIMIT 50', (_iso(start), _iso(end)))]


def today_stats(now=None):
    now = now or datetime.now(UTC)
    day = now.astimezone(CASA).date()
    row = checkpoints(day, day).get(day.isoformat())
    if not row:
        return {'day': day.isoformat(), 'pv_kwh': 0.0, 'measured_kwh': 0.0, 'estimated_kwh': 0.0, 'peak_kw': None,
                'avoided_cost_mad': 0.0, 'avoided_co2_kg': 0.0}
    return {'day': row['day'], 'pv_kwh': row['pv_kwh'], 'measured_kwh': row['measured_kwh'],
            'estimated_kwh': row['estimated_kwh'], 'peak_kw': row['pv_peak_kw'],
            'avoided_cost_mad': row['avoided_cost_mad'], 'avoided_co2_kg': row['avoided_co2_kg']}


_cache: dict = {}
_cache_lock = threading.Lock()


def cached(key, ttl, function):
    """Tiny TTL cache so that /api/pv/live polling stays (almost) free of database reads."""
    import time
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get((str(store.DB), key))
        if entry and now - entry[0] < ttl:
            return entry[1]
    value = function()
    with _cache_lock:
        _cache[(str(store.DB), key)] = (now, value)
    return value


def clear_cache():
    with _cache_lock:
        _cache.clear()


def json_safe(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value
