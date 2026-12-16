"""PV monitoring: parsing, integration, tariff split, fleet anomalies, calibration,
provenance rules, backfill idempotency, MQTT protocol and zero billing regression."""
import json
import socket
import struct
import threading
import time
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import analytics, pdf, pv, pv_backfill, pv_mqtt
from app.engine import CASA, UTC, D
from test_performance_parity import exact, put, readings

PV_SAMPLE = b'[1.86,1.91,1.96,2.05,1.97,1.96,1.86,1.86,1.81,1.96]'


def local(*args):
    return datetime(*args, tzinfo=CASA).astimezone(UTC)


def row(ts, kw, source='mqtt_live', interval=60, campus=None, energy=None):
    return {'timestamp': ts.astimezone(UTC).replace(microsecond=0).isoformat(), 'forge_pv_kw': kw,
            'campus_avg_pv_kw': campus, 'campus_total_pv_kw': None, 'active_inverters': None,
            'energy_kwh': kw * interval / 3600 if energy is None else energy, 'source': source,
            'quality': 'ok', 'interval_s': interval}


@pytest.fixture
def pvdb(db):
    pv.init_db()
    pv.clear_cache()
    return db


# ------------------------------------------------------------ parsing ----

def test_pv_array_index_9_and_campus_average():
    sample = pv.parse_payload(PV_SAMPLE, 'array_index', 9)
    assert sample['forge_pv_kw'] == pytest.approx(1.96)
    others = [1.86, 1.91, 1.96, 2.05, 1.97, 1.96, 1.86, 1.86, 1.81]
    assert sample['campus_avg_pv_kw'] == pytest.approx(sum(others) / 9)
    assert sample['campus_total_pv_kw'] == pytest.approx(19.2)
    assert sample['active_inverters'] == 10
    night = pv.parse_payload('[0,0,0,0,0,0,0,0.005,-0.02,0]', 'array_index', 9)
    assert night['forge_pv_kw'] == 0 and night['active_inverters'] == 0 and night['campus_avg_pv_kw'] == pytest.approx(0.005 / 9)


def test_float_and_json_key_modes():
    assert pv.parse_payload(b'3.25', 'float')['forge_pv_kw'] == 3.25
    assert pv.parse_payload(b'-0.4', 'float')['forge_pv_kw'] == 0
    assert pv.parse_payload(b'{"kw": 2.5}', 'json_key', key='kw')['forge_pv_kw'] == 2.5
    assert pv.parse_payload(b'{"forge": {"kw": 1.5}}', 'json_key', key='forge.kw')['forge_pv_kw'] == 1.5
    for payload, mode in ((b'[1,2]', 'array_index'), (b'"x"', 'float'), (b'{"w":1}', 'json_key'),
                          (b'NaN', 'float'), (b'[1,2,3,4,5,6,7,8,9,true]', 'array_index'), (b'', 'float')):
        with pytest.raises(ValueError):
            pv.parse_payload(payload, mode, 9, 'kw')


# --------------------------------------------------------- integration ----

def test_trapezoidal_energy_and_gaps():
    constant = [(t, 2.0) for t in range(0, 61)]
    assert pv.trapezoid_kwh(constant) == pytest.approx(2 * 60 / 3600)
    ramp = [(t, t / 60 * 3.0) for t in range(0, 61)]           # 0 -> 3 kW in 60 s
    assert pv.trapezoid_kwh(ramp) == pytest.approx(1.5 * 60 / 3600)
    gapped = [(0, 2.0), (1, 2.0), (100, 2.0), (101, 2.0)]       # 99 s hole is not integrated
    assert pv.trapezoid_kwh(gapped) == pytest.approx(2 * 2 / 3600)


def test_minute_aggregator_splits_at_boundaries_and_never_rewrites():
    aggregator = pv.MinuteAggregator()
    base = 1_800_000_000 - 1_800_000_000 % 60                    # a minute boundary
    for t in range(-30, 91):                                     # 1 Hz from m-0:30 to m+1:30
        aggregator.add(base + t + .5, {'forge_pv_kw': 2.0, 'campus_avg_pv_kw': 2.5,
                                       'campus_total_pv_kw': 24.5, 'active_inverters': 10})
    rows = aggregator.flush(base + 60)
    assert [r['timestamp'] for r in rows] == [datetime.fromtimestamp(base - 60, UTC).isoformat(),
                                              datetime.fromtimestamp(base, UTC).isoformat()]
    full = rows[1]
    assert full['energy_kwh'] == pytest.approx(2 * 60 / 3600) and full['quality'] == 'ok'
    assert full['forge_pv_kw'] == pytest.approx(2.0) and full['campus_avg_pv_kw'] == pytest.approx(2.5)
    assert rows[0]['quality'] == 'partial'
    aggregator.add(base + 59, {'forge_pv_kw': 9.0})               # late sample for a written minute
    assert all(m >= base + 60 for m in aggregator.buckets)


