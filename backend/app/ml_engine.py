"""Wave 2: physics-backed AI/ML engine (pure Python standard library).

Five components, all computed by ONE background worker (20 s after start-up, then every
30 min, or on an admin request; a mutex makes concurrent runs impossible):

1. 48 h PV forecast (ridge regression on the calibrated physical model, honest chronological
   holdout) + calendar-aware workshop load forecast + recommended solar run windows.
2. Unsupervised anomaly detector (robust MAD z-scores + regularized diagonal Mahalanobis distance
   per (day type, local hour) slot): phantom load, unusual peaks, reactive / PF shifts.
3. Fleet-normalized PV health: Forge ÷ campus mean peer ratio (mqtt_live only), Theil-Sen trend.
4. NILM-lite: deterministic k-means++ regimes on 10-minute (P, Q, S) blocks.
5. Deterministic French audit brief assembled only from the numbers above (optional LLM rephrasing
   hook, disabled by default, never allowed to change a number).

Data discipline: readings / pv_readings are read on a dedicated query_only connection; all the
math runs in memory; results are then written in ONE short transaction to ai_cache / ai_anomalies
(and app_settings for labels / settings). Nothing here writes a measurement or touches billing.
Signed Q is kept (capacitive Q < 0 on the PM5110) and missing data stays missing.
"""
import hashlib
import json
import logging
import math
import os
import random
import re
import sqlite3
import statistics
import threading
import time
from bisect import bisect_right
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.error import URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import pv_backfill, store
from .engine import CASA, UTC
from .engineering import NoData, Tou, fr, iso, ro_connect, table_exists, tariff_versions

LOGGER = logging.getLogger(__name__)

MODE = 'live'
STARTUP_DELAY_S = 20
INTERVAL_S = 30 * 60
WEATHER_TIMEOUT_S = 8
WEATHER_PAST_DAYS = 60
WEATHER_KEEP_DAYS = 120
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
MIN_HOUR_SAMPLES = 45            # An hourly bucket needs >= 45 one-minute readings.
MIN_BLOCK_SAMPLES = 8            # A 10-minute block needs >= 8 one-minute readings.

# 1. Forecast
RIDGE_MIN_HOURS = 24
HOLDOUT_FRACTION = 0.25
RIDGE_LAMBDAS = (0.1, 1.0, 10.0)
DARK_IRRADIANCE = 5.0
CLAMP_FACTOR = 1.35
SLOT_MIN_PV_KW = 0.8
REFERENCE_BATCH_KWH = 5.0
LOAD_HISTORY_DAYS = 60
LOAD_HALF_LIFE_DAYS = 14
LOAD_HOLDOUT_DAYS = 7
LOAD_MIN_DAYS = 14
FEATURES = ['1', 'P_phys', 'G/1000', '(G/1000)²', 'T_cell − 25', 'sin(2πh/24)', 'cos(2πh/24)']

# 2. Anomalies
ANOMALY_DAYS = 30
MIN_SLOT_SAMPLES = 5
PHANTOM_MIN_KW = 0.15
PHANTOM_K = 3.5
PHANTOM_MIN_HOURS = 2
PHANTOM_CEILING = 0.5            # × median active load in workshop hours.
NIGHT_START, NIGHT_END = 20, 7
SURGE_Z = 4.0                     # Severity scale only: the trigger is the active-hour threshold below.
SURGE_MIN_KW = 2.5               # A surge is never below 2,5 kW (hourly mean).
SURGE_K = 3.5                    # p > max(2,5 ; médiane active + 3,5·σ_P)
SURGE_SIGMA_FLOOR_KW = 0.35      # σ_P = max(1,4826·MAD_P actif ; 0,35 kW)
ACTIVE_MIN_SAMPLES = 6           # Slot baseline only with ≥ 6 active hours, else pooled by day type, else all.
PQ_MIN_KW = 0.3                  # "Active hour": hourly mean P above 0,3 kW (zero-inflated idle hours excluded).
PQ_Z = 3.5
PQ_MIN_HOURS = 2
PQ_MIN_KVAR = 2.5                # |Q| > max(2,5 ; médiane |Q| active + 4·max(1,4826·MAD ; 0,45))
PQ_K = 4.0
PQ_SIGMA_FLOOR_KVAR = 0.45
PQ_INDUCTIVE_Q_KVAR = 0.5        # Inductive degradation: Q > 0,5 kvar, cos φ < 0,75 and well below the inductive norm.
PQ_INDUCTIVE_PF = 0.75
PQ_PF_MARGIN = 0.08

# 3. PV health
PEER_MIN_CAMPUS_KW = 0.4
PEER_MIN_MINUTES = 30
SOILING_MIN_DAYS = 14
PV_HEALTH_DAYS = 90
FAULT_RECENT_HOURS = 48

# 4. NILM-lite
NILM_DAYS = 30
IDLE_KW = 0.08
NILM_MIN_ACTIVE = 12
KMEANS_SEED = 42
KMEANS_RESTARTS = 4
KMEANS_MAX_ITER = 60
KMEANS_SAMPLE = 2000
SILHOUETTE_SAMPLE = 600
DEFAULT_LABELS = {0: 'Veille atelier', 'aux': 'Auxiliaires & éclairage', 'machines': 'Machines / usinage',
                  'heavy': 'Forte charge / équipements lourds'}
ACTIVE_LABELS = {1: ['machines'], 2: ['aux', 'machines'], 3: ['aux', 'machines', 'heavy']}

