"""Wave 1 engineering analytics: exact formulas, physics invariants, honesty on missing
registers, read-only guarantees and Pi health safety on any host."""
import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import engineering, pv
from app.engine import CASA, UTC

MINUTE = timedelta(minutes=1)


@pytest.fixture
def edb(db):
    pv.init_db()
    pv.clear_cache()
    engineering.clear_cache()
    yield db
    engineering.clear_cache()


def local_midnight(days_ago):
    today = datetime.now(CASA).date() - timedelta(days=days_ago)
    return datetime(today.year, today.month, today.day, tzinfo=CASA).astimezone(UTC)


def put_readings(db, rows, mode='live'):
    """rows: (instant, p, q, s, pf, imported, reactive_imported, raw)."""
    with db.connect() as con:
        con.executemany('INSERT INTO readings (mode,timestamp,energy_at,imported,exported,p,q,s,pf,quality,raw,'
                        'reactive_imported) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                        [(mode, t.isoformat(), t.isoformat() if imp is not None else None, imp, 0.0 if imp is not None else None,
                          p, q, s, pf, 'ok', raw, rimp) for t, p, q, s, pf, imp, rimp, raw in rows])


def minutes(first, count):
    return [first + i * MINUTE for i in range(count)]


def constant_load(first, days, p, q, *, pf=True, counters=True):
    rows, index = [], 1000.0
    for t in minutes(first, days * 1440):
        index += p / 60
        s = math.hypot(p, q) if q is not None else None
        rows.append((t, p, q, s, (p / s if s else None) if pf else None, index if counters else None,
                     None, None))
    return rows