# ------------------------------------------------------- tariff split ----

def test_avoided_cost_uses_billing_periods_and_rounding(pvdb):
    tou = pv.TouContext()
    # Demo schedule: HC 00-07, HPL 07-18, HP 18-22, HC 22-24 (local); rates 0.80 / 1.20 / 1.60 HT, VAT 0.
    rows = [row(local(2026, 12, 1, 3, 0), 60, 'imported_real', 60),           # 1 kWh HC
            row(local(2026, 12, 1, 6, 30), 1, 'imported_real', 3600),         # 1 kWh across 07:00
            row(local(2026, 12, 1, 19, 0), 60, 'imported_real', 60)]          # 1 kWh HP
    stats = pv.aggregate(rows, tou)
    lines = pv._lines([stats['tou']['measured']])
    split = pv.period_split(lines)
    assert split == pytest.approx({'HC': 1.5, 'HPL': 0.5, 'HP': 1.0})
    cost = tou.avoided_cost(lines)
    assert cost['total'] == D('1.20') + D('0.60') + D('1.60')


# ---------------------------------------------------- fleet anomalies ----

def test_fleet_anomaly_needs_15_consecutive_live_minutes():
    start = local(2026, 12, 1, 12, 0)
    under = [row(start + timedelta(minutes=i), 0.5, campus=1.0) for i in range(20)]
    events = pv.detect_anomalies(under)
    assert len(events) == 1 and events[0]['minutes'] == 20
    assert events[0]['deficit_pct'] == pytest.approx(50)
    assert pv.detect_anomalies(under[:14]) == []
    assert pv.detect_anomalies([row(start + timedelta(minutes=i), 0.1, campus=0.4) for i in range(30)]) == []
    holed = under[:10] + under[11:]                              # one missing minute breaks the run
    assert pv.detect_anomalies(holed) == []
    ok = [row(start + timedelta(minutes=i), 0.9, campus=1.0) for i in range(30)]   # 10 % below: tolerated
    assert pv.detect_anomalies(ok) == []


# -------------------------------------------------------- calibration ----

def test_model_and_robust_median():
    assert pv_backfill.model_factor(1000, 25) == pytest.approx(1 - 0.004 * 25)   # T_cell = 50 °C
    assert pv_backfill.model_factor(500, 5) == pytest.approx(0.5)               # T_cell = 17.5 °C
    assert pv_backfill.model_factor(0, 20) == 0
    k, kept = pv_backfill.robust_median([3.1, 3.0, 3.2, 2.9, 3.05, 40.0])
    assert k == pytest.approx(3.05) and kept == 5


def fake_weather(g_day=600.0, temperature=15.0):
    """Open-Meteo stand-in: clear-sky-like bell between 08:00 and 17:00 UTC."""
    def irradiance(hour):
        return max(0.0, g_day * (1 - ((hour - 12.5) / 4.5) ** 2)) if 8 <= hour <= 17 else 0.0

    def fetch(url, params):
        if 'current' in params:
            return {'current': {'time': '2026-12-10T12:00', 'global_tilted_irradiance': irradiance(12.5),
                                'temperature_2m': temperature}}
        first, last = date.fromisoformat(params['start_date']), date.fromisoformat(params['end_date'])
        step = timedelta(minutes=15) if 'minutely_15' in params else timedelta(hours=1)
        times, values, temps = [], [], []
        cursor = datetime(first.year, first.month, first.day)
        while cursor < datetime(last.year, last.month, last.day) + timedelta(days=1):
            middle = cursor - step / 2                             # mean over the preceding interval
            times.append(cursor.strftime('%Y-%m-%dT%H:%M'))
            values.append(irradiance(middle.hour + middle.minute / 60))
            temps.append(temperature)
            cursor += step
        block = {'time': times, 'global_tilted_irradiance': values, 'temperature_2m': temps,
                 'shortwave_radiation': values, 'direct_radiation': values, 'diffuse_radiation': values}
        return {'minutely_15': block} if 'minutely_15' in params else {'hourly': block}
    return fetch, irradiance