CACHE_KEYS = ('forecast_48h', 'anomaly_summary', 'pv_soiling', 'nilm_regimes', 'audit_brief')
COMPONENTS = ('forecast', 'anomalies', 'pv_health', 'regimes', 'brief')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS ai_cache (key TEXT PRIMARY KEY, computed_at TEXT NOT NULL, payload_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_anomalies (
  id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT UNIQUE, detected_at TEXT, start_utc TEXT, end_utc TEXT,
  category TEXT, severity TEXT, title TEXT, detail TEXT, metric_value REAL, baseline_value REAL,
  wasted_kwh REAL, annualized_mad REAL, acknowledged INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_ai_anomalies_start ON ai_anomalies(start_utc);
CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
'''


class Busy(RuntimeError):
    """A recompute is already running."""


# ------------------------------------------------------------ storage ----

@contextmanager
def write_connect():
    """Short write transactions on the AI tables only (timeout 10 s, immediate lock)."""
    con = sqlite3.connect(store.DB, timeout=10, isolation_level=None)
    try:
        con.execute('BEGIN IMMEDIATE')
        yield con
        con.execute('COMMIT')
    except BaseException:
        if con.in_transaction:
            con.execute('ROLLBACK')
        raise
    finally:
        con.close()


def init_db():
    """Additive migration: AI tables only (existing tables untouched). No database, no file."""
    if not store.DB.exists():
        return False
    with store.LOCK:
        con = sqlite3.connect(store.DB, timeout=10)
        try:
            con.executescript(SCHEMA)
        finally:
            con.close()
    return True


def ai_ready(con):
    return table_exists(con, 'ai_cache') and table_exists(con, 'ai_anomalies')


def to_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=_default)


def _default(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def money(value):
    return None if value is None else round(float(value), 2)


def r3(value, digits=3):
    return None if value is None or not math.isfinite(value) else round(value, digits)


# ------------------------------------------------------------ settings ----

class AiSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ai_cleaning_cost_mad: float = Field(300, ge=0, le=100000)
    ai_llm_enabled: bool = False
    ai_llm_url: str | None = Field(None, max_length=300)
    ai_llm_model: str | None = Field(None, max_length=100)
    ai_llm_timeout_s: float = Field(6, ge=1, le=8)

    @field_validator('ai_llm_url')
    @classmethod
    def http_url(cls, value):
        if value in (None, ''):
            return None
        if not re.match(r'^https?://[^\s]+$', value):
            raise ValueError('URL du service LLM : http(s)://…')
        return value


DEFAULT_SETTINGS = AiSettings().model_dump()


class RegimeLabels(BaseModel):
    model_config = ConfigDict(extra='forbid')
    labels: dict[str, str]

    @field_validator('labels')
    @classmethod
    def valid(cls, labels):
        clean = {}
        for key, label in labels.items():
            if key not in ('0', '1', '2', '3'):
                raise ValueError('Régimes 0 à 3 uniquement.')
            label = ' '.join(label.split())
            if not 1 <= len(label) <= 40:
                raise ValueError('Nom de régime : 1 à 40 caractères.')
            clean[key] = label
        return clean


def read_app_settings(con, prefix):
    if not table_exists(con, 'app_settings'):
        return {}
    values = {}
    for key, value in con.execute("SELECT key, value FROM app_settings WHERE key LIKE ? ESCAPE '\\'",
                                  (prefix.replace('_', '\\_') + '%',)):
        try:
            values[key] = json.loads(value)
        except ValueError:
            pass
    return values


def settings_from(con):
    stored = read_app_settings(con, 'ai_')
    values = {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if k in DEFAULT_SETTINGS}}
    try:
        return AiSettings.model_validate(values).model_dump()
    except ValueError:
        return dict(DEFAULT_SETTINGS)


def get_settings():
    try:
        with ro_connect() as con:
            return settings_from(con)
    except NoData:
        return dict(DEFAULT_SETTINGS)


def regime_labels(con):
    labels = read_app_settings(con, 'ai_regime_labels').get('ai_regime_labels') or {}
    return {str(k): v for k, v in labels.items() if isinstance(v, str)}


def put_settings(rows):
    """Brief upsert of app_settings keys (AI settings and regime labels only)."""
    init_db()
    now = datetime.now(UTC).isoformat()
    with store.LOCK, write_connect() as con:
        con.executemany('INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) '
                        'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                        [(key, json.dumps(value, ensure_ascii=False), now) for key, value in rows.items()])


def save_settings(new: AiSettings):
    put_settings(new.model_dump())
    return get_settings()


def save_labels(new: RegimeLabels):
    try:
        with ro_connect() as con:
            current = regime_labels(con)
    except NoData:
        current = {}
    put_settings({'ai_regime_labels': {**current, **new.labels}})
    return new.labels


# ------------------------------------------------------------- helpers ----

def hkey(instant):
    return instant.astimezone(UTC).strftime('%Y-%m-%dT%H')


def hparse(key):
    return datetime.strptime(key, '%Y-%m-%dT%H').replace(tzinfo=UTC)


def floor_hour(instant):
    return instant.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def local_text(instant):
    return instant.astimezone(CASA).isoformat()


def median(values):
    return statistics.median(values) if values else None


def mad(values, center=None):
    if not values:
        return None
    center = statistics.median(values) if center is None else center
    return statistics.median(abs(v - center) for v in values)


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def weighted_mean(pairs):
    total = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / total if total > 0 else None


def weighted_median(pairs):
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    if total <= 0:
        return None
    acc = 0.0
    for value, weight in pairs:
        acc += weight
        if acc >= total / 2:
            return value
    return pairs[-1][0]


def metrics(actual, predicted):
    """Out-of-sample error metrics. R² is undefined (None) for fewer than 2 points or a flat target."""
    n = len(actual)
    if n == 0:
        return {'mae_kw': None, 'rmse_kw': None, 'r2': None, 'n': 0}
    errors = [p - a for a, p in zip(actual, predicted)]
    mean = sum(actual) / n
    ss_tot = sum((a - mean) ** 2 for a in actual)
    ss_res = sum(e * e for e in errors)
    return {'mae_kw': r3(sum(abs(e) for e in errors) / n), 'rmse_kw': r3(math.sqrt(ss_res / n)),
            'r2': r3(1 - ss_res / ss_tot) if n >= 2 and ss_tot > 1e-12 else None, 'n': n}


def pause():
    """Releases the GIL briefly between heavy steps: API requests keep their latency."""
    time.sleep(0.005)


def tariff_config(tou, instant):
    index = bisect_right(tou.context.effective, instant) - 1
    if index < 0:
        return tou.versions[0] if tou.versions else None
    return tou.versions[index]


def operating_day(tou, instant):
    config = tariff_config(tou, instant)
    return config is not None and instant.astimezone(CASA).weekday() in config['operating_days']


def cost_total(tou, lines):
    """TTC energy cost of {(version, code): kWh} with the billing rounding (HALF_UP per line)."""
    lines = {key: kwh for key, kwh in lines.items() if key[1] is not None and kwh > 0}
    return tou.context.avoided_cost(lines)['total'] if lines else Decimal(0)


def add_line(lines, key, kwh):
    lines[key] = lines.get(key, 0.0) + kwh


# --------------------------------------------------------- linear algebra ----

def cholesky_solve(matrix, rhs):
    n = len(matrix)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            total = matrix[i][j] - sum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                if total <= 1e-12:
                    raise ValueError('Matrice non définie positive')
                lower[i][i] = math.sqrt(total)
            else:
                lower[i][j] = total / lower[j][j]
    y = [0.0] * n
    for i in range(n):
        y[i] = (rhs[i] - sum(lower[i][k] * y[k] for k in range(i))) / lower[i][i]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (y[i] - sum(lower[k][i] * x[k] for k in range(i + 1, n))) / lower[i][i]
    return x


def gauss_solve(matrix, rhs):
    n = len(matrix)
    a = [list(row) + [value] for row, value in zip(matrix, rhs)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            raise ValueError('Système singulier')
        a[col], a[pivot] = a[pivot], a[col]
        for row in range(col + 1, n):
            factor = a[row][col] / a[col][col]
            for k in range(col, n + 1):
                a[row][k] -= factor * a[col][k]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (a[i][n] - sum(a[i][k] * x[k] for k in range(i + 1, n))) / a[i][i]
    return x


def ridge_fit(rows, targets, lam):
    """Ridge (L2) on standardized features; the intercept (column 0) is not penalized."""
    p = len(rows[0])
    n = len(rows)
    means = [0.0] + [sum(r[j] for r in rows) / n for j in range(1, p)]
    scales = [1.0]
    for j in range(1, p):
        sd = math.sqrt(sum((r[j] - means[j]) ** 2 for r in rows) / n)
        scales.append(sd if sd > 1e-9 else 1.0)
    z = [[1.0] + [(r[j] - means[j]) / scales[j] for j in range(1, p)] for r in rows]
    gram = [[sum(row[a] * row[b] for row in z) + (lam if a == b and a > 0 else 0.0) for b in range(p)] for a in range(p)]
    rhs = [sum(row[a] * y for row, y in zip(z, targets)) for a in range(p)]
    try:
        beta = cholesky_solve(gram, rhs)
    except ValueError:
        beta = gauss_solve(gram, rhs)
    return {'means': means, 'scales': scales, 'beta': beta, 'lambda': lam}


def ridge_predict(model, row):
    return sum(b * ((x - m) / s if j else 1.0)
               for j, (b, x, m, s) in enumerate(zip(model['beta'], row, model['means'], model['scales'])))


# ================================================================ weather ==

def fetch_json(url, params, timeout=WEATHER_TIMEOUT_S):
    return pv_backfill.fetch_json(url, params, timeout=min(timeout, WEATHER_TIMEOUT_S))


def fetch_weather(fetch=fetch_json):
    """Hourly Meknès weather, past 60 days + 3 forecast days, keyed by the hour START (UTC).

    Open-Meteo radiation labelled H is the mean over [H−1 h, H): it is stored under H−1 h, the same
    key as the measured hour [H−1 h, H). Value: [G tilted 30° south (W/m²), T air (°C), GHI].
    """
    data = fetch(pv_backfill.FORECAST_URL, {
        'latitude': pv_backfill.LATITUDE, 'longitude': pv_backfill.LONGITUDE,
        'hourly': 'global_tilted_irradiance,shortwave_radiation,temperature_2m',
        'tilt': pv_backfill.TILT, 'azimuth': pv_backfill.AZIMUTH, 'timezone': 'UTC',
        'forecast_days': 3, 'past_days': WEATHER_PAST_DAYS})
    hourly = data['hourly']
    out = {}
    for i, label in enumerate(hourly['time']):
        g, ghi, t = (hourly['global_tilted_irradiance'][i], hourly['shortwave_radiation'][i],
                     hourly['temperature_2m'][i])
        if t is None or (g is None and ghi is None):
            continue
        end = datetime.fromisoformat(label).replace(tzinfo=UTC)
        out[hkey(end - HOUR)] = [float(g if g is not None else ghi), float(t), None if ghi is None else float(ghi)]
    if not out:
        raise ValueError('Réponse Open-Meteo vide')
    return out


def refresh_weather(cached, now, fetch):
    """Merges a fresh download into the cache; offline or error: the cache is used as is."""
    cached = cached or {}
    hours = dict(cached.get('hours') or {})
    info = {'source': 'cache' if hours else 'none', 'fetched_at': cached.get('fetched_at'), 'error': None}
    try:
        fresh = fetch_weather(fetch)
        hours.update(fresh)
        info.update(source='open-meteo', fetched_at=now.isoformat())
    except Exception as error:   # Network, HTTP, JSON, schema: never fatal for the worker.
        info['error'] = f'Open-Meteo indisponible ({type(error).__name__}) : dernière prévision en cache utilisée.' \
            if hours else f'Open-Meteo indisponible ({type(error).__name__}) et aucune prévision en cache.'
        LOGGER.warning('Prévision Open-Meteo indisponible : %s', error)
    oldest = hkey(now - timedelta(days=WEATHER_KEEP_DAYS))
    hours = {k: v for k, v in hours.items() if k >= oldest}
    if info['fetched_at']:
        info['age_h'] = r3((now - datetime.fromisoformat(info['fetched_at'])).total_seconds() / 3600, 1)
    return {'hours': hours, 'fetched_at': info['fetched_at']}, info


# =============================================================== loaders ==

def calibration(con):
    if table_exists(con, 'pv_meta'):
        row = con.execute("SELECT value FROM pv_meta WHERE key='calibration'").fetchone()
        if row:
            try:
                value = json.loads(row[0])
                if value.get('k_eff_kwp'):
                    return float(value['k_eff_kwp']), value.get('mode', 'provisional')
            except ValueError:
                pass
    return pv_backfill.DEFAULT_KWP, 'default'


def pv_hours(con, start, end):
    """Mean measured PV power per UTC hour (mqtt_live only, >= 45 minutes)."""
    if not table_exists(con, 'pv_readings'):
        return {}
    rows = con.execute("SELECT substr(timestamp, 1, 13), COUNT(*), AVG(forge_pv_kw) FROM pv_readings "
                       "WHERE source='mqtt_live' AND timestamp>=? AND timestamp<? GROUP BY 1",
                       (iso(start), iso(end)))
    return {key: mean for key, n, mean in rows if n >= MIN_HOUR_SAMPLES}


def reading_hours(con, start, end):
    """Hourly PM5110 aggregates: P mean and the signed / absolute Q means (>= 45 minutes)."""
    rows = con.execute(
        'SELECT substr(timestamp, 1, 13), COUNT(p), AVG(p), COUNT(q), AVG(q), AVG(ABS(q)), '
        'AVG(CASE WHEN q > 0 THEN q ELSE 0 END) FROM readings '
        'WHERE mode=? AND timestamp>=? AND timestamp<? GROUP BY 1 ORDER BY 1', (MODE, iso(start), iso(end)))
    out = []
    for key, n_p, p, n_q, q, absq, qpos in rows:
        if n_p < MIN_HOUR_SAMPLES:
            continue
        has_q = n_q >= MIN_HOUR_SAMPLES
        out.append({'key': key, 'start': hparse(key), 'n': n_p, 'p': p, 'q': q if has_q else None,
                    'absq': absq if has_q else None, 'qpos': qpos if has_q else None})
    return out


# ======================================================= 1. forecast ======

def pv_features(g, t, k_eff, start):
    phys = pv_backfill.estimate_kw(k_eff, g, t)
    gn = g / 1000
    angle = 2 * math.pi * (start.hour + 0.5) / 24        # Hour centre, UTC (≈ solar time at −5,5°).
    return [1.0, phys, gn, gn * gn, pv_backfill.cell_temperature(g, t) - 25, math.sin(angle), math.cos(angle)], phys


def clamp_pv(value, g, k_eff):
    if g is None or g <= DARK_IRRADIANCE:
        return 0.0
    return min(max(value, 0.0), k_eff * CLAMP_FACTOR)


def chronological_split(samples, fraction=HOLDOUT_FRACTION):
    """Train = oldest part, validation = most recent part: no future data in training."""
    n_val = max(1, round(len(samples) * fraction))
    return samples[:len(samples) - n_val], samples[len(samples) - n_val:]


def select_lambda(train):
    inner_train, inner_val = chronological_split(train, 0.2)
    if len(inner_val) < 5 or len(inner_train) < 12:
        return 1.0
    best = None
    for lam in RIDGE_LAMBDAS:
        model = ridge_fit([s['x'] for s in inner_train], [s['y'] for s in inner_train], lam)
        err = metrics([s['y'] for s in inner_val],
                      [clamp_pv(ridge_predict(model, s['x']), s['g'], s['k']) for s in inner_val])['rmse_kw']
        if best is None or err < best[0]:
            best = (err, lam)
    return best[1]


def train_pv_model(samples, k_eff, k_mode):
    """samples: chronological [{'start', 'x', 'phys', 'y', 'g', 'k'}] of measured daylight hours."""
    info = {'k_eff_kwp': r3(k_eff, 4), 'calibration_mode': k_mode, 'features': FEATURES, 'n_samples': len(samples),
            'clamp': f'[0 ; {fr(k_eff * CLAMP_FACTOR, 2)} kW] et 0 si G ≤ {DARK_IRRADIANCE:g} W/m²'}
    physical_all = metrics([s['y'] for s in samples], [s['phys'] for s in samples])
    if len(samples) < RIDGE_MIN_HOURS:
        info.update(mode='provisional_physical', status='provisional', model=None, n_train=0, n_val=len(samples),
                    validation={'model': physical_all, 'physical': physical_all,
                                'basis': 'Modèle physique sur toutes les heures mesurées (k_eff calibré sur ces mêmes '
                                         'mesures : indicatif, ce n’est pas une validation indépendante).'},
                    reason=f'{len(samples)}/{RIDGE_MIN_HOURS} heures de jour mesurées : la régression ridge '
                           'n’est activée qu’à partir de 24 heures.')
        return None, info
    train, val = chronological_split(samples)
    assert train[-1]['start'] < val[0]['start']     # Never any leakage of the validation hours.
    lam = select_lambda(train)
    model = ridge_fit([s['x'] for s in train], [s['y'] for s in train], lam)
    actual = [s['y'] for s in val]
    ridge_val = metrics(actual, [clamp_pv(ridge_predict(model, s['x']), s['g'], s['k']) for s in val])
    phys_val = metrics(actual, [s['phys'] for s in val])
    info.update(n_train=len(train), n_val=len(val), train_end_utc=train[-1]['start'].isoformat(),
                val_start_utc=val[0]['start'].isoformat(), val_end_utc=(val[-1]['start'] + HOUR).isoformat(),
                ridge_lambda=lam,
                validation={'model': ridge_val, 'physical': phys_val,
                            'basis': f'Validation chronologique : les {len(val)} heures de jour mesurées les plus '
                                     f'récentes, jamais vues à l’entraînement ({len(train)} heures antérieures).'})
    if ridge_val['rmse_kw'] is None or phys_val['rmse_kw'] is not None and ridge_val['rmse_kw'] >= phys_val['rmse_kw']:
        info.update(mode='provisional_physical', status='provisional', model=None,
                    reason='La régression ridge ne bat pas le modèle physique sur la validation : modèle physique conservé.')
        info['validation']['model'] = phys_val
        return None, info
    final = ridge_fit([s['x'] for s in samples], [s['y'] for s in samples], lam)   # Refit on all hours for forecasting.
    info.update(mode='ridge', status='calibrated', model={'beta': [r3(b, 5) for b in final['beta']]},
                reason='Régression ridge validée hors échantillon, réentraînée sur toutes les heures pour la prévision.')
    return final, info


def load_profile(hours, tou, reference):
    """Recency-weighted MEAN per (day type, local hour), with day-type and global fallbacks.

    The workshop is idle (0 kW) most hours: a median collapses every slot to 0 kW, whereas the mean is the
    minimum-MSE point forecast of an intermittent load (expected kW, including the probability of a session)."""
    slots, by_type, every = {}, {}, []
    for h in hours:
        weight = 0.5 ** (max(0.0, (reference - h['start']).total_seconds() / 86400) / LOAD_HALF_LIFE_DAYS)
        local = h['start'].astimezone(CASA)
        key = (operating_day(tou, h['start']), local.hour)
        slots.setdefault(key, []).append((h['p'], weight))
        by_type.setdefault(key[0], []).append((h['p'], weight))
        every.append((h['p'], weight))
    return ({k: weighted_mean(v) for k, v in slots.items()},
            {k: weighted_mean(v) for k, v in by_type.items()}, weighted_mean(every))


def predict_load(profile, tou, start):
    slots, by_type, overall = profile
    key = (operating_day(tou, start), start.astimezone(CASA).hour)
    if key in slots:
        return slots[key]
    return by_type.get(key[0], overall)


def train_load_model(hours, tou, now):
    days = sorted({h['start'].astimezone(CASA).date() for h in hours})
    info = {'method': f'Moyenne pondérée par l’ancienneté (demi-vie {LOAD_HALF_LIFE_DAYS} j) par type de jour '
                      '(activité / repos) et heure locale de Casablanca : espérance de charge, séances de TP '
                      'intermittentes comprises', 'days_history': len(days),
            'n_hours_history': len(hours)}
    if not hours:
        info.update(status='unavailable', metrics=None, reason='Aucune heure complète PM5110 sur 60 jours.')
        return None, info
    if len(days) >= LOAD_MIN_DAYS:
        cutoff = days[-LOAD_HOLDOUT_DAYS]
        train = [h for h in hours if h['start'].astimezone(CASA).date() < cutoff]
        val = [h for h in hours if h['start'].astimezone(CASA).date() >= cutoff]
        assert train[-1]['start'] < val[0]['start']
        profile = load_profile(train, tou, train[-1]['start'])
        actual = [h['p'] for h in val]
        result = metrics(actual, [predict_load(profile, tou, h['start']) for h in val])
        zero = metrics(actual, [0.0] * len(actual))
        info.update(status='calibrated', metrics={**result, 'n_hours': result['n']},
                    reference_zero={'mae_kw': zero['mae_kw'], 'rmse_kw': zero['rmse_kw']},
                    holdout=f'Validation sur les {LOAD_HOLDOUT_DAYS} derniers jours (depuis le {cutoff.strftime("%d/%m/%Y")}), profil appris sur les {len(train)} heures antérieures uniquement.')
    else:
        info.update(status='provisional', metrics=None,
                    reason=f'{len(days)}/{LOAD_MIN_DAYS} jours d’historique : validation sur 7 jours dès 14 jours mesurés.')
    return load_profile(hours, tou, now), info


def hour_period(tou, start):
    version, code = tou.lookup(start + timedelta(minutes=30))
    codes = {tou.lookup(start + timedelta(minutes=m))[1] for m in (1, 30, 59)}
    return version, code, 'HP' in codes


def solar_slots(points, tou):
    """Best non-overlapping 2-hour windows: PV ≥ 0.8 kW both hours, never in HP, most PV left after the load."""
    candidates = []
    for a, b in zip(points, points[1:]):
        pair = (a, b)
        if any(p['pv_kw'] is None or p['load_kw'] is None or p['hp'] or p['pv_kw'] < SLOT_MIN_PV_KW for p in pair):
            continue
        if hparse(b['key']) - hparse(a['key']) != HOUR:
            continue
        pv_mean = (a['pv_kw'] + b['pv_kw']) / 2
        load_mean = (a['load_kw'] + b['load_kw']) / 2
        candidates.append({'pair': pair, 'pv_mean': pv_mean, 'load_mean': load_mean, 'score': pv_mean - load_mean,
                           'operating': a['operating'] and b['operating']})
    candidates.sort(key=lambda c: (not c['operating'], -c['score'], c['pair'][0]['key']))
    chosen, used = [], set()
    for c in candidates:
        keys = {c['pair'][0]['key'], c['pair'][1]['key']}
        if keys & used:
            continue
        used |= keys
        chosen.append(c)
        if len(chosen) == 3:
            break
    slots = []
    for rank, c in enumerate(chosen, 1):
        a, b = c['pair']
        half = REFERENCE_BATCH_KWH / 2
        slot_lines, hp_lines = {}, {}
        for p in (a, b):
            add_line(slot_lines, (p['version'], p['period']), half)
            add_line(hp_lines, (p['version'], 'HP'), half)
        has_hp = all('HP' in (tou.config(p['version']) or {}).get('rates', {}) for p in (a, b))
        saved = cost_total(tou, hp_lines) - cost_total(tou, slot_lines) if has_hp else None
        coverable = sum(min(half, max(0.0, p['pv_kw'] - p['load_kw'])) for p in (a, b))
        start = hparse(a['key'])
        slots.append({'rank': rank, 'start_utc': start.isoformat(), 'end_utc': (start + 2 * HOUR).isoformat(),
                      'start_local': local_text(start), 'end_local': local_text(start + 2 * HOUR),
                      'periods': sorted({a['period'], b['period']} - {None}), 'operating_hours': c['operating'],
                      'pv_kw': r3(c['pv_mean'], 2), 'load_kw': r3(c['load_mean'], 2),
                      'pv_surplus_kw': r3(c['score'], 2), 'pv_coverable_kwh': r3(coverable, 2),
                      'mad_saved_per_5kwh': money(saved),
                      'basis': 'Lot de référence 5 kWh déplacé des heures de pointe (HP) vers ce créneau, tarifs actifs TTC.'})
    return slots


def forecast(con, now, weather, tou, k_eff, k_mode):
    history_start = now - timedelta(days=WEATHER_PAST_DAYS)
    measured = pv_hours(con, history_start, floor_hour(now))
    samples = []
    for key in sorted(measured):
        w = weather.get(key)
        if w is None or w[0] <= DARK_IRRADIANCE:
            continue
        start = hparse(key)
        x, phys = pv_features(w[0], w[1], k_eff, start)
        samples.append({'start': start, 'x': x, 'phys': phys, 'y': measured[key], 'g': w[0], 'k': k_eff})
    model, pv_info = train_pv_model(samples, k_eff, k_mode)
    pause()
    load_hours = reading_hours(con, now - timedelta(days=LOAD_HISTORY_DAYS), floor_hour(now))
    profile, load_info = train_load_model(load_hours, tou, now)
    pause()
    first = floor_hour(now) + HOUR
    points = []
    for i in range(48):
        start = first + i * HOUR
        key = hkey(start)
        w = weather.get(key)
        pv_kw = phys = None
        if w is not None:
            x, phys = pv_features(w[0], w[1], k_eff, start)
            raw = ridge_predict(model, x) if model else phys
            pv_kw = clamp_pv(raw, w[0], k_eff)
            phys = clamp_pv(phys, w[0], k_eff)
        load_kw = predict_load(profile, tou, start) if profile else None
        version, period, hp = hour_period(tou, start)
        points.append({'key': key, 'start_utc': start.isoformat(), 'start_local': local_text(start),
                       'pv_kw': r3(pv_kw), 'pv_phys_kw': r3(phys), 'load_kw': r3(load_kw),
                       'net_kw': r3(load_kw - pv_kw) if load_kw is not None and pv_kw is not None else None,
                       'irradiance_w_m2': r3(w[0], 1) if w else None, 'temperature_c': r3(w[1], 1) if w else None,
                       'version': version, 'period': period, 'hp': hp,
                       'operating': tou.operating(start + timedelta(minutes=30))})
    slots = solar_slots(points, tou)
    for p in points:
        p.pop('version')
    return {'available': True, 'generated_at': now.isoformat(), 'horizon_start_utc': first.isoformat(),
            'points': points, 'pv_model': pv_info, 'load_model': load_info, 'slots': slots,
            'synthetic_tariff': tou.synthetic(),
            'missing_weather_hours': sum(p['pv_kw'] is None for p in points),
            'notes': ['Le PV Forge est raccordé en amont du PM5110 : la production solaire ne réduit pas la consommation '
                      'mesurée ni la facture calculée du PM5110. L’économie affichée vient uniquement du déplacement des '
                      'heures de pointe (HP) vers une plage moins chère (arbitrage tarifaire TOU). L’énergie solaire '
                      'autoconsommée pendant le créneau (« couvrable par le PV ») profite au compteur ONEE du campus.',
                      'Prévision PV : Open-Meteo (plan incliné 30° plein sud, Meknès) et modèle calibré sur les mesures '
                      'MQTT de l’onduleur Forge ; aucune heure sans prévision météo n’est extrapolée.']}


# ======================================================= 2. anomalies =====

def robust_z(value, center, spread, floor):
    return 0.6745 * (value - center) / max(spread, floor)


def slot_statistics(hours, tou):
    groups = {}
    for h in hours:
        key = (operating_day(tou, h['start']), h['start'].astimezone(CASA).hour)
        groups.setdefault(key, []).append(h)
    stats = {}
    for key, members in groups.items():
        if len(members) < MIN_SLOT_SAMPLES:
            continue
        entry = {'n': len(members)}
        for name in ('p', 'absq', 'pf', 'q'):
            values = [m[name] for m in members if m[name] is not None]
            if len(values) >= MIN_SLOT_SAMPLES:
                center = statistics.median(values)
                entry[name] = (center, mad(values, center))
        stats[key] = entry
    return stats


def active_baselines(active, name, key_of):
    """Robust (median, MAD) of `name` over ACTIVE hours: per slot with ≥ 6 samples, else per day type, else all."""
    slots, types, every = {}, {}, []
    for h in active:
        value = h[name]
        if value is None:
            continue
        key = key_of(h)
        slots.setdefault(key, []).append(value)
        types.setdefault(key[0], []).append(value)
        every.append(value)

    def stat(values):
        center = statistics.median(values)
        return center, mad(values, center), len(values)
    slot_stats = {k: stat(v) for k, v in slots.items() if len(v) >= ACTIVE_MIN_SAMPLES}
    type_stats = {k: stat(v) for k, v in types.items() if len(v) >= ACTIVE_MIN_SAMPLES}
    overall = stat(every) if every else None

    def lookup(h):
        key = key_of(h)
        if key in slot_stats:
            return (*slot_stats[key], 'en heure active à cette heure')
        if key[0] in type_stats:
            return (*type_stats[key[0]], 'en heure active ' + ('de jour travaillé' if key[0] else 'de jour de repos'))
        return (*overall, 'en heure active') if overall else None
    return lookup


def runs(hours, flag, minimum):
    """Consecutive (contiguous UTC hours) flagged buckets, at least `minimum` long."""
    out, current = [], []
    for h in hours:
        if flag(h) and (not current or h['start'] - current[-1]['start'] == HOUR):
            current.append(h)
            continue
        if len(current) >= minimum:
            out.append(current)
        current = [h] if flag(h) else []
    if len(current) >= minimum:
        out.append(current)
    return out


def fingerprint(category, start):
    return hashlib.sha1(f'{category}|{start}'.encode()).hexdigest()[:24]


def window_text(run):
    first, last = run[0]['start'].astimezone(CASA), (run[-1]['start'] + HOUR).astimezone(CASA)
    return f'{first:%d/%m %H:%M} → {last:%d/%m %H:%M}'


def anomalies(con, now, tou):
    end = floor_hour(now)
    start = end - timedelta(days=ANOMALY_DAYS)
    hours = reading_hours(con, start, end)
    for h in hours:
        h['pf'] = h['p'] / math.hypot(h['p'], h['q']) if h['q'] is not None and h['p'] > 0.05 else None
        local = h['start'].astimezone(CASA)
        h['operating_day'] = operating_day(tou, h['start'])
        h['night_or_rest'] = not h['operating_day'] or local.hour >= NIGHT_START or local.hour < NIGHT_END
        h['line'] = tou.lookup(h['start'] + timedelta(minutes=30))
    covered_days = len(hours) / 24
    summary = {'last_scan_utc': now.isoformat(), 'scan_start_utc': start.isoformat(), 'scan_end_utc': end.isoformat(),
               'scan_days': ANOMALY_DAYS, 'covered_hours': len(hours), 'covered_days': r3(covered_days, 1),
               'method': 'Pointes et dérives réactives : références robustes (médiane, MAD) calculées sur les seules '
                         'heures actives (P > 0,3 kW) par créneau (type de jour, heure locale) s’il compte ≥ 6 heures '
                         'actives, sinon par type de jour, sinon sur toutes les heures actives ; σ plancher 0,35 kW / '
                         '0,45 kvar. Les régimes capacitif et inductif normaux de l’atelier ne sont pas signalés. '
                         'Q signé conservé.'}
    if not hours:
        summary.update(available=False, reason='Aucune heure complète PM5110 sur 30 jours.', events=0, phantom_events=0,
                       estimated_annual_waste_mad=0.0)
        return summary, []
    stats = slot_statistics(hours, tou)
    annual = 365 / max(covered_days, 1.0)
    events = []

    def distance(h, slot):
        parts = []
        for name, floor in (('p', 0.02), ('absq', 0.02), ('pf', 0.01)):
            if h[name] is not None and name in slot:
                center, spread = slot[name]
                parts.append(robust_z(h[name], center, spread, max(floor, 0.05 * abs(center)) if name != 'pf' else floor))
        return math.sqrt(sum(z * z for z in parts) / len(parts)) if parts else None

    # Phantom load: night (20 h–7 h) or non-operating days, against the 25th percentile of those hours.
    quiet = [h for h in hours if h['night_or_rest']]
    waste_cost_total = Decimal(0)
    if len(quiet) >= 24:
        values = [h['p'] for h in quiet]
        baseline = percentile(values, 0.25)
        spread = mad(values)
        threshold = max(PHANTOM_MIN_KW, baseline + PHANTOM_K * spread)
        # A standby is not production: hours at production level (≥ half the median active load in workshop
        # hours) are work outside the calendar (e.g. a Saturday shift), not a phantom load.
        production = [h['p'] for h in hours if h['p'] > PQ_MIN_KW and tou.operating(h['start'] + timedelta(minutes=30))]
        ceiling = max(threshold, PHANTOM_CEILING * statistics.median(production)) if production else math.inf
        summary['phantom'] = {'baseline_kw': r3(baseline), 'mad_kw': r3(spread), 'threshold_kw': r3(threshold),
                              'ceiling_kw': r3(ceiling) if math.isfinite(ceiling) else None, 'quiet_hours': len(quiet),
                              'rule': f'max(0,15 kW ; P25 + 3,5·MAD) < P < 50 % de la charge active médiane en horaires '
                                      f'd’atelier, pendant ≥ {PHANTOM_MIN_HOURS} h consécutives, 20 h–7 h ou jour non travaillé'}
        for run in runs(hours, lambda h: h['night_or_rest'] and threshold < h['p'] < ceiling, PHANTOM_MIN_HOURS):
            lines = {}
            wasted = 0.0
            for h in run:
                excess = h['p'] - baseline
                wasted += excess
                add_line(lines, h['line'], excess)
            cost = cost_total(tou, lines)
            waste_cost_total += cost
            mean_p = sum(h['p'] for h in run) / len(run)
            peak_d = max((distance(h, stats.get((h['operating_day'], h['start'].astimezone(CASA).hour), {})) or 0) for h in run)
            events.append({'category': 'phantom_load', 'run': run, 'metric': mean_p, 'baseline': baseline,
                           'wasted': wasted, 'annual': float(cost) * annual, 'distance': peak_d,
                           'severity': 'critical' if float(cost) * annual >= 500 or len(run) >= 8 else 'warning',
                           'title': 'Charge fantôme / veille anormale',
                           'detail': f'{len(run)} h à {fr(mean_p, 2)} kW en moyenne (veille de référence {fr(baseline, 2)} kW, '
                                     f'seuil {fr(threshold, 2)} kW) : {fr(wasted, 2)} kWh au-delà de la veille, '
                                     f'{fr(float(cost), 2)} MAD au tarif TOU réel.'})
    else:
        quiet_hours = _pl(len(quiet), 'heure de nuit / repos mesurée', 'heures de nuit / repos mesurées',
                          zero='Aucune heure de nuit / repos mesurée')
        summary['phantom'] = {'reason': f'{quiet_hours} : 24 au minimum.'}

    # Baselines on ACTIVE hours only (P > 0,3 kW): the workshop is idle (0 kW) most hours, and a zero-inflated
    # slot median would turn every normal lab session into an "anomaly".
    def slot_key(h):
        return h['operating_day'], h['start'].astimezone(CASA).hour
    active = [h for h in hours if h['p'] > PQ_MIN_KW]
    p_base = active_baselines(active, 'p', slot_key)
    absq_base = active_baselines(active, 'absq', slot_key)
    inductive_pf = [h['pf'] for h in active if h['q'] is not None and h['q'] > 0 and h['pf'] is not None]
    inductive_norm = statistics.median(inductive_pf) if len(inductive_pf) >= ACTIVE_MIN_SAMPLES else None
    inductive_floor = (min(PQ_INDUCTIVE_PF, inductive_norm - max(PQ_PF_MARGIN, PQ_K * 1.4826 * mad(inductive_pf)))
                       if inductive_norm is not None else PQ_INDUCTIVE_PF)
    summary['active_hours'] = len(active)
    summary['active_share_pct'] = r3(100 * len(active) / len(hours), 1)
    summary['inductive_pf_norm'] = r3(inductive_norm)

    # Unusual peaks: hourly P genuinely above normal active operation.
    def surge(h):
        if h['p'] <= SURGE_MIN_KW:
            return False
        base = p_base(h)
        if base is None:
            return False
        center, spread, n, scope = base
        sigma = max(1.4826 * spread, SURGE_SIGMA_FLOOR_KW)
        h['z_p'] = (h['p'] - center) / sigma
        h['base_p'], h['base_scope'], h['base_n'] = center, scope, n
        return h['p'] > max(SURGE_MIN_KW, center + SURGE_K * sigma)
    for run in runs(hours, surge, 1):
        top = max(run, key=lambda h: h['p'])
        events.append({'category': 'power_surge', 'run': run, 'metric': top['p'], 'baseline': top['base_p'],
                       'wasted': None, 'annual': None, 'distance': None,
                       'severity': 'critical' if top['z_p'] > 2 * SURGE_Z else 'warning', 'title': 'Pointe inhabituelle',
                       'detail': f'{fr(top["p"], 2)} kW en moyenne horaire contre {fr(top["base_p"], 2)} kW '
                                 f'{top["base_scope"]} (médiane de {top["base_n"]} h actives, écart robuste '
                                 f'z = {fr(top["z_p"], 1)}).'})

    # Reactive / PF shift: only active hours, against ACTIVE reactive history. Both workshop regimes are normal
    # (capacitive machining Q < 0, cos φ ≈ 0,65; inductive heavy loads Q > 0, cos φ ≈ 0,92): only a genuine |Q|
    # outlier or a sustained inductive degradation well below the inductive norm is flagged (signed Q kept).
    def pq(h):
        if h['p'] <= PQ_MIN_KW or h['absq'] is None:
            return False
        base = absq_base(h)
        if base is None:
            return False
        center, spread, _, scope = base
        sigma = max(1.4826 * spread, PQ_SIGMA_FLOOR_KVAR)
        h['z_q'] = (h['absq'] - center) / sigma
        h['base_absq'], h['base_scope'] = center, scope
        h['pq_reason'] = None
        if h['absq'] > max(PQ_MIN_KVAR, center + PQ_K * sigma):
            h['pq_reason'] = 'absq'
        elif h['q'] > PQ_INDUCTIVE_Q_KVAR and h['pf'] is not None and h['pf'] < inductive_floor:
            h['pq_reason'] = 'inductive'
        return h['pq_reason'] is not None
    for run in runs(hours, pq, PQ_MIN_HOURS):
        mean_absq = sum(h['absq'] for h in run) / len(run)
        mean_q = sum(h['q'] for h in run) / len(run)
        base_absq = statistics.median(h['base_absq'] for h in run)
        nature = 'capacitif (Q < 0)' if mean_q < 0 else 'inductif (Q > 0)'
        pfs = [h['pf'] for h in run if h['pf'] is not None]
        inductive = all(h['pq_reason'] == 'inductive' for h in run)
        reason = (f'cos φ inductif dégradé sous {fr(inductive_floor, 2)}'
                  + (f' (norme inductive active {fr(inductive_norm, 2)})' if inductive_norm is not None else '')
                  if inductive else f'|Q| au-delà de la plage active normale (z robuste {fr(max(h["z_q"] for h in run), 1)})')
        events.append({'category': 'power_quality_shift', 'run': run, 'metric': mean_absq, 'baseline': base_absq,
                       'wasted': None, 'annual': None, 'distance': None,
                       'severity': 'warning', 'title': 'Dérive réactive / cos φ',
                       'detail': f'|Q| moyen {fr(mean_absq, 2)} kvar contre {fr(base_absq, 2)} kvar {run[0]["base_scope"]} '
                                 f'({len(run)} h actives consécutives) : {reason}. Réactif {nature}, Q signé moyen '
                                 f'{fr(mean_q, 2, sign=True)} kvar'
                                 + (f', cos φ effectif {fr(sum(pfs) / len(pfs), 3)}' if pfs else '') + '.'})

    rows = []
    for e in events:
        run = e['run']
        start_utc = run[0]['start'].isoformat()
        rows.append({'fingerprint': fingerprint(e['category'], start_utc), 'start_utc': start_utc,
                     'end_utc': (run[-1]['start'] + HOUR).isoformat(), 'category': e['category'],
                     'severity': e['severity'], 'title': e['title'],
                     'detail': f'{window_text(run)} · {e["detail"]}'
                               + (f' Distance robuste {fr(e["distance"], 1)}.' if e['distance'] else ''),
                     'metric_value': r3(e['metric']), 'baseline_value': r3(e['baseline']),
                     'wasted_kwh': r3(e['wasted']), 'annualized_mad': money(e['annual'])})
    summary.update(available=True, events=len(rows), phantom_events=sum(r['category'] == 'phantom_load' for r in rows),
                   surge_events=sum(r['category'] == 'power_surge' for r in rows),
                   pq_events=sum(r['category'] == 'power_quality_shift' for r in rows),
                   estimated_annual_waste_mad=money(float(waste_cost_total) * annual),
                   annualization=f'Coût des charges fantômes de la période × 365 / {fr(covered_days, 1)} jours couverts.',
                   slots_with_history=len(stats))
    return summary, rows


# ===================================================== 3. PV fleet health ==

def theil_sen(points):
    """Median pairwise slope (robust to outliers) and median intercept."""
    slopes = [(y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(points) for x2, y2 in points[i + 1:] if x2 != x1]
    if not slopes:
        return None, None
    slope = statistics.median(slopes)
    return slope, statistics.median(y - slope * x for x, y in points)


def pv_rate(con, now):
    """Average value of a Forge PV kWh (campus side) from the daily PV checkpoints of the last 30 days."""
    if not table_exists(con, 'pv_daily_checkpoints'):
        return None
    first = (now.astimezone(CASA).date() - timedelta(days=30)).isoformat()
    kwh, cost = con.execute('SELECT TOTAL(pv_kwh), TOTAL(avoided_cost_mad) FROM pv_daily_checkpoints WHERE day>=?',
                            (first,)).fetchone()
    return cost / kwh if kwh and kwh > 0 else None


def pv_health(con, now, weather, k_eff, settings):
    base = {'available': True, 'required_days': SOILING_MIN_DAYS, 'generated_at': now.isoformat(),
            'source': 'mqtt_live uniquement (la reconstitution Open-Meteo n’entre jamais dans ce diagnostic)',
            'method': 'Ratio de pairs = médiane journalière de PV Forge ÷ moyenne des 10 onduleurs du campus (minutes où '
                      'la moyenne campus ≥ 0,4 kW, ≥ 30 min/jour) : même ciel de Meknès, la météo s’annule. '
                      'Tendance : pente de Theil-Sen (médiane des pentes deux à deux).'}
    if not table_exists(con, 'pv_readings'):
        return {**base, 'available': False, 'status': 'no_data', 'reason': 'Aucune mesure PV.'}
    since = now - timedelta(days=PV_HEALTH_DAYS)
    rows = con.execute("SELECT timestamp, forge_pv_kw, campus_avg_pv_kw, interval_s FROM pv_readings "
                       "WHERE source='mqtt_live' AND timestamp>=? AND timestamp<? ORDER BY timestamp",
                       (iso(since), iso(now))).fetchall()
    days = {}
    hourly = {}
    for ts, forge, campus, interval in rows:
        instant = datetime.fromisoformat(ts)
        day = days.setdefault(instant.astimezone(CASA).date(), {'ratios': [], 'energy': 0.0, 'minutes': 0})
        day['energy'] += forge * interval / 3600
        day['minutes'] += 1
        if campus is not None and campus >= PEER_MIN_CAMPUS_KW:
            day['ratios'].append(forge / campus)
        entry = hourly.setdefault(hkey(instant), [0.0, 0])
        entry[0] += forge
        entry[1] += 1
    pause()
    # Daily performance ratio against the calibrated physical model, on fully measured daylight hours.
    pr_parts = {}
    for key, w in weather.items():
        if w[0] <= DARK_IRRADIANCE:
            continue
        start = hparse(key)
        if not since <= start < now:
            continue
        day = start.astimezone(CASA).date()
        part = pr_parts.setdefault(day, [0.0, 0.0, 0, 0])
        part[3] += 1
        total, n = hourly.get(key, (0.0, 0))
        if n >= MIN_HOUR_SAMPLES:
            part[0] += total / n
            part[1] += pv_backfill.estimate_kw(k_eff, w[0], w[1])
            part[2] += 1
    series = []
    for day in sorted(days):
        d = days[day]
        if len(d['ratios']) < PEER_MIN_MINUTES:
            continue
        measured, expected, n_hours, daylight = pr_parts.get(day, (0.0, 0.0, 0, 0))
        pr = measured / expected if expected > 0 and daylight and n_hours >= 0.8 * daylight else None
        series.append({'day': day.isoformat(), 'peer_ratio_pct': r3(statistics.median(d['ratios']) * 100, 2),
                       'peer_minutes': len(d['ratios']), 'energy_kwh': r3(d['energy']), 'pr': r3(pr)})
    n = len(series)
    # Instantaneous string-fault check (pv.detect_anomalies: >= 15 min > 15 % below the campus mean).
    from .pv import detect_anomalies
    recent = [{'source': 'mqtt_live', 'timestamp': ts, 'forge_pv_kw': f, 'campus_avg_pv_kw': c, 'interval_s': i}
              for ts, f, c, i in rows if datetime.fromisoformat(ts) >= now - timedelta(days=7)]
    faults = [{'start_utc': e['start'], 'end_utc': e['end'], 'minutes': e['minutes'],
               'deficit_pct': r3(e['deficit_pct'], 1), 'forge_kw': r3(e['forge_kw'], 2),
               'campus_avg_kw': r3(e['campus_avg_kw'], 2)} for e in detect_anomalies(recent)]
    latest = rows[-1] if rows else None
    instant = None
    if latest and datetime.fromisoformat(latest[0]) >= now - timedelta(minutes=10):
        ratio = latest[1] / latest[2] * 100 if latest[2] and latest[2] >= PEER_MIN_CAMPUS_KW else None
        instant = {'at_utc': latest[0], 'forge_kw': r3(latest[1], 2), 'campus_avg_kw': r3(latest[2], 2),
                   'ratio_pct': r3(ratio, 1),
                   'status': 'night' if ratio is None else 'fault' if ratio < 85 else 'ok'}
    recent_fault = any(datetime.fromisoformat(f['end_utc']) >= now - timedelta(hours=FAULT_RECENT_HOURS) for f in faults)
    trend = None
    if n >= 2:
        first_day = datetime.fromisoformat(series[0]['day'])
        points = [((datetime.fromisoformat(s['day']) - first_day).days, s['peer_ratio_pct']) for s in series]
        slope, intercept = theil_sen(points)
        residuals = [y - (intercept + slope * x) for x, y in points]
        sigma = 1.4826 * statistics.median(abs(r) for r in residuals)
        xs = [x for x, _ in points]
        mean_x = sum(xs) / n
        sxx = sum((x - mean_x) ** 2 for x in xs)
        se = sigma / math.sqrt(sxx) if sxx > 0 else None
        edge = max(1, min(7, n // 3))
        trend = {'slope_pct_per_week': r3(slope * 7, 3), 'intercept_pct': r3(intercept, 2),
                 'noise_floor_pct_per_week': r3(2 * se * 7, 3) if se is not None else None,
                 'sigma_pct': r3(sigma, 2), 'baseline_ratio_pct': r3(statistics.median(y for _, y in points[:edge]), 2),
                 'current_ratio_pct': r3(statistics.median(y for _, y in points[-edge:]), 2), 'n_days': n,
                 'edge_days': edge}
    result = {**base, 'measured_days': n, 'days': series, 'trend': trend, 'faults': faults, 'instant': instant,
              'soiling': None, 'cleaning_cost_mad': settings['ai_cleaning_cost_mad']}
    if n < SOILING_MIN_DAYS:
        result.update(status='insufficient_history', label='Historique insuffisant',
                      message=f'Tendance indicative — {n}/{SOILING_MIN_DAYS} jours mesurés : au moins 14 jours de mesures '
                              'MQTT sont nécessaires pour distinguer un encrassement réel de la variabilité saisonnière.')
        if recent_fault:
            result['message'] += ' Défaut onduleur / string récent détecté (voir ci-dessous).'
        return result
    if recent_fault:
        result.update(status='inverter_fault', label='Défaut onduleur / string',
                      message='Chute de production d’au moins 15 min, > 15 % sous la moyenne des onduleurs du campus, dans '
                              'les dernières 48 h : inspecter l’onduleur Forge, ses strings et ses protections DC.')
        return result
    slope_week, floor = trend['slope_pct_per_week'], trend['noise_floor_pct_per_week'] or 0.0
    loss = trend['baseline_ratio_pct'] - trend['current_ratio_pct']
    if slope_week < 0 and abs(slope_week) > floor and loss > max(trend['sigma_pct'], 1.0):
        fraction = loss / trend['baseline_ratio_pct']
        recent_days = series[-14:]
        monthly = sum(s['energy_kwh'] or 0 for s in recent_days) / len(recent_days) * 30
        lost_kwh = monthly * fraction / (1 - fraction) if fraction < 1 else None
        rate = pv_rate(con, now)
        lost_mad = lost_kwh * rate if lost_kwh is not None and rate is not None else None
        cost = settings['ai_cleaning_cost_mad']
        result['soiling'] = {'loss_pct': r3(fraction * 100, 1), 'lost_kwh_month': r3(lost_kwh, 1),
                             'rate_mad_kwh': r3(rate, 3), 'lost_mad_month': money(lost_mad), 'cleaning_cost_mad': cost,
                             'payback_months': r3(cost / lost_mad, 1) if lost_mad else None,
                             'basis': 'Perte = production mensuelle mesurée × écart relatif du ratio de pairs ; valorisée au '
                                      'coût évité moyen du PV (côté compteur du campus, le PV étant en amont du PM5110).'}
        result.update(status='soiling_probable', label='Encrassement progressif probable',
                      message=f'Ratio de pairs en baisse de {fr(abs(slope_week), 2)} pt/semaine (seuil de bruit '
                              f'{fr(floor, 2)}) : {fr(trend["baseline_ratio_pct"], 1)} % → {fr(trend["current_ratio_pct"], 1)} %.')
    else:
        result.update(status='normal', label='Normal',
                      message=f'Ratio de pairs stable ({fr(slope_week, 2, sign=True)} pt/semaine, seuil de bruit '
                              f'{fr(floor, 2)}) : pas d’encrassement mesurable par rapport au campus.')
    return result


# ========================================================= 4. NILM-lite ===

def kmeans(points, k, seed):
    """Deterministic k-means++ then Lloyd iterations; returns (centroids, labels, inertia)."""
    rng = random.Random(seed)
    centroids = [points[rng.randrange(len(points))]]
    while len(centroids) < k:
        d2 = [min(sum((a - b) ** 2 for a, b in zip(p, c)) for c in centroids) for p in points]
        total = sum(d2)
        if total <= 0:
            break
        target, acc = rng.random() * total, 0.0
        for p, d in zip(points, d2):
            acc += d
            if acc >= target:
                centroids.append(p)
                break
    labels = [0] * len(points)
    for _ in range(KMEANS_MAX_ITER):
        new = [min(range(len(centroids)), key=lambda j: sum((a - b) ** 2 for a, b in zip(p, centroids[j])))
               for p in points]
        moved = new != labels
        labels = new
        for j in range(len(centroids)):
            members = [p for p, label in zip(points, labels) if label == j]
            if members:
                centroids[j] = [sum(c) / len(members) for c in zip(*members)]
        time.sleep(0)
        if not moved:
            break
    inertia = sum(sum((a - b) ** 2 for a, b in zip(p, centroids[label])) for p, label in zip(points, labels))
    return centroids, labels, inertia


def silhouette(points, labels):
    clusters = set(labels)
    if len(clusters) < 2:
        return None
    scores = []
    for i, (p, label) in enumerate(zip(points, labels)):
        sums = {}
        for j, (q, other) in enumerate(zip(points, labels)):
            if i != j:
                entry = sums.setdefault(other, [0.0, 0])
                entry[0] += math.dist(p, q)
                entry[1] += 1
        own = sums.get(label)
        if not own or own[1] == 0:
            scores.append(0.0)
            continue
        a = own[0] / own[1]
        b = min(total / count for other, (total, count) in sums.items() if other != label and count)
        scores.append((b - a) / max(a, b) if max(a, b) > 0 else 0.0)
    return sum(scores) / len(scores)


def regimes(con, now, tou):
    end = now.astimezone(UTC).replace(minute=now.minute - now.minute % 10, second=0, microsecond=0)
    start = end - timedelta(days=NILM_DAYS)
    rows = con.execute('SELECT substr(timestamp, 1, 15), COUNT(p), AVG(p), COUNT(q), AVG(q), COUNT(s), AVG(s) '
                       'FROM readings WHERE mode=? AND timestamp>=? AND timestamp<? GROUP BY 1 ORDER BY 1',
                       (MODE, iso(start), iso(end)))
    blocks = []
    for key, n_p, p, n_q, q, n_s, s in rows:
        if n_p >= MIN_BLOCK_SAMPLES and n_q >= MIN_BLOCK_SAMPLES and n_s >= MIN_BLOCK_SAMPLES:
            instant = datetime.strptime(key + '0', '%Y-%m-%dT%H:%M').replace(tzinfo=UTC)
            blocks.append({'start': instant, 'p': p, 'q': q, 's': s})
    base = {'generated_at': now.isoformat(), 'period_start_utc': start.isoformat(), 'period_end_utc': end.isoformat(),
            'method': 'Blocs de 10 min (P, Q, S) sur 30 jours. P ≤ 0,08 kW : « Veille atelier » (règle). Blocs actifs : '
                      'k-means++ déterministe (graine 42, variables standardisées), régimes triés par puissance active.'}
    if not blocks:
        return {**base, 'available': False, 'reason': 'Aucun bloc de 10 min complet sur 30 jours.', 'n_blocks': 0}
    idle = [b for b in blocks if b['p'] <= IDLE_KW]
    active = [b for b in blocks if b['p'] > IDLE_KW]
    distinct = len({(round(b['p'], 4), round(b['q'], 4), round(b['s'], 4)) for b in active})
    k = 3 if len(active) >= NILM_MIN_ACTIVE else 2 if len(active) >= 6 else 1 if active else 0
    k = min(k, distinct)
    sil, sil_n = None, 0
    if k:
        raw = [(b['p'], b['q'], b['s']) for b in active]
        means = [sum(c) / len(raw) for c in zip(*raw)]
        sds = [math.sqrt(sum((v - m) ** 2 for v in c) / len(raw)) or 1.0 for c, m in zip(zip(*raw), means)]
        z = [[(v - m) / sd for v, m, sd in zip(r, means, sds)] for r in raw]
        stride = max(1, math.ceil(len(z) / KMEANS_SAMPLE))
        sample = z[::stride]
        best = None
        for restart in range(KMEANS_RESTARTS):
            centroids, _, inertia = kmeans(sample, k, KMEANS_SEED + restart)
            if best is None or inertia < best[1] - 1e-12:
                best = (centroids, inertia)
            pause()
        centroids = best[0]
        labels = [min(range(len(centroids)), key=lambda j: sum((a - b) ** 2 for a, b in zip(p, centroids[j]))) for p in z]
        # Order clusters by mean active power (original units) for stable, meaningful ids 1..k.
        used = sorted(set(labels), key=lambda j: sum(b['p'] for b, l in zip(active, labels) if l == j)
                      / sum(1 for l in labels if l == j))
        rank = {j: i + 1 for i, j in enumerate(used)}
        for b, label in zip(active, labels):
            b['regime'] = rank[label]
        k = len(used)
        s_stride = max(1, math.ceil(len(z) / SILHOUETTE_SAMPLE))
        s_points, s_labels = z[::s_stride], [rank[l] for l in labels[::s_stride]]
        sil, sil_n = silhouette(s_points, s_labels), len(s_points)
    for b in idle:
        b['regime'] = 0
    names = ['Veille atelier'] + [DEFAULT_LABELS[key] for key in ACTIVE_LABELS.get(k, [])]
    groups = {}
    for b in blocks:
        groups.setdefault(b['regime'], []).append(b)
    total_hours = len(blocks) / 6
    total_kwh = sum(b['p'] / 6 for b in blocks)
    out, costs = [], {}
    for regime in sorted(groups):
        members = groups[regime]
        lines = {}
        for b in members:
            add_line(lines, tou.lookup(b['start'] + timedelta(minutes=5)), max(0.0, b['p']) / 6)
        costs[regime] = cost_total(tou, lines)
        p = sum(b['p'] for b in members) / len(members)
        q = sum(b['q'] for b in members) / len(members)
        s = sum(b['s'] for b in members) / len(members)
        out.append({'id': regime, 'default_label': names[regime] if regime < len(names) else f'Régime {regime}',
                    'blocks': len(members), 'hours': r3(len(members) / 6, 2),
                    'time_pct': r3(len(members) / len(blocks) * 100, 2),
                    'energy_kwh': r3(sum(b['p'] / 6 for b in members), 3),
                    'centroid': {'p_kw': r3(p), 'q_kvar': r3(q), 's_kva': r3(s),
                                 'cos_phi': r3(p / math.hypot(p, q), 3) if math.hypot(p, q) > 0 else None}})
    total_cost = sum(costs.values(), Decimal(0))
    for entry in out:
        entry['energy_pct'] = r3(entry['energy_kwh'] / total_kwh * 100, 2) if total_kwh > 0 else None
        entry['cost_mad'] = money(costs[entry['id']])
        entry['cost_pct'] = r3(float(costs[entry['id']] / total_cost * 100), 2) if total_cost > 0 else None
    return {**base, 'available': True, 'n_blocks': len(blocks), 'n_idle': len(idle), 'n_active': len(active),
            'k_active': k, 'n_clusters': len(out), 'silhouette': r3(sil, 3), 'silhouette_sample': sil_n,
            'silhouette_note': 'Silhouette (−1 à 1) sur les blocs actifs standardisés ; la veille est attribuée par règle.'
                               if sil is not None else 'Silhouette non définie : moins de deux régimes actifs.',
            'merged_note': None if k == 3 else (f'{_cap(_pl(len(active), "bloc actif", "blocs actifs", zero="aucun bloc actif"))} : '
                                                f'{_pl(k, "régime actif", "régimes actifs", zero="aucun régime actif")} au lieu de 3.'),
            'regimes': out, 'totals': {'hours': r3(total_hours, 2), 'energy_kwh': r3(total_kwh, 3), 'cost_mad': money(total_cost)},
            'conservation': {'hours_error': r3(sum(e['blocks'] for e in out) / 6 - total_hours, 9),
                             'energy_error_kwh': r3(sum(sum(b['p'] / 6 for b in groups[e['id']]) for e in out) - total_kwh, 9)},
            'synthetic_tariff': tou.synthetic()}


# ======================================================== 5. audit brief ===

def consumption_30d(con, now, tou):
    end = floor_hour(now)
    start = end - timedelta(days=30)
    hours = reading_hours(con, start, end)
    lines, energy_p = {}, 0.0
    for h in hours:
        kwh = max(0.0, h['p']) * h['n'] / 60
        energy_p += kwh
        add_line(lines, tou.lookup(h['start'] + timedelta(minutes=30)), kwh)
    first = con.execute('SELECT imported FROM readings WHERE mode=? AND timestamp>=? AND timestamp<? AND imported IS NOT NULL '
                        'ORDER BY timestamp LIMIT 1', (MODE, iso(start), iso(end))).fetchone()
    last = con.execute('SELECT imported FROM readings WHERE mode=? AND timestamp>=? AND timestamp<? AND imported IS NOT NULL '
                       'ORDER BY timestamp DESC LIMIT 1', (MODE, iso(start), iso(end))).fetchone()
    counter = last[0] - first[0] if first and last and last[0] >= first[0] else None
    energy = counter if counter is not None else energy_p
    scale = energy / energy_p if energy_p > 0 and counter is not None else 1.0
    cost = cost_total(tou, {key: kwh * scale for key, kwh in lines.items()})
    return {'energy_kwh': r3(energy, 1), 'energy_basis': 'différence d’index importés' if counter is not None else
            'intégrale des puissances minute', 'energy_cost_mad': money(cost), 'covered_hours': len(hours),
            'start_utc': start.isoformat(), 'end_utc': end.isoformat()}


def pv_30d(con, now, tou):
    if not table_exists(con, 'pv_readings'):
        return {'pv_measured_kwh': None, 'pv_co2_avoided_kg': None}
    start = now - timedelta(days=30)
    kwh = con.execute("SELECT TOTAL(energy_kwh) FROM pv_readings WHERE source IN ('mqtt_live','imported_real') "
                      'AND timestamp>=? AND timestamp<?', (iso(start), iso(now))).fetchone()[0]
    override = read_app_settings(con, 'pv_co2_factor_kg_kwh').get('pv_co2_factor_kg_kwh')
    factor = tou.context.current_co2_factor(override, now)
    return {'pv_measured_kwh': r3(kwh, 1), 'pv_co2_avoided_kg': r3(kwh * factor, 1) if factor is not None else None,
            'co2_factor_kg_kwh': factor}


def wave1_numbers(now):
    from . import engineering
    end = floor_hour(now)
    start = end - timedelta(days=30)
    out = {}
    try:
        quality = engineering.power_quality(MODE, start, end)
        if quality.get('available'):
            weighted, bank = quality['energy_weighted'], quality['capacitor_bank']
            out.update(cos_phi_onee=weighted.get('cos_phi_onee'), dominant_reactive=weighted.get('dominant_reactive'),
                       qc_kvar=bank.get('qc_kvar'), pf_threshold=quality['settings']['pf_threshold'],
                       pf_annual_exposure_mad=quality['surcharge'].get('annualized_mad'))
    except Exception as error:
        LOGGER.warning('Synthèse IA : qualité réseau indisponible : %s', error)
    pause()
    try:
        demand = engineering.demand_contract(MODE, start, end)
        sp = demand.get('subscribed_power') if demand.get('available') else None
        if sp:
            current = sp.get('current') or {}
            out.update(optimal_kva=sp['optimal_kva'], current_kva=current.get('subscribed_kva'),
                       ps_savings_mad=current.get('savings_vs_optimal_mad'),
                       ps_assumptions=bool(sp.get('assumptions')))
    except Exception as error:
        LOGGER.warning('Synthèse IA : puissance souscrite indisponible : %s', error)
    return out


def number(value, digits=0):
    return '—' if value is None else fr(float(value), digits)


def grouped(value, digits=0):
    """French figure with thousands grouped by a narrow no-break space (16492.4 -> '16 492')."""
    if value is None:
        return '—'
    return f'{float(value):,.{digits}f}'.replace(',', ' ').replace('.', ',')


def _pl(n, singular, plural, zero=None):
    """Natural French count: 0 -> `zero` when given ('aucune anomalie'), 0 and 1 -> singular, 2+ -> plural."""
    n = int(n or 0)
    if n == 0 and zero is not None:
        return zero
    return f'{grouped(n)} {singular if abs(n) < 2 else plural}'


def _cap(text):
    return text[:1].upper() + text[1:]


def pv_health_short(health):
    """Compact PV-health fragment for a highlight tile ('santé PV 97 %', 'PV 7/14 j')."""
    status = (health or {}).get('status')
    if status == 'insufficient_history':
        return f'PV {health.get("measured_days") or 0}/{SOILING_MIN_DAYS} j'
    if status == 'inverter_fault':
        return 'défaut onduleur'
    if status == 'soiling_probable':
        return 'encrassement PV probable'
    if status == 'normal':
        ratio = (health.get('trend') or {}).get('current_ratio_pct')
        return f'santé PV {grouped(ratio)} %' if ratio is not None else 'santé PV normale'
    return 'PV non mesuré'


def pv_health_sentence(health):
    status = (health or {}).get('status')
    if status == 'insufficient_history':
        days = _pl(health.get('measured_days'), 'jour mesuré', 'jours mesurés', zero='aucun jour mesuré')
        return f'historique PV en cours de constitution ({days} sur {SOILING_MIN_DAYS})'
    if status in ('inverter_fault', 'soiling_probable'):
        return f'santé PV : {health.get("label", "").lower()}'
    if status == 'normal':
        ratio = (health.get('trend') or {}).get('current_ratio_pct')
        return f'santé PV normale ({grouped(ratio)} % de la moyenne campus)' if ratio is not None else 'santé PV normale'
    return 'flux PV non mesuré'


def brief_highlights(consumption, pv_numbers, wave1, anomaly_summary, health, synthetic):
    """Four compact tiles for the 30-day window; every figure is one already present in `kpis`."""
    energy, cost = consumption.get('energy_kwh'), consumption.get('energy_cost_mad')
    use = {'key': 'consumption', 'label': 'Consommation (30 j)', 'tone': 'neutral',
           'value': f'{grouped(energy)} kWh' if energy is not None else '—',
           'detail': (f'≈ {grouped(cost)} MAD TTC' if cost is not None else 'Coût indisponible')
                     + (' · tarif fictif' if synthetic else '')}
    pv_kwh, co2 = pv_numbers.get('pv_measured_kwh'), pv_numbers.get('pv_co2_avoided_kg')
    if pv_kwh is None:
        pv = {'value': '—', 'detail': 'Flux PV non mesuré', 'tone': 'neutral'}
    elif pv_kwh <= 0:
        pv = {'value': '0 kWh', 'detail': 'Aucune production mesurée', 'tone': 'neutral'}
    else:
        pv = {'value': f'{grouped(pv_kwh, 1)} kWh', 'tone': 'ok',
              'detail': f'{grouped(co2)} kg CO₂ évités' if co2 is not None else 'Production mesurée (MQTT)'}
    cos, threshold, optimal = wave1.get('cos_phi_onee'), wave1.get('pf_threshold'), wave1.get('optimal_kva')
    capacitive = wave1.get('dominant_reactive') == 'capacitive'
    if cos is None:
        quality = {'value': '—', 'tone': 'neutral',
                   'detail': f'Puissance optimale {grouped(optimal)} kVA' if optimal else 'Qualité réseau indisponible'}
    else:
        below = threshold is not None and float(cos) < float(threshold)
        bits = ['capacitif' if capacitive else 'inductif'] + ([f'opt. {grouped(optimal)} kVA'] if optimal else [])
        quality = {'value': f'cos φ {number(cos, 3)}', 'detail': ' · '.join(bits),
                   'tone': 'warn' if capacitive or below else 'ok'}
    status = (health or {}).get('status')
    pv_alert = status in ('inverter_fault', 'soiling_probable')
    if not (anomaly_summary and anomaly_summary.get('available')):
        watch = {'value': 'Non évaluée', 'detail': _cap(pv_health_short(health)), 'tone': 'warn' if pv_alert else 'neutral'}
    elif anomaly_summary.get('events'):
        phantom = _pl(anomaly_summary.get('phantom_events'), 'charge fantôme', 'charges fantômes', zero='aucune charge fantôme')
        watch = {'value': _pl(anomaly_summary['events'], 'anomalie', 'anomalies'), 'tone': 'warn',
                 'detail': f'{_cap(phantom)} · {pv_health_short(health)}'}
    else:
        watch = {'value': 'Aucune anomalie', 'detail': _cap(pv_health_short(health)), 'tone': 'warn' if pv_alert else 'ok'}
    return [use, {'key': 'pv', 'label': 'Production PV', **pv}, {'key': 'quality', 'label': 'Qualité & contrat', **quality},
            {'key': 'watch', 'label': 'Veille & santé PV', **watch}]


def brief_points(consumption, synthetic, actions, wave1, anomaly_summary, health):
    """Two or three short takeaways (label + sentence) so the UI never renders a wall of text."""
    points = []
    energy, cost = consumption.get('energy_kwh'), consumption.get('energy_cost_mad')
    if energy is not None:
        points.append({'label': 'Bilan', 'tone': 'neutral',
                       'text': f'{grouped(energy)} kWh consommés sur 30 jours'
                               + (f', soit ≈ {grouped(cost)} MAD TTC hors prime fixe' if cost is not None else '')
                               + (' (tarif fictif).' if synthetic else '.')})
    if actions:
        top = actions[0]
        impact = f' : ≈ {grouped(top["impact_mad_year"])} MAD/an.' if top.get('impact_mad_year') else '.'
        points.append({'label': 'Priorité', 'tone': 'ok', 'text': top['title'] + impact})
    else:
        points.append({'label': 'Priorité', 'tone': 'ok', 'text': 'Aucune action chiffrable sur 30 jours.'})
    cos, threshold = wave1.get('cos_phi_onee'), wave1.get('pf_threshold')
    events = (anomaly_summary or {}).get('events') if (anomaly_summary or {}).get('available') else None
    status = (health or {}).get('status')
    if wave1.get('dominant_reactive') == 'capacitive':
        warning = ('Réactif à dominante capacitive (Q < 0) : ne pas installer de condensateurs avant d’avoir vérifié '
                   'le câblage TC/TP.')
    elif cos is not None and threshold is not None and float(cos) < float(threshold):
        warning = f'cos φ ONEE {number(cos, 3)} sous le seuil de {number(threshold, 2)} : compensation à étudier.'
    elif events:
        warning = f'{_pl(events, "anomalie détectée", "anomalies détectées")} sur 30 jours : voir l’onglet Anomalies.'
    elif status in ('inverter_fault', 'soiling_probable'):
        warning = f'{_cap(pv_health_sentence(health))} : voir l’onglet Santé PV.'
    else:
        warning = None
    if warning:
        points.append({'label': 'Vigilance', 'tone': 'warn', 'text': warning})
    else:
        watched = 'Aucune anomalie détectée sur 30 jours' if events == 0 else 'Détection d’anomalies en attente d’historique'
        points.append({'label': 'Veille', 'tone': 'ok', 'text': f'{watched} ; {pv_health_sentence(health)}.'})
    return points


def brief(con, now, tou, forecast_payload, anomaly_summary, health, settings):
    consumption = consumption_30d(con, now, tou)
    pv_numbers = pv_30d(con, now, tou)
    wave1 = wave1_numbers(now)
    active = con.execute('SELECT COUNT(*) FROM ai_anomalies WHERE acknowledged=0 AND start_utc>=?',
                         (iso(now - timedelta(days=30)),)).fetchone()[0] if table_exists(con, 'ai_anomalies') else 0
    slot = (forecast_payload or {}).get('slots', [None])[0] if (forecast_payload or {}).get('slots') else None
    kpis = {**consumption, **pv_numbers, **wave1, 'anomalies_active_before_scan': active,
            'anomalies_scan': (anomaly_summary or {}).get('events'),
            'phantom_events': (anomaly_summary or {}).get('phantom_events'),
            'phantom_annual_mad': (anomaly_summary or {}).get('estimated_annual_waste_mad'),
            'top_slot': slot, 'pv_status': (health or {}).get('status'), 'pv_status_label': (health or {}).get('label'),
            'pv_measured_days': (health or {}).get('measured_days'), 'synthetic_tariff': tou.synthetic()}
    actions = []
    if kpis['phantom_annual_mad']:
        actions.append({'title': 'Couper les veilles anormales (nuit / repos)', 'impact_mad_year': kpis['phantom_annual_mad'],
                        'detail': f'{_pl(kpis["phantom_events"], "épisode", "épisodes")} de charge fantôme sur 30 jours : ≈ '
                                  f'{number(kpis["phantom_annual_mad"])} MAD/an au rythme observé. Vérifier compresseur, '
                                  'éclairage et équipements laissés sous tension.', 'source': 'Détection d’anomalies (Wave 2)'})
    if wave1.get('ps_savings_mad') and float(wave1['ps_savings_mad']) > 0.5:
        actions.append({'title': f'Ajuster la puissance souscrite à {number(wave1["optimal_kva"])} kVA',
                        'impact_mad_year': money(float(wave1['ps_savings_mad'])),
                        'detail': f'Contrat actuel {number(wave1.get("current_kva"))} kVA : ≈ {number(wave1["ps_savings_mad"])} '
                                  'MAD/an' + (' (prime de démonstration : à confirmer avec le contrat).' if wave1.get('ps_assumptions') else '.'),
                        'source': 'Monotone & puissance souscrite (Wave 1)'})
    if slot and slot.get('mad_saved_per_5kwh') is not None:
        actions.append({'title': 'Programmer les charges décalables sur le créneau solaire recommandé',
                        'impact_mad_year': None, 'impact_mad_batch': slot['mad_saved_per_5kwh'],
                        'detail': f'{datetime.fromisoformat(slot["start_local"]):%d/%m %H:%M}–'
                                  f'{datetime.fromisoformat(slot["end_local"]):%H:%M} : ≈ {number(slot["mad_saved_per_5kwh"], 2)} '
                                  f'MAD économisés par lot de 5 kWh sorti des heures de pointe ; PV prévu {number(slot["pv_kw"], 2)} kW.',
                        'source': 'Prévision 48 h (Wave 2)'})
    if wave1.get('dominant_reactive') == 'capacitive':
        actions.append({'title': 'Ne pas installer de condensateurs : vérifier le câblage TC/TP', 'impact_mad_year': None, 'tone': 'caution',
                        'detail': f'Réactif à dominante capacitive (Q < 0) ; cos φ ONEE {number(wave1.get("cos_phi_onee"), 3)}. '
                                  'Une batterie de condensateurs aggraverait le déphasage.', 'source': 'Qualité réseau (Wave 1)'})
    elif wave1.get('qc_kvar') and float(wave1.get('pf_annual_exposure_mad') or 0) > 0:
        actions.append({'title': f'Compenser {number(wave1["qc_kvar"], 1)} kvar', 'impact_mad_year': wave1.get('pf_annual_exposure_mad'),
                        'detail': f'cos φ ONEE {number(wave1.get("cos_phi_onee"), 3)} sous la cible.', 'source': 'Qualité réseau (Wave 1)'})
    status = (health or {}).get('status')
    if status == 'soiling_probable' and health.get('soiling'):
        s = health['soiling']
        actions.append({'title': 'Nettoyer les panneaux PV Forge', 'impact_mad_year': money((s['lost_mad_month'] or 0) * 12) or None,
                        'detail': f'Perte ≈ {number(s["lost_kwh_month"], 1)} kWh/mois ; retour du nettoyage '
                                  f'{number(s["payback_months"], 1)} mois.', 'source': 'Santé PV (Wave 2)'})
    elif status == 'inverter_fault':
        actions.append({'title': 'Inspecter l’onduleur Forge et ses strings', 'impact_mad_year': None, 'tone': 'caution',
                        'detail': health['message'], 'source': 'Santé PV (Wave 2)'})
    elif status == 'insufficient_history':
        actions.append({'title': 'Poursuivre la collecte MQTT PV', 'impact_mad_year': None,
                        'detail': f'{health.get("measured_days")}/{SOILING_MIN_DAYS} jours mesurés avant un diagnostic '
                                  'd’encrassement fiable.', 'source': 'Santé PV (Wave 2)'})
    actions.sort(key=lambda a: -(a['impact_mad_year'] or 0))
    actions = actions[:4]
    for priority, action in enumerate(actions, 1):
        action['priority'] = priority
        action.setdefault('tone', 'routine')      # 'caution' = verify before acting (e.g. capacitive Q < 0).
    parts = [f'Sur 30 jours, l’atelier a consommé {number(consumption["energy_kwh"])} kWh '
             f'(≈ {number(consumption["energy_cost_mad"])} MAD d’énergie TTC hors prime fixe'
             + (', tarif fictif' if tou.synthetic() else '') + ').']
    if pv_numbers.get('pv_measured_kwh'):
        parts.append(f'Le PV Forge a produit {number(pv_numbers["pv_measured_kwh"], 1)} kWh mesurés'
                     + (f', soit {number(pv_numbers["pv_co2_avoided_kg"])} kg de CO₂ évités.' if pv_numbers.get('pv_co2_avoided_kg') is not None else '.'))
    if wave1.get('cos_phi_onee') is not None:
        parts.append(f'Le cos φ ONEE est de {number(wave1["cos_phi_onee"], 3)} (réactif '
                     f'{"capacitif" if wave1.get("dominant_reactive") == "capacitive" else "inductif"})'
                     + (f', pour une puissance souscrite optimale de {number(wave1.get("optimal_kva"))} kVA.'
                        if wave1.get('optimal_kva') else '.'))
    if anomaly_summary and anomaly_summary.get('available'):
        events, phantom = anomaly_summary.get('events') or 0, anomaly_summary.get('phantom_events') or 0
        if events:
            found = _cap(_pl(events, 'anomalie détectée', 'anomalies détectées'))
            parts.append(f'{found}, dont {_pl(phantom, "charge fantôme", "charges fantômes")}.' if phantom
                         else f'{found} (aucune charge fantôme).')
        else:
            parts.append('Aucune anomalie détectée sur la période (charges fantômes, pointes, dérives réactives).')
    if health:
        days = _pl(health.get('measured_days'), 'jour mesuré', 'jours mesurés', zero='aucun jour mesuré')
        parts.append(f'Santé PV normale ({days}).' if health.get('status') == 'normal'
                     else f'Santé PV : {health.get("label", "—").lower()} ({days}).')
    summary = ' '.join(parts)
    synthetic = tou.synthetic()
    result = {'available': True, 'generated_at': now.isoformat(), 'engine': 'Gabarit déterministe hors ligne',
              'summary': summary, 'actions': actions, 'kpis': kpis,
              'highlights': brief_highlights(consumption, pv_numbers, wave1, anomaly_summary, health, synthetic),
              'summary_points': brief_points(consumption, synthetic, actions, wave1, anomaly_summary, health),
              'sources': ['PM5110 (index et puissances minute)', 'PV mqtt_live', 'Tarifs ONEE versionnés',
                          'Analyses Wave 1 (cos φ, puissance souscrite)', 'Modèles Wave 2'],
              'llm': {'enabled': bool(settings['ai_llm_enabled'] and settings['ai_llm_url']), 'used': False}}
    if result['llm']['enabled']:
        result['llm'].update(llm_rephrase(summary, actions, settings))
    return result


def llm_rephrase(summary, actions, settings):
    """Optional rephrasing by an admin-configured endpoint (OpenAI-compatible chat API).

    Only a separate `narrative` text may come from it; KPIs and actions stay deterministic, and any
    number in the reply that is absent from the deterministic text rejects the reply.
    """
    source = summary + '\n' + '\n'.join(f'- {a["title"]} : {a["detail"]}' for a in actions)
    body = {'model': settings['ai_llm_model'] or 'default', 'temperature': 0, 'messages': [
        {'role': 'system', 'content': 'Reformule en français professionnel, 4 phrases au plus, sans ajouter ni modifier '
                                      'aucun chiffre ni aucune recommandation.'},
        {'role': 'user', 'content': source}]}
    try:
        request = Request(settings['ai_llm_url'], data=json.dumps(body).encode(), method='POST',
                          headers={'Content-Type': 'application/json', 'User-Agent': 'forge-energie-ai/1.0'})
        with urlopen(request, timeout=min(float(settings['ai_llm_timeout_s']), WEATHER_TIMEOUT_S)) as response:
            text = json.load(response)['choices'][0]['message']['content'].strip()
        allowed = set(re.findall(r'\d+(?:[.,]\d+)?', source))
        if not text or any(n not in allowed for n in re.findall(r'\d+(?:[.,]\d+)?', text)):
            return {'used': False, 'error': 'Réponse LLM écartée : chiffres absents de la synthèse vérifiée.'}
        return {'used': True, 'narrative': text[:2000]}
    except Exception as error:
        return {'used': False, 'error': f'LLM indisponible ({type(error).__name__}) : synthèse déterministe affichée.'}


# ============================================================== worker ====

RUN_LOCK = threading.Lock()


def read_cache(con, key):
    row = con.execute('SELECT computed_at, payload_json FROM ai_cache WHERE key=?', (key,)).fetchone()
    return (row[0], row[1]) if row else None


def recompute(*, now=None, fetch=fetch_json, trigger='manual'):
    """One full run: read-only compute in memory, then one short write transaction."""
    if not RUN_LOCK.acquire(blocking=False):
        raise Busy('Un recalcul des modèles est déjà en cours.')
    try:
        return _recompute(now or datetime.now(UTC), fetch, trigger)
    finally:
        RUN_LOCK.release()


def _recompute(now, fetch, trigger):
    began = time.perf_counter()
    if not store.DB.exists():
        return {'status': 'no_data', 'last_error': 'Base de données absente.'}
    init_db()
    components = {}
    results = {}
    with ro_connect() as con:
        previous = read_cache(con, 'weather')
        weather_state, weather_info = refresh_weather(json.loads(previous[1]) if previous else None, now, fetch)
        weather = weather_state['hours']
        settings = settings_from(con)
        tou = Tou(tariff_versions(con))
        k_eff, k_mode = calibration(con)
        steps = (('forecast', lambda: forecast(con, now, weather, tou, k_eff, k_mode)),
                 ('anomalies', lambda: anomalies(con, now, tou)),
                 ('pv_health', lambda: pv_health(con, now, weather, k_eff, settings)),
                 ('regimes', lambda: regimes(con, now, tou)),
                 ('brief', lambda: brief(con, now, tou, results.get('forecast'), (results.get('anomalies') or (None,))[0],
                                         results.get('pv_health'), settings)))
        for name, step in steps:
            started = time.perf_counter()
            try:
                results[name] = step()
                components[name] = {'ok': True, 'ms': round((time.perf_counter() - started) * 1000)}
            except Exception as error:
                LOGGER.exception('Composant IA %s en échec', name)
                components[name] = {'ok': False, 'ms': round((time.perf_counter() - started) * 1000),
                                    'error': f'{type(error).__name__}: {str(error)[:200]}'}
            pause()
    if 'forecast' in results:
        results['forecast']['weather'] = weather_info
    status = {'last_run_utc': now.isoformat(), 'trigger': trigger, 'components': components,
              'weather': weather_info, 'compute_ms': round((time.perf_counter() - began) * 1000),
              'last_error': next((f'{name} : {c["error"]}' for name, c in components.items() if not c['ok']), None)}
    stamp = now.isoformat()
    cache_rows = [('weather', stamp, to_json(weather_state))]
    for name, key in (('forecast', 'forecast_48h'), ('pv_health', 'pv_soiling'), ('regimes', 'nilm_regimes'),
                      ('brief', 'audit_brief')):
        if name in results:
            cache_rows.append((key, stamp, to_json(results[name])))
    events, scanned = [], False
    if 'anomalies' in results:
        summary, events = results['anomalies']
        cache_rows.append(('anomaly_summary', stamp, to_json(summary)))
        scanned = bool(summary.get('available'))
    written = time.perf_counter()
    with store.LOCK, write_connect() as con:
        con.executemany('INSERT INTO ai_cache(key, computed_at, payload_json) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE '
                        'SET computed_at=excluded.computed_at, payload_json=excluded.payload_json', cache_rows)
        con.executemany(
            'INSERT INTO ai_anomalies(fingerprint, detected_at, start_utc, end_utc, category, severity, title, detail, '
            'metric_value, baseline_value, wasted_kwh, annualized_mad) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) '
            'ON CONFLICT(fingerprint) DO UPDATE SET end_utc=excluded.end_utc, severity=excluded.severity, '
            'title=excluded.title, detail=excluded.detail, metric_value=excluded.metric_value, '
            'baseline_value=excluded.baseline_value, wasted_kwh=excluded.wasted_kwh, annualized_mad=excluded.annualized_mad',
            [(e['fingerprint'], stamp, e['start_utc'], e['end_utc'], e['category'], e['severity'], e['title'], e['detail'],
              e['metric_value'], e['baseline_value'], e['wasted_kwh'], e['annualized_mad']) for e in events])
        if scanned:
            # Unacknowledged rows absent from a successful 30-day scan are stale (outside the window, or produced
            # by an older detector): they go. Acknowledged rows stay as audit history.
            current = {e['fingerprint'] for e in events}
            stale = [(f,) for (f,) in con.execute('SELECT fingerprint FROM ai_anomalies WHERE acknowledged=0')
                     if f not in current]
            con.executemany('DELETE FROM ai_anomalies WHERE fingerprint=? AND acknowledged=0', stale)
            status['anomalies_pruned'] = len(stale)
        status['write_ms'] = round((time.perf_counter() - written) * 1000, 1)
        status['duration_ms'] = round((time.perf_counter() - began) * 1000)
        if previous_status := con.execute("SELECT payload_json FROM ai_cache WHERE key='worker_status'").fetchone():
            old = json.loads(previous_status[0])
            status['runs'] = old.get('runs', 0) + 1
            status['last_success_utc'] = stamp if not status['last_error'] else old.get('last_success_utc')
        else:
            status['runs'] = 1
            status['last_success_utc'] = None if status['last_error'] else stamp
        con.execute('INSERT INTO ai_cache(key, computed_at, payload_json) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE '
                    'SET computed_at=excluded.computed_at, payload_json=excluded.payload_json',
                    ('worker_status', stamp, to_json(status)))
    return status


def worker_enabled():
    return os.environ.get('ENERGY_AI_WORKER', '1').strip().lower() not in ('0', 'false', 'no', 'off')


class Worker:
    def __init__(self):
        self.thread = None
        self.stopping = threading.Event()
        self.next_run = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stopping.clear()
        self.next_run = time.time() + STARTUP_DELAY_S
        self.thread = threading.Thread(target=self.run, name='forge-ai-worker', daemon=True)
        self.thread.start()

    def run(self):
        try:   # Lower OS priority of this thread only (Linux): PM5110 ingestion and the API come first.
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        delay = STARTUP_DELAY_S
        while not self.stopping.wait(delay):
            try:
                recompute(trigger='schedule')
            except Busy:
                pass
            except Exception:
                LOGGER.exception('Recalcul IA en échec ; nouvel essai dans 30 min.')
            delay = INTERVAL_S
            self.next_run = time.time() + delay

    def stop(self):
        self.stopping.set()
        if self.thread:
            self.thread.join(timeout=5)

    def state(self):
        return {'enabled': worker_enabled(), 'running': bool(self.thread and self.thread.is_alive()),
                'busy': RUN_LOCK.locked(), 'interval_s': INTERVAL_S, 'startup_delay_s': STARTUP_DELAY_S,
                'next_run_utc': datetime.fromtimestamp(self.next_run, UTC).isoformat() if self.next_run else None}


WORKER = Worker()


def start():
    """Startup hook: migration + worker. Any failure leaves the rest of Forge Énergie untouched."""
    try:
        init_db()
        if worker_enabled():
            WORKER.start()
            return True
    except Exception:
        LOGGER.exception('Moteur IA non démarré ; le reste de Forge Énergie fonctionne normalement.')
    return False


# ========================================================== read API ======

PENDING = {'available': False, 'status': 'pending',
           'reason': 'Premier calcul des modèles en attente (20 s après le démarrage, puis toutes les 30 min).'}


def cached_json(key):
    """Raw JSON text of a precomputed result, or None (served as is: no re-serialization)."""
    try:
        with ro_connect() as con:
            if not ai_ready(con):
                return None
            row = read_cache(con, key)
    except NoData:
        return None
    return row[1] if row else None


def status():
    raw = cached_json('worker_status')
    return {**(json.loads(raw) if raw else {'last_run_utc': None}), 'worker': WORKER.state(),
            'settings': {k: v for k, v in get_settings().items() if k != 'ai_llm_url'}}


def regimes_payload():
    raw = cached_json('nilm_regimes')
    if raw is None:
        return dict(PENDING)
    payload = json.loads(raw)
    try:
        with ro_connect() as con:
            labels = regime_labels(con)
    except NoData:
        labels = {}
    for regime in payload.get('regimes', []):
        custom = labels.get(str(regime['id']))
        regime['label'] = custom or regime['default_label']
        regime['custom_label'] = bool(custom)
    return payload


def anomalies_payload(days=90, limit=200):
    raw = cached_json('anomaly_summary')
    summary = json.loads(raw) if raw else dict(PENDING)
    try:
        with ro_connect() as con:
            if not ai_ready(con):
                return {'summary': summary, 'events': []}
            columns = ('id', 'fingerprint', 'detected_at', 'start_utc', 'end_utc', 'category', 'severity', 'title', 'detail',
                       'metric_value', 'baseline_value', 'wasted_kwh', 'annualized_mad', 'acknowledged')
            since = iso(datetime.now(UTC) - timedelta(days=days))
            events = [dict(zip(columns, row)) for row in con.execute(
                f'SELECT {",".join(columns)} FROM ai_anomalies WHERE start_utc>=? ORDER BY start_utc DESC LIMIT ?',
                (since, limit))]
            active_since = iso(datetime.now(UTC) - timedelta(days=ANOMALY_DAYS))
            total_active = con.execute('SELECT COUNT(*) FROM ai_anomalies WHERE acknowledged=0 AND start_utc>=?',
                                       (active_since,)).fetchone()[0]
    except NoData:
        return {'summary': summary, 'events': []}
    for event in events:
        event['acknowledged'] = bool(event['acknowledged'])
    return {'summary': {**summary, 'total_active': total_active}, 'events': events}


def acknowledge(anomaly_id):
    init_db()
    with store.LOCK, write_connect() as con:
        changed = con.execute('UPDATE ai_anomalies SET acknowledged=1 WHERE id=?', (anomaly_id,)).rowcount
    return changed > 0
