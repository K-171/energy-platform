"""Wave 2 AI/ML engine: honest validation, anomaly detection with deduplication, fleet-normalized
PV health, deterministic NILM-lite, grounded brief, read-only guarantees and offline safety."""
import hashlib
import json
import math
import re
import threading
import time
from datetime import datetime, timedelta
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from app import engineering, ml_engine, pv, pv_backfill, store
from app.engine import CASA, UTC

MINUTE = timedelta(minutes=1)


@pytest.fixture
def adb(db):
    pv.init_db()
    ml_engine.init_db()
    engineering.clear_cache()
    yield db
    engineering.clear_cache()


def offline(*_args, **_kwargs):
    raise URLError('hors ligne (test)')


def now_aligned(days_ahead=0):
    today = datetime.now(CASA).date() + timedelta(days=days_ahead)
    return datetime(today.year, today.month, today.day, tzinfo=CASA).astimezone(UTC)


def put_minutes(db, rows, mode='live'):
    """rows: (instant, p, q). s = |P + jQ|, pf = P/S, an imported counter integrating P."""
    index = 1000.0
    out = []
    for t, p, q in rows:
        index += max(p, 0) / 60
        s = math.hypot(p, q)
        out.append((mode, t.isoformat(), t.isoformat(), index, 0.0, p, q, s, p / s if s else None, 'ok', None, None))
    with db.connect() as con:
        con.executemany('INSERT INTO readings (mode,timestamp,energy_at,imported,exported,p,q,s,pf,quality,raw,'
                        'reactive_imported) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', out)


def put_pv(db, rows):
    """rows: (instant, forge_kw, campus_avg_kw), mqtt_live minutes."""
    with db.connect() as con:
        con.executemany('INSERT INTO pv_readings (timestamp, forge_pv_kw, campus_avg_pv_kw, campus_total_pv_kw, '
                        "active_inverters, energy_kwh, source, quality, interval_s) VALUES (?,?,?,?,?,?,'mqtt_live','ok',60)",
                        [(t.isoformat(), f, c, None if c is None else c * 10, 10, f / 60) for t, f, c in rows])