def live_day(day_start, k_true, irradiance, temperature=15.0, campus_factor=1.0):
    rows = []
    for minute in range(24 * 60):
        t = day_start + timedelta(minutes=minute)
        hour = t.hour + t.minute / 60 + 1 / 120
        kw = k_true * pv_backfill.model_factor(irradiance(hour), temperature)
        rows.append(row(t, kw, campus=kw * campus_factor))
    return rows


def test_calibration_recovers_effective_kwp_from_live_quarters(pvdb):
    fetch, irradiance = fake_weather()
    day = datetime(2026, 12, 9, tzinfo=UTC)
    pv.write_rows(live_day(day, 3.2, irradiance))
    result = pv_backfill.calibrate(fetch=fetch, now=day + timedelta(days=1))
    assert result['mode'] == 'calibrated' and result['method'] == 'median_live_quarter_hours'
    assert result['k_eff_kwp'] == pytest.approx(3.2, rel=0.03)
    assert result['calibration_samples'] >= 20


def test_cold_start_bounds_and_default(pvdb):
    fetch, irradiance = fake_weather()
    sample = {'forge_pv_kw': 3.0 * pv_backfill.model_factor(irradiance(12.5), 15.0)}
    result = pv_backfill.calibrate(live_sample=sample, fetch=fetch)
    assert result['mode'] == 'provisional' and result['k_eff_kwp'] == pytest.approx(3.0, rel=1e-3)
    huge = pv_backfill.calibrate(live_sample={'forge_pv_kw': 50.0}, fetch=fetch)
    assert huge['k_eff_kwp'] == 6.0 and huge['cold_start']['bounded']
    night = pv_backfill.calibrate(live_sample={'forge_pv_kw': 0.0}, fetch=fetch)
    assert night['k_eff_kwp'] == 4.0 and night['method'] == 'default'


# ---------------------------------------------------------- provenance ----

def test_estimation_never_overwrites_measured_rows(pvdb):
    t = local(2026, 12, 2, 12, 0)
    pv.write_rows([row(t, 1.5)])
    pv.write_rows([row(t, 9.9, pv.ESTIMATED, 900)])                     # same instant
    pv.write_rows([row(t - timedelta(minutes=5), 9.9, pv.ESTIMATED, 900)])  # overlapping slot
    rows = pv.fetch_rows(t - timedelta(hours=1), t + timedelta(hours=1))
    assert [(r['source'], r['forge_pv_kw']) for r in rows] == [('mqtt_live', 1.5)]
    pv.write_rows([row(t, 7.0, 'imported_real')])                       # another real source cannot replace it
    assert pv.fetch_rows(t, t + timedelta(minutes=1))[0]['source'] == 'mqtt_live'


def test_measured_rows_replace_overlapping_estimates(pvdb):
    t = local(2026, 12, 2, 12, 0)
    pv.write_rows([row(t, 2.0, pv.ESTIMATED, 900), row(t + timedelta(minutes=15), 2.0, pv.ESTIMATED, 900)])
    pv.write_rows([row(t + timedelta(minutes=7), 1.0)])
    rows = pv.fetch_rows(t, t + timedelta(hours=1))
    assert [(r['timestamp'], r['source']) for r in rows] == [
        ((t + timedelta(minutes=7)).isoformat(), 'mqtt_live'), ((t + timedelta(minutes=15)).isoformat(), pv.ESTIMATED)]


