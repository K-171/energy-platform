"""Wave 1 engineering analytics: power quality, demand contract, BESS replay, CUSUM, Pi health.

Deterministic, standard library only, strictly read-only on the measurement tables:
every analytics query runs on its own connection opened with ``timeout=10`` and
``PRAGMA query_only = ON`` so PM5110 and PV writers never meet ``database is locked``.

Nothing here alters ``readings``, ``pv_readings``, ``pv_daily_checkpoints``, the billing
report or its checkpoints. Quantities the current PM5110 poller does not log are
reported ``available: false``; they are never synthesised or zero-filled.

Sampling: the PM5110 poller stores one reading per minute. Power aggregates are computed
in SQLite per 10-minute UTC block (``substr(timestamp, 1, 15)``); Africa/Casablanca
offsets are whole hours, so these blocks are also aligned on local 10-minute boundaries.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import sqlite3
import sys
import threading
import time
from array import array
from bisect import bisect_right
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import store
from .analytics import THD_CURRENT_MIN_KW, THD_REFERENCE_PCT
from .engine import CASA, UTC, D, charge_line, money, parse_time, percentile, pf_surcharge, select_tariff

ACTIVE_KW = 0.1                 # Below this, the workshop is idle (meter noise, standby).
MIN_BLOCK_SAMPLES = 8           # A 10-minute window needs >= 8 one-minute readings.
MIN_DAY_COVERAGE = 0.9          # CUSUM: a civil day needs >= 90 % of its minutes.
MIN_SIGNIFICANCE_DAYS = 7       # A full week of reference before calling a drift significant.
NOISE_FLOOR = 0.01              # CUSUM noise floor: 1 % of the mean reference day.
RAW_SAMPLE_TARGET = 1500        # Per-phase JSON rows inspected at most (stride sampling).
MIN_PHASE_CURRENT_A = 0.5       # Current unbalance is meaningless on near-zero currents.
CACHE_SIZE = 4
DEMO_PREMIUM_MAD = Decimal('450')
NOT_MEASURED = 'Non mesuré par l’acquisition actuelle'
THD_WARNING_PCT = 5.0           # IEC 61000-2-4 class 1 level: above it, a plain bank risks resonance.
THD_CURRENT_HIGH_PCT = 20.0     # Loaded current THD typical of drives/rectifiers: favour detuned banks.
THD_UNAVAILABLE = {'available': False, 'reason': NOT_MEASURED + ' : aucun relevé THD (bloc harmonics du poller '
                   'PM5110, registres 21300–21339) sur la période. Les relevés bruts sont conservés 14 jours.'}


# ----------------------------------------------------------- connection ----

class NoData(Exception):
    """No database yet: every analysis answers 'unavailable' instead of creating a file."""


@contextmanager
def ro_connect():
    if not store.DB.exists():
        raise NoData
    con = sqlite3.connect(store.DB, timeout=10, isolation_level=None)
    try:
        con.execute('PRAGMA query_only = ON')
        yield con
    finally:
        con.close()


def table_exists(con, name):
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def tariff_versions(con):
    """Same merge and order as store.versions(), on the read-only connection."""
    configs = [{**store.tariff_audit_defaults(), **json.loads(config), 'id': ident, 'created_at': created}
               for ident, created, config in con.execute('SELECT id, created_at, config FROM tariff_versions')]
    return sorted(configs, key=lambda config: parse_time(config['effective_at']))


def iso(instant):
    return instant.astimezone(UTC).isoformat()


def local_iso(instant):
    return instant.astimezone(CASA).isoformat()


def rounded(value, digits=3):
    return None if value is None or not math.isfinite(value) else round(value, digits)


# -------------------------------------------------------------- settings ----

class EngineeringSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    eng_target_pf: float = Field(0.95, ge=0.80, le=1.0)
    eng_pf_threshold: float = Field(0.80, ge=0.50, le=0.99)
    eng_kva_premium_mad: float | None = Field(None, ge=0, le=100000)      # None: premium of the tariff.
    eng_overrun_coefficient: float = Field(1.5, ge=0, le=10)
    eng_subscribed_kva: float | None = Field(None, gt=0, le=100000)       # None: tariff subscribed power.
    eng_battery_capex_mad_per_kwh: float = Field(3500, ge=0, le=100000)
    eng_capacitor_capex_mad_per_kvar: float = Field(300, ge=0, le=100000)

    @model_validator(mode='after')
    def target_above_threshold(self):
        if self.eng_target_pf <= self.eng_pf_threshold:
            raise ValueError('Le cos φ cible doit dépasser le seuil de pénalité ONEE.')
        return self


DEFAULT_SETTINGS = EngineeringSettings().model_dump()


def read_settings(con):
    values = dict(DEFAULT_SETTINGS)
    if table_exists(con, 'app_settings'):
        for key, value in con.execute("SELECT key, value FROM app_settings WHERE key LIKE 'eng\\_%' ESCAPE '\\'"):
            if key in values:
                try:
                    values[key] = json.loads(value)
                except ValueError:
                    pass
    try:
        return EngineeringSettings.model_validate(values).model_dump()
    except ValueError:
        return dict(DEFAULT_SETTINGS)


def get_settings():
    try:
        with ro_connect() as con:
            return read_settings(con)
    except NoData:
        return dict(DEFAULT_SETTINGS)


def save_settings(new: EngineeringSettings):
    """The only write of this module: engineering assumptions in app_settings (never measurements)."""
    from . import pv
    pv.ensure_schema()   # Creates app_settings if this database predates the PV release.
    now = datetime.now(UTC).isoformat()
    with store.LOCK, store.connect() as con:
        con.executemany('INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) '
                        'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                        [(key, json.dumps(value), now) for key, value in new.model_dump().items()])
    clear_cache()
    return get_settings()


# --------------------------------------------------------- 10-min blocks ----

BLOCK_SQL = '''
SELECT substr(timestamp, 1, 15) AS block, COUNT(*),
       COUNT(p), TOTAL(p), MAX(p), COUNT(s), TOTAL(s), COUNT(q),
       TOTAL(CASE WHEN q > 0 THEN q END), TOTAL(CASE WHEN q < 0 THEN -q END),
       SUM(p > :active AND q IS NOT NULL), TOTAL(CASE WHEN p > :active AND q IS NOT NULL THEN p END),
       TOTAL(CASE WHEN p > :active AND q > 0 THEN q END), TOTAL(CASE WHEN p > :active AND q < 0 THEN -q END),
       SUM(p > :active AND q > 0 AND p * p * (1 - :t2) < :t2 * q * q),
       SUM(p > :active AND q IS NOT NULL AND p * p * (1 - :t2) < :t2 * q * q),
       COUNT(pf), COUNT(reactive_imported),
       MIN(imported), MAX(imported), MIN(reactive_imported), MAX(reactive_imported)
FROM readings WHERE mode = :mode AND timestamp >= :start AND timestamp < :end
GROUP BY block ORDER BY block'''
FIELDS = ('key', 'n', 'n_p', 'sum_p', 'max_p', 'n_s', 'sum_s', 'n_q', 'q_pos', 'q_neg',
          'n_active', 'p_active', 'qpos_active', 'qneg_active', 'n_low_ind', 'n_low_any',
          'n_pf', 'n_rimp', 'imp_min', 'imp_max', 'rimp_min', 'rimp_max')
CACHE = OrderedDict()
CACHE_LOCK = threading.Lock()


def clear_cache():
    with CACHE_LOCK:
        CACHE.clear()
        DAY_CACHE.clear()
        RANGE_SIGNATURES.clear()


def block_start(key):
    return datetime(int(key[0:4]), int(key[5:7]), int(key[8:10]), int(key[11:13]), int(key[14]) * 10, tzinfo=UTC)


def revision(con, mode, start, end):
    """Changes when any reading of the period is inserted or removed (late imports included)."""
    return tuple(con.execute('SELECT COUNT(*), MAX(rowid) FROM readings WHERE mode=? AND timestamp>=? AND timestamp<?',
                             (mode, iso(start), iso(end))).fetchone())


def cached(kind, con, mode, start, end, extra, compute):
    key = (str(store.DB), kind, mode, start, end, extra, revision(con, mode, start, end))
    with CACHE_LOCK:
        if key in CACHE:
            CACHE.move_to_end(key)
            return CACHE[key]
    value = compute()
    with CACHE_LOCK:
        CACHE[key] = value
        while len(CACHE) > CACHE_SIZE:
            CACHE.popitem(last=False)
    return value


DAY = timedelta(days=1)
DAY_CACHE = OrderedDict()       # (db, mode, threshold, UTC day) -> ((count, max rowid), block tuples)
DAY_CACHE_LIMIT = 120
RANGE_SIGNATURES = {}


def block_rows(con, mode, start, end, threshold):
    return con.execute(BLOCK_SQL, {'mode': mode, 'start': iso(start), 'end': iso(end),
                                   'active': ACTIVE_KW, 't2': threshold * threshold}).fetchall()


def to_blocks(tou, rows):
    return annotate(tou, [dict(zip(FIELDS, row), start=block_start(row[0])) for row in rows])


def closed_day_blocks(con, tou, mode, first, last, threshold):
    """Full UTC days [first, last), annotated once and reused while their (count, max rowid) is unchanged.

    Cached blocks are shared between requests: callers only read them.
    """
    db = str(store.DB)
    versions = tuple((v['id'], v['created_at']) for v in tou.versions)
    prefix = (db, mode, threshold, versions)
    span = (*prefix, first, last)
    signature = tuple(con.execute('SELECT COUNT(*), MAX(rowid) FROM readings WHERE mode=? AND timestamp>=? '
                                  'AND timestamp<?', (mode, iso(first), iso(last))).fetchone())
    days = []
    cursor = first
    while cursor < last:
        days.append(cursor.date().isoformat())
        cursor += DAY
    with CACHE_LOCK:
        if RANGE_SIGNATURES.get(span) == signature and all((*prefix, day) in DAY_CACHE for day in days):
            result = []
            for day in days:
                DAY_CACHE.move_to_end((*prefix, day))
                result.extend(DAY_CACHE[(*prefix, day)][1])
            return result
    per_day = {day: (count, newest) for day, count, newest in con.execute(
        'SELECT substr(timestamp, 1, 10), COUNT(*), MAX(rowid) FROM readings WHERE mode=? AND timestamp>=? '
        'AND timestamp<? GROUP BY 1', (mode, iso(first), iso(last)))}
    with CACHE_LOCK:
        stale = [day for day in days if (*prefix, day) not in DAY_CACHE
                 or DAY_CACHE[(*prefix, day)][0] != per_day.get(day, (0, None))]
    if stale:
        low = datetime.fromisoformat(stale[0]).replace(tzinfo=UTC)
        high = datetime.fromisoformat(stale[-1]).replace(tzinfo=UTC) + DAY
        fresh = {day: [] for day in stale}
        for row in block_rows(con, mode, low, high, threshold):
            if row[0][:10] in fresh:
                fresh[row[0][:10]].append(row)
        with CACHE_LOCK:
            for day, rows in fresh.items():
                DAY_CACHE[(*prefix, day)] = (per_day.get(day, (0, None)), to_blocks(tou, rows))
    with CACHE_LOCK:
        RANGE_SIGNATURES[span] = signature
        result = []
        for day in days:
            DAY_CACHE.move_to_end((*prefix, day))
            result.extend(DAY_CACHE[(*prefix, day)][1])
        while len(DAY_CACHE) > max(DAY_CACHE_LIMIT, len(days)):
            DAY_CACHE.popitem(last=False)
        if len(RANGE_SIGNATURES) > 64:
            RANGE_SIGNATURES.clear()
    return result


def blocks(con, tou, mode, start, end, threshold):
    """Annotated 10-minute aggregates of [start, end): cached closed UTC days + fresh edges."""
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    first = start.replace(hour=0, minute=0, second=0, microsecond=0)
    if first < start:
        first += DAY
    last = min(end.replace(hour=0, minute=0, second=0, microsecond=0), today)
    if first >= last:
        return to_blocks(tou, block_rows(con, mode, start, end, threshold))
    return (to_blocks(tou, block_rows(con, mode, start, first, threshold)) if start < first else []) \
        + closed_day_blocks(con, tou, mode, first, last, threshold) \
        + (to_blocks(tou, block_rows(con, mode, last, end, threshold)) if last < end else [])


class Tou:
    """Read-only reuse of the billing TOU tables (pv.TouContext → analytics.TariffView)."""

    def __init__(self, versions):
        from .pv import TouContext
        self.context = TouContext(versions)
        self.versions = versions

    def lookup(self, instant):
        return self.context.lookup(instant)

    def config(self, version):
        return self.context.by_id.get(version)

    def rate_ht(self, version, code):
        config = self.config(version)
        if config is None or code not in (config or {}).get('rates', {}):
            return None
        rate = D(config['rates'][code])
        return rate / (1 + D(config['vat_rate'])) if config['prices_include_vat'] else rate

    def operating(self, instant):
        index = bisect_right(self.context.effective, instant) - 1
        if index < 0:
            return False
        config = self.versions[index]
        local = instant.astimezone(CASA)
        minute = local.hour * 60 + local.minute
        return (local.weekday() in config['operating_days']
                and config['operating_start_minute'] <= minute < config['operating_end_minute'])

    def synthetic(self):
        return self.context.synthetic()


def month_key(instant):
    local = instant.astimezone(CASA)
    return f'{local.year:04d}-{local.month:02d}'


def annotate(tou, data):
    """Adds local time, TOU (version, code) and workshop-hours flag to each block.

    One zone conversion per UTC hour (Casablanca offsets are whole hours) and the
    billing engine's per-minute day_codes tables, instead of one lookup per block.
    """
    context = tou.context
    hours = {}
    for b in data:
        key = b['key']
        hour = hours.get(key[:13])
        if hour is None:
            at = b['start'].replace(minute=0)
            local = at.astimezone(CASA)
            index = bisect_right(context.effective, at) - 1
            steady = index == bisect_right(context.effective, at + timedelta(minutes=59)) - 1
            config = tou.versions[index] if index >= 0 else None
            table = context.views[index].day_codes(local.month * 100 + local.day) if steady and index >= 0 else None
            working = config is not None and local.weekday() in config['operating_days']
            hour = hours[key[:13]] = (local, f'{local.year:04d}-{local.month:02d}', index, table, config, working)
        local, month, index, table, config, working = hour
        minute = local.hour * 60 + int(key[14]) * 10
        code = table[minute] if table is not None else None
        if code is not None:
            b['line'] = (context.views[index].id, code)
        else:
            b['line'] = tou.lookup(b['start'])
        b['local'] = local + timedelta(minutes=int(key[14]) * 10)
        b['month'] = month
        b['operating'] = working and config['operating_start_minute'] <= minute < config['operating_end_minute']
    return data


# -------------------------------------------------- 1. power quality ----

def fr(value, digits=1, sign=False):
    """French decimal comma for the sentences shown in the UI (2.5 -> '2,5')."""
    text = f'{value:{"+" if sign else ""}.{digits}f}'
    return text.replace('.', ',')


def modular_steps(qc):
    if qc <= 0:
        return None
    step = 2.5 if qc <= 15 else 5.0 if qc <= 50 else 10.0
    count = math.ceil(qc / step - 1e-9)
    return {'step_kvar': step, 'steps': count, 'installed_kvar': count * step,
            'composition': f'{count} gradin(s) de {fr(step, 1).removesuffix(",0")} kvar',
            'note': 'Gradins standard 2,5 / 5 / 10 kvar ; régulateur varmétrique automatique recommandé.'}


def raw_retention_days():
    value = os.environ.get('ENERGY_RAW_RETENTION_DAYS', '14')
    return int(value) if value.isdigit() else 14


def phase_thd(con, mode, start, end):
    """THD P95 / max per phase from the raw PM5110 JSON (14-day window), % of the fundamental.

    Voltage THD uses every sample. Current THD only counts while the workshop is loaded
    (P > THD_CURRENT_MIN_KW): on near-zero idle currents the ratio is noise.
    """
    start = max(start, datetime.now(UTC) - timedelta(days=raw_retention_days() + 1))
    if start >= end:
        return THD_UNAVAILABLE
    params = (mode, iso(start), iso(end))
    count = con.execute('SELECT COUNT(*) FROM readings WHERE mode=? AND timestamp>=? AND timestamp<?',
                        params).fetchone()[0]
    if not count:
        return THD_UNAVAILABLE
    stride = max(1, math.ceil(count / RAW_SAMPLE_TARGET))
    names = ([f'thd_voltage_l{i}_n_pct' for i in (1, 2, 3)]
             + [f'thd_voltage_l{a}_l{b}_pct' for a, b in ((1, 2), (2, 3), (3, 1))]
             + [f'thd_current_l{i}_pct' for i in (1, 2, 3)])
    paths = ', '.join(f"json_extract(raw, '$.measurements.{name}')" for name in names)
    try:
        rows = con.execute(f'SELECT timestamp, p, {paths} FROM readings WHERE mode=? AND timestamp>=? AND timestamp<? '
                           'AND raw IS NOT NULL AND (rowid % ?) = 0 ORDER BY timestamp', (*params, stride)).fetchall()
    except sqlite3.OperationalError:
        return {'available': False, 'reason': 'Extension JSON SQLite indisponible : THD non calculé.'}

    def valid(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0

    ln, ll, current = ([[], [], []] for _ in range(3))
    idle = 0
    for timestamp, p, *values in rows:
        for k in range(3):
            if valid(values[k]):
                ln[k].append((timestamp, values[k]))
            if valid(values[3 + k]):
                ll[k].append((timestamp, values[3 + k]))
        currents = values[6:]
        if any(valid(c) for c in currents):
            if p is not None and p > THD_CURRENT_MIN_KW:
                for k in range(3):
                    if valid(currents[k]):
                        current[k].append((timestamp, currents[k]))
            else:
                idle += 1

    def stats(per_phase, labels):
        phases = []
        for label, series in zip(labels, per_phase):
            if series:
                worst = max(series, key=lambda item: item[1])
                phases.append({'phase': label, 'p95_pct': rounded(percentile([v for _, v in series], 0.95), 2),
                               'max_pct': rounded(worst[1], 2), 'max_at_local': local_iso(parse_time(worst[0])),
                               'samples': len(series)})
        if not phases:
            return None
        top = max(phases, key=lambda item: item['p95_pct'])
        peak = max(phases, key=lambda item: item['max_pct'])
        return {'available': True, 'phases': phases, 'p95_pct': top['p95_pct'], 'p95_phase': top['phase'],
                'max_pct': peak['max_pct'], 'max_phase': peak['phase'], 'max_at_local': peak['max_at_local'],
                'samples': max(item['samples'] for item in phases)}

    voltage = stats(ln, ('V1', 'V2', 'V3'))
    basis = 'phase-neutre V1/V2/V3'
    if voltage is None:
        voltage, basis = stats(ll, ('U12', 'U23', 'U31')), 'composée U12/U23/U31'
    loaded = stats(current, ('I1', 'I2', 'I3'))
    if voltage is None and loaded is None:
        if idle:
            return {'available': False, 'reason': f'{NOT_MEASURED} : THD courant relevé uniquement à vide '
                    f'(P ≤ {fr(THD_CURRENT_MIN_KW)} kW), non significatif.'}
        return THD_UNAVAILABLE
    if voltage is not None:
        p95 = voltage['p95_pct']
        voltage.update(basis=basis, status='critical' if p95 > THD_REFERENCE_PCT
                       else 'warning' if p95 > THD_WARNING_PCT else 'ok')
    sampling = f'1 relevé brut sur {stride}' if stride > 1 else 'tous les relevés bruts'
    stamps = [series[0][0] for series in (*ln, *ll, *current) if series]
    lasts = [series[-1][0] for series in (*ln, *ll, *current) if series]
    return {'available': True, 'reference_pct': THD_REFERENCE_PCT, 'warning_pct': THD_WARNING_PCT,
            'current_high_pct': THD_CURRENT_HIGH_PCT, 'current_min_kw': THD_CURRENT_MIN_KW,
            'voltage': voltage or {'available': False, 'reason': f'{NOT_MEASURED} : aucune valeur THD tension exploitable.'},
            'current': loaded or {'available': False, 'reason': f'{NOT_MEASURED} : aucune valeur THD courant en charge '
                                  f'(P > {fr(THD_CURRENT_MIN_KW)} kW) sur la fenêtre.'},
            'idle_samples': idle, 'samples': max((v or {}).get('samples', 0) for v in (voltage, loaded)),
            'first_local': local_iso(parse_time(min(stamps))), 'last_local': local_iso(parse_time(max(lasts))),
            'sampling': sampling, 'window_days': raw_retention_days()}


def resonance_note(thd):
    """Capacitor-bank caveat: generic without THD, specific once THD is measured."""
    if not thd.get('available'):
        return ('Dimensionnement théorique sur le facteur de déplacement. Une étude harmonique et de résonance '
                'reste nécessaire (THD non mesuré).')
    v, c = thd['voltage'], thd['current']
    vp = v['p95_pct'] if v.get('available') else None
    cp = c['p95_pct'] if c.get('available') else None
    measured = ' · '.join(([f'THDu P95 {fr(vp)} %'] if vp is not None else [])
                          + ([f'THDi P95 en charge {fr(cp)} %'] if cp is not None else []))
    if (vp is not None and vp > THD_WARNING_PCT) or (cp is not None and cp > THD_CURRENT_HIGH_PCT):
        return (f'Distorsion harmonique notable ({measured}, relevés bruts des 14 derniers jours) : une batterie '
                'classique risque d’entrer en résonance et d’amplifier les harmoniques. Préférer une batterie '
                'désaccordée (selfs anti-harmoniques p = 7 %, accord ≈ 189 Hz) validée par une étude de résonance.')
    return (f'Distorsion harmonique faible ({measured}, relevés bruts des 14 derniers jours ; référence EN 50160 : '
            f'THDu ≤ {fr(THD_REFERENCE_PCT, 0)} %). Dimensionnement théorique sur le facteur de déplacement ; '
            'une étude de résonance reste recommandée avant installation.')


def harmonic_risk(thd):
    if not thd.get('available'):
        return None
    v, c = thd['voltage'], thd['current']
    return bool((v.get('available') and v['p95_pct'] > THD_WARNING_PCT)
                or (c.get('available') and c['p95_pct'] > THD_CURRENT_HIGH_PCT))


def phase_unbalance(con, mode, start, end):
    """NEMA unbalance from per-phase values kept in the raw PM5110 JSON (retained 14 days)."""
    unavailable = {'available': False, 'reason': NOT_MEASURED + ' : aucun relevé brut (JSON PM5110) sur la période. '
                   'Les relevés bruts par phase sont conservés 14 jours.'}
    # Raw JSON only exists for the retention window: never scan older rows for it.
    start = max(start, datetime.now(UTC) - timedelta(days=raw_retention_days() + 1))
    if start >= end:
        return unavailable, unavailable
    params = (mode, iso(start), iso(end))
    # Index-only count; the rowid stride is then tested before any table row is read.
    count = con.execute('SELECT COUNT(*) FROM readings WHERE mode=? AND timestamp>=? AND timestamp<?',
                        params).fetchone()[0]
    if not count:
        return unavailable, unavailable
    stride = max(1, math.ceil(count / RAW_SAMPLE_TARGET))
    paths = [f"json_extract(raw, '$.measurements.{name}')" for name in (
        'voltage_l1_l2_v', 'voltage_l2_l3_v', 'voltage_l3_l1_v', 'current_l1_a', 'current_l2_a', 'current_l3_a')]
    try:
        rows = con.execute(f'SELECT timestamp, p, {", ".join(paths)} FROM readings WHERE mode=? AND timestamp>=? '
                           'AND timestamp<? AND raw IS NOT NULL AND (rowid % ?) = 0 ORDER BY timestamp',
                           (*params, stride)).fetchall()
    except sqlite3.OperationalError:
        reason = {'available': False, 'reason': 'Extension JSON SQLite indisponible : déséquilibre non calculé.'}
        return reason, reason
    if not rows:
        return unavailable, unavailable

    def percent(values):
        if any(v is None or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in values):
            return None
        mean = sum(values) / 3
        return None if mean <= 0 else 100 * max(abs(v - mean) for v in values) / mean

    def summary(series, limit, label, condition):
        if not series:
            return {'available': False, 'reason': f'{NOT_MEASURED} : aucune valeur {label} exploitable ({condition}).'}
        worst = max(series, key=lambda item: item[1])
        p95 = percentile([value for _, value in series], 0.95)
        return {'available': True, 'p95_percent': rounded(p95, 2), 'max_percent': rounded(worst[1], 2),
                'max_at_local': local_iso(parse_time(worst[0])), 'samples': len(series), 'limit_percent': limit,
                'flag': p95 > limit, 'first_local': local_iso(parse_time(series[0][0])),
                'last_local': local_iso(parse_time(series[-1][0])), 'condition': condition}

    voltage, current = [], []
    for timestamp, p, *values in rows:
        v = percent(values[:3])
        if v is not None:
            voltage.append((timestamp, v))
        currents = values[3:]
        if p is not None and p > ACTIVE_KW and all(isinstance(c, (int, float)) for c in currents) \
                and sum(currents) / 3 >= MIN_PHASE_CURRENT_A:
            c = percent(currents)
            if c is not None:
                current.append((timestamp, c))
    sampling = f'1 relevé brut sur {stride}' if stride > 1 else 'tous les relevés bruts'
    return (summary(voltage, 2.0, 'de tension composée', f'U12/U23/U31, {sampling}'),
            summary(current, 10.0, 'de courant', f'P > {ACTIVE_KW:g} kW et I moyen ≥ {MIN_PHASE_CURRENT_A:g} A, {sampling}'))


def power_quality(mode, start, end):
    try:
        with ro_connect() as con:
            settings = read_settings(con)
            versions = tariff_versions(con)
            tou = Tou(versions)
            data = blocks(con, tou, mode, start, end, settings['eng_pf_threshold'])
            voltage_unbalance, current_unbalance = phase_unbalance(con, mode, start, end)
            thd = phase_thd(con, mode, start, end)
    except NoData:
        data, versions, settings = [], [], dict(DEFAULT_SETTINGS)
        voltage_unbalance = current_unbalance = {'available': False, 'reason': 'Base de mesures absente.'}
        thd = THD_UNAVAILABLE
    threshold, target = settings['eng_pf_threshold'], settings['eng_target_pf']
    n_p = sum(b['n_p'] for b in data)
    n_q = sum(b['n_q'] for b in data)
    n_pf = sum(b['n_pf'] for b in data)
    n_rimp = sum(b['n_rimp'] for b in data)
    capabilities = {
        'active_power_total': {'available': n_p > 0, 'samples': n_p, 'source': 'colonne p (kW)'},
        'reactive_power_total': {'available': n_q > 0, 'samples': n_q, 'source': 'colonne q (kvar), signe conservé'},
        'apparent_power_total': {'available': any(b['n_s'] for b in data), 'samples': sum(b['n_s'] for b in data),
                                 'source': 'colonne s (kVA)'},
        'power_factor_register': {'available': n_pf > 0, 'samples': n_pf,
                                  'source': 'colonne pf (registre PM5110, convention de signe non exploitée)'},
        'reactive_energy_counter': {'available': n_rimp > 0, 'samples': n_rimp,
                                    'source': 'colonne reactive_imported (kvarh importés)'},
        'phase_voltage_unbalance': {'available': voltage_unbalance['available'], 'source': 'relevés bruts JSON, 14 jours'},
        'phase_current_unbalance': {'available': current_unbalance['available'], 'source': 'relevés bruts JSON, 14 jours'},
        'harmonics_thd': {'available': True, 'samples': thd['samples'],
                          'source': 'relevés bruts JSON, bloc harmonics (registres 21300–21339), 14 jours'}
        if thd['available'] else {'available': False, 'reason': thd['reason']},
    }
    base = {'available': False, 'mode': mode, 'start': iso(start), 'end': iso(end), 'capabilities': capabilities,
            'voltage_unbalance': voltage_unbalance, 'current_unbalance': current_unbalance, 'harmonics': thd,
            'settings': {'pf_threshold': threshold, 'target_pf': target,
                         'capex_mad_per_kvar': settings['eng_capacitor_capex_mad_per_kvar']}}
    if not n_q or not n_p:
        return {**base, 'reason': 'Aucune mesure simultanée de P et Q sur la période.'}
    tou = Tou(versions)

    # Energies from one-minute samples (kWh = Σ kW / 60), per local civil month.
    p_kwh = sum(b['sum_p'] for b in data) / 60
    q_ind = sum(b['q_pos'] for b in data) / 60
    q_cap = sum(b['q_neg'] for b in data) / 60
    months = {}
    for b in data:
        month = months.get(b['month'])
        if month is None:
            month = months[b['month']] = {'p': 0.0, 'q_ind': 0.0, 'q_cap': 0.0, 'lines': {}, 'minutes': 0}
        month['p'] += b['sum_p'] / 60
        month['q_ind'] += b['q_pos'] / 60
        month['q_cap'] += b['q_neg'] / 60
        month['minutes'] += b['n']
        if b['sum_p'] > 0:
            month['lines'][b['line']] = month['lines'].get(b['line'], 0.0) + b['sum_p'] / 60
    for month in months.values():
        rates = [(tou.rate_ht(*line), kwh) for line, kwh in month['lines'].items()]
        month['rated'] = all(rate is not None for rate, _ in rates)
        month['base'] = sum((D(round(kwh, 6)) * rate for rate, kwh in rates if rate is not None), D(0))

    def cos(p, q):
        return p / math.hypot(p, q) if p > 0 else None

    monthly, exposure = [], D(0)
    for key, m in sorted(months.items()):
        pf_m = cos(m['p'], m['q_ind'])
        penalty = pf_surcharge(money(m['base']), pf_m, threshold) if pf_m is not None and m['rated'] else None
        if penalty is not None:
            exposure += penalty
        monthly.append({'month': key, 'active_kwh': rounded(m['p'], 2), 'inductive_kvarh': rounded(m['q_ind'], 2),
                        'capacitive_kvarh': rounded(m['q_cap'], 2), 'cos_phi_onee': rounded(pf_m, 4),
                        'tan_phi_onee': rounded(m['q_ind'] / m['p'], 4) if m['p'] > 0 else None,
                        'energy_base_ht_mad': money(m['base']), 'surcharge_mad': penalty,
                        'covered_hours': rounded(m['minutes'] / 60, 1)})
    covered_days = sum(b['n'] for b in data) / 1440
    annual_exposure = money(exposure * D(365) / D(covered_days)) if covered_days >= 1 and exposure > 0 else money(0)

    # Sizing reference: P95 of 10-min active load during workshop hours only.
    active_blocks = [b for b in data if b['n_p'] >= MIN_BLOCK_SAMPLES and b['sum_p'] / b['n_p'] > ACTIVE_KW
                     and b['operating']]
    reference_basis = 'P95 des moyennes 10 min en heures d’activité'
    if not active_blocks:
        active_blocks = [b for b in data if b['n_p'] >= MIN_BLOCK_SAMPLES and b['sum_p'] / b['n_p'] > ACTIVE_KW]
        reference_basis = 'P95 des moyennes 10 min actives (aucune fenêtre dans les horaires d’activité)'
    p_ref = percentile([b['sum_p'] / b['n_p'] for b in active_blocks], 0.95) if active_blocks else None
    p_active = sum(b['p_active'] for b in data)
    tan1 = sum(b['qpos_active'] for b in data) / p_active if p_active > 0 else None
    tan1_inverted = sum(b['qneg_active'] for b in data) / p_active if p_active > 0 else None
    tan2 = math.tan(math.acos(target))
    qc = p_ref * max(0.0, tan1 - tan2) if p_ref is not None and tan1 is not None else None
    steps = modular_steps(qc) if qc is not None else None
    capex = (D(steps['installed_kvar']) * D(settings['eng_capacitor_capex_mad_per_kvar'])) if steps else None
    payback = (capex / annual_exposure) if capex is not None and annual_exposure > 0 else None
    capacitive = q_cap > q_ind
    if capacitive:
        verdict = ('Charge à dominante capacitive (Q < 0) : une batterie de condensateurs aggraverait le déphasage. '
                   'Vérifier la convention de signe du PM5110 et le câblage TC/TP avant tout investissement.')
    elif qc is not None and qc > 0:
        verdict = f'Compensation de {fr(qc)} kvar pour atteindre cos φ = {fr(target, 2)} sur la charge de référence.'
    else:
        verdict = 'Le cos φ inductif atteint déjà la cible : aucune compensation nécessaire.'
    n_active = sum(b['n_active'] for b in data)
    metered = None
    counters = [(b['rimp_min'], b['rimp_max']) for b in data if b['rimp_min'] is not None]
    if counters and all(later[0] >= earlier[1] - 1e-6 for earlier, later in zip(counters, counters[1:])):
        metered = counters[-1][1] - counters[0][0]
    return {**base, 'available': True,
            'energy_weighted': {'active_kwh': rounded(p_kwh, 2), 'inductive_kvarh': rounded(q_ind, 2),
                                'capacitive_kvarh': rounded(q_cap, 2), 'metered_reactive_kvarh': rounded(metered, 2),
                                'cos_phi_onee': rounded(cos(p_kwh, q_ind), 4),
                                'tan_phi_onee': rounded(q_ind / p_kwh, 4) if p_kwh > 0 else None,
                                'cos_phi_all_reactive': rounded(cos(p_kwh, q_ind + q_cap), 4),
                                'dominant_reactive': 'capacitive' if capacitive else 'inductive',
                                'basis': 'Intégrales des relevés minute de P et Q (signe de Q conservé). Le cos φ ONEE '
                                         'ne retient que l’énergie réactive inductive (Q > 0).'},
            'operating_hours': {'active_hours': rounded(n_active / 60, 1),
                                'below_threshold_hours': rounded(sum(b['n_low_ind'] for b in data) / 60, 1),
                                'below_threshold_any_sign_hours': rounded(sum(b['n_low_any'] for b in data) / 60, 1),
                                'active_threshold_kw': ACTIVE_KW},
            'surcharge': {'monthly': monthly, 'period_mad': money(exposure), 'annualized_mad': annual_exposure,
                          'covered_days': rounded(covered_days, 2), 'synthetic_tariff': tou.synthetic(),
                          'formula': 'Formule du cours : 2 × max(0, seuil − cos φ mensuel) × base énergie HT du mois, '
                                     'seuil configurable. Indicatif, hors facture.'},
            'capacitor_bank': {'p_ref_kw': rounded(p_ref, 2), 'p_ref_basis': reference_basis,
                               'tan_phi_1': rounded(tan1, 4), 'tan_phi_2': rounded(tan2, 4), 'target_pf': target,
                               'qc_kvar': rounded(qc, 2), 'formula': 'Qc = P_ref × (tan φ1 − tan φ2)',
                               'steps': steps, 'capex_mad': money(capex) if capex is not None else None,
                               'payback_years': rounded(float(payback), 2) if payback is not None else None,
                               'qc_if_sign_inverted_kvar': rounded(p_ref * max(0.0, tan1_inverted - tan2), 2)
                               if capacitive and p_ref is not None and tan1_inverted is not None else None,
                               'verdict': verdict, 'harmonic_risk': harmonic_risk(thd)},
            'note': resonance_note(thd)}


# ------------------------------------------------- 2. demand & contract ----

def demand_contract(mode, start, end):
    try:
        with ro_connect() as con:
            settings = read_settings(con)
            versions = tariff_versions(con)
            data = blocks(con, Tou(versions), mode, start, end, settings['eng_pf_threshold'])
            meter = latest_meter_demand(con, mode)
    except NoData:
        data, versions, settings, meter = [], [], dict(DEFAULT_SETTINGS), None
    windows, month_of, period_of = [], {}, {}
    for b in data:
        if b['n_p'] >= MIN_BLOCK_SAMPLES:
            s = b['sum_s'] / b['n_s'] if b['n_s'] >= MIN_BLOCK_SAMPLES else None
            windows.append((b['start'], b['sum_p'] / b['n_p'], s))
            month_of[b['start']], period_of[b['start']] = b['month'], b['line'][1]
    incomplete = len(data) - len(windows)
    base = {'available': False, 'mode': mode, 'start': iso(start), 'end': iso(end), 'windows': len(windows),
            'incomplete_windows_excluded': incomplete, 'meter_max_demand': meter,
            'method': f'Fenêtres fixes de 10 min alignées sur l’horloge (Africa/Casablanca), moyenne des relevés '
                      f'minute ; une fenêtre exige au moins {MIN_BLOCK_SAMPLES} relevés.'}
    if len(windows) < 2:
        return {**base, 'reason': 'Moins de deux fenêtres de 10 minutes complètes sur la période.'}

    # Top 10 distinct peaks (>= 30 min apart), by 10-min active power.
    peaks = []
    for start_at, p, s in sorted(windows, key=lambda w: w[1], reverse=True):
        if all(abs(start_at - other[0]) >= timedelta(minutes=30) for other in peaks):
            peaks.append((start_at, p, s))
            if len(peaks) == 10:
                break
    top = [{'start_local': local_iso(at), 'end_local': local_iso(at + timedelta(minutes=10)),
            'p_10min_kw': rounded(p, 3), 's_10min_kva': rounded(s, 3), 'period': period_of[at]}
           for at, p, s in peaks]

    def ldc(values):
        ordered = sorted(values, reverse=True)
        last = len(ordered) - 1
        return [ordered[round(i * last / 99)] for i in range(100)]

    p_curve = ldc([p for _, p, _ in windows])
    s_values = [s for _, _, s in windows if s is not None]
    s_curve = ldc(s_values) if len(s_values) >= 2 else None
    curve = [{'percent_time': round(i * 100 / 99, 3), 'p_kw': rounded(p_curve[i], 3),
              's_kva': rounded(s_curve[i], 3) if s_curve else None} for i in range(100)]

    # Subscribed power sweep on the apparent 10-min peak (kVA), annual basis.
    apparent = bool(s_values)
    demand = [(at, s if apparent else p) for at, p, s in windows if (s if apparent else p) is not None]
    peak = max(value for _, value in demand)
    monthly = {}
    for at, value in demand:
        key = month_of[at]
        monthly[key] = max(monthly.get(key, 0.0), value)
    config = select_tariff(versions, end) if versions else None
    assumptions = []
    if settings['eng_kva_premium_mad'] is not None:
        premium, premium_source = D(settings['eng_kva_premium_mad']), 'Paramètres › Hypothèses d’ingénierie'
    elif config and config.get('annual_kva_premium') is not None:
        premium, premium_source = D(config['annual_kva_premium']), f'Tarif v{config["id"]}'
    else:
        premium, premium_source = DEMO_PREMIUM_MAD, 'Valeur de démonstration (aucune prime renseignée)'
        assumptions.append('Prime fixe de démonstration : 450 MAD/kVA/an, à remplacer par la prime du contrat.')
    if config and config.get('synthetic'):
        assumptions.append('Tarif actif fictif (démonstration).')
    coefficient = D(str(settings['eng_overrun_coefficient']))
    current = settings['eng_subscribed_kva']
    if current is None and config and config.get('subscribed_kva') is not None:
        current = float(config['subscribed_kva'])
    if not apparent:
        assumptions.append('Puissance apparente indisponible : balayage sur la puissance active (kW ≈ kVA si cos φ = 1).')

    def annual_cost(kva):
        kva = D(str(kva))
        overrun = sum((coefficient * premium / 12 * max(D(0), D(str(round(m, 4))) - kva) for m in monthly.values()), D(0))
        overrun_annual = overrun * 12 / len(monthly)
        return premium * kva, overrun_annual

    low, high = max(5, math.ceil(peak * 0.5)), max(math.ceil(peak * 1.3), max(5, math.ceil(peak * 0.5)))
    sweep = []
    for kva in range(low, high + 1):
        fixed, overrun = annual_cost(kva)
        sweep.append({'subscribed_kva': kva, 'fixed_mad': money(fixed), 'overrun_mad': money(overrun),
                      'total_mad': money(fixed + overrun)})
    optimal = min(sweep, key=lambda row: (row['total_mad'], row['subscribed_kva']))
    current_cost = None
    if current is not None:
        fixed, overrun = annual_cost(current)
        current_cost = {'subscribed_kva': current, 'fixed_mad': money(fixed), 'overrun_mad': money(overrun),
                        'total_mad': money(fixed + overrun),
                        'savings_vs_optimal_mad': money(fixed + overrun - optimal['total_mad'])}
    return {**base, 'available': True, 'top_peaks': top, 'load_duration_curve': curve,
            'peak_10min_kw': rounded(max(p for _, p, _ in windows), 3),
            'peak_10min_kva': rounded(max(s_values), 3) if s_values else None,
            'monthly_peaks': [{'month': key, 'peak': rounded(value, 3)} for key, value in sorted(monthly.items())],
            'subscribed_power': {'basis': 'kVA' if apparent else 'kW', 'peak': rounded(peak, 3),
                                 'premium_mad_per_kva_year': premium, 'premium_source': premium_source,
                                 'overrun_coefficient': coefficient, 'sweep': sweep,
                                 'optimal_kva': optimal['subscribed_kva'], 'optimal': optimal, 'current': current_cost,
                                 'assumptions': assumptions,
                                 'formula': 'Coût annuel(Ps) = prime × Ps + 12 × moyenne mensuelle de '
                                            'k × prime/12 × max(0, pointe 10 min du mois − Ps). Mois partiels : '
                                            'pointe observée = borne basse.'}}


def latest_meter_demand(con, mode):
    """PM5110 maximum demand register (context only, from the latest raw snapshot)."""
    try:
        row = con.execute("SELECT timestamp, json_extract(raw, '$.measurements.maximum_demand_kw'), "
                          "json_extract(raw, '$.measurements.maximum_demand_meter_local_time') FROM readings "
                          'WHERE mode=? AND raw IS NOT NULL ORDER BY timestamp DESC LIMIT 1', (mode,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row or not isinstance(row[1], (int, float)):
        return None
    return {'kw': rounded(row[1], 3), 'meter_local_time': row[2], 'read_at': row[0],
            'note': 'Registre de demande maximale du PM5110 (depuis sa dernière remise à zéro), fuseau du compteur non vérifié.'}


# ----------------------------------------------------- 3. BESS replay ----

class BessRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    mode: Literal['live', 'demo'] = 'live'
    start_date: date | None = None
    end_date: date | None = None
    include_estimated: bool = True
    capacity_kwh: float = Field(10, ge=1, le=100)
    max_power_kw: float = Field(3, ge=0.5, le=50)
    roundtrip_efficiency: float = Field(0.90, ge=0.70, le=0.98)
    soc_min_pct: float = Field(10, ge=5, le=40)
    soc_max_pct: float = Field(90, ge=60, le=100)
    strategy: Literal['autoconsommation_pv', 'ecretage_pointe', 'arbitrage_hc_hp'] = 'autoconsommation_pv'
    shift_peak_pct: float = Field(0, ge=0, le=60)
    capex_mad_per_kwh: float | None = Field(None, ge=0, le=100000)
    peak_threshold_kw: float | None = Field(None, ge=0, le=100000)


NAN = float('nan')


class Inputs:
    """Minute arrays of one period: load (PM5110 kW), PV (kW), TOU line, civil day."""
    __slots__ = ('start', 'minutes', 'load', 'pv', 'line', 'codes', 'lines', 'day', 'days', 'pv_measured_min',
                 'pv_estimated_min', 'versions')


def build_inputs(con, mode, start, end, include_estimated):
    minutes = int((end - start).total_seconds() // 60)
    inputs = Inputs()
    inputs.start, inputs.minutes = start, minutes
    load = array('d', [NAN]) * minutes
    hour_base = {}
    # One reading per minute: the UTC minute of the timestamp is its slot (no SQL GROUP BY needed).
    for key, p in con.execute('SELECT timestamp, p FROM readings WHERE mode=? AND timestamp>=? AND timestamp<? '
                              'AND p IS NOT NULL', (mode, iso(start), iso(end))):
        hour = key[:13]
        if hour not in hour_base:
            at = datetime(int(key[0:4]), int(key[5:7]), int(key[8:10]), int(key[11:13]), tzinfo=UTC)
            hour_base[hour] = int((at - start).total_seconds() // 60)
        index = hour_base[hour] + int(key[14:16])
        if 0 <= index < minutes:
            load[index] = p
    pv_kw = array('d', [0.0]) * minutes
    measured = estimated = 0
    if table_exists(con, 'pv_readings'):
        sources = "('mqtt_live','imported_real','estimated_openmeteo')" if include_estimated else "('mqtt_live','imported_real')"
        first = iso(start - timedelta(hours=1))
        for timestamp, kwh, interval, source in con.execute(
                f'SELECT timestamp, energy_kwh, interval_s, source FROM pv_readings WHERE timestamp>=? AND timestamp<? '
                f'AND source IN {sources}', (first, iso(end))):
            at = parse_time(timestamp)
            offset = int((at - start).total_seconds() // 60)
            span = max(1, int(interval) // 60)
            kw = kwh * 3600 / max(1, int(interval))
            for index in range(max(0, offset), min(minutes, offset + span)):
                pv_kw[index] += kw
                if source == 'estimated_openmeteo':
                    estimated += 1
                else:
                    measured += 1
    inputs.load, inputs.pv = load, pv_kw
    inputs.pv_measured_min, inputs.pv_estimated_min = measured, estimated
    versions = tariff_versions(con)
    inputs.versions = versions
    tou = Tou(versions)
    line_index, lines = {}, []
    line = array('i', [-1]) * minutes
    codes = bytearray(minutes)           # 0 unknown, 1 HC, 2 HPL, 3 HP.
    day = array('i', [0]) * minutes
    days = []
    code_number = {'HC': 1, 'HPL': 2, 'HP': 3}
    context = tou.context
    hour = 0
    # Casablanca offsets are whole hours: one zone conversion per UTC hour, the same
    # day_codes tables as the billing engine for its 60 minutes.
    while hour * 60 < minutes:
        at = start + timedelta(hours=hour)
        local = at.astimezone(CASA)
        if not days or days[-1] != local.date():
            days.append(local.date())
        first = bisect_right(context.effective, at) - 1
        same_version = first == bisect_right(context.effective, at + timedelta(minutes=59)) - 1
        table = context.views[first].day_codes(local.month * 100 + local.day) if same_version and first >= 0 else None
        for minute in range(60):
            index = hour * 60 + minute
            if index >= minutes:
                break
            code = table[local.hour * 60 + minute] if table is not None else None
            key = (context.views[first].id, code) if code is not None else tou.lookup(at + timedelta(minutes=minute))
            number = line_index.get(key)
            if number is None:
                number = line_index[key] = len(lines)
                lines.append(key)
            line[index] = number
            codes[index] = code_number.get(key[1], 0)
            day[index] = len(days) - 1
        hour += 1
    inputs.line, inputs.lines, inputs.codes, inputs.day, inputs.days = line, lines, codes, day, days
    return inputs


def shifted_load(inputs, pct):
    """Moves pct % of HP load of each civil day into PV surplus minutes, then HC minutes of that day."""
    load, pv, codes, day = inputs.load, inputs.pv, inputs.codes, inputs.day
    result = array('d', load)
    if pct <= 0:
        return result, 0.0, 0.0
    fraction = pct / 100
    by_day = {}
    for i in range(inputs.minutes):
        if load[i] == load[i]:
            by_day.setdefault(day[i], []).append(i)
    moved_total = unplaced_total = 0.0
    for indexes in by_day.values():
        removed = 0.0
        for i in indexes:
            if codes[i] == 3:
                cut = load[i] * fraction if load[i] > 0 else 0.0
                result[i] -= cut
                removed += cut
        if removed <= 0:
            continue
        remaining = removed
        surplus = [(i, pv[i] - result[i]) for i in indexes if pv[i] - result[i] > 0 and codes[i] != 3]
        total_surplus = sum(value for _, value in surplus)
        if total_surplus > 0:
            placed = min(remaining, total_surplus)
            for i, value in surplus:
                result[i] += placed * value / total_surplus
            remaining -= placed
        if remaining > 1e-12:
            off_peak = [i for i in indexes if codes[i] == 1]
            if off_peak:
                share = remaining / len(off_peak)
                for i in off_peak:
                    result[i] += share
                remaining = 0.0
            else:
                for i in indexes:             # No HC minute that day: the load is not moved.
                    if codes[i] == 3 and load[i] > 0:
                        result[i] += remaining * (load[i] * fraction) / removed
                unplaced_total += remaining
        moved_total += removed - (remaining if remaining > 1e-12 else 0.0)
    return result, moved_total / 60, unplaced_total / 60


def peak_10min(load, pv, minutes):
    """Highest 10-minute mean of the net load (load − PV), windows with >= MIN_BLOCK_SAMPLES readings."""
    best = None
    for first in range(0, minutes, 10):
        total, count = 0.0, 0
        for i in range(first, min(first + 10, minutes)):
            value = load[i]
            if value == value:
                total += value - pv[i]
                count += 1
        if count >= MIN_BLOCK_SAMPLES and (best is None or total / count > best):
            best = total / count
    return best


def simulate(inputs, params: BessRequest, load, threshold):
    """Minute replay fused with its accounting: physics, TOU energy, export, 10-min peaks, chart buckets.

    Positive battery power discharges to the load, negative charges. A minute without
    PM5110 reading is skipped: battery idle, nothing counted.
    """
    eta = math.sqrt(params.roundtrip_efficiency)
    capacity = params.capacity_kwh
    e_min, e_max = capacity * params.soc_min_pct / 100, capacity * params.soc_max_pct / 100
    p_max, dt = params.max_power_kw, 1 / 60
    pv, codes, line, original = inputs.pv, inputs.codes, inputs.line, inputs.load
    minutes = inputs.minutes
    strategy = {'autoconsommation_pv': 0, 'ecretage_pointe': 1, 'arbitrage_hc_hp': 2}[params.strategy]
    before_lines, shift_lines, after_lines = ([0.0] * len(inputs.lines) for _ in range(3))
    energy = e_min                                # Starts at SoC min (empty): conservative.
    charged = discharged = max_power = 0.0
    low = high = energy
    pv_total = export_before = export_after = 0.0
    valid = 0
    peak_before = peak_after = None
    block_before = block_after = 0.0
    block_n = 0
    step = max(1, math.ceil(minutes / 600))
    chart = []
    bucket_first, bucket_before, bucket_after, bucket_n, bucket_soc = 0, 0.0, 0.0, 0, None
    for i in range(minutes):
        if i % 10 == 0:
            if block_n >= MIN_BLOCK_SAMPLES:
                mean_before, mean_after = block_before / block_n, block_after / block_n
                peak_before = mean_before if peak_before is None or mean_before > peak_before else peak_before
                peak_after = mean_after if peak_after is None or mean_after > peak_after else peak_after
            block_before = block_after = 0.0
            block_n = 0
        if i % step == 0:
            if bucket_n:
                chart.append((bucket_first, bucket_before / bucket_n, bucket_after / bucket_n, bucket_soc))
            bucket_first, bucket_before, bucket_after, bucket_n = i, 0.0, 0.0, 0
        demand = load[i]
        if demand != demand:
            continue
        produced = pv[i]
        net = demand - produced
        charge = discharge = 0.0
        room = (e_max - energy) / (eta * dt)      # AC power that would fill the battery this minute.
        available = (energy - e_min) * eta / dt   # AC power that would empty it.
        if net < 0:
            charge = min(-net, p_max, room)       # PV surplus first, in every strategy.
        elif strategy == 0:
            discharge = min(net, p_max, available)
        elif strategy == 1:
            if net > threshold:
                discharge = min(net - threshold, p_max, available)
            elif codes[i] == 1:
                charge = min(threshold - net, p_max, room)
        elif codes[i] == 1:
            charge = min(p_max, room)
        elif codes[i] == 3:
            discharge = min(net, p_max, available)
        if charge < 0.0:
            charge = 0.0
        if discharge < 0.0:
            discharge = 0.0
        energy += charge * dt * eta - discharge * dt / eta
        if energy < e_min and e_min - energy < 1e-9:
            energy = e_min
        elif energy > e_max and energy - e_max < 1e-9:
            energy = e_max
        charged += charge
        discharged += discharge
        power = charge if charge > discharge else discharge
        if power > max_power:
            max_power = power
        if energy < low:
            low = energy
        elif energy > high:
            high = energy
        grid = net + charge - discharge
        base = original[i] - produced
        k = line[i]
        if base > 0:
            before_lines[k] += base
        else:
            export_before -= base
        if net > 0:
            shift_lines[k] += net
        if grid > 0:
            after_lines[k] += grid
        else:
            export_after -= grid
        pv_total += produced
        valid += 1
        block_before += base
        block_after += grid
        block_n += 1
        bucket_before += base
        bucket_after += grid
        bucket_n += 1
        bucket_soc = energy
    if block_n >= MIN_BLOCK_SAMPLES:
        mean_before, mean_after = block_before / block_n, block_after / block_n
        peak_before = mean_before if peak_before is None or mean_before > peak_before else peak_before
        peak_after = mean_after if peak_after is None or mean_after > peak_after else peak_after
    if bucket_n:
        chart.append((bucket_first, bucket_before / bucket_n, bucket_after / bucket_n, bucket_soc))
    by_line = lambda values: {inputs.lines[k]: kwh / 60 for k, kwh in enumerate(values) if kwh > 0}
    return {'charged_kwh': charged * dt, 'discharged_kwh': discharged * dt, 'final_kwh': energy, 'initial_kwh': e_min,
            'eta_one_way': eta, 'max_power_kw': max_power, 'energy_low_kwh': low, 'energy_high_kwh': high,
            'e_min': e_min, 'e_max': e_max, 'valid': valid, 'pv_kwh': pv_total * dt,
            'export_before_kwh': export_before * dt, 'export_after_kwh': export_after * dt,
            'before': by_line(before_lines), 'shift': by_line(shift_lines), 'after': by_line(after_lines),
            'peak_before': peak_before or 0.0, 'peak_after': peak_after or 0.0, 'chart': chart}


def simulate_bess(params: BessRequest, start, end):
    try:
        with ro_connect() as con:
            settings = read_settings(con)
            inputs = cached('bess', con, params.mode, start, end, params.include_estimated,
                            lambda: build_inputs(con, params.mode, start, end, params.include_estimated))
    except NoData:
        return {'available': False, 'reason': 'Base de mesures absente.'}
    valid = sum(1 for value in inputs.load if value == value)
    if valid < 60:
        return {'available': False, 'reason': 'Moins d’une heure de puissance PM5110 mesurée sur la période.',
                'start': iso(start), 'end': iso(end)}
    tou = Tou(inputs.versions)
    load, moved_kwh, unplaced_kwh = shifted_load(inputs, params.shift_peak_pct)
    if params.peak_threshold_kw is not None:
        threshold = params.peak_threshold_kw
    elif params.strategy == 'ecretage_pointe':
        threshold = max(0.0, (peak_10min(inputs.load, inputs.pv, inputs.minutes) or 0.0) - params.max_power_kw)
    else:
        threshold = 0.0
    run = simulate(inputs, params, load, threshold)
    price = lambda energy: tou.context.avoided_cost(energy)['total']
    cost_before, cost_shift, cost_after = price(run['before']), price(run['shift']), price(run['after'])
    days = valid / 1440
    factor = D(365) / D(days)
    annual = money((cost_before - cost_after) * factor)
    capex_rate = params.capex_mad_per_kwh if params.capex_mad_per_kwh is not None else settings['eng_battery_capex_mad_per_kwh']
    capex = money(D(str(params.capacity_kwh)) * D(str(capex_rate)))
    payback = float(capex / annual) if annual > 0 else None
    npv = -capex + sum((annual / D('1.05') ** year for year in range(1, 11)), D(0))
    eta = run['eta_one_way']
    delta_stored = (run['final_kwh'] - run['initial_kwh']) * eta   # Energy the battery could still return (AC side).
    conservation_error = run['charged_kwh'] * params.roundtrip_efficiency - (run['discharged_kwh'] + delta_stored)
    pv_total, export_before, export_after = run['pv_kwh'], run['export_before_kwh'], run['export_after_kwh']
    self_before = (pv_total - export_before) / pv_total * 100 if pv_total > 0 else None
    self_after = (pv_total - export_after) / pv_total * 100 if pv_total > 0 else None
    series = [{'t': local_iso(start + timedelta(minutes=first)), 'grid_before_kw': round(before, 3),
               'grid_after_kw': round(after, 3),
               'soc_pct': round(soc / params.capacity_kwh * 100, 2) if soc is not None else None}
              for first, before, after, soc in run['chart']]
    return {
        'available': True, 'start': iso(start), 'end': iso(end), 'mode': params.mode,
        'parameters': {**params.model_dump(mode='json'), 'capex_mad_per_kwh': capex_rate,
                       'peak_threshold_kw': round(threshold, 3) if params.strategy == 'ecretage_pointe' else None},
        'coverage': {'measured_minutes': valid, 'period_minutes': inputs.minutes, 'days': round(days, 2),
                     'pv_measured_minutes': inputs.pv_measured_min, 'pv_estimated_minutes': inputs.pv_estimated_min,
                     'include_estimated': params.include_estimated,
                     'pv_note': ('PV mesurée (MQTT/import) + reconstituée Open-Meteo.' if params.include_estimated
                                 else 'PV mesurée uniquement : minutes sans mesure PV comptées à 0 kW.')},
        'kpis': {'pv_kwh': round(pv_total, 3), 'export_before_kwh': round(export_before, 3),
                 'export_after_kwh': round(export_after, 3),
                 'self_consumption_gain_kwh': round(export_before - export_after, 3),
                 'self_consumption_before_pct': rounded(self_before, 2), 'self_consumption_after_pct': rounded(self_after, 2),
                 'self_consumption_gain_pct': rounded(self_after - self_before, 2) if self_before is not None else None,
                 'peak_10min_before_kw': round(run['peak_before'], 3), 'peak_10min_after_kw': round(run['peak_after'], 3),
                 'peak_shaving_kw': round(run['peak_before'] - run['peak_after'], 3),
                 'grid_import_before_kwh': round(sum(run['before'].values()), 3),
                 'grid_import_after_kwh': round(sum(run['after'].values()), 3),
                 'cost_before_mad': cost_before, 'cost_after_mad': cost_after,
                 'shifted_kwh': round(moved_kwh, 3), 'shift_unplaced_kwh': round(unplaced_kwh, 3),
                 'annual_savings_mad': annual, 'annual_savings_battery_only_mad': money((cost_shift - cost_after) * factor),
                 'annual_savings_shift_only_mad': money((cost_before - cost_shift) * factor),
                 'capex_mad': capex, 'payback_years': rounded(payback, 2), 'npv_10y_mad': money(npv),
                 'discount_rate': 0.05,
                 'cycles_equivalent': round(run['discharged_kwh'] / max(1e-9, run['e_max'] - run['e_min']), 2)},
        'physics': {'charged_kwh': round(run['charged_kwh'], 6), 'discharged_kwh': round(run['discharged_kwh'], 6),
                    'delta_stored_kwh': round(delta_stored, 6), 'conservation_error_kwh': conservation_error,
                    'soc_min_observed_pct': round(run['energy_low_kwh'] / params.capacity_kwh * 100, 4),
                    'soc_max_observed_pct': round(run['energy_high_kwh'] / params.capacity_kwh * 100, 4),
                    'max_battery_power_kw': round(run['max_power_kw'], 6),
                    'convention': 'η_charge = η_décharge = √η_aller-retour ; ΔE_restituable = ΔE_stockée × √η ; '
                                  'énergie chargée × η = énergie déchargée + ΔE_restituable. SoC initial = SoC min.'},
        'series': series,
        'architecture_note': 'Simulation d’un couplage derrière le compteur : batterie et onduleur PV Forge raccordés '
                             'en aval du PM5110. Le câblage actuel injecte la PV en amont du PM5110 (facturation '
                             'inchangée) : ce scénario suppose une modification du raccordement.',
        'tariff_note': 'Coûts : tarif TOU ONEE configuré, arrondi par ligne identique à la facturation ; '
                       'énergie exportée valorisée à 0 MAD ; prime de puissance et dégradation batterie non incluses.'
                       + (' Tarif fictif de démonstration.' if tou.synthetic() else ''),
    }



# ----------------------------------------------------------- 4. CUSUM ----

def cusum(mode, start, end, baseline_start=None, baseline_end=None):
    try:
        with ro_connect() as con:
            settings = read_settings(con)
            versions = tariff_versions(con)
            data = blocks(con, Tou(versions), mode, start, end, settings['eng_pf_threshold'])
    except NoData:
        data, versions = [], []
    first_day, last_day = start.astimezone(CASA).date(), (end - timedelta(microseconds=1)).astimezone(CASA).date()
    config = select_tariff(versions, end) if versions else None
    operating_days = set(config['operating_days']) if config else {0, 1, 2, 3, 4}
    per_day = {}
    previous_max = None
    reset_days = set()
    for b in data:
        day = b['local'].date()
        entry = per_day.setdefault(day, {'first': None, 'last': None, 'minutes': 0})
        entry['minutes'] += b['n']
        if b['imp_min'] is None:
            continue
        if previous_max is not None and b['imp_min'] < previous_max - 1e-6:
            reset_days.add(day)
        previous_max = b['imp_max']
        entry['first'] = b['imp_min'] if entry['first'] is None else min(entry['first'], b['imp_min'])
        entry['last'] = b['imp_max'] if entry['last'] is None else max(entry['last'], b['imp_max'])
    days = []
    day = first_day
    previous = None
    while day <= last_day:
        entry = per_day.get(day)
        day_start = datetime(day.year, day.month, day.day, tzinfo=CASA)
        following = day + timedelta(days=1)
        expected = (datetime(following.year, following.month, following.day, tzinfo=CASA) - day_start).total_seconds() / 60
        row = {'day': day.isoformat(), 'operating_day': day.weekday() in operating_days, 'energy_kwh': None,
               'coverage': round(entry['minutes'] / expected, 4) if entry else 0.0, 'valid': False, 'reason': None}
        if entry and entry['last'] is not None:
            if previous is not None and previous[0] == day - timedelta(days=1) and previous[1] is not None:
                energy = entry['last'] - previous[1]
                partial = False
            else:
                energy = entry['last'] - entry['first']
                partial = True
            row['energy_kwh'] = round(energy, 3)
            if day in reset_days or energy < 0:
                row['reason'] = 'Index décroissant (remise à zéro) : jour exclu.'
            elif row['coverage'] < MIN_DAY_COVERAGE:
                row['reason'] = f'Couverture {row["coverage"] * 100:.0f} % < {MIN_DAY_COVERAGE * 100:.0f} %.'
            elif partial:
                row['reason'] = 'Veille sans index : énergie du jour incomplète.'
            else:
                row['valid'] = True
            previous = (day, entry['last'])
        else:
            row['reason'] = 'Aucun index importé.'
            previous = None
        days.append(row)
        day = following
    valid = [row for row in days if row['valid']]
    base = {'available': False, 'mode': mode, 'start': iso(start), 'end': iso(end), 'days': days,
            'valid_days': len(valid), 'operating_days': sorted(operating_days),
            'method': 'Énergie journalière = différence des index importés en fin de journée civile (Africa/Casablanca). '
                      f'Jour retenu si couverture ≥ {MIN_DAY_COVERAGE * 100:.0f} % et sans remise à zéro.'}
    if baseline_start or baseline_end:
        reference = [row for row in valid if (baseline_start is None or row['day'] >= baseline_start.isoformat())
                     and (baseline_end is None or row['day'] <= baseline_end.isoformat())]
        window = 'explicit'
    else:
        reference = valid[:max(1, len(valid) // 2)] if len(valid) >= 4 else []
        window = 'first_half'
    if len(valid) < 4 or len(reference) < 2:
        return {**base, 'reason': 'Au moins 4 jours complets, dont 2 de référence, sont nécessaires au modèle CUSUM.'}
    groups = {}
    for row in reference:
        groups.setdefault(row['operating_day'], []).append(row['energy_kwh'])
    overall = sum(row['energy_kwh'] for row in reference) / len(reference)
    model = {kind: sum(values) / len(values) for kind, values in groups.items()}
    reference_days = {row['day'] for row in reference}
    total = 0.0
    residuals = []
    for row in days:
        row['reference'] = row['day'] in reference_days
        if not row['valid']:
            row.update(baseline_kwh=None, residual_kwh=None, cusum_kwh=round(total, 3))
            continue
        expected = model.get(row['operating_day'], overall)
        residual = row['energy_kwh'] - expected
        total += residual
        row.update(baseline_kwh=round(expected, 3), residual_kwh=round(residual, 3), cusum_kwh=round(total, 3))
        if row['reference']:
            residuals.append((row['energy_kwh'], residual))
    mean_ref = sum(e for e, _ in residuals) / len(residuals)
    ss_tot = sum((e - mean_ref) ** 2 for e, _ in residuals)
    ss_res = sum(r * r for _, r in residuals)
    std = math.sqrt(ss_res / (len(residuals) - 1)) if len(residuals) > 1 else None
    after = [row for row in days if row['valid'] and not row['reference']]
    drift = sum(row['residual_kwh'] for row in after)
    # Noise floor: identical reference days (std = 0) must not make every kWh "significant".
    noise = max(std or 0.0, NOISE_FLOOR * overall)
    direction = 'surconsommation' if drift > 0 else 'économie'
    if not after:
        verdict = 'Aucun jour après la période de référence.'
    elif len(reference) < MIN_SIGNIFICANCE_DAYS:
        verdict = (f'Indicatif : {fr(drift, sign=True)} kWh cumulés depuis la référence ({direction}), '
                   f'mais {len(reference)} jour(s) de référence seulement ({MIN_SIGNIFICANCE_DAYS} recommandés). '
                   'Élargissez la période (30 ou 60 jours) pour un verdict statistique.')
    elif abs(drift) > 2 * noise * math.sqrt(len(after)):
        verdict = f'Dérive significative : {fr(drift, sign=True)} kWh cumulés depuis la référence ({direction}).'
    else:
        verdict = f'Pas de dérive significative ({fr(drift, sign=True)} kWh cumulés, dans le bruit du modèle).'
    # R² is undefined for a constant model (a single day type in the reference) or a flat reference.
    r2 = 1 - ss_res / ss_tot if ss_tot > 1e-9 and len(groups) > 1 else None
    return {**base, 'available': True,
            'baseline': {'window': window, 'first_day': reference[0]['day'], 'last_day': reference[-1]['day'],
                         'days': len(reference), 'model': 'moyenne par type de jour (activité / repos)',
                         'operating_day_kwh': rounded(model.get(True), 3), 'rest_day_kwh': rounded(model.get(False), 3),
                         'r2': rounded(r2, 4),
                         'residual_std_kwh': rounded(std, 3)},
            'cusum_final_kwh': round(total, 3), 'drift_after_baseline_kwh': round(drift, 3), 'verdict': verdict,
            'reading': 'CUSUM(d) = Σ (E réelle − E référence). Une pente descendante indique une économie durable, '
                       'une pente montante une dérive ; une courbe plate autour de 0 un fonctionnement conforme.'}


# ----------------------------------------------------- 5. system health ----

PROCESS_STARTED = time.time()


def read_text(path):
    try:
        with open(path, encoding='ascii') as handle:
            return handle.read()
    except (OSError, ValueError):
        return None


def meminfo():
    text = read_text('/proc/meminfo')
    if not text:
        return None, None
    values = {}
    for line in text.splitlines():
        name, _, rest = line.partition(':')
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[name] = int(parts[0])
    total, available = values.get('MemTotal'), values.get('MemAvailable')
    if not total or available is None:
        return None, None
    return round((total - available) / total * 100, 1), round(available / 1024, 1)


def process_rss_mb():
    text = read_text('/proc/self/status')
    if text:
        for line in text.splitlines():
            if line.startswith('VmRSS:'):
                return round(int(line.split()[1]) / 1024, 1)
    return None


def cpu_temp_c():
    text = read_text('/sys/class/thermal/thermal_zone0/temp')
    try:
        return round(int(text.strip()) / 1000, 1) if text else None
    except ValueError:
        return None


def system_uptime_s():
    text = read_text('/proc/uptime')
    try:
        return round(float(text.split()[0])) if text else None
    except (ValueError, IndexError):
        return None


THRESHOLDS = {'cpu_temp_c': (75, 80), 'disk_used_pct': (85, 95), 'ram_used_pct': (85, 95), 'pm5110_age_s': (300, 1800)}


def badge(name, value):
    if value is None:
        return 'unknown'
    warning, critical = THRESHOLDS[name]
    return 'critical' if value > critical else 'warning' if value > warning else 'ok'


def system_health():
    ram_pct, ram_available = meminfo()
    try:
        usage = shutil.disk_usage(store.DATA if store.DATA.exists() else store.ROOT)
        disk_pct, disk_free = round(usage.used / usage.total * 100, 1), round(usage.free / 1024 ** 3, 2)
    except OSError:
        disk_pct = disk_free = None
    db_size = None
    if store.DB.exists():
        db_size = sum(path.stat().st_size for path in (store.DB, store.DB.with_name(store.DB.name + '-wal'))
                      if path.exists())
        db_size = round(db_size / 1024 ** 2, 2)
    pm_age = pm_last = None
    try:
        with ro_connect() as con:
            pm_last = con.execute("SELECT MAX(timestamp) FROM readings WHERE mode='live'").fetchone()[0]
    except (NoData, sqlite3.Error):
        pm_last = None
    if pm_last:
        pm_age = round(max(0.0, (datetime.now(UTC) - parse_time(pm_last)).total_seconds()), 1)
    pv_connected = pv_age = None
    pv_status = 'unknown'
    try:
        from . import pv_mqtt
        snapshot = pv_mqtt.COLLECTOR.snapshot()
        pv_connected, pv_age, pv_status = bool(snapshot['connected']), snapshot['age_s'], snapshot['status']
    except Exception:          # The health probe must never fail because of PV.
        pass
    values = {'cpu_temp_c': cpu_temp_c(), 'ram_used_pct': ram_pct, 'disk_used_pct': disk_pct, 'pm5110_age_s': pm_age}
    badges = {name: badge(name, value) for name, value in values.items()}
    # PV never affects billing: a silent broker is a warning, not a critical state.
    badges['pv_mqtt'] = 'ok' if pv_status == 'live' else 'warning' if pv_status in ('stale', 'offline') else 'unknown'
    order = {'ok': 0, 'unknown': 0, 'warning': 1, 'critical': 2}
    overall = max(badges.values(), key=lambda value: order[value])
    return {'status': 'ok' if overall == 'unknown' else overall, 'badges': badges, 'thresholds': THRESHOLDS,
            'cpu_temp_c': values['cpu_temp_c'], 'ram_used_pct': ram_pct, 'ram_available_mb': ram_available,
            'disk_used_pct': disk_pct, 'disk_free_gb': disk_free, 'db_size_mb': db_size,
            'process_rss_mb': process_rss_mb(), 'pm5110_last_utc': pm_last, 'pm5110_age_s': pm_age,
            'pv_mqtt_connected': pv_connected, 'pv_mqtt_status': pv_status, 'pv_mqtt_age_s': pv_age,
            'uptime_s': system_uptime_s(), 'process_uptime_s': round(time.time() - PROCESS_STARTED),
            'platform': sys.platform, 'server_time': datetime.now(UTC).isoformat()}