def snapshot(db):
    with db.connect() as con:
        digest = hashlib.sha256()
        for table in ('readings', 'pv_readings', 'pv_daily_checkpoints'):
            for row in con.execute(f'SELECT * FROM {table} ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode())
        return digest.hexdigest()


def workshop(first, days, *, phantom_day=None, surge_day=None):
    """Weekday 08:00-18:00 at ~3 kW (capacitive Q), 0.2 kW otherwise; optional injected events."""
    rows = []
    for i in range(days * 1440):
        t = first + i * MINUTE
        local = t.astimezone(CASA)
        day = (t - first).days
        working = local.weekday() < 5 and 8 <= local.hour < 18
        p = 3.0 + 0.05 * (day % 5 - 2) if working else 0.20 + 0.005 * (day % 3)
        q = -0.4 if working else -0.1
        if phantom_day is not None and (
                (day == phantom_day and local.hour >= 22) or (day == phantom_day + 1 and local.hour < 2)):
            p = 1.0                                           # A machine left running at night.
        if surge_day is not None and day == surge_day and local.hour == 10:
            p = 9.0
        rows.append((t, p, q))
    return rows


def weekday_offset(first, offset, weekday=True):
    """First day index >= offset that is a weekday (or a weekend day) in Casablanca."""
    day = offset
    while ((first + timedelta(days=day)).astimezone(CASA).weekday() < 5) != weekday:
        day += 1
    return day


# ----------------------------------------------------------- ridge model ----

def test_ridge_recovers_exact_linear_coefficients():
    rows = [[1.0, x / 10, (x % 7) / 3] for x in range(40)]
    y = [2 + 3 * r[1] - r[2] for r in rows]
    model = ml_engine.ridge_fit(rows, y, 1e-9)
    assert all(ml_engine.ridge_predict(model, r) == pytest.approx(t, abs=1e-6) for r, t in zip(rows, y))


def solar_samples(n_days, k_eff=3.0):
    samples = []
    start = datetime(2026, 11, 1, tzinfo=UTC)
    for day in range(n_days):
        cloud = 0.55 + 0.45 * abs(math.sin(day * 1.7))
        for hour in range(8, 17):
            instant = start + timedelta(days=day, hours=hour)
            g = 950 * math.sin(math.pi * (hour + 0.5 - 7) / 10.5) * cloud
            t = 12 + 6 * math.sin(math.pi * (hour - 6) / 12)
            x, phys = ml_engine.pv_features(g, t, k_eff, instant)
            y = 0.72 * phys + 0.5 * (g / 1000) ** 2            # A real array that the physical model misfits.
            samples.append({'start': instant, 'x': x, 'phys': phys, 'y': y, 'g': g, 'k': k_eff})
    return samples


def test_ridge_beats_physical_model_on_chronological_holdout():
    samples = solar_samples(14)
    model, info = ml_engine.train_pv_model(samples, 3.0, 'calibrated')
    assert model is not None and info['mode'] == 'ridge' and info['status'] == 'calibrated'
    assert info['n_train'] + info['n_val'] == len(samples) and info['n_val'] == round(0.25 * len(samples))
    assert info['train_end_utc'] < info['val_start_utc']           # Strictly chronological split.
    assert info['validation']['model']['r2'] > 0.98
    assert info['validation']['model']['rmse_kw'] < info['validation']['physical']['rmse_kw']
    assert info['validation']['model']['n'] == info['n_val']


def test_validation_hours_never_reach_training(monkeypatch):
    samples = solar_samples(10)
    calls = []
    real = ml_engine.ridge_fit
    monkeypatch.setattr(ml_engine, 'ridge_fit', lambda rows, y, lam: calls.append({id(r) for r in rows}) or real(rows, y, lam))
    _, info = ml_engine.train_pv_model(samples, 3.0, 'calibrated')
    validation = {id(s['x']) for s in samples[-info['n_val']:]}
    *fits, final = calls
    assert fits and all(not (call & validation) for call in fits)      # Lambda selection and holdout fit.
    assert final == {id(s['x']) for s in samples}                       # Refit on all hours, after validation.


def test_physical_fallback_below_24_daylight_hours():
    samples = solar_samples(3)[:20]
    model, info = ml_engine.train_pv_model(samples, 3.0, 'provisional')
    assert model is None and info['mode'] == 'provisional_physical' and info['status'] == 'provisional'
    assert info['n_train'] == 0 and '20/24' in info['reason']
    assert ml_engine.clamp_pv(5.0, 3.0, 3.0) == 0.0 and ml_engine.clamp_pv(99.0, 800, 3.0) == pytest.approx(3.0 * 1.35)


# ------------------------------------------------------- load forecaster ----

def test_load_model_holds_out_the_last_seven_days(adb):
    first = now_aligned(-20)
    tou = engineering.Tou(store.versions())
    hours = [{'start': first + timedelta(hours=h), 'p': 3.0 if 8 <= (first + timedelta(hours=h)).astimezone(CASA).hour < 18 else 0.2}
             for h in range(20 * 24)]
    profile, info = ml_engine.train_load_model(hours, tou, first + timedelta(days=20))
    assert info['status'] == 'calibrated' and info['metrics']['n_hours'] == 7 * 24
    assert info['metrics']['mae_kw'] < 1.0 and profile is not None
    _, short = ml_engine.train_load_model(hours[:10 * 24], tou, first + timedelta(days=10))
    assert short['status'] == 'provisional' and short['metrics'] is None


# ------------------------------------------------- anomalies & dedupe ----

def test_phantom_and_surge_detection_with_deduplication(adb):
    now = now_aligned()
    first = now - timedelta(days=30)
    phantom = weekday_offset(first, 10)
    surge = weekday_offset(first, 18)
    put_minutes(adb, workshop(first, 30, phantom_day=phantom, surge_day=surge))
    before = snapshot(adb)
    ml_engine.recompute(now=now, fetch=offline)
    result = ml_engine.anomalies_payload(days=40)
    events = result['events']
    phantoms = [e for e in events if e['category'] == 'phantom_load']
    surges = [e for e in events if e['category'] == 'power_surge']
    assert len(phantoms) == 1 and len(surges) == 1, [e['detail'] for e in events]
    p = phantoms[0]
    assert p['wasted_kwh'] == pytest.approx(4 * (1.0 - result['summary']['phantom']['baseline_kw']), abs=0.05)
    assert p['annualized_mad'] > 0 and result['summary']['estimated_annual_waste_mad'] == pytest.approx(p['annualized_mad'])
    assert (datetime.fromisoformat(p['end_utc']) - datetime.fromisoformat(p['start_utc'])) == timedelta(hours=4)
    assert surges[0]['metric_value'] == pytest.approx(9.0) and not [e for e in events if e['category'] == 'power_quality_shift']
    # Re-runs never duplicate events, and acknowledgements survive them.
    assert ml_engine.acknowledge(p['id'])
    ml_engine.recompute(now=now + timedelta(minutes=30), fetch=offline)
    again = ml_engine.anomalies_payload(days=40)
    assert len(again['events']) == len(events)
    assert next(e for e in again['events'] if e['id'] == p['id'])['acknowledged'] is True
    assert again['summary']['total_active'] == len(events) - 1
    assert snapshot(adb) == before                                    # readings / pv_readings untouched.


def test_production_on_a_rest_day_is_not_a_phantom_load(adb):
    now = now_aligned()
    first = now - timedelta(days=30)
    saturday = weekday_offset(first, 8, weekday=False)
    rows = [(t, 3.0 if (t - first).days == saturday and 9 <= t.astimezone(CASA).hour < 15 else p, q)
            for t, p, q in workshop(first, 30)]
    put_minutes(adb, rows)
    ml_engine.recompute(now=now, fetch=offline)
    assert not [e for e in ml_engine.anomalies_payload(days=40)['events'] if e['category'] == 'phantom_load']


def test_reactive_shift_respects_signed_q(adb):
    now = now_aligned()
    first = now - timedelta(days=30)
    day = weekday_offset(first, 20)
    rows = [(t, p, -3.2 if (t - first).days == day and 9 <= t.astimezone(CASA).hour < 13 else q)
            for t, p, q in workshop(first, 30)]
    put_minutes(adb, rows)
    ml_engine.recompute(now=now, fetch=offline)
    shifts = [e for e in ml_engine.anomalies_payload(days=40)['events'] if e['category'] == 'power_quality_shift']
    assert len(shifts) == 1 and 'capacitif (Q < 0)' in shifts[0]['detail']
    assert shifts[0]['metric_value'] == pytest.approx(3.2) and shifts[0]['baseline_value'] == pytest.approx(0.4)


# ------------------------------------- Wave 2.1: zero-inflated workshop ----

def sparse_workshop(first, days, *, spike=None, inductive_fault=None):
    """The real Pi profile: ~90 % idle hours at 0,00 kW; weekday 3-hour TP sessions at 1,5-2,2 kW, either
    capacitive machining (Q ≈ -1,8 kvar, cos φ ≈ 0,65) or inductive heavy load (Q ≈ +1,17 kvar, cos φ ≈ 0,87).
    spike=(day, hour_offset): one hour at 5,65 kW inside that day's session.
    inductive_fault=day: that day's session runs inductive at Q = +2,0 kvar, P = 1,6 kW (cos φ ≈ 0,62)."""
    rows = []
    for i in range(days * 1440):
        t = first + i * MINUTE
        local = t.astimezone(CASA)
        day = (t - first).days
        start = 9 + 2 * (day % 3)
        p, q = 0.0, 0.0
        if local.weekday() < 5 and start <= local.hour < start + 3:
            p = 1.5 + 0.7 * ((day * 37) % 10) / 9
            q = 1.17 if day % 4 == 0 else -1.8
            if spike and day == spike[0] and local.hour == start + spike[1]:
                p = 5.65
            if inductive_fault is not None and day == inductive_fault:
                p, q = 1.6, 2.0
        rows.append((t, p, q))
    return rows


def test_sparse_workshop_sessions_are_not_anomalies_but_a_real_spike_is(adb):
    now = now_aligned()
    first = now - timedelta(days=30)
    spike_day = weekday_offset(first, 15)
    rows = sparse_workshop(first, 30, spike=(spike_day, 1))
    idle = sum(p == 0 for _, p, _ in rows) / len(rows)
    assert 0.85 <= idle <= 0.95                                      # Same zero inflation as on the production Pi.
    put_minutes(adb, rows)
    ml_engine.recompute(now=now, fetch=offline)
    result = ml_engine.anomalies_payload(days=40)
    events = result['events']
    assert [e['category'] for e in events] == ['power_surge'], [e['detail'] for e in events]
    surge = events[0]
    assert surge['metric_value'] == pytest.approx(5.65)
    assert 1.5 <= surge['baseline_value'] <= 2.2                      # Active-hour baseline, never 0 kW.
    assert 'contre 0,00' not in surge['detail'] and 'en heure active' in surge['detail'] and 'h actives' in surge['detail']
    assert result['summary']['active_hours'] < 0.15 * result['summary']['covered_hours']


def test_sustained_inductive_degradation_is_flagged_but_capacitive_machining_is_not(adb):
    now = now_aligned()
    first = now - timedelta(days=30)
    fault = weekday_offset(first, 20)
    put_minutes(adb, sparse_workshop(first, 30, inductive_fault=fault))
    ml_engine.recompute(now=now, fetch=offline)
    events = ml_engine.anomalies_payload(days=40)['events']
    assert [e['category'] for e in events] == ['power_quality_shift'], [e['detail'] for e in events]
    shift = events[0]
    assert 'inductif (Q > 0)' in shift['detail'] and 'cos φ inductif dégradé' in shift['detail']
    start = datetime.fromisoformat(shift['start_utc'])
    assert (start - first).days == fault and (datetime.fromisoformat(shift['end_utc']) - start) == timedelta(hours=3)


def test_stale_unacknowledged_anomalies_are_pruned_and_acknowledged_ones_kept(adb):
    now = now_aligned()
    first = now - timedelta(days=30)
    put_minutes(adb, sparse_workshop(first, 30))
    with adb.connect() as con:
        con.executemany('INSERT INTO ai_anomalies(fingerprint, detected_at, start_utc, end_utc, category, severity, title, '
                        'detail, acknowledged) VALUES(?,?,?,?,?,?,?,?,?)',
                        [(f'old-{i}', now.isoformat(), (first + timedelta(days=i)).isoformat(),
                          (first + timedelta(days=i, hours=1)).isoformat(), 'power_surge', 'critical', 'Pointe inhabituelle',
                          '1,80 kW contre 0,00 kW habituellement', 1 if i == 3 else 0) for i in range(5)])
    status = ml_engine.recompute(now=now, fetch=offline)
    assert status['anomalies_pruned'] == 4 and status['write_ms'] < 50
    with adb.connect() as con:
        left = [tuple(r) for r in con.execute('SELECT fingerprint, acknowledged FROM ai_anomalies')]
    assert left == [('old-3', 1)]                                     # Audit history preserved.


def test_no_pruning_when_the_anomaly_scan_fails(adb, monkeypatch):
    now = now_aligned()
    put_minutes(adb, sparse_workshop(now - timedelta(days=5), 5))
    with adb.connect() as con:
        con.execute("INSERT INTO ai_anomalies(fingerprint, detected_at, start_utc, end_utc, category, severity, title, "
                    "detail) VALUES('keep', 'x', 'x', 'x', 'power_surge', 'warning', 't', 'd')")

    def broken(*_args):
        raise RuntimeError('scan en échec')
    monkeypatch.setattr(ml_engine, 'anomalies', broken)
    status = ml_engine.recompute(now=now, fetch=offline)
    assert not status['components']['anomalies']['ok'] and 'anomalies_pruned' not in status
    with adb.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM ai_anomalies WHERE fingerprint='keep'").fetchone()[0] == 1


def test_mean_load_forecast_is_not_flat_zero_on_an_intermittent_workshop(adb):
    now = now_aligned()
    first = now - timedelta(days=28)
    tou = engineering.Tou(store.versions())
    by_hour = {}
    for t, p, _ in sparse_workshop(first, 28):
        by_hour.setdefault(t.replace(minute=0), []).append(p)
    hours = [{'start': k, 'p': sum(v) / len(v)} for k, v in sorted(by_hour.items())]
    profile, info = ml_engine.train_load_model(hours, tou, now)
    assert info['status'] == 'calibrated' and info['method'].startswith('Moyenne pondérée par l’ancienneté (demi-vie 14 j)')
    assert info['metrics']['rmse_kw'] <= info['reference_zero']['rmse_kw']      # Never worse than a flat 0 kW.
    monday = now + timedelta(days=(7 - now.astimezone(CASA).weekday()) % 7 or 7)
    day = [ml_engine.predict_load(profile, tou, monday + timedelta(hours=h)) for h in range(24)]
    night = [ml_engine.predict_load(profile, tou, monday + timedelta(hours=h)) for h in (1, 3, 22)]
    assert max(day) > 0.3 and all(v == pytest.approx(0.0) for v in night)
    assert ml_engine.weighted_median([(0.0, 1)] * 9 + [(2.0, 1)]) == 0.0     # Why the median was flat zero.


# ---------------------------------------------------------- PV health ----

def peer_days(first, ratios, fault_on_last=False):
    rows = []
    for day, ratio in enumerate(ratios):
        start = first + timedelta(days=day, hours=10)
        for m in range(60):
            forge = 2.0 * ratio
            if fault_on_last and day == len(ratios) - 1 and m < 20:
                forge = 1.0                                   # 50 % of the campus mean for 20 minutes.
            rows.append((start + m * MINUTE, forge, 2.0))
    return rows


def test_theil_sen_is_robust_to_an_outlier():
    points = [(x, 100 - 0.5 * x) for x in range(20)]
    points[7] = (7, 30.0)
    slope, intercept = ml_engine.theil_sen(points)
    assert slope == pytest.approx(-0.5) and intercept == pytest.approx(100)


def test_pv_health_insufficient_history_still_shows_ratios(adb):
    now = now_aligned()
    put_pv(adb, peer_days(now - timedelta(days=10), [0.97] * 10))
    ml_engine.recompute(now=now, fetch=offline)
    health = json.loads(ml_engine.cached_json('pv_soiling'))
    assert health['status'] == 'insufficient_history' and health['measured_days'] == 10
    assert '10/14 jours mesurés' in health['message'] and len(health['days']) == 10
    assert all(d['peer_ratio_pct'] == pytest.approx(97.0) for d in health['days'])
    assert health['soiling'] is None


def test_pv_health_detects_progressive_soiling(adb):
    now = now_aligned()
    ratios = [0.98 - 0.004 * d + (0.001 if d % 2 else -0.001) for d in range(21)]
    put_pv(adb, peer_days(now - timedelta(days=21), ratios))
    ml_engine.recompute(now=now, fetch=offline)
    health = json.loads(ml_engine.cached_json('pv_soiling'))
    assert health['status'] == 'soiling_probable', health['message']
    assert health['trend']['slope_pct_per_week'] == pytest.approx(-2.8, abs=0.1)
    soiling = health['soiling']
    assert soiling['lost_kwh_month'] > 0 and soiling['cleaning_cost_mad'] == 300
    assert soiling['lost_mad_month'] is None          # No PV value checkpoint yet: no invented price.


def test_pv_health_normal_and_inverter_fault(adb):
    now = now_aligned()
    stable = [0.97 + (0.002 if d % 2 else -0.002) for d in range(16)]
    put_pv(adb, peer_days(now - timedelta(days=16), stable))
    ml_engine.recompute(now=now, fetch=offline)
    assert json.loads(ml_engine.cached_json('pv_soiling'))['status'] == 'normal'
    with adb.connect() as con:
        con.execute('DELETE FROM pv_readings')
    put_pv(adb, peer_days(now - timedelta(days=16), stable, fault_on_last=True))
    ml_engine.recompute(now=now, fetch=offline)
    health = json.loads(ml_engine.cached_json('pv_soiling'))
    assert health['status'] == 'inverter_fault' and health['faults'][0]['minutes'] == 20


# ------------------------------------------------------------ NILM-lite ----

LEVELS = [(0.05, 0.0), (0.6, 0.3), (3.0, 1.2), (8.0, 3.5)]


def regime_rows(first, blocks, pattern):
    rows = []
    for b in range(blocks):
        p, q = LEVELS[pattern[b % len(pattern)]]
        jitter = 0.01 * ((b * 7) % 5 - 2)
        for m in range(10):
            rows.append((first + timedelta(minutes=10 * b + m), p + jitter, q))
    return rows


def test_kmeans_regimes_are_deterministic_and_conserve_energy(adb):
    now = now_aligned()
    first = now - timedelta(days=3)
    rows = regime_rows(first, 3 * 144, [0, 0, 1, 2, 2, 3, 1, 0, 2])
    put_minutes(adb, rows)
    ml_engine.recompute(now=now, fetch=offline)
    a = ml_engine.regimes_payload()
    ml_engine.recompute(now=now, fetch=offline)
    b = ml_engine.regimes_payload()
    assert a['regimes'] == b['regimes']                                   # Fixed seed: identical results.
    assert a['k_active'] == 3 and a['n_clusters'] == 4 and [r['id'] for r in a['regimes']] == [0, 1, 2, 3]
    assert [r['label'] for r in a['regimes']] == ['Veille atelier', 'Auxiliaires & éclairage', 'Machines / usinage',
                                                  'Forte charge / équipements lourds']
    assert [r['centroid']['p_kw'] for r in a['regimes']] == pytest.approx([0.05, 0.6, 3.0, 8.0], abs=0.02)
    assert a['silhouette'] > 0.8
    assert sum(r['hours'] for r in a['regimes']) == pytest.approx(a['totals']['hours'])
    assert a['totals']['hours'] == pytest.approx(3 * 24)
    assert sum(r['energy_kwh'] for r in a['regimes']) == pytest.approx(a['totals']['energy_kwh'], abs=1e-6)
    assert a['totals']['energy_kwh'] == pytest.approx(sum(p for _, p, _ in rows) / 60, abs=1e-3)
    assert sum(r['time_pct'] for r in a['regimes']) == pytest.approx(100, abs=0.05)
    assert sum(r['cost_pct'] for r in a['regimes']) == pytest.approx(100, abs=0.05)
    assert a['conservation'] == {'hours_error': 0.0, 'energy_error_kwh': 0.0}


def test_few_active_blocks_merge_into_fewer_regimes(adb):
    now = now_aligned()
    first = now - timedelta(days=1)
    pattern = [0] * 30 + [2, 3, 2, 3, 2, 3, 2, 3]
    put_minutes(adb, regime_rows(first, len(pattern), pattern))
    ml_engine.recompute(now=now, fetch=offline)
    result = ml_engine.regimes_payload()
    assert result['n_active'] == 8 and result['k_active'] == 2 and result['n_clusters'] == 3
    assert result['merged_note'] == '8 blocs actifs : 2 régimes actifs au lieu de 3.'


def test_regime_labels_persist_and_need_admin(adb):
    from app.main import app
    now = now_aligned()
    put_minutes(adb, regime_rows(now - timedelta(days=2), 2 * 144, [0, 1, 2, 3]))
    ml_engine.recompute(now=now, fetch=offline)
    with TestClient(app) as client:
        body = {'labels': {'3': 'Four à induction', '2': '  Tour   CNC '}}
        assert client.put('/api/ai/regimes/labels', json=body).status_code == 403
        key = {'X-Admin-Key': adb.admin_secret()}
        assert client.put('/api/ai/regimes/labels', json={'labels': {'7': 'X'}}, headers=key).status_code == 422
        assert client.put('/api/ai/regimes/labels', json={'labels': {'1': ''}}, headers=key).status_code == 422
        assert client.put('/api/ai/regimes/labels', json=body, headers=key).status_code == 200
        regimes = {r['id']: r for r in client.get('/api/ai/regimes').json()['regimes']}
        assert regimes[3]['label'] == 'Four à induction' and regimes[2]['label'] == 'Tour CNC' and regimes[3]['custom_label']
        assert regimes[1]['label'] == 'Auxiliaires & éclairage' and not regimes[1]['custom_label']
    ml_engine.recompute(now=now, fetch=offline)                       # Labels survive a recompute.
    assert {r['id']: r['label'] for r in ml_engine.regimes_payload()['regimes']}[3] == 'Four à induction'


# ---------------------------------------------- forecast & Open-Meteo ----

def open_meteo(now):
    """A synthetic Open-Meteo forecast payload: past 60 days + 3 days, hourly, labels = hour END."""
    times, gti, ghi, temp = [], [], [], []
    start = (now - timedelta(days=60)).replace(minute=0, second=0, microsecond=0)
    for i in range(63 * 24):
        end = start + timedelta(hours=i + 1)
        mid = (end - timedelta(minutes=30)).hour + 0.5
        g = max(0.0, 900 * math.sin(math.pi * (mid - 7) / 10.5)) if 7 < mid < 17.5 else 0.0
        times.append(end.strftime('%Y-%m-%dT%H:%M'))
        gti.append(round(g, 1)); ghi.append(round(g * 0.8, 1)); temp.append(15.0)
    return {'hourly': {'time': times, 'global_tilted_irradiance': gti, 'shortwave_radiation': ghi,
                       'temperature_2m': temp}}


def test_forecast_slots_and_offline_fallback(adb):
    now = now_aligned()
    weather = open_meteo(now)
    first = now - timedelta(days=30)
    put_minutes(adb, workshop(first, 30))
    pv_rows = []
    for i in range(30 * 1440):
        t = first + i * MINUTE
        hour = t.hour + t.minute / 60
        g = max(0.0, 900 * math.sin(math.pi * (hour - 7) / 10.5)) if 7 < hour < 17.5 else 0.0
        if g > 0:
            pv_rows.append((t, 2.4 * g / 1000, 2.6 * g / 1000))
    put_pv(adb, pv_rows)
    calls = []
    ml_engine.recompute(now=now, fetch=lambda url, params: calls.append(params) or weather)
    assert calls[0]['forecast_days'] == 3 and calls[0]['tilt'] == 30 and calls[0]['azimuth'] == 0
    assert calls[0]['latitude'] == 33.8935 and calls[0]['longitude'] == -5.5473 and calls[0]['timezone'] == 'UTC'
    forecast = json.loads(ml_engine.cached_json('forecast_48h'))
    assert forecast['weather']['source'] == 'open-meteo' and len(forecast['points']) == 48
    assert forecast['pv_model']['n_samples'] >= 24 and forecast['pv_model']['validation']['model']['n'] > 0
    assert forecast['load_model']['status'] == 'calibrated'
    slots = forecast['slots']
    assert 1 <= len(slots) <= 3
    by_key = {p['start_utc']: p for p in forecast['points']}
    used = set()
    for slot in slots:
        start = datetime.fromisoformat(slot['start_utc'])
        hours = [by_key[(start + timedelta(hours=h)).isoformat()] for h in (0, 1)]
        assert all(not h['hp'] and h['pv_kw'] >= 0.8 for h in hours)
        assert not used & {h['start_utc'] for h in hours}
        used |= {h['start_utc'] for h in hours}
        assert slot['mad_saved_per_5kwh'] == pytest.approx(5 * (1.60 - 1.20) if slot['periods'] == ['HPL'] else 5 * (1.60 - 0.80))
    # Offline: the last cached forecast is reused, nothing crashes, and the status says so.
    status = ml_engine.recompute(now=now + timedelta(minutes=30), fetch=offline)
    assert status['last_error'] is None and status['weather']['source'] == 'cache'
    again = json.loads(ml_engine.cached_json('forecast_48h'))
    assert again['weather']['source'] == 'cache' and 'dernière prévision en cache' in again['weather']['error']
    assert any(p['pv_kw'] for p in again['points'])


def test_open_meteo_timeout_is_capped_and_failure_is_contained(adb, monkeypatch):
    seen = {}

    def hanging(url, params, timeout=30):
        seen['timeout'] = timeout
        raise TimeoutError('timed out')
    monkeypatch.setattr(pv_backfill, 'fetch_json', hanging)
    with pytest.raises(TimeoutError):
        ml_engine.fetch_weather()
    assert seen['timeout'] <= 8
    status = ml_engine.recompute(now=now_aligned())        # Default fetch: still no crash, no weather.
    assert status['weather']['source'] == 'none' and status['components']['forecast']['ok']
    forecast = json.loads(ml_engine.cached_json('forecast_48h'))
    assert all(p['pv_kw'] is None for p in forecast['points'])          # Never fabricated.


# ------------------------------------------- brief, API and isolation ----

def test_brief_is_grounded_and_llm_cannot_change_numbers(adb, monkeypatch):
    now = now_aligned()
    first = now - timedelta(days=30)
    put_minutes(adb, workshop(first, 30, phantom_day=weekday_offset(first, 12)))
    ml_engine.recompute(now=now, fetch=offline)
    brief = json.loads(ml_engine.cached_json('audit_brief'))
    assert brief['engine'] == 'Gabarit déterministe hors ligne' and brief['llm'] == {'enabled': False, 'used': False}
    assert brief['actions'][0]['title'].startswith('Couper les veilles')
    summary = ml_engine.anomalies_payload(days=40)['summary']
    assert brief['actions'][0]['impact_mad_year'] == summary['estimated_annual_waste_mad']
    assert brief['kpis']['energy_basis'] == 'différence d’index importés'
    assert brief['kpis']['dominant_reactive'] == 'capacitive'
    assert any('condensateurs' in a['title'] for a in brief['actions'])
    # Natural French and the structured payload, without dropping the legacy `summary` string.
    assert '(s)' not in brief['summary'] and all('(s)' not in a['detail'] for a in brief['actions'])
    assert re.search(r'\b1 anomalie détectée, dont 1 charge fantôme\.|\b\d+ anomalies détectées, dont', brief['summary'])
    assert [h['key'] for h in brief['highlights']] == ['consumption', 'pv', 'quality', 'watch']
    assert all(h['tone'] in ('ok', 'warn', 'neutral') and h['label'] and h['value'] and h['detail'] for h in brief['highlights'])
    tiles = {h['key']: h for h in brief['highlights']}
    assert tiles['consumption']['tone'] == 'neutral' and tiles['consumption']['value'].endswith(' kWh')
    assert tiles['quality']['tone'] == 'warn' and tiles['quality']['detail'].startswith('capacitif')
    assert tiles['watch']['tone'] == 'warn' and tiles['watch']['value'].endswith(('anomalie', 'anomalies'))
    points = brief['summary_points']
    assert 2 <= len(points) <= 3 and [p['label'] for p in points][:2] == ['Bilan', 'Priorité']
    assert points[-1] == {'label': 'Vigilance', 'tone': 'warn', 'text': points[-1]['text']} and 'Q < 0' in points[-1]['text']
    cautions = [a for a in brief['actions'] if a['tone'] == 'caution']
    assert [a['title'] for a in cautions] == ['Ne pas installer de condensateurs : vérifier le câblage TC/TP']
    assert all(a['tone'] in ('routine', 'caution') for a in brief['actions'])

    class Reply:
        def __init__(self, text): self.text = text
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, *a): return json.dumps({'choices': [{'message': {'content': self.text}}]}).encode()
    settings = {**ml_engine.DEFAULT_SETTINGS, 'ai_llm_enabled': True, 'ai_llm_url': 'http://127.0.0.1:9/v1'}
    monkeypatch.setattr(ml_engine, 'urlopen', lambda *a, **k: Reply('Économie de 99999 MAD garantie.'))
    assert ml_engine.llm_rephrase('Coût 120 MAD.', [], settings)['used'] is False
    monkeypatch.setattr(ml_engine, 'urlopen', lambda *a, **k: Reply('Le coût observé reste de 120 MAD.'))
    assert ml_engine.llm_rephrase('Coût 120 MAD.', [], settings) == {'used': True, 'narrative': 'Le coût observé reste de 120 MAD.'}
    monkeypatch.setattr(ml_engine, 'urlopen', offline)
    assert 'synthèse déterministe' in ml_engine.llm_rephrase('Coût 120 MAD.', [], settings)['error']