def test_backfill_fills_only_before_live_start_and_is_idempotent(pvdb, monkeypatch):
    fetch, irradiance = fake_weather()
    today = datetime.now(CASA).date()
    start_day = today - timedelta(days=4)
    pv.save_settings(pv.PvSettings.model_validate({**pv.get_settings(), 'pv_backfill_start': start_day.isoformat()}))
    live_start = pv.local_day_bounds(today - timedelta(days=1))[0]
    pv.write_rows(live_day(live_start, 3.0, irradiance))                 # one full live day
    now = live_start + timedelta(days=1, hours=2)
    first = pv_backfill.run_backfill(recalibrate=True, fetch=fetch, now=now)
    assert first['k_eff_kwp'] == pytest.approx(3.0, rel=0.03)
    # Three days before the live start, plus the 2 h outage after the live day (> 30 min).
    assert first['slots_written'] == 3 * 96 + 8
    with pvdb.connect() as con:
        counts = dict(con.execute('SELECT source, COUNT(*) FROM pv_readings GROUP BY source').fetchall())
        assert counts == {'mqtt_live': 1440, pv.ESTIMATED: 3 * 96 + 8}
        assert con.execute("SELECT COUNT(*) FROM pv_readings WHERE source=? AND timestamp>=? AND timestamp<?",
                           (pv.ESTIMATED, live_start.isoformat(), (live_start + timedelta(days=1)).isoformat())).fetchone()[0] == 0
    second = pv_backfill.run_backfill(fetch=fetch, now=now)
    assert second['slots_written'] == 0 and second['estimated_kwh'] == pytest.approx(first['estimated_kwh'])
    assert first['measured_kwh'] > 0 and first['estimated_kwh'] > 0
    days = pv.checkpoints(start_day, today)
    assert days[(today - timedelta(days=1)).isoformat()]['source_summary'] == 'live'
    assert days[start_day.isoformat()]['source_summary'] == 'estimated'
    live_kwh = days[(today - timedelta(days=1)).isoformat()]['pv_kwh']
    assert days[start_day.isoformat()]['pv_kwh'] == pytest.approx(live_kwh, rel=0.05)


def test_backfill_survives_open_meteo_outage(pvdb):
    def offline(url, params):
        raise OSError('réseau indisponible')
    report = pv_backfill.run_backfill(recalibrate=True, fetch=offline, now=datetime.now(UTC))
    assert report['slots_written'] == 0 and report['weather_error']
    assert report['k_eff_kwp'] == 4.0


def test_csv_import_is_real_and_rebuilds_checkpoints(pvdb):
    text = 'timestamp;forge_pv_kw;campus_avg_pv_kw\n2026-12-03 12:00:00;2.0;2.1\n2026-12-03 12:01:00;2.2;2.1\n'
    result = pv_backfill.import_csv(text)
    assert result['rows'] == 2 and result['written'] == 2
    rows = pv.fetch_rows(local(2026, 12, 3), local(2026, 12, 4))
    assert {r['source'] for r in rows} == {'imported_real'}
    assert rows[0]['timestamp'] == local(2026, 12, 3, 12).isoformat()
    assert pv.checkpoints(date(2026, 12, 3), date(2026, 12, 3))['2026-12-03']['measured_kwh'] == pytest.approx((2.0 + 2.2) / 60)
    with pytest.raises(ValueError):
        pv_backfill.import_csv('time;kw\n1;2\n')


# --------------------------------------------------------------- MQTT ----

def test_packet_reader_handles_fragments_and_publish():
    topic = b'campus/pv'
    body = struct.pack('!H', len(topic)) + topic + PV_SAMPLE
    frame = bytes([0x30]) + pv_mqtt._remaining_length(len(body)) + body
    reader = pv_mqtt.PacketReader()
    assert reader.feed(frame[:3]) == []
    packets = reader.feed(frame[3:] + b'\xd0\x00')
    assert packets[0][0] >> 4 == 3 and packets[1][0] >> 4 == 13
    assert pv_mqtt.parse_publish(*packets[0]) == ('campus/pv', PV_SAMPLE, False)
    assert pv_mqtt._remaining_length(321) == b'\xc1\x02'
    assert pv_mqtt.connect_packet('x')[:2] == b'\x10\x0d'


def fake_broker(messages, stop):
    server = socket.socket()
    server.bind(('127.0.0.1', 0))
    server.listen(1)

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.recv(1024)                                          # CONNECT
            conn.sendall(b'\x20\x02\x00\x00')                        # CONNACK accepted
            conn.recv(1024)                                          # SUBSCRIBE
            conn.sendall(b'\x90\x03\x00\x01\x00')                    # SUBACK QoS 0
            topic = b'campus/pv'
            for payload in messages:
                body = struct.pack('!H', len(topic)) + topic + payload
                conn.sendall(bytes([0x30]) + pv_mqtt._remaining_length(len(body)) + body)
                time.sleep(.05)
            stop.wait(5)
        server.close()
    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1]


