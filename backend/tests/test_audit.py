import json
import math
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import analytics, engine
from app.engine import CASA, D, UTC, parse_time
from app.main import app
from app.models import Tariff


def local_time(year, month, day, hour=0, minute=0, second=0):
    return datetime(year, month, day, hour, minute, second, tzinfo=CASA).astimezone(UTC)


def sample(t, energy=None, *, p=0, q=0, s=0, reactive=None, raw=None):
    iso = t.isoformat()
    return ('live', iso, iso if energy is not None or reactive is not None else None,
            energy, None, p, q, s, None, 'ok', raw, reactive)


def put(db, samples):
    with db.connect() as con:
        con.executemany(f'INSERT INTO readings ({db.READING_COLUMNS},reactive_imported) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        samples)


def snapshot(at, measurements, **statuses):
    return {'schema_version': 1, 'department': 'forge_foundry', 'timestamp': at.isoformat(),
            'source': {'device': 'PM5110'}, 'quality': 'ok', 'measurements': measurements,
            'missing_required_blocks': [], 'unavailable_measurements': [],
            'block_status': {name: {'status': status, 'last_read_at': at.isoformat()}
                             for name, status in statuses.items()}}


def test_pi_schema_migration_is_idempotent_and_preserves_legacy_data(db):
    at = parse_time('2026-11-06T10:00:00Z')
    raw = '{"retained":"données PM5110"}'
    legacy_row = sample(at, 123.25, p=3.5, raw=raw)[:-1]
    legacy_tariff = db.default_tariff()
    for key in db.tariff_audit_defaults():
        legacy_tariff.pop(key)
    stored_config = json.dumps(legacy_tariff)
    with db.connect() as con:
        con.executescript('''
          DROP TABLE readings;
          DROP TABLE activity_logs;
          CREATE TABLE readings (
            mode TEXT NOT NULL, timestamp TEXT NOT NULL, energy_at TEXT,
            imported REAL, exported REAL, p REAL, q REAL, s REAL, pf REAL,
            quality TEXT NOT NULL, raw TEXT, PRIMARY KEY(mode,timestamp));
        ''')
        con.execute('INSERT INTO readings VALUES(?,?,?,?,?,?,?,?,?,?,?)', legacy_row)
        con.execute('UPDATE tariff_versions SET config=?', (stored_config,))
        con.execute('INSERT INTO invoices VALUES(?,?,?)', ('FE-OLD', at.isoformat(), '{"total_mad":"62.10"}'))
    db.init_db()
    db.add_activity({'activity_date': '2026-11-06', 'label': 'Forge', 'quantity': 2, 'unit': 'pièces'})
    db.init_db()
    db.init_db()
    with db.connect() as con:
        columns = [tuple(c) for c in con.execute('PRAGMA table_info(readings)')]
        assert [(c[1], c[2], c[3]) for c in columns if c[1] == 'reactive_imported'] == [('reactive_imported', 'REAL', 0)]
        assert tuple(con.execute('SELECT * FROM readings').fetchone()) == (*legacy_row, None)
        assert con.execute('SELECT config FROM tariff_versions').fetchone()[0] == stored_config
        assert con.execute('SELECT report FROM invoices').fetchone()[0] == '{"total_mad":"62.10"}'
        assert con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert db.list_activities()[0]['quantity'] == 2
    tariff = db.versions()[0]
    assert {key: tariff[key] for key in db.tariff_audit_defaults()} == db.tariff_audit_defaults()


@pytest.mark.parametrize('changes', [
    {'operating_days': []}, {'operating_days': [1, 1]}, {'operating_days': [7]},
    {'operating_days': [True]}, {'operating_days': ['1']}, {'operating_days': [-1]},
    {'operating_start_minute': 600, 'operating_end_minute': 600},
    {'operating_start_minute': -1}, {'operating_end_minute': 1441}, {'co2_kg_per_kwh': '-.01'},
    {'co2_kg_per_kwh': 'NaN'},
])
def test_audit_tariff_validation(db, changes):
    with pytest.raises(ValidationError):
        Tariff.model_validate(dict(db.default_tariff(), **changes))


def test_tariff_api_round_trip_preserves_versions_and_old_keys(db):
    first = db.versions()[0]
    draft = dict(db.default_tariff(), effective_at='2026-11-01T08:00:00+01:00', operating_days=[2, 6],
                 operating_start_minute=0, operating_end_minute=1440, co2_kg_per_kwh='0')
    with TestClient(app) as client:
        saved = client.post('/api/tariffs', json=draft, headers={'X-Admin-Key': db.admin_secret()})
        assert saved.status_code == 200
        versions = client.get('/api/tariffs').json()['versions']
    assert versions[0] == first
    assert versions[1]['effective_at'] == '2026-11-01T07:00:00+00:00'
    assert versions[1]['operating_days'] == [2, 6]
    assert (versions[1]['operating_start_minute'], versions[1]['operating_end_minute']) == (0, 1440)
    assert D(versions[1]['co2_kg_per_kwh']) == 0


def test_ingest_only_persists_fresh_valid_reactive_energy(db, monkeypatch):
    monkeypatch.setenv('ENERGY_INGEST_KEY', 'phase-two-test')
    headers = {'X-Ingest-Key': 'phase-two-test'}
    at = datetime.now(UTC) - timedelta(minutes=4)
    readings = [
        snapshot(at, {'imported_energy_kwh': 20, 'imported_reactive_energy_kvarh': 14}, energy='fresh'),
        snapshot(at + timedelta(minutes=1), {'imported_reactive_energy_kvarh': 17}, energy='stale'),
        snapshot(at + timedelta(minutes=2), {'imported_reactive_energy_kvarh': 17}, energy='fresh'),
        snapshot(at + timedelta(minutes=3), {'imported_reactive_energy_kvarh': -1}, energy='fresh'),
    ]
    with TestClient(app) as client:
        assert [client.post('/api/ingest', json=row, headers=headers).status_code for row in readings] == [200, 200, 200, 422]
    rows = db.rows('live', at, at + timedelta(minutes=3))
    assert [(r['imported'], r['reactive_imported']) for r in rows] == [(20, 14), (None, None), (None, 17)]
    assert rows[2]['energy_at'] == readings[2]['timestamp']
    assert db.latest('live')['measurements']['imported_reactive_energy_kvarh'] == 17


def test_baseload_splits_one_tariff_minute_at_off_hours_and_preserves_totals(db):
    start = local_time(2026, 11, 9, 18, 29, 30)  # Monday, crossing 18:30.
    end = start + timedelta(minutes=1)
    put(db, [sample(start, 10, p=1), sample(end, 12, p=1)])
    report = analytics.report('live', start, end)
    audit = report['baseload_audit']
    assert audit['operating_energy_kwh'] == audit['off_hours_energy_kwh'] == 1
    assert audit['off_hours_cost_mad'] == audit['operating_cost_mad'] == D('1.60')
    assert audit['off_hours_share_percent'] == 50
    assert audit['standby_kw'] is None and audit['standby_anomalies_count'] is None
    assert audit['annualized_off_hours_cost_mad'] is None
    assert report['co2_kg'] == D('1.36')
    assert report['energy_reconciliation']['known_index_kwh'] == 2


def test_casablanca_clock_changes_use_absolute_minutes_and_civil_operating_hours(db):
    cursor = datetime(2026, 1, 1, tzinfo=UTC)
    transitions = []
    while cursor.year == 2026:
        earlier = (cursor - timedelta(minutes=1)).astimezone(CASA).utcoffset()
        if earlier != cursor.astimezone(CASA).utcoffset():
            transitions.append(cursor)
        cursor += timedelta(hours=1)
    assert len(transitions) >= 2
    for instant in transitions:
        start, end = instant - timedelta(seconds=30), instant + timedelta(seconds=30)
        before = start.astimezone(CASA)
        minute = before.hour * 60 + before.minute
        db.save_tariff(dict(db.default_tariff(), effective_at=start.isoformat(),
                            operating_days=list(range(7)), operating_start_minute=minute,
                            operating_end_minute=minute + 1))
        put(db, [sample(start, 10), sample(end, 12)])
        report = analytics.report('live', start, end)
        audit = report['baseload_audit']
        assert audit['operating_energy_kwh'] == audit['off_hours_energy_kwh'] == 1
        assert report['energy_kwh'] == 2 and report['coverage_percent'] == 100


def test_weekend_standby_percentile_and_anomalies_use_only_off_hours_samples(db):
    start = local_time(2026, 11, 7, 10)  # Saturday is off-hours despite daytime.
    readings = [sample(start + timedelta(minutes=i), p=p) for i, p in enumerate([*range(1, 11), 30])]
    put(db, readings + [sample(start + timedelta(days=2), p=100)])
    audit = analytics.report('live', start, start + timedelta(days=2, minutes=1))['baseload_audit']
    assert audit['off_hours_samples'] == 11
    assert audit['standby_kw'] == 2
    assert audit['standby_anomalies_count'] == 4  # Strict threshold > 7 kW.
    assert audit['off_hours_share_percent'] is None
    assert audit['annualized_off_hours_cost_mad'] is None


def test_baseload_annualization_and_real_peak_shift_savings(db):
    start = local_time(2026, 11, 7)
    put(db, [sample(start + timedelta(minutes=i), 1000 + i, p=60, s=60) for i in range(1441)])
    report = analytics.report('live', start, start + timedelta(days=1))
    audit = report['baseload_audit']
    assert report['coverage_percent'] == 100
    assert audit['off_hours_energy_kwh'] == 1440 and audit['off_hours_share_percent'] == 100
    # 540 kWh at .80, 660 at 1.20, 240 at 1.60, all off-hours.
    assert audit['off_hours_cost_mad'] == D('1608')
    assert audit['annualized_off_hours_cost_mad'] == D('586920')
    assert report['demand_analysis']['load_factor'] == 1
    alerts = {item['id']: item for item in report['audit_insights']}
    assert alerts['shift_hp']['shifted_energy_kwh'] == 72
    assert alerts['shift_hp']['estimated_period_savings_mad'] == D('57.60')
    assert alerts['shift_hp']['estimated_annual_savings_mad'] == D('21024')
    assert alerts['off_hours']['estimated_annual_savings_mad'] == D('117384')
    assert analytics.annualize(D(2), 80, 86400) == 730
    assert analytics.annualize(D(2), 79.99, 86400) is None
    assert analytics.annualize(D(2), 100, 86399) is None


def test_carbon_respects_tariff_boundaries_and_known_unallocated_gaps(db):
    start = local_time(2026, 11, 9, 7, 59, 30)
    split = start + timedelta(seconds=30)
    db.save_tariff(dict(db.default_tariff(), effective_at=split.isoformat(), co2_kg_per_kwh='0.30',
                        operating_start_minute=0))
    end = start + timedelta(minutes=5)
    put(db, [sample(start, 100), sample(start + timedelta(minutes=1), 102), sample(end, 106)])
    report = analytics.report('live', start, end)
    assert report['co2_kg'] == D('2.18')  # 1 x .68 + (1 + 4) x .30.
    assert report['co2_unattributed_kwh'] == 0
    assert report['baseload_audit']['operating_energy_kwh'] == 1
    assert report['baseload_audit']['off_hours_energy_kwh'] == 1
    assert report['energy_reconciliation']['long_gap_kwh'] == 4

    with db.connect() as con:
        con.execute('DELETE FROM readings WHERE timestamp=?', ((start + timedelta(minutes=1)).isoformat(),))
    analytics.CACHE.clear()
    unresolved = analytics.report('live', start, end)
    assert unresolved['energy_kwh'] == unresolved['co2_unattributed_kwh'] == 6
    assert unresolved['co2_kg'] is None
    assert unresolved['energy_reconciliation']['long_gap_kwh'] == 6


def test_time_weighted_rolling_power_interpolates_only_inside_valid_spans():
    start = parse_time('2026-11-09T10:00:00Z')
    offsets = [0, 35, 100, 155, 280, 340, 400, 460, 520, 580, 640, 700, 760, 820, 880, 895, 1000, 1030]

    def at(seconds):
        return start + timedelta(seconds=seconds)

    result = engine.rolling_power([(at(seconds), seconds / 60) for seconds in offsets])
    assert at(640) not in result  # The 125-second gap broke the first run.
    assert result[at(895)] == pytest.approx((295 + 895) / 120)
    with_missing = engine.rolling_power([(at(x), None if x == 520 else 10) for x in offsets])
    assert with_missing == {}


def test_demand_peaks_and_load_duration_are_ordered_and_separated(db):
    start = local_time(2026, 11, 9, 10)
    readings = []
    for index in range(131):
        p = 100 if 20 <= index <= 30 else 90 if 45 <= index <= 55 else 80 if 85 <= index <= 95 else 10
        readings.append(sample(start + timedelta(minutes=index), 1000 + index / 6, p=p, s=p * 1.25))
    put(db, readings)
    report = analytics.report('live', start, start + timedelta(minutes=130))
    demand = report['demand_analysis']
    assert demand['peak_10min_kw'] == demand['peak_instant_kw'] == 100
    assert demand['peak_10min_kva'] == 125
    assert float(demand['load_factor']) == pytest.approx(.10)
    assert demand['top_peaks'][0]['timestamp_local'] == (start + timedelta(minutes=30)).astimezone(CASA).isoformat()
    assert demand['top_peaks'][0]['period'] == 'HPL'
    assert demand['top_peaks'][0]['apparent_10min_kva'] == 125
    times = [parse_time(item['timestamp_local']) for item in demand['top_peaks']]
    assert 2 <= len(times) <= 5
    assert all(abs(a - b) >= timedelta(minutes=30) for i, a in enumerate(times) for b in times[i+1:])
    curve = demand['load_duration_curve']
    assert len(curve) == 60
    assert [p['percent_time'] for p in curve] == pytest.approx([i * 100 / 59 for i in range(60)])
    assert [p['power_kw'] for p in curve] == sorted((p['power_kw'] for p in curve), reverse=True)
    assert (curve[0]['power_kw'], curve[-1]['power_kw'], curve[-1]['apparent_power_kva']) == (100, 10, 12.5)
    assert 'low_load_factor' in {item['id'] for item in report['audit_insights']}


def test_kva_rolling_peak_can_be_available_when_kw_is_missing(db):
    start = local_time(2026, 11, 9)
    end = start + timedelta(minutes=10)
    put(db, [sample(start + timedelta(minutes=i), p=None, s=23) for i in range(11)])
    result = analytics.report('live', start, end)['demand_analysis']
    assert result['peak_10min_kva'] == 23
    assert result['peak_10min_kw'] is None and result['peak_instant_kw'] is None
    assert result['top_peaks'] == result['load_duration_curve'] == []


def electrical_snapshot(at):
    values = dict(zip(('voltage_l1_l2_v', 'voltage_l2_l3_v', 'voltage_l3_l1_v'), (388, 400, 412)))
    values.update(voltage_l1_n_v=207, voltage_l2_n_v=230, voltage_l3_n_v=253,
                  current_l1_a=8, current_l2_a=10, current_l3_a=12, frequency_hz=50.5,
                  power_factor_total=-.8, active_power_total_kw=5, active_power_l1_kw=-1,
                  active_power_l2_kw=3, active_power_l3_kw=3)
    return snapshot(at, values, voltage_ll='fresh', voltage_ln='fresh', currents='fresh',
                    frequency='fresh', power='fresh', power_factor='fresh')


def test_diagnostics_exact_thresholds_stale_data_and_commissioning_check():
    reading = electrical_snapshot(datetime.now(UTC))
    checks = analytics.snapshot_diagnostics(reading)
    assert checks['voltage_ll_unbalance'] == {'percent': 3, 'status': 'warning'}
    assert checks['current_unbalance'] == {'percent': 20, 'status': 'warning'}
    assert checks['en50160']['voltage_ln_ok'] is True and checks['en50160']['voltage_ll_ok'] is True
    assert checks['en50160']['frequency_ok'] is True and checks['en50160']['instantaneous'] is True
    engineering = checks['commissioning']
    expected = math.sqrt(3) * 400 * 10 * .8 / 1000
    assert engineering['expected_kw'] == pytest.approx(expected)
    assert engineering['discrepancy_percent'] == pytest.approx(100 * (expected - 5) / expected)
    assert engineering['reversed_ct_suspected'] is True

    reading['measurements'].update(voltage_l1_l2_v=386, voltage_l3_l1_v=414, current_l1_a=7,
                                   current_l3_a=13, frequency_hz=49.49, voltage_l1_n_v=254,
                                   active_power_total_kw=.5)
    checks = analytics.snapshot_diagnostics(reading)
    assert checks['voltage_ll_unbalance']['status'] == checks['current_unbalance']['status'] == 'critical'
    assert checks['en50160']['frequency_ok'] is False and checks['en50160']['voltage_ln_ok'] is False
    assert checks['commissioning']['reversed_ct_suspected'] is False
    reading['block_status']['voltage_ll']['status'] = 'stale'
    reading['measurements'].update(current_l1_a=0, current_l2_a=0, current_l3_a=0)
    checks = analytics.snapshot_diagnostics(reading)
    assert checks['voltage_ll_unbalance'] == checks['current_unbalance'] == {'percent': None, 'status': None}
    assert checks['en50160']['voltage_ll_ok'] is None
    assert checks['commissioning']['expected_kw'] is None and checks['commissioning']['discrepancy_percent'] is None


def test_dashboard_live_diagnostics_and_insight_merge_do_not_mutate_historical_report(db):
    today = datetime.now(CASA).date()
    day = today - timedelta(days=1)
    query = {'mode': 'live', 'start_date': day.isoformat(), 'end_date': day.isoformat(), 'summary': 'false'}
    with TestClient(app) as client:
        empty = client.get('/api/dashboard', params=query).json()
        assert empty['diagnostics'] is None
        reading = electrical_snapshot(datetime.now(UTC) - timedelta(seconds=30))
        db.ingest(reading)
        dashboard = client.get('/api/dashboard', params=query).json()
        assert dashboard['diagnostics']['timestamp'] == reading['timestamp']
        assert {'snapshot', 'selected', 'today', 'month', 'minute_series', 'current_period',
                'current_tariff', 'meta', 'server_time'} <= dashboard.keys()
        alerts = dashboard['selected']['audit_insights']
        assert alerts[0]['id'] == 'reversed_ct'
        assert {item['severity'] for item in alerts} == {'critical', 'warning'}
        historical = client.get('/api/report', params=query).json()
        assert historical['audit_insights'] == []


def test_metered_pf_and_penalties_use_ht_lines_and_stay_out_of_invoice(db):
    start = local_time(2026, 11, 9, 10)
    tariff = dict(db.default_tariff(), effective_at=start.isoformat(), subscribed_kva='100',
                  annual_kva_premium='360', fixed_allocation='Quote-part départementale documentée',
                  pf_method='course', exceedance_method='course')
    db.save_tariff(tariff)
    put(db, [sample(start + timedelta(minutes=i), 100 + 3*i, p=180, q=240, s=300, reactive=200 + 4*i)
             for i in range(11)])
    report = analytics.report('live', start, start + timedelta(minutes=10))
    sim = report['tariff_simulation']
    assert sim['equivalent_pf'] == D('.6') and sim['pf_basis'] == 'metered_kvarh'
    assert (sim['metered_active_kwh'], sim['metered_reactive_kvarh']) == (30, 40)
    assert sim['indicative'] and sim['amount_basis'] == 'HT'
    assert sim['exceedance_mad'] == D('2.08')  # 45 x 200 x 10 / (30 x 1440), rounded.
    assert sim['spans'][0]['pf_base_mad'] == D('38.77')  # 36 + .69 + 2.08.
    assert sim['pf_penalty_mad'] == D('23.26')
    assert report['total_mad'] == D('36.69')
    assert all(report[key] is None for key in ('billing_pf', 'monthly_demand_kva', 'pf_penalty', 'exceedance_charge'))
    insight = next(item for item in report['audit_insights'] if item['id'] == 'low_pf')
    assert insight['qc_kvar'] == pytest.approx(180 * (4/3 - math.sqrt(1-.9**2) / .9))
    assert insight['estimated_annual_savings_mad'] is None


def test_penalty_simulation_uses_peaks_from_each_civil_month(db):
    start = local_time(2026, 10, 31, 23, 50)
    db.save_tariff(dict(db.default_tariff(), effective_at=start.isoformat(), subscribed_kva='50',
                        annual_kva_premium='720', fixed_allocation='Département',
                        exceedance_method='course'))
    put(db, [sample(start + timedelta(minutes=i), 1000 + i, p=60,
                    s=60 if i <= 10 else 120)
             for i in range(22)])
    report = analytics.report('live', start, start + timedelta(minutes=21))
    details = report['tariff_simulation']['spans']
    assert [span['peak_10min_kva'] for span in details] == [60, 120]
    assert report['demand_analysis']['peak_10min_kva'] == 120
    assert [span['exceedance_mad'] for span in details] == [D('.20'), D('1.60')]
    assert report['tariff_simulation']['exceedance_mad'] == D('1.80')


def test_sparse_reactive_counters_are_aligned_and_reactive_reset_is_excluded(db):
    start = local_time(2026, 11, 9, 10)
    increments = [(100, 100), (101, None), (102, 103), (103, 1)]
    put(db, [sample(start + timedelta(minutes=i), active, p=3, q=4, reactive=reactive)
             for i, (active, reactive) in enumerate(increments)])
    sim = analytics.report('live', start, start + timedelta(minutes=3))['tariff_simulation']
    assert sim['pf_basis'] == 'metered_kvarh'
    assert float(sim['equivalent_pf']) == pytest.approx(2 / math.sqrt(13))
    assert (sim['metered_active_kwh'], sim['metered_reactive_kvarh']) == (2, 3)
    assert sim['pf_penalty_mad'] is None and sim['exceedance_mad'] is None
    later = analytics.report('live', start + timedelta(minutes=2), start + timedelta(minutes=3))
    assert later['tariff_simulation']['pf_basis'] == 'indicative_pq'
    assert later['tariff_simulation']['equivalent_pf'] == D('.6')
    empty = analytics.report('live', start + timedelta(days=1), start + timedelta(days=2))
    assert empty['tariff_simulation']['pf_basis'] is None
    assert empty['tariff_simulation']['equivalent_pf'] is None


def test_compensation_api_uses_optional_costs_and_returns_a_theoretical_result(db):
    body = {'p_kw': 100, 'initial_pf': .8, 'capex_mad_per_kvar': '500', 'annual_savings_mad': '4000'}
    with TestClient(app) as client:
        response = client.post('/api/optimize/compensation', json=body)
        assert response.status_code == 200
        result = response.json()
        kvar = 100 * (.75 - math.sqrt(1-.92**2) / .92)
        assert result['qc_kvar'] == pytest.approx(kvar)
        assert result['s_before_kva'] == 125 and result['s_after_kva'] == pytest.approx(100/.92)
        assert D(result['capex_mad']) == D('16200.09')
        assert float(result['payback_years']) == pytest.approx(500*kvar/4000)
        assert result['indicative'] and result['theoretical']
        assert client.post('/api/optimize/compensation', json=dict(body, annual_savings_mad=0)).json()['payback_years'] is None
        assert client.post('/api/optimize/compensation', json={'p_kw': 10, 'initial_pf': .9}).json()['capex_mad'] is None
        for invalid in ({'target_pf': .75}, {'initial_pf': 0}, {'initial_pf': 5e-324}, {'p_kw': -2},
                        {'capex_mad_per_kvar': -1}, {'capex_mad_per_kvar': '1e1000'}):
            assert client.post('/api/optimize/compensation', json=dict(body, **invalid)).status_code == 422


def test_subscribed_power_api_cost_curve_minimum_and_current_tariff_default(db):
    with TestClient(app) as client:
        assert client.post('/api/optimize/subscribed-power', json={'peak_kva': 100}).status_code == 422
        response = client.post('/api/optimize/subscribed-power', json={'peak_kva': 100, 'annual_kva_premium': 120})
        assert response.status_code == 200
        result = response.json()
        assert D(result['optimal_kva']) == 100 and result['indicative']
        curve = {D(point['subscribed_kva']): point for point in result['curve']}
        assert len(curve) == 21
        assert D(curve[80]['monthly_subscription_mad']) == 800
        assert D(curve[80]['monthly_exceedance_mad']) == 300
        assert D(curve[80]['total_monthly_mad']) == 1100
        assert min(D(p['total_monthly_mad']) for p in curve.values()) == 1000
        db.save_tariff(dict(db.default_tariff(), effective_at='2026-01-01T00:00:00Z', subscribed_kva='73',
                            annual_kva_premium='240', fixed_allocation='Département'))
        fallback = client.post('/api/optimize/subscribed-power', json={'peak_kva': 100}).json()
        assert D(fallback['annual_kva_premium']) == 240
        assert any(D(row['subscribed_kva']) == 73 for row in fallback['curve'])
        assert client.post('/api/optimize/subscribed-power', json={'peak_kva': 0}).status_code == 422


def test_activities_api_authorization_dates_enpi_and_cache_invalidation(db, monkeypatch):
    import ipaddress
    from app import main

    date = datetime.now(CASA).date() - timedelta(days=2)
    start = datetime.combine(date, datetime.min.time(), CASA).astimezone(UTC)
    end = start + timedelta(days=1)
    put(db, [sample(start, 10), sample(start + timedelta(minutes=1), 15)])
    selected_date = date.isoformat()
    payload = {'activity_date': selected_date, 'label': '  Production forge  ', 'quantity': 2, 'unit': 'pièces'}
    headers = {'X-Admin-Key': db.admin_secret()}
    params = {'start_date': selected_date, 'end_date': selected_date}
    assert analytics.report('live', start, end)['production_sec'] is None
    with TestClient(app) as client:
        assert client.get('/api/activities').json() == {'activities': []}
        assert client.post('/api/activities', json=payload).status_code == 403
        assert client.post('/api/activities', json=dict(payload, quantity=0), headers=headers).status_code == 422
        assert client.post('/api/activities', json=dict(payload, unit='  '), headers=headers).status_code == 422
        one = client.post('/api/activities', json=payload, headers=headers)
        assert one.status_code == 201
        row = one.json()
        assert row['label'] == 'Production forge' and row['created_at'].endswith('+00:00')
        two = client.post('/api/activities', json=dict(payload, quantity=3), headers=headers).json()
        tomorrow = (date + timedelta(days=1)).isoformat()
        outside = client.post('/api/activities', json=dict(payload, activity_date=tomorrow), headers=headers).json()
        assert [item['id'] for item in client.get('/api/activities', params=params).json()['activities']] == [row['id'], two['id']]
        assert [item['id'] for item in client.get('/api/activities', params={'start_date': tomorrow}).json()['activities']] == [outside['id']]
        assert client.get('/api/activities', params={'start_date': tomorrow, 'end_date': selected_date}).status_code == 422

        current = client.get('/api/report', params={**params, 'mode': 'live'}).json()['production_sec']
        assert current['available'] and current['unit'] == 'pièces' and current['entries_count'] == 2
        assert D(current['total_quantity']) == 5 and D(current['energy_per_unit']) == 1
        removed = client.delete(f"/api/activities/{row['id']}", headers=headers)
        assert removed.status_code == 204 and removed.content == b''
        updated = analytics.report('live', start, end)['production_sec']
        assert updated['entries_count'] == 1 and updated['energy_per_unit'] == D(5)/3
        other = client.post('/api/activities', json=dict(payload, unit='kg'), headers=headers).json()
        assert analytics.report('live', start, end)['production_sec']['available'] is False
        assert analytics.report('demo', start, end)['production_sec'] is None
        unrelated = analytics.report('live', end, end + timedelta(days=1))['production_sec']
        assert unrelated['available'] is False and 'Aucun intervalle' in unrelated['reason']
        assert client.delete(f"/api/activities/{row['id']}", headers=headers).status_code == 404
        assert client.delete(f"/api/activities/{other['id']}").status_code == 403
        assert client.delete('/api/activities/9223372036854775808', headers=headers).status_code == 404

    monkeypatch.setattr(main, 'LAN_INTERFACE', ipaddress.IPv4Interface('200.200.200.161/24'))
    with TestClient(app, base_url='http://200.200.200.161', client=('200.200.200.120', 9876)) as lan:
        assert lan.get('/api/activities').status_code == 200
        assert lan.post('/api/activities', headers=headers, json=payload).status_code == 403
        assert lan.delete(f"/api/activities/{other['id']}", headers=headers).status_code == 403


def test_insight_ranking_prioritizes_severity_then_annual_savings():
    candidates = [
        {'id': 'A', 'severity': 'info', 'estimated_annual_savings_mad': 9000},
        {'id': 'B', 'severity': 'warning', 'estimated_annual_savings_mad': None},
        {'id': 'C', 'severity': 'warning', 'estimated_annual_savings_mad': 5},
        {'id': 'D', 'severity': 'critical', 'estimated_annual_savings_mad': None},
        {'id': 'E', 'severity': 'warning', 'estimated_annual_savings_mad': 15},
    ]
    assert [item['id'] for item in analytics.ranked_insights(candidates)] == ['D', 'E', 'C', 'B', 'A']