def test_french_plurals_and_brief_highlights_are_deterministic():
    pl = ml_engine._pl
    assert pl(0, 'anomalie détectée', 'anomalies détectées', zero='aucune anomalie détectée') == 'aucune anomalie détectée'
    assert pl(0, 'charge fantôme', 'charges fantômes', zero='aucune charge fantôme') == 'aucune charge fantôme'
    assert pl(0, 'jour mesuré', 'jours mesurés') == '0 jour mesuré'          # French: zero takes the singular.
    assert pl(1, 'anomalie détectée', 'anomalies détectées') == '1 anomalie détectée'
    assert pl(1, 'jour mesuré', 'jours mesurés') == '1 jour mesuré'
    assert pl(2, 'anomalie détectée', 'anomalies détectées') == '2 anomalies détectées'
    assert pl(7, 'jour mesuré', 'jours mesurés') == '7 jours mesurés'
    assert pl(None, 'bloc', 'blocs') == '0 bloc'
    assert ml_engine.grouped(16492.4) == '16 492' and ml_engine.grouped(103.44, 1) == '103,4'
    assert ml_engine.grouped(None) == '—'

    consumption = {'energy_kwh': 122.0, 'energy_cost_mad': 125.4}
    pv_numbers = {'pv_measured_kwh': 103.4, 'pv_co2_avoided_kg': 70.3}
    health_short = {'status': 'insufficient_history', 'label': 'Historique insuffisant', 'measured_days': 7}
    capacitive = {'cos_phi_onee': 0.983, 'dominant_reactive': 'capacitive', 'pf_threshold': 0.8, 'optimal_kva': 5}
    two = {'available': True, 'events': 2, 'phantom_events': 0}
    tiles = ml_engine.brief_highlights(consumption, pv_numbers, capacitive, two, health_short, True)
    assert tiles == [
        {'key': 'consumption', 'label': 'Consommation (30 j)', 'tone': 'neutral', 'value': '122 kWh',
         'detail': '≈ 125 MAD TTC · tarif fictif'},
        {'key': 'pv', 'label': 'Production PV', 'value': '103,4 kWh', 'tone': 'ok', 'detail': '70 kg CO₂ évités'},
        {'key': 'quality', 'label': 'Qualité & contrat', 'value': 'cos φ 0,983', 'detail': 'capacitif · opt. 5 kVA',
         'tone': 'warn'},
        {'key': 'watch', 'label': 'Veille & santé PV', 'value': '2 anomalies', 'tone': 'warn',
         'detail': 'Aucune charge fantôme · PV 7/14 j'}]

    # Healthy site: inductive above threshold, no anomaly, normal PV health -> all green, PV ratio shown.
    inductive = {'cos_phi_onee': 0.93, 'dominant_reactive': 'inductive', 'pf_threshold': 0.8, 'optimal_kva': 140}
    healthy = {'status': 'normal', 'label': 'Normal', 'measured_days': 20, 'trend': {'current_ratio_pct': 97.3}}
    none = {'available': True, 'events': 0, 'phantom_events': 0}
    tiles = {t['key']: t for t in ml_engine.brief_highlights(consumption, pv_numbers, inductive, none, healthy, False)}
    assert tiles['consumption']['detail'] == '≈ 125 MAD TTC'
    assert (tiles['quality']['tone'], tiles['quality']['detail']) == ('ok', 'inductif · opt. 140 kVA')
    assert tiles['watch'] == {'key': 'watch', 'label': 'Veille & santé PV', 'value': 'Aucune anomalie',
                              'detail': 'Santé PV 97 %', 'tone': 'ok'}
    # Below the ONEE threshold is a warning even when inductive; zero PV is neutral, never "ok".
    low = {**inductive, 'cos_phi_onee': 0.72}
    tiles = {t['key']: t for t in ml_engine.brief_highlights(consumption, {'pv_measured_kwh': 0.0}, low, none, healthy, False)}
    assert tiles['quality']['tone'] == 'warn' and tiles['pv'] == {
        'key': 'pv', 'label': 'Production PV', 'value': '0 kWh', 'detail': 'Aucune production mesurée', 'tone': 'neutral'}

    actions = [{'title': 'Couper les veilles anormales (nuit / repos)', 'impact_mad_year': 8466.0}]
    points = ml_engine.brief_points(consumption, False, actions, inductive, none, healthy)
    assert points == [
        {'label': 'Bilan', 'tone': 'neutral', 'text': '122 kWh consommés sur 30 jours, soit ≈ 125 MAD TTC hors prime fixe.'},
        {'label': 'Priorité', 'tone': 'ok', 'text': 'Couper les veilles anormales (nuit / repos) : ≈ 8 466 MAD/an.'},
        {'label': 'Veille', 'tone': 'ok',
         'text': 'Aucune anomalie détectée sur 30 jours ; santé PV normale (97 % de la moyenne campus).'}]
    assert ml_engine.brief_points({}, True, [], capacitive, two, health_short)[-1]['label'] == 'Vigilance'
    assert len(ml_engine.brief_points({}, True, [], inductive, none, healthy)) == 2