def test_collector_against_local_broker_and_offline_resilience(pvdb):
    stop = threading.Event()
    port = fake_broker([PV_SAMPLE, b'garbage', PV_SAMPLE], stop)
    collector = pv_mqtt.Collector()
    collector.start({**pv.get_settings(), 'pv_mqtt_host': '127.0.0.1', 'pv_mqtt_port': port})
    for _ in range(100):
        if collector.snapshot()['messages'] >= 2:
            break
        time.sleep(.05)
    snap = collector.snapshot()
    assert snap['status'] == 'live' and snap['forge_pv_kw'] == pytest.approx(1.96)
    campus = (19.2 - 1.96) / 9
    assert snap['fleet_delta_pct'] == pytest.approx((1.96 - campus) / campus * 100)
    assert snap['parse_errors'] == 1
    stop.set()
    collector.stop()
    # Unreachable broker: the collector keeps retrying in the background, never raises.
    closed = socket.socket(); closed.bind(('127.0.0.1', 0)); dead_port = closed.getsockname()[1]; closed.close()
    offline = pv_mqtt.Collector()
    began = time.monotonic()
    offline.start({**pv.get_settings(), 'pv_mqtt_host': '127.0.0.1', 'pv_mqtt_port': dead_port})
    time.sleep(.3)
    assert offline.snapshot()['status'] == 'offline' and offline.snapshot()['collector_running']
    offline.stop()
    assert time.monotonic() - began < 5


# ---------------------------------------------------------------- API ----

def test_pv_api_routes_and_unchanged_live_payload(pvdb):
    with TestClient(app_client()) as client:
        live = client.get('/api/live').json()
        assert set(live) == {'snapshot', 'diagnostics', 'current_period', 'server_time'}
        # No broker in the repository: the PV source is idle (« Non configuré »), never « Hors ligne ».
        assert client.get('/api/live?pv=true').json()['pv']['status'] == 'disabled'
        state = client.get('/api/pv/live').json()
        assert state['status_label'] == 'Non configuré' and state['configured'] is False and state['forge_pv_kw'] is None
        summary = client.get('/api/pv/summary?start_date=2026-12-01&end_date=2026-12-02').json()
        assert summary['pv_kwh'] == 0 and summary['series'] == [] and 'amont du PM5110' in summary['provenance']
        assert client.get('/api/settings').json()['pv']['pv_array_index'] == 9
        assert client.put('/api/settings', json={'pv': {'pv_array_index': 3}}).status_code == 403
        key = {'X-Admin-Key': pvdb.admin_secret()}
        bad = client.put('/api/settings', json={'pv': {'pv_mqtt_topic': 'campus/#'}}, headers=key)
        assert bad.status_code == 422
        saved = client.put('/api/settings', json={'pv': {'pv_mqtt_topic': 'forge_pv', 'pv_parse_mode': 'float'}}, headers=key)
        assert saved.status_code == 200 and saved.json()['pv']['pv_parse_mode'] == 'float'
        assert client.post('/api/pv/backfill').status_code == 403


def test_summary_split_and_coverage_ratio(pvdb):
    start = local(2026, 12, 1)
    put(pvdb, readings(start - timedelta(minutes=5), start + timedelta(days=2)))
    pv.write_rows([row(start + timedelta(hours=10, minutes=i), 3.0, campus=3.0) for i in range(120)])
    pv.write_rows([row(start + timedelta(days=1, hours=10, minutes=15 * i), 2.0, pv.ESTIMATED, 900) for i in range(8)])
    pv.rebuild_all()
    end = start + timedelta(days=2)
    result = pv.summary(start, end)
    assert result['measured_kwh'] == pytest.approx(6.0) and result['estimated_kwh'] == pytest.approx(4.0)
    pm = analytics.report('live', start, end)['energy_kwh']
    assert result['coverage_percent'] == pytest.approx(10.0 / float(pm) * 100)
    assert result['fleet']['health_pct'] == pytest.approx(100)
    measured_only = pv.summary(start, end, include_estimated=False)
    assert measured_only['pv_kwh'] == pytest.approx(6.0)
    assert {p['source'] for p in result['series']} == {'live', 'estimated'}
    assert all(p['source'] == 'live' for p in measured_only['series'])


# ----------------------------------------------------- zero regression ----