def snapshot_tables(db):
    with db.connect() as con:
        digest = hashlib.sha256()
        for table in ('readings', 'pv_readings', 'pv_daily_checkpoints'):
            for row in con.execute(f'SELECT * FROM {table} ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode())
        return digest.hexdigest(), con.total_changes


# -------------------------------------------------- power quality ----

def test_capacitor_bank_exact_formula(edb):
    first = local_midnight(8)
    p, pf0 = 50.0, 0.70
    q = p * math.tan(math.acos(pf0))
    put_readings(edb, constant_load(first, 7, p, q))
    result = engineering.power_quality('live', first, first + timedelta(days=7))
    bank = result['capacitor_bank']
    tan2 = math.tan(math.acos(0.95))
    assert result['available'] and bank['p_ref_kw'] == pytest.approx(p)
    assert bank['tan_phi_1'] == pytest.approx(q / p, abs=1e-4)
    assert bank['qc_kvar'] == pytest.approx(p * (q / p - tan2), abs=0.01)
    assert bank['steps']['installed_kvar'] >= bank['qc_kvar'] and bank['steps']['step_kvar'] == 5.0
    assert result['energy_weighted']['cos_phi_onee'] == pytest.approx(pf0, abs=1e-4)
    assert result['energy_weighted']['dominant_reactive'] == 'inductive'
    # cos φ 0.70 < 0.80 at every active minute: the whole period is below the threshold.
    hours = result['operating_hours']
    assert hours['below_threshold_hours'] == pytest.approx(hours['active_hours']) == pytest.approx(7 * 24)
    # Course formula 2 × (0.80 − 0.70) × base: 20 % of the energy charge of each month.
    for month in result['surcharge']['monthly']:
        assert float(month['surcharge_mad']) == pytest.approx(0.2 * float(month['energy_base_ht_mad']), abs=0.02)
    assert float(result['surcharge']['annualized_mad']) > 0 and bank['payback_years'] is not None


def test_target_already_met_and_capacitive_load_never_recommend_capacitors(edb):
    first = local_midnight(4)
    put_readings(edb, constant_load(first, 3, 20.0, 2.0))       # cos φ 0.995, inductive.
    result = engineering.power_quality('live', first, first + timedelta(days=3))
    assert result['capacitor_bank']['qc_kvar'] == 0 and result['capacitor_bank']['steps'] is None
    engineering.clear_cache()
    with edb.connect() as con:
        con.execute('DELETE FROM readings')
    put_readings(edb, constant_load(first, 3, 2.0, -2.5))       # PM5110 field data: Q < 0 (capacitive).
    result = engineering.power_quality('live', first, first + timedelta(days=3))
    assert result['energy_weighted']['dominant_reactive'] == 'capacitive'
    assert result['capacitor_bank']['qc_kvar'] == 0
    assert 'capacitive' in result['capacitor_bank']['verdict']
    assert result['capacitor_bank']['qc_if_sign_inverted_kvar'] > 0
    assert result['operating_hours']['below_threshold_hours'] == 0
    assert result['operating_hours']['below_threshold_any_sign_hours'] > 0


def test_missing_registers_are_reported_unavailable_never_zero_filled(edb):
    first = local_midnight(3)
    put_readings(edb, constant_load(first, 2, 10.0, None, pf=False, counters=False))
    result = engineering.power_quality('live', first, first + timedelta(days=2))
    assert result['available'] is False and 'P et Q' in result['reason']
    caps = result['capabilities']
    assert caps['reactive_power_total']['available'] is False
    assert caps['power_factor_register']['available'] is False
    assert caps['reactive_energy_counter']['available'] is False
    assert caps['harmonics_thd']['available'] is False and 'Non mesuré' in caps['harmonics_thd']['reason']
    assert result['voltage_unbalance']['available'] is False and 'Non mesuré' in result['voltage_unbalance']['reason']
    assert result['current_unbalance']['available'] is False
    empty = engineering.power_quality('live', first - timedelta(days=30), first - timedelta(days=29))
    assert empty['available'] is False and empty['capabilities']['active_power_total']['samples'] == 0


def test_phase_unbalance_from_raw_json(edb):
    first = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(hours=3)
    raw = json.dumps({'measurements': {'voltage_l1_l2_v': 400.0, 'voltage_l2_l3_v': 404.0, 'voltage_l3_l1_v': 396.0,
                                       'current_l1_a': 10.0, 'current_l2_a': 10.0, 'current_l3_a': 13.0}})
    put_readings(edb, [(t, 5.0, 2.0, math.hypot(5, 2), 0.93, None, None, raw) for t in minutes(first, 120)])
    result = engineering.power_quality('live', first, first + timedelta(hours=2))
    voltage, current = result['voltage_unbalance'], result['current_unbalance']
    assert voltage['available'] and voltage['p95_percent'] == pytest.approx(1.0) and voltage['flag'] is False
    assert current['available'] and current['max_percent'] == pytest.approx(200 / 11, abs=0.01) and current['flag'] is True
    assert result['capabilities']['phase_current_unbalance']['available'] is True


# ------------------------------------------------- demand & contract ----

def test_ten_minute_peaks_ldc_and_subscribed_power(edb):
    first = local_midnight(3)
    rows = []
    for i, t in enumerate(minutes(first, 2 * 1440)):
        p = 10.0
        if 600 <= i < 610:
            p = 40.0                      # One full aligned window at 40 kW.
        if 1000 <= i < 1005:
            p = 100.0                     # A burst inside one window, diluted by its average.
        rows.append((t, p, 0.0, 20.0 if 600 <= i < 610 else p, 1.0, None, None, None))
    rows = [r for i, r in enumerate(rows) if not 2000 <= i < 2008]   # One incomplete window (2/10).
    put_readings(edb, rows)
    result = engineering.demand_contract('live', first, first + timedelta(days=2))
    assert result['available'] and result['incomplete_windows_excluded'] == 1
    top = result['top_peaks']
    assert top[0]['p_10min_kw'] == pytest.approx(55.0) and top[1]['p_10min_kw'] == pytest.approx(40.0)
    assert len(top) == 10 and len({p['start_local'] for p in top}) == 10
    peak_start = datetime.fromisoformat(top[1]['start_local'])
    assert peak_start == (first + 600 * MINUTE).astimezone(CASA)
    curve = result['load_duration_curve']
    assert len(curve) == 100 and curve[0]['percent_time'] == 0 and curve[-1]['percent_time'] == 100
    assert all(a['p_kw'] >= b['p_kw'] for a, b in zip(curve, curve[1:]))
    assert all(a['s_kva'] >= b['s_kva'] for a, b in zip(curve, curve[1:]))
    assert curve[0]['p_kw'] == pytest.approx(55.0) and curve[-1]['p_kw'] == pytest.approx(10.0)
    sweep = result['subscribed_power']
    peak = result['peak_10min_kva']
    assert sweep['basis'] == 'kVA' and peak == pytest.approx(55.0)
    kvas = [row['subscribed_kva'] for row in sweep['sweep']]
    assert kvas[0] == max(5, math.ceil(peak * 0.5)) and kvas[-1] == math.ceil(peak * 1.3)
    # One month, coefficient 1.5 > 1: the annual cost is minimal at the observed peak.
    assert sweep['optimal_kva'] == 55
    totals = [float(row['total_mad']) for row in sweep['sweep']]
    assert min(totals) == float(sweep['optimal']['total_mad'])
    assert any('démonstration' in text for text in sweep['assumptions'])


# ------------------------------------------------------------ BESS ----

def solar_day(first, days, load_kw, pv_peak_kw):
    """Constant load, half-sine PV between 07:00 and 17:00 local each day."""
    rows, pv_rows = [], []
    for t in minutes(first, days * 1440):
        rows.append((t, load_kw, 0.5, math.hypot(load_kw, 0.5), 0.99, None, None, None))
        hour = t.astimezone(CASA).hour + t.astimezone(CASA).minute / 60
        kw = pv_peak_kw * math.sin(math.pi * (hour - 7) / 10) if 7 <= hour < 17 else 0.0
        if kw > 0:
            pv_rows.append({'timestamp': t.replace(microsecond=0).isoformat(), 'forge_pv_kw': kw, 'campus_avg_pv_kw': None,
                            'campus_total_pv_kw': None, 'active_inverters': None, 'energy_kwh': kw / 60,
                            'source': 'mqtt_live', 'quality': 'ok', 'interval_s': 60})
    return rows, pv_rows


@pytest.mark.parametrize('strategy', ['autoconsommation_pv', 'ecretage_pointe', 'arbitrage_hc_hp'])
@pytest.mark.parametrize('shift', [0, 30])
def test_bess_physics_invariants(edb, strategy, shift):
    first = local_midnight(5)
    rows, pv_rows = solar_day(first, 4, 1.5, 4.0)
    put_readings(edb, rows)
    pv.write_rows(pv_rows)
    params = engineering.BessRequest(strategy=strategy, capacity_kwh=8, max_power_kw=2, roundtrip_efficiency=0.81,
                                     soc_min_pct=10, soc_max_pct=90, shift_peak_pct=shift)
    result = engineering.simulate_bess(params, first, first + timedelta(days=4))
    physics = result['physics']
    assert result['available']
    assert abs(physics['conservation_error_kwh']) < 1e-9
    assert physics['charged_kwh'] * 0.81 == pytest.approx(physics['discharged_kwh'] + physics['delta_stored_kwh'], abs=1e-5)
    assert 10 - 1e-6 <= physics['soc_min_observed_pct'] <= physics['soc_max_observed_pct'] <= 90 + 1e-6
    assert physics['max_battery_power_kw'] <= 2 + 1e-12
    assert all(10 - 1e-6 <= point['soc_pct'] <= 90 + 1e-6 for point in result['series'] if point['soc_pct'] is not None)
    assert len(result['series']) <= 601
    if strategy == 'autoconsommation_pv':
        assert physics['charged_kwh'] > 0 and result['kpis']['self_consumption_gain_kwh'] > 0
        assert result['kpis']['export_after_kwh'] < result['kpis']['export_before_kwh']
    assert 'amont du PM5110' in result['architecture_note']


def test_bess_zero_drift_without_pv_and_cheap_hours(edb):
    first = local_midnight(3)
    rows, _ = solar_day(first, 2, 1.0, 0.0)
    put_readings(edb, rows)
    params = engineering.BessRequest(strategy='autoconsommation_pv')
    result = engineering.simulate_bess(params, first, first + timedelta(days=2))
    physics, kpis = result['physics'], result['kpis']
    assert physics['charged_kwh'] == 0 and physics['discharged_kwh'] == 0 and physics['delta_stored_kwh'] == 0
    assert float(kpis['annual_savings_mad']) == 0 and kpis['payback_years'] is None
    assert float(kpis['npv_10y_mad']) == -float(kpis['capex_mad']) == -35000
    assert kpis['grid_import_before_kwh'] == kpis['grid_import_after_kwh'] == pytest.approx(48.0)


def test_load_shift_conserves_daily_energy(edb):
    first = local_midnight(3)
    rows, pv_rows = solar_day(first, 2, 2.0, 3.0)
    put_readings(edb, rows)
    pv.write_rows(pv_rows)
    with engineering.ro_connect() as con:
        inputs = engineering.build_inputs(con, 'live', first, first + timedelta(days=2), True)
    shifted, moved, unplaced = engineering.shifted_load(inputs, 40)
    assert moved > 0 and unplaced == 0
    for index in range(len(inputs.days)):
        before = sum(v for v, d in zip(inputs.load, inputs.day) if d == index and v == v)
        after = sum(v for v, d in zip(shifted, inputs.day) if d == index and v == v)
        assert after == pytest.approx(before, rel=1e-12)
    hp = [i for i in range(inputs.minutes) if inputs.codes[i] == 3 and inputs.load[i] == inputs.load[i]]
    assert hp and all(shifted[i] == pytest.approx(inputs.load[i] * 0.6) for i in hp)


def test_bess_validation_bounds():
    for bad in ({'capacity_kwh': 0.5}, {'capacity_kwh': 101}, {'max_power_kw': 0.4}, {'roundtrip_efficiency': 0.99},
                {'soc_min_pct': 41}, {'soc_max_pct': 59}, {'strategy': 'trading'}, {'shift_peak_pct': 61},
                {'capacity_kwh': float('nan')}, {'unknown': 1}):
        with pytest.raises(ValueError):
            engineering.BessRequest(**bad)


# ----------------------------------------------------------- CUSUM ----

def daily_profile(first, energies):
    rows, index = [], 5000.0
    for day, energy in enumerate(energies):
        start = first + timedelta(days=day)
        following = (start.astimezone(CASA) + timedelta(days=1)).replace(hour=0)
        count = int((following.astimezone(UTC) - start).total_seconds() // 60)
        for t in minutes(start, count):
            index += energy / count
            rows.append((t, energy / 24, 0.0, energy / 24, 1.0, index, None, None))
    return rows


def test_cusum_mean_model_and_drift(edb):
    first = local_midnight(15)
    days = [(first + timedelta(days=i)).astimezone(CASA).date() for i in range(14)]
    base = [100.0 if d.weekday() < 5 else 20.0 for d in days]
    drifted = [e + (15.0 if i >= 10 else 0.0) for i, e in enumerate(base)]
    put_readings(edb, daily_profile(first, drifted))
    result = engineering.cusum('live', first, first + timedelta(days=14))
    assert result['available'] and result['baseline']['window'] == 'first_half'
    valid = [row for row in result['days'] if row['valid']]
    assert len(valid) == 13          # Day 1 has no previous index: excluded as incomplete.
    assert all(row['energy_kwh'] == pytest.approx(e, abs=1e-6) for row, e in zip(result['days'][1:], drifted[1:]))
    assert result['baseline']['r2'] == pytest.approx(1.0) and result['baseline']['residual_std_kwh'] == pytest.approx(0, abs=1e-9)
    assert result['cusum_final_kwh'] == pytest.approx(4 * 15.0)
    cumulative = 0.0
    for row in result['days']:
        if row['valid']:
            cumulative += row['energy_kwh'] - row['baseline_kwh']
            assert row['cusum_kwh'] == pytest.approx(cumulative, abs=1e-3)
    assert 'surconsommation' in result['verdict'] and result['verdict'].startswith('Indicatif')   # 6 reference days < 7.
    assert '+60,0 kWh' in result['verdict']                                                            # French decimals.
    explicit = engineering.cusum('live', first, first + timedelta(days=14), baseline_start=days[1], baseline_end=days[5])
    assert explicit['baseline']['window'] == 'explicit' and explicit['baseline']['days'] == 5


def test_cusum_verdict_needs_a_week_of_reference_and_a_noise_floor(edb):
    first = local_midnight(30)
    days = [(first + timedelta(days=i)).astimezone(CASA).date() for i in range(30)]
    flat = [100.0 + (0.5 if i >= 20 else 0.0) for i in range(30)]   # Identical reference days, then +0.5 kWh/day.
    put_readings(edb, daily_profile(first, flat))
    result = engineering.cusum('live', first, first + timedelta(days=30), baseline_start=days[1], baseline_end=days[14])
    assert result['baseline']['r2'] is None            # Constant model on identical days: R² undefined, not 0.
    assert result['verdict'].startswith('Pas de dérive')    # +5 kWh over 15 days < 2 x (1 % x 100) x sqrt(15).
    engineering.clear_cache()
    with edb.connect() as con:
        con.execute('DELETE FROM readings')
    put_readings(edb, daily_profile(first, [100.0 + (20.0 if i >= 20 else 0.0) for i in range(30)]))
    result = engineering.cusum('live', first, first + timedelta(days=30), baseline_start=days[1], baseline_end=days[14])
    assert result['verdict'].startswith('Dérive significative : +200,0 kWh')


def test_cusum_requires_enough_days(edb):
    first = local_midnight(3)
    put_readings(edb, daily_profile(first, [50.0, 50.0]))
    result = engineering.cusum('live', first, first + timedelta(days=2))
    assert result['available'] is False and 'jours' in result['reason']


# ------------------------------------------------------ Pi health ----

def test_system_health_on_any_host(edb, monkeypatch):
    first = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=2)
    put_readings(edb, [(first, 1.0, 0.0, 1.0, 1.0, None, None, None)])
    health = engineering.system_health()
    for key in ('cpu_temp_c', 'ram_used_pct', 'ram_available_mb', 'disk_used_pct', 'disk_free_gb', 'db_size_mb',
                'process_rss_mb', 'pm5110_age_s', 'pv_mqtt_connected', 'pv_mqtt_age_s', 'uptime_s', 'badges', 'status'):
        assert key in health
    assert health['pm5110_age_s'] < 300 and health['badges']['pm5110_age_s'] == 'ok'
    assert health['db_size_mb'] > 0 and 0 <= health['disk_used_pct'] <= 100
    # Simulated Raspberry Pi: hot CPU, nearly full RAM.
    files = {'/sys/class/thermal/thermal_zone0/temp': '77500\n', '/proc/uptime': '3600.5 100.0\n',
             '/proc/meminfo': 'MemTotal:       4000000 kB\nMemAvailable:    200000 kB\n',
             '/proc/self/status': 'Name:\tpython\nVmRSS:\t  102400 kB\n'}
    monkeypatch.setattr(engineering, 'read_text', lambda path: files.get(path))
    pi = engineering.system_health()
    assert pi['cpu_temp_c'] == 77.5 and pi['badges']['cpu_temp_c'] == 'warning'
    assert pi['ram_used_pct'] == 95.0 and pi['badges']['ram_used_pct'] == 'warning'
    assert pi['ram_available_mb'] == pytest.approx(195.3, abs=0.1) and pi['process_rss_mb'] == 100.0
    assert pi['uptime_s'] == 3600 and pi['status'] in ('warning', 'critical')
    # Non-Linux host: every Linux-only probe is None, nothing raises.
    monkeypatch.setattr(engineering, 'read_text', lambda path: None)
    other = engineering.system_health()
    assert other['cpu_temp_c'] is None and other['ram_used_pct'] is None and other['process_rss_mb'] is None
    assert other['badges']['cpu_temp_c'] == 'unknown'
    assert engineering.badge('pm5110_age_s', 400) == 'warning' and engineering.badge('pm5110_age_s', 4000) == 'critical'
    assert engineering.badge('disk_used_pct', 96) == 'critical'


def test_system_health_without_database(tmp_path, monkeypatch):
    from app import store
    monkeypatch.setattr(store, 'DATA', tmp_path / 'absent')
    monkeypatch.setattr(store, 'DB', tmp_path / 'absent' / 'energy.sqlite3')
    health = engineering.system_health()
    assert health['pm5110_age_s'] is None and health['db_size_mb'] is None
    assert not (tmp_path / 'absent' / 'energy.sqlite3').exists()
    assert engineering.power_quality('live', local_midnight(2), local_midnight(1))['available'] is False


# ---------------------------------------------- read-only guarantee ----

def test_analytics_connection_is_query_only(edb):
    with engineering.ro_connect() as con:
        assert con.execute('PRAGMA query_only').fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            con.execute("INSERT INTO readings (mode,timestamp,quality) VALUES ('live','2026-01-01T00:00:00+00:00','ok')")


def test_engineering_api_never_writes_measurements(edb):
    from app.main import app
    first = local_midnight(6)
    rows, pv_rows = solar_day(first, 5, 1.2, 3.0)
    put_readings(edb, rows)
    pv.write_rows(pv_rows)
    before = snapshot_tables(edb)
    start, end = (first + timedelta(hours=2)).astimezone(CASA).date(), (first + timedelta(days=4)).astimezone(CASA).date()
    with TestClient(app) as client:
        query = f'start_date={start}&end_date={end}'
        for path in ('power-quality', 'demand-contract', 'cusum'):
            response = client.get(f'/api/engineering/{path}?{query}')
            assert response.status_code == 200, response.text
        alias = client.get(f'/api/engineering/power-quality?start={start}&end={end}').json()
        assert alias['start'] == client.get(f'/api/engineering/power-quality?{query}').json()['start']
        bess = client.post('/api/engineering/simulate-bess', json={'start_date': str(start), 'end_date': str(end),
                                                                  'strategy': 'arbitrage_hc_hp', 'shift_peak_pct': 20})
        assert bess.status_code == 200 and bess.json()['available']
        assert client.post('/api/engineering/simulate-bess', json={'capacity_kwh': 0}).status_code == 422
        long = {'start_date': str(start - timedelta(days=70)), 'end_date': str(end)}
        assert client.post('/api/engineering/simulate-bess', json=long).status_code == 422
        health = client.get('/api/system/health')
        assert health.status_code == 200 and health.json()['status'] in ('ok', 'warning', 'critical')
        # Demo mode is read as it is: the engineering endpoints never seed demonstration rows.
        assert client.get(f'/api/engineering/demand-contract?mode=demo&{query}').json()['available'] is False
        assert client.get(f'/api/engineering/cusum?mode=other&{query}').status_code == 422
    assert snapshot_tables(edb)[0] == before[0]
    with edb.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM readings WHERE mode='demo'").fetchone()[0] == 0


def test_engineering_settings_roundtrip(edb):
    from app.main import app
    with TestClient(app) as client:
        settings = client.get('/api/engineering/settings').json()
        assert settings['engineering']['eng_pf_threshold'] == 0.80 and settings['engineering']['eng_target_pf'] == 0.95
        assert client.put('/api/engineering/settings', json={'engineering': {'eng_target_pf': 0.97}}).status_code == 403
        key = {'X-Admin-Key': edb.admin_secret()}
        bad = client.put('/api/engineering/settings', json={'engineering': {'eng_target_pf': 0.75}}, headers=key)
        assert bad.status_code == 422
        saved = client.put('/api/engineering/settings', headers=key, json={'engineering': {
            'eng_target_pf': 0.97, 'eng_kva_premium_mad': 600, 'eng_battery_capex_mad_per_kwh': 4000}})
        assert saved.status_code == 200 and saved.json()['engineering']['eng_target_pf'] == 0.97
        assert client.get('/api/engineering/settings').json()['engineering']['eng_kva_premium_mad'] == 600
        assert client.get('/api/settings').json() == {'pv': pv.get_settings()}   # PV settings payload unchanged.
    first = local_midnight(3)
    put_readings(edb, constant_load(first, 2, 30.0, 25.0))
    result = engineering.power_quality('live', first, first + timedelta(days=2))
    assert result['capacitor_bank']['target_pf'] == 0.97
    contract = engineering.demand_contract('live', first, first + timedelta(days=2))
    assert float(contract['subscribed_power']['premium_mad_per_kva_year']) == 600
    assert 'Paramètres' in contract['subscribed_power']['premium_source']