def test_api_reads_are_fast_precomputed_and_admin_guarded(adb):
    from app.main import app
    now = now_aligned()
    put_minutes(adb, workshop(now - timedelta(days=30), 30, phantom_day=10))
    with TestClient(app) as client:
        assert client.get('/api/ai/forecast').json()['status'] == 'pending'
        assert client.post('/api/ai/recompute').status_code == 403
        key = {'X-Admin-Key': adb.admin_secret()}
        recomputed = client.post('/api/ai/recompute', headers=key)
        assert recomputed.status_code == 200 and recomputed.json()['write_ms'] < 50
        for path in ('forecast', 'pv-health', 'brief', 'regimes', 'anomalies', 'status', 'settings'):
            client.get(f'/api/ai/{path}')
            began = time.perf_counter()
            response = client.get(f'/api/ai/{path}')
            assert response.status_code == 200 and time.perf_counter() - began < 0.25, path
        events = client.get('/api/ai/anomalies').json()['events']
        assert client.post('/api/ai/anomalies/999999/ack', headers=key).status_code == 404
        if events:
            assert client.post(f'/api/ai/anomalies/{events[0]["id"]}/ack').status_code == 403
            assert client.post(f'/api/ai/anomalies/{events[0]["id"]}/ack', headers=key).json()['acknowledged']
        assert client.put('/api/ai/settings', json={'ai': {'ai_llm_timeout_s': 30}}, headers=key).status_code == 422
        assert client.put('/api/ai/settings', json={'ai': {'ai_cleaning_cost_mad': 450}}, headers=key).json()['ai'][
            'ai_cleaning_cost_mad'] == 450
        assert ml_engine.RUN_LOCK.acquire(blocking=False)
        try:
            assert client.post('/api/ai/recompute', headers=key).status_code == 409      # Mutex: no concurrent run.
        finally:
            ml_engine.RUN_LOCK.release()
        assert client.get('/api/settings').json().keys() == {'pv'}                         # Existing payload unchanged.