def test_billing_report_and_pdf_unchanged_by_pv_data(pvdb):
    from reportlab import rl_config
    start = local(2026, 12, 1)
    end = start + timedelta(days=2)
    put(pvdb, readings(start - timedelta(minutes=5), end))
    analytics.CACHE.clear(); analytics.CHECKPOINTS.clear()
    before = exact(analytics.report('live', start, end))
    rl_config.invariant = 1
    try:
        pdf_before = pdf.make_pdf(json.loads(before), 'FE-TEST')
        pv.write_rows([row(start + timedelta(hours=11, minutes=i), 2.5, campus=2.4) for i in range(300)])
        pv.write_rows([row(start + timedelta(days=1, hours=9, minutes=15 * i), 2.0, pv.ESTIMATED, 900) for i in range(20)])
        pv.rebuild_all()
        analytics.CACHE.clear(); analytics.CHECKPOINTS.clear()
        after = exact(analytics.report('live', start, end))
        assert after == before
        assert pdf.make_pdf(json.loads(after), 'FE-TEST') == pdf_before
        annex = pv.json_safe(pv.summary(start, end, with_series=False))
        with_pv = pdf.make_pdf(json.loads(after), 'FE-TEST', pv=annex)
        assert len(with_pv) > len(pdf_before)
    finally:
        rl_config.invariant = 0
    with pvdb.connect() as con:
        columns = [c[1] for c in con.execute('PRAGMA table_info(readings)')]
    assert columns == ['mode', 'timestamp', 'energy_at', 'imported', 'exported', 'p', 'q', 's', 'pf', 'quality', 'raw',
                       'reactive_imported']


def app_client():
    from app.main import app
    return app


# ------------------------------------------------- polish: CO2 & surplus ----

def test_pv_co2_uses_the_same_tariff_factor_as_consumption(pvdb):
    start = local(2026, 12, 1)
    put(pvdb, readings(start - timedelta(minutes=5), start + timedelta(days=1)))
    pv.write_rows([row(start + timedelta(hours=11, minutes=i), 3.0, campus=3.0) for i in range(60)])
    pv.rebuild_all()
    end = start + timedelta(days=1)
    result = pv.summary(start, end)
    report = analytics.report('live', start, end)
    consumption_factor = float(report['co2_kg']) / float(report['allocated_energy_kwh'])
    assert result['co2_factor_source'] == 'tariff'
    assert result['co2_factor_kg_kwh'] == pytest.approx(0.68) == pytest.approx(consumption_factor)
    assert result['avoided_co2_kg'] == pytest.approx(3.0 * 0.68)
    assert pv.checkpoints(start.date(), start.date())[start.astimezone(CASA).date().isoformat()]['avoided_co2_kg'] == pytest.approx(3.0 * 0.68)
    custom = pv.save_settings(pv.PvSettings.model_validate({**pv.get_settings(), 'pv_co2_factor_kg_kwh': 0.5}))
    assert custom['pv_co2_factor_kg_kwh'] == 0.5
    assert pv.summary(start, end)['avoided_co2_kg'] == pytest.approx(1.5)


def test_former_pv_default_migrates_to_shared_factor(db):
    with db.connect() as con:
        con.execute('CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)')
        con.execute("INSERT INTO app_settings VALUES('pv_co2_factor_kg_kwh','0.65','x')")
    pv._schema_ready.discard(str(db.DB))
    pv.init_db()
    assert pv.get_settings()['pv_co2_factor_kg_kwh'] is None
    pv.save_settings(pv.PvSettings.model_validate({**pv.get_settings(), 'pv_co2_factor_kg_kwh': 0.65}))
    pv._schema_ready.discard(str(db.DB))
    pv.init_db()                                     # Runs once: a later explicit choice is kept.
    assert pv.get_settings()['pv_co2_factor_kg_kwh'] == 0.65


def test_surplus_when_pv_exceeds_workshop_consumption(pvdb):
    start = local(2026, 12, 1)
    put(pvdb, readings(start - timedelta(minutes=5), start + timedelta(hours=2)))   # ~ night load only
    end = start + timedelta(days=1)
    pm = float(analytics.report('live', start, end)['energy_kwh'])
    pv.write_rows([row(start + timedelta(hours=10), 0, 'imported_real', 3600, energy=pm + 25.0)])
    pv.rebuild_all()
    result = pv.summary(start, end)
    assert result['net_producer'] and result['surplus_kwh'] == pytest.approx(25.0)
    assert result['coverage_percent'] > 100