def test_recompute_is_read_only_on_measurements_and_ai_tables_are_isolated(adb):
    now = now_aligned()
    put_minutes(adb, workshop(now - timedelta(days=5), 5))
    put_pv(adb, peer_days(now - timedelta(days=5), [0.97] * 5))
    before = snapshot(adb)
    with adb.connect() as con:
        tables_before = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    ml_engine.recompute(now=now, fetch=offline)
    assert snapshot(adb) == before
    with adb.connect() as con:
        tables_after = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        keys = {r[0] for r in con.execute('SELECT key FROM ai_cache')}
    assert tables_after == tables_before
    assert keys == {'weather', 'forecast_48h', 'anomaly_summary', 'pv_soiling', 'nilm_regimes', 'audit_brief', 'worker_status'}


def test_no_database_no_file_and_worker_opt_out(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'DB', tmp_path / 'absent.sqlite3')
    assert ml_engine.recompute(fetch=offline)['status'] == 'no_data'
    assert ml_engine.cached_json('forecast_48h') is None and not (tmp_path / 'absent.sqlite3').exists()
    monkeypatch.setenv('ENERGY_AI_WORKER', '0')
    assert ml_engine.worker_enabled() is False


def test_worker_runs_after_its_startup_delay_and_stops(monkeypatch):
    ran = threading.Event()
    monkeypatch.setattr(ml_engine, 'STARTUP_DELAY_S', 0.05)
    monkeypatch.setattr(ml_engine, 'recompute', lambda **kwargs: ran.set())
    worker = ml_engine.Worker()
    worker.start()
    try:
        assert ran.wait(5)
    finally:
        worker.stop()
    assert not worker.thread.is_alive()
