"""Wave 3: water flowmeter collector, leak watchdog, MNF history, unified alert center and push dispatcher.

Every test runs on a temporary database; no network thread starts (ENERGY_WATER_COLLECTOR=0,
ENERGY_ALERT_DISPATCHER=0) and every outbound request goes through a mocked transport.
"""
import hashlib
import hmac
import json
import socket
import sqlite3
import struct
import threading
import time
from datetime import datetime, timedelta
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from app import alerts, engineering, ml_engine, pv, pv_mqtt, store, water_mqtt
from app.engine import CASA, UTC

MINUTE = timedelta(minutes=1)
TOKEN = '123456789:AAHfakeTokenForTests_abcdefghijklmnop'
CALM = {'status': 'ok', 'cpu_temp_c': 48.0, 'ram_used_pct': 41.0, 'disk_used_pct': 37.0, 'pm5110_age_s': 12.0,
        'pm5110_last_utc': None}


@pytest.fixture
def wdb(db, monkeypatch):
    pv.init_db()
    ml_engine.init_db()
    water_mqtt.init_db()
    alerts.init_db()
    water_mqtt.clear_cache()
    alerts.clear_cache()
    monkeypatch.setattr(engineering, 'system_health', lambda: dict(CALM))   # Host-independent system domain.
    monkeypatch.setattr(water_mqtt, 'COLLECTOR', water_mqtt.WaterCollector())
    monkeypatch.setattr(alerts, 'TRANSPORT', forbidden_transport)
    yield db
    water_mqtt.clear_cache()
    alerts.clear_cache()


def forbidden_transport(*_args, **_kwargs):
    raise AssertionError('Aucun trafic sortant ne doit partir sans activation explicite.')


class Always:
    """Calendar stub: every minute is « hors exploitation » (night watchdog testable at any hour)."""

    def __init__(self, closed=True):
        self.value = closed

    def closed(self, _instant):
        return self.value


def local(day_offset, hour, minute=0):
    """A Tuesday (operating day) at the given Casablanca time, ``day_offset`` weeks back."""
    today = datetime.now(CASA).date()
    tuesday = today - timedelta(days=(today.weekday() - 1) % 7 + 7 * day_offset)
    return datetime(tuesday.year, tuesday.month, tuesday.day, hour, minute, tzinfo=CASA).astimezone(UTC)


def put_water(db, rows, campus=10.0):
    """rows: (instant, flow L/min), one closed minute each."""
    with db.connect() as con:
        con.executemany('INSERT INTO water_readings (timestamp, flow_l_min, max_flow_l_min, volume_l, campus_total_l_min, '
                        "sample_count, source) VALUES (?,?,?,?,?,6,'mqtt_live')",
                        [(t.replace(second=0, microsecond=0).isoformat(), f, f, f, campus) for t, f in rows])
    water_mqtt.clear_cache()
    alerts.clear_cache()


def measurement_digest(db):
    digest = hashlib.sha256()
    with db.connect() as con:
        for table in ('readings', 'pv_readings', 'pv_daily_checkpoints', 'tariff_versions', 'invoices'):
            for row in con.execute(f'SELECT * FROM {table} ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def settings(**overrides):
    return {**water_mqtt.DEFAULT_SETTINGS, **overrides}


# ------------------------------------------------------------- parsing ----

def test_array_index_and_json_keys_parsing():
    sample = water_mqtt.parse_payload(b'[0, 0.8, 0, 0, 0.22, 0, 0, 0.33, 0, 5.38, 0.17, 0, 0.55]')
    assert sample == {'flow_l_min': 0.22, 'campus_total_l_min': pytest.approx(7.45)}
    assert water_mqtt.parse_payload('[0,0,0,0,4.59,1]')['flow_l_min'] == 4.59
    keyed = json.dumps({'date': '2026-12-15 10:31:00', 'unite': 'L/min', 'flow_other': 1.5, 'flow_1': 0.4, 'flow_2': 0.1})
    parsed = water_mqtt.parse_payload(keyed, 'json_keys', 4, ['flow_1', 'flow_2'])
    assert parsed == {'flow_l_min': pytest.approx(0.5), 'campus_total_l_min': pytest.approx(2.0)}
    # Invalid campus elements are skipped from the total, never from the Forge channel.
    assert water_mqtt.parse_payload('[1, -3, "x", null, 2]', 'array_index', 4)['campus_total_l_min'] == 3.0


@pytest.mark.parametrize('payload, mode', [
    (b'[0, 0, 0, 0, NaN]', 'array_index'), (b'[0, 0, 0, 0, -0.5]', 'array_index'),
    (b'[0, 0, 0, 0, Infinity]', 'array_index'), (b'[0, 0, 0]', 'array_index'), (b'[0,0,0,0,true]', 'array_index'),
    (b'{"flow_1": 0.2}', 'array_index'), (b'not json', 'array_index'), (b'', 'array_index'),
    (b'\xff\xfe', 'array_index'), (b'[' * 5000 + b']' * 5000, 'array_index'),
    (b'{"flow_1": 0.2}', 'json_keys'), (b'{"flow_1": -1, "flow_2": 0}', 'json_keys'), (b'[1,2]', 'json_keys'),
])
def test_malformed_negative_or_nan_payloads_are_counted_not_crashing(wdb, payload, mode):
    collector = water_mqtt.WaterCollector()
    collector.settings = settings(parse_mode=mode)
    assert collector.on_message(payload, time.time()) is False
    assert collector.state['parse_errors'] == 1 and collector.state['messages'] == 0
    assert collector.aggregator.buckets == {}
    assert collector.on_message(b'[0,0,0,0,1.25]' if mode == 'array_index' else b'{"flow_1":1,"flow_2":0.25}',
                                time.time()) is True
    assert collector.state['flow_l_min'] == 1.25


def test_settings_validation_and_defaults():
    # Neutral defaults: no broker in the repository; topic and index are placeholders (see .env.example).
    assert water_mqtt.DEFAULT_SETTINGS['array_index'] == 4 and water_mqtt.DEFAULT_SETTINGS['topic'] == 'campus/water'
    assert water_mqtt.DEFAULT_SETTINGS['enabled'] is True and water_mqtt.DEFAULT_SETTINGS['host'] == ''
    assert water_mqtt.DEFAULT_SETTINGS['json_keys'] == ['flow_1', 'flow_2']
    assert water_mqtt.WaterSettings(host='mqtt.example.local').host == 'mqtt.example.local'
    for bad in ({'topic': 'campus/water/#'}, {'host': 'bad host'}, {'json_keys': []}, {'json_keys': ['a b']},
                {'night_leak_threshold_l_min': 0}, {'port': 70000}, {'parse_mode': 'float'}, {'unknown': 1}):
        with pytest.raises(ValueError):
            water_mqtt.WaterSettings.model_validate({**water_mqtt.DEFAULT_SETTINGS, **bad})


# ------------------------------------------------- minute aggregation ----

def test_one_minute_buckets_integrate_volume_and_write_only_water_readings(wdb):
    before = measurement_digest(wdb)
    aggregator = water_mqtt.WaterAggregator()
    start = 1_800_000_000.0 - 1_800_000_000.0 % 60
    for second in range(0, 120, 5):              # 2 L/min for two full minutes, then silence.
        aggregator.add(start + second, 2.0, 12.0)
    aggregator.add(start + 120, 0.0, 10.0)
    rows = aggregator.flush(start + 300)
    assert [r['volume_l'] for r in rows[:2]] == [2.0, 2.0]
    assert rows[0]['flow_l_min'] == 2.0 and rows[0]['max_flow_l_min'] == 2.0 and rows[0]['sample_count'] == 12
    assert rows[0]['campus_total_l_min'] == 12.0 and rows[0]['source'] == 'mqtt_live'
    assert sum(r['volume_l'] for r in rows) == pytest.approx(4.0)
    assert aggregator.flush(start + 300) == []            # Nothing is written twice.
    written, elapsed = water_mqtt.write_rows(rows)
    assert written == len(rows) and elapsed < 20
    with wdb.connect() as con:
        assert con.execute('SELECT COUNT(*) FROM water_readings').fetchone()[0] == len(rows)
    assert measurement_digest(wdb) == before


def test_partial_minute_rewritten_after_restart_keeps_the_most_complete_bucket(wdb):
    t = datetime(2026, 12, 15, 10, 30, tzinfo=UTC)
    base = {'timestamp': t.isoformat(), 'campus_total_l_min': None, 'source': 'mqtt_live'}
    water_mqtt.write_rows([{**base, 'flow_l_min': 1.0, 'max_flow_l_min': 1.0, 'volume_l': 0.2, 'sample_count': 2}])
    water_mqtt.write_rows([{**base, 'flow_l_min': 1.0, 'max_flow_l_min': 1.2, 'volume_l': 0.9, 'sample_count': 9}])
    water_mqtt.write_rows([{**base, 'flow_l_min': 1.0, 'max_flow_l_min': 1.0, 'volume_l': 0.1, 'sample_count': 1}])
    with wdb.connect() as con:
        assert [tuple(r) for r in con.execute('SELECT volume_l, sample_count FROM water_readings')] == [(0.9, 9)]


def test_retained_message_is_shown_but_never_integrated(wdb):
    collector = water_mqtt.WaterCollector()
    collector.settings = settings()
    collector.on_message(b'[0,0,0,0,3.5,1]', time.time(), retained=True)
    assert collector.state['flow_l_min'] == 3.5 and collector.aggregator.buckets == {}


# ------------------------------------------------------ leak watchdog ----

def minutes_at(start, flows):
    return [(start + i * MINUTE, flow) for i, flow in enumerate(flows)]


def test_two_minute_tap_flush_at_night_does_not_alert_but_fifteen_minutes_does():
    calendar = water_mqtt.Calendar([])
    night = local(1, 2)
    flush = minutes_at(night, [0, 0, 6.0, 6.0, 0, 0, 0])
    state = water_mqtt.watchdog(flush, settings(), calendar, now=flush[-1][0] + MINUTE)
    assert state['status'] == 'ok' and not state['active']
    leak = minutes_at(night, [0.25] * 15)
    state = water_mqtt.watchdog(leak, settings(), calendar, now=leak[-1][0] + MINUTE + timedelta(seconds=20))
    assert state['status'] == 'leak' and state['active']
    episode = state['night_leak']
    assert episode['minutes'] == 15 and episode['rate_l_h'] == 15.0
    assert episode['projected_m3_month'] == pytest.approx(0.25 * 60 * 24 * 30 / 1000)
    assert episode['projected_mad_month'] == pytest.approx(episode['projected_m3_month'] * 12.0, abs=0.01)
    almost = minutes_at(night, [0.25] * 14)
    state = water_mqtt.watchdog(almost, settings(), calendar, now=almost[-1][0] + MINUTE)
    assert state['status'] == 'watching' and state['running_minutes']['night_leak'] == 14 and not state['active']
    # A single missing minute breaks the run: a leak must be continuous.
    broken = minutes_at(night, [0.25] * 8) + minutes_at(night + 9 * MINUTE, [0.25] * 8)
    assert not water_mqtt.watchdog(broken, settings(), calendar, now=broken[-1][0] + MINUTE)['active']


def test_daytime_flow_below_burst_threshold_is_not_a_night_leak_and_burst_triggers():
    calendar = water_mqtt.Calendar([])           # Default operating days: Monday to Friday.
    day = local(1, 10)
    usage = minutes_at(day, [3.0] * 90)
    state = water_mqtt.watchdog(usage, settings(), calendar, now=usage[-1][0] + MINUTE)
    assert state['status'] == 'ok' and not state['night_leak'] and not state['burst']
    burst = minutes_at(day, [0.5, 18.0, 19.5, 21.0, 20.0])
    state = water_mqtt.watchdog(burst, settings(), calendar, now=burst[-1][0] + MINUTE)
    assert state['status'] == 'burst' and state['burst']['minutes'] == 4 and state['burst']['peak_flow_l_min'] == 21.0
    # The same low flow on a Sunday afternoon is « hors exploitation ».
    sunday = local(1, 15) + timedelta(days=5)
    weekend = minutes_at(sunday, [0.3] * 20)
    assert water_mqtt.watchdog(weekend, settings(), calendar, now=weekend[-1][0] + MINUTE)['status'] == 'leak'
    # An old episode is history, not a live alarm.
    assert not water_mqtt.watchdog(burst, settings(), calendar, now=burst[-1][0] + timedelta(minutes=30))['active']


def test_history_hourly_volumes_mnf_cost_and_episodes(wdb):
    first = local(1, 0)
    rows = []
    for minute in range(3 * 24 * 60):
        t = first + minute * MINUTE
        hour = t.astimezone(CASA).hour
        rows.append((t, 0.3 if hour < 7 or hour >= 20 else 2.0))
    put_water(wdb, rows)
    now = first + timedelta(days=3)
    result = water_mqtt.history(7, now=now)
    total = sum(f for _, f in rows)
    assert result['volume_l'] == pytest.approx(total, abs=0.5)
    assert result['cost_mad'] == pytest.approx(total / 1000 * 12.0, abs=0.01)
    assert result['resolution'] == 'hour' and result['measured_minutes'] == len(rows)
    assert result['nights'] and all(n['mnf_l_min'] == pytest.approx(0.3) and n['above_threshold'] for n in result['nights'])
    assert result['mnf_l_min'] == pytest.approx(0.3)
    assert any(e['kind'] == 'night_leak' for e in result['episodes'])
    assert result['collection_started_utc'] == first.isoformat()
    daily = water_mqtt.history(30, now=now)
    assert daily['resolution'] == 'day' and len(daily['series']) in (3, 4)
    assert sum(p['volume_l'] for p in daily['series']) == pytest.approx(total, abs=1)


def test_water_api_live_history_and_admin_settings(wdb, monkeypatch):
    from app.main import app
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    put_water(wdb, [(now - (6 - i) * MINUTE, f) for i, f in enumerate([0.5, 18, 19, 20, 21, 22])])
    with TestClient(app) as client:
        live = client.get('/api/water/live').json()
        assert live['leak_watchdog']['status'] == 'burst' and live['leak_watchdog']['burst']['minutes'] == 5
        assert live['source']['label'] == 'campus/water[4] · broker non configuré'
        assert live['status'] == 'disabled' and live['status_label'] == 'Non configuré' and live['configured'] is False
        assert live['today_volume_l'] >= 0 and 'indicatif' in live['tariff_note']
        assert client.get('/api/water/history?days=61').status_code == 422
        assert client.get('/api/water/history?days=1').status_code == 200
        assert client.put('/api/water/settings', json={'water': {'burst_threshold_l_min': 30}}).status_code == 403
        key = {'X-Admin-Key': wdb.admin_secret()}
        assert client.put('/api/water/settings', json={'water': {'topic': 'campus/water/#'}}, headers=key).status_code == 422
        saved = client.put('/api/water/settings', json={'water': {'burst_threshold_l_min': 30}}, headers=key).json()
        assert saved['water']['burst_threshold_l_min'] == 30 and saved['collector_reloaded'] is False
        assert client.get('/api/water/live').json()['leak_watchdog']['burst'] is None   # 30 L/min threshold now.
        assert client.get('/api/water/settings').json()['water']['burst_threshold_l_min'] == 30
        assert client.get('/api/settings').json().keys() == {'pv'}        # Existing payload unchanged.


# -------------------------------------------------------- alert center ----

def put_anomaly(db, fingerprint, severity='warning', acknowledged=0, hours_ago=3, detected_hours_ago=1):
    now = datetime.now(UTC)
    with db.connect() as con:
        con.execute('INSERT INTO ai_anomalies (fingerprint, detected_at, start_utc, end_utc, category, severity, title, '
                    'detail, metric_value, baseline_value, acknowledged) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (fingerprint, (now - timedelta(hours=detected_hours_ago)).isoformat(),
                     (now - timedelta(hours=hours_ago)).isoformat(), (now - timedelta(hours=hours_ago - 1)).isoformat(),
                     'power_surge', severity, 'Pointe inhabituelle', '5,65 kW contre 1,80 kW en heure active', 5.65, 1.8,
                     acknowledged))
    alerts.clear_cache()


def test_unified_feed_aggregates_sorts_and_syncs_ai_acknowledgement(wdb, monkeypatch):
    from app.main import app
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    put_water(wdb, [(now - (5 - i) * MINUTE, 25.0) for i in range(5)])
    put_anomaly(wdb, 'a' * 24)
    put_anomaly(wdb, 'b' * 24, acknowledged=1)
    monkeypatch.setattr(engineering, 'system_health', lambda: {**CALM, 'cpu_temp_c': 77.5})
    snapshot = pv_mqtt.COLLECTOR.snapshot()
    monkeypatch.setattr(pv_mqtt.COLLECTOR, 'snapshot', lambda: {**snapshot, 'fleet_delta_pct': -40.0,
                        'anomaly': {'consecutive_minutes': 20, 'alert': True, 'rule': 'Forge > 15 % sous la moyenne'}})
    with wdb.connect() as con:
        con.execute("INSERT INTO ai_cache(key, computed_at, payload_json) VALUES('pv_soiling', ?, ?)",
                    (now.isoformat(), json.dumps({'status': 'soiling_probable', 'message': 'Ratio de pairs en baisse.',
                                                  'soiling': {'lost_mad_month': 85.0}})))
    with TestClient(app) as client:
        feed = client.get('/api/alerts').json()
        domains = [a['domain'] for a in feed['alerts']]
        assert feed['alerts'][0]['domain'] == 'water' and feed['alerts'][0]['severity'] == 'critical'
        assert [a['severity'] for a in feed['alerts']] == sorted([a['severity'] for a in feed['alerts']],
                                                               key=lambda s: -alerts.RANK[s])
        assert set(domains) == {'water', 'ai', 'pv', 'system'}
        assert feed['by_domain'] == {'water': 1, 'ai': 1, 'pv': 2, 'system': 1}
        assert feed['active_count'] == 5 and feed['critical_count'] == 1 and feed['warning_count'] == 4
        ai = next(a for a in feed['alerts'] if a['domain'] == 'ai')
        assert ai['fingerprint'] == 'a' * 24 and ai['page'] == 'ai' and ai['ai_anomaly_id'] > 0
        assert {a['page'] for a in feed['alerts']} == {'water', 'ai', 'solar', 'electrical'}
        assert all({'fingerprint', 'domain', 'severity', 'title', 'detail', 'started_at', 'page', 'acknowledged'}
                   <= a.keys() for a in feed['alerts'])
        assert feed['dispatcher_status']['enabled'] is False
        # Acknowledging through the alert center updates the AI source of truth.
        assert client.post('/api/alerts/' + 'a' * 24 + '/ack').status_code == 403
        key = {'X-Admin-Key': wdb.admin_secret()}
        result = client.post('/api/alerts/' + 'a' * 24 + '/ack', headers=key).json()
        assert result['domain'] == 'ai' and result['acknowledged']
        events = client.get('/api/ai/anomalies').json()['events']
        assert next(e for e in events if e['fingerprint'] == 'a' * 24)['acknowledged'] is True
        # Non-AI acknowledgement: kept visible, flagged, and no longer counted as active.
        water = next(a for a in client.get('/api/alerts').json()['alerts'] if a['domain'] == 'water')
        from urllib.parse import quote
        assert client.post('/api/alerts/' + quote(water['fingerprint'], safe='') + '/ack', headers=key).json()['domain'] == 'water'
        after = client.get('/api/alerts').json()
        assert after['active_count'] == 3 and after['critical_count'] == 0
        assert next(a for a in after['alerts'] if a['domain'] == 'water')['acknowledged'] is True
        assert after['alerts'][-1]['acknowledged'] is True                  # Acknowledged alerts sink to the bottom.
        assert client.post('/api/alerts/water:unknown:x/ack', headers=key).status_code == 404
        assert client.post('/api/alerts/' + quote('bad fp!', safe='') + '/ack', headers=key).status_code == 404
    with wdb.connect() as con:
        assert con.execute('SELECT COUNT(*) FROM alert_acks').fetchone()[0] == 1


def test_feed_deduplicates_and_isolates_a_failing_domain(wdb, monkeypatch):
    now = datetime.now(UTC).isoformat()
    twice = alerts.alert('system:x:1', 'system', 'warning', 'Doublon', 'détail', now)

    def broken(_now):
        raise RuntimeError('capteur')
    monkeypatch.setattr(alerts, 'BUILDERS', (('system', lambda _now: [twice, dict(twice)]), ('pv', broken)))
    feed = alerts.collect()
    assert [a['fingerprint'] for a in feed['alerts']] == ['system:x:1']
    assert feed['errors'] == [{'domain': 'pv', 'error': 'RuntimeError'}]


def test_offline_streams_raise_warnings_only_when_monitored(wdb, monkeypatch):
    assert not [a for a in alerts.collect()['alerts'] if 'offline' in a['fingerprint']]   # Opt-out: silent.
    monkeypatch.setattr(water_mqtt, 'collector_enabled', lambda: True)
    monkeypatch.setattr(pv_mqtt, 'collector_enabled', lambda: True)
    monkeypatch.setattr(engineering, 'PROCESS_STARTED', time.time() - 3600)
    # A configured broker is required: an unconfigured source is idle, never « offline ».
    monkeypatch.setattr(water_mqtt.COLLECTOR, 'settings', {**water_mqtt.DEFAULT_SETTINGS, 'host': 'mqtt.example.local'})
    monkeypatch.setattr(pv_mqtt.COLLECTOR, 'settings', {**pv_mqtt.pv.DEFAULT_SETTINGS, 'pv_mqtt_host': 'mqtt.example.local'})
    water_mqtt.clear_cache()
    offline = {a['fingerprint'].split(':')[0]: a for a in alerts.collect()['alerts'] if ':offline:' in a['fingerprint']}
    assert set(offline) == {'water', 'pv'} and all(a['severity'] == 'warning' for a in offline.values())
    assert 'aveugle' in offline['water']['detail'] and 'facturation PM5110' in offline['pv']['detail']


def test_system_thresholds_follow_wave1_badges(wdb, monkeypatch):
    monkeypatch.setattr(engineering, 'system_health', lambda: {**CALM, 'ram_used_pct': 96.0, 'disk_used_pct': 86.0,
                                                              'pm5110_age_s': 400.0, 'pm5110_last_utc': '2026-12-15T09:00:00+00:00'})
    found = {a['fingerprint'].split(':')[1]: a['severity'] for a in alerts.collect()['alerts']}
    assert found == {'ram_used_pct': 'critical', 'disk_used_pct': 'warning', 'pm5110_stale': 'warning'}


# ------------------------------------------------------------ settings ----

def test_secrets_are_write_only_and_masked(wdb):
    from app.main import app
    with TestClient(app) as client:
        key = {'X-Admin-Key': wdb.admin_secret()}
        defaults = client.get('/api/alerts/settings').json()['alerts']
        assert defaults['enabled'] is False and defaults['telegram_enabled'] is False and defaults['webhook_enabled'] is False
        assert defaults['cooldown_minutes'] == 360
        body = {'alerts': {'telegram_bot_token': TOKEN, 'telegram_chat_id': '-1001234567890', 'telegram_enabled': True,
                           'webhook_url': 'https://hooks.example.com/forge/s3cr3t-path', 'webhook_secret': 'hmac-secret-42',
                           'webhook_enabled': True, 'enabled': True, 'min_severity': 'warning'}}
        assert client.put('/api/alerts/settings', json=body).status_code == 403
        saved = client.put('/api/alerts/settings', json=body, headers=key)
        assert saved.status_code == 200
        for response in (saved, client.get('/api/alerts/settings'), client.get('/api/alerts'),
                         client.get('/api/alerts/dispatches')):
            text = response.text
            assert TOKEN not in text and 'hmac-secret-42' not in text and 's3cr3t-path' not in text
        public = client.get('/api/alerts/settings').json()['alerts']
        assert public['telegram_bot_token_configured'] and public['telegram_bot_token_preview'] == '••••••mnop'
        assert public['webhook_url_preview'] == 'https://hooks.example.com/…' and public['webhook_secret_configured']
        # Omitted / null secrets are kept; '' erases them.
        client.put('/api/alerts/settings', json={'alerts': {'cooldown_minutes': 60, 'telegram_bot_token': None}}, headers=key)
        assert alerts.stored_settings()['telegram_bot_token'] == TOKEN
        assert client.put('/api/alerts/settings', json={'alerts': {'telegram_bot_token': ''}}, headers=key).status_code == 422
        client.put('/api/alerts/settings', json={'alerts': {'telegram_enabled': False, 'telegram_bot_token': ''}}, headers=key)
        assert alerts.stored_settings()['telegram_bot_token'] is None
        for bad in ({'webhook_url': 'http://hooks.example.com/x'}, {'webhook_url': 'https://127.0.0.1/x'},
                    {'webhook_url': 'https://10.1.2.3/x'}, {'webhook_url': 'https://localhost/x'},
                    {'webhook_url': 'https://user:pw@hooks.example.com/x'}, {'webhook_url': 'https://[::1]/x'},
                    {'webhook_url': 'https://forge.local/x'}, {'webhook_url': 'https://169.254.169.254/latest'},
                    {'telegram_bot_token': 'nope'}, {'telegram_chat_id': 'abc def'}, {'min_severity': 'info'},
                    {'cooldown_minutes': 1}, {'unknown': True}):
            assert client.put('/api/alerts/settings', json={'alerts': bad}, headers=key).status_code == 422, bad


# ---------------------------------------------------------- dispatcher ----

class Recorder:
    def __init__(self, status=200, error=None):
        self.calls, self.status, self.error = [], status, error

    def __call__(self, url, body, headers, timeout):
        self.calls.append({'url': url, 'body': json.loads(body), 'headers': headers, 'timeout': timeout})
        if self.error:
            raise self.error
        return self.status


def enable(**overrides):
    values = {'enabled': True, 'telegram_enabled': True, 'telegram_bot_token': TOKEN, 'telegram_chat_id': '42',
              'min_severity': 'critical', **overrides}
    alerts.update_settings(values)


def burst_rows(wdb):
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    put_water(wdb, [(now - (5 - i) * MINUTE, 25.0) for i in range(5)])


def test_disabled_by_default_means_zero_outbound_traffic(wdb):
    burst_rows(wdb)
    put_anomaly(wdb, 'c' * 24, severity='critical')
    report = alerts.tick()                       # forbidden_transport would raise on any request.
    assert report['sent'] == 0 and alerts.dispatches() == []


def test_telegram_delivery_cooldown_ack_and_severity_filter(wdb, monkeypatch):
    burst_rows(wdb)
    put_anomaly(wdb, 'd' * 24, severity='warning')
    recorder = Recorder()
    monkeypatch.setattr(alerts, 'TRANSPORT', recorder)
    enable()
    report = alerts.tick()
    assert report['sent'] == 1 and len(recorder.calls) == 1       # Warning AI anomaly filtered out.
    call = recorder.calls[0]
    assert call['url'] == f'https://api.telegram.org/bot{TOKEN}/sendMessage' and call['timeout'] <= 6
    assert call['body']['chat_id'] == '42' and 'Surdébit / rupture potentielle' in call['body']['text']
    assert 'heure de Casablanca' in call['body']['text']
    assert alerts.tick()['skipped_cooldown'] == 1 and len(recorder.calls) == 1   # 6 h cooldown.
    later = datetime.now(UTC) + timedelta(hours=7)
    # After the cooldown the same, still unacknowledged, alert is reminded once.
    assert alerts.cooling((datetime.now(UTC).isoformat(), 1), later, 360) is False
    fingerprint = alerts.collect()['alerts'][0]['fingerprint']
    assert alerts.acknowledge(fingerprint)['acknowledged']
    alerts.clear_cache()
    assert alerts.tick()['sent'] == 0 and len(recorder.calls) == 1   # Acknowledged: never pushed again.
    enable(min_severity='warning')
    alerts.tick()
    assert len(recorder.calls) == 2 and 'Pointe inhabituelle' in recorder.calls[1]['body']['text']
    log = alerts.dispatches()
    assert {row['channel'] for row in log} == {'telegram'} and all(row['ok'] for row in log)
    assert TOKEN not in json.dumps(log)


def test_old_ai_anomalies_are_not_pushed_on_first_activation(wdb, monkeypatch):
    put_anomaly(wdb, 'e' * 24, severity='critical', hours_ago=80, detected_hours_ago=72)
    recorder = Recorder()
    monkeypatch.setattr(alerts, 'TRANSPORT', recorder)
    enable()
    assert alerts.tick()['sent'] == 0 and recorder.calls == []


def test_offline_network_fails_safely_is_logged_and_retried_later(wdb, monkeypatch):
    burst_rows(wdb)
    failing = Recorder(error=URLError(f'getaddrinfo failed for https://api.telegram.org/bot{TOKEN}/sendMessage'))
    monkeypatch.setattr(alerts, 'TRANSPORT', failing)
    enable()
    report = alerts.tick()
    assert report['failed'] == 1 and report['sent'] == 0
    row = alerts.dispatches()[0]
    assert row['ok'] is False and 'Réseau indisponible' in row['detail'] and TOKEN not in row['detail']
    assert alerts.tick()['skipped_cooldown'] == 1                       # No hammering: retry after 15 min.
    attempt = (row['sent_at'], 0)
    assert alerts.cooling(attempt, datetime.now(UTC) + timedelta(minutes=10), 360)
    assert not alerts.cooling(attempt, datetime.now(UTC) + timedelta(minutes=16), 360)
    monkeypatch.setattr(alerts, 'TRANSPORT', Recorder(status=500))
    assert alerts.deliver('telegram', alerts.stored_settings(), 'x', {}) == (False, 'HTTP 500')


def test_webhook_is_signed_and_ssrf_guarded_at_send_time(wdb, monkeypatch):
    burst_rows(wdb)
    recorder = Recorder()
    monkeypatch.setattr(alerts, 'TRANSPORT', recorder)
    monkeypatch.setattr(alerts, 'RESOLVER', lambda host, port: [(2, 1, 6, '', ('93.184.216.34', port))])
    enable(telegram_enabled=False, webhook_enabled=True, webhook_url='https://hooks.example.com/forge',
           webhook_secret='hmac-secret-42')
    assert alerts.tick()['sent'] == 1
    call = recorder.calls[0]
    assert call['url'] == 'https://hooks.example.com/forge' and call['body']['event'] == 'alert'
    raw = json.dumps(call['body'], ensure_ascii=False, separators=(',', ':')).encode()
    expected = hmac.new(b'hmac-secret-42', call['headers']['X-Forge-Timestamp'].encode() + b'.' + raw, hashlib.sha256)
    assert call['headers']['X-Forge-Signature'] == 'sha256=' + expected.hexdigest()
    # DNS rebinding to a private address: refused before any request.
    monkeypatch.setattr(alerts, 'RESOLVER', lambda host, port: [(2, 1, 6, '', ('192.168.1.10', port))])
    ok, detail = alerts.deliver('webhook', alerts.stored_settings(), 'x', {'event': 'test'})
    assert not ok and 'adresse locale ou privée' in detail and len(recorder.calls) == 1
    monkeypatch.setattr(alerts, 'RESOLVER', lambda host, port: [(10, 1, 6, '', ('::ffff:127.0.0.1', port, 0, 0))])
    assert alerts.deliver('webhook', alerts.stored_settings(), 'x', {})[0] is False
    assert any(isinstance(h, alerts.NoRedirect) for h in alerts._OPENER.handlers)   # Redirects never followed.


def test_test_message_endpoint_reports_results_without_touching_alert_state(wdb, monkeypatch):
    from app.main import app
    recorder = Recorder()
    monkeypatch.setattr(alerts, 'TRANSPORT', recorder)
    with TestClient(app) as client:
        key = {'X-Admin-Key': wdb.admin_secret()}
        assert client.post('/api/alerts/test', headers=key).status_code == 422          # No channel configured.
        enable(enabled=False)
        assert client.post('/api/alerts/test').status_code == 403
        result = client.post('/api/alerts/test', headers=key).json()
        assert result == {'ok': True, 'results': [{'channel': 'telegram', 'ok': True, 'detail': 'HTTP 200'}]}
        assert 'message de test' in recorder.calls[0]['body']['text']
        log = client.get('/api/alerts/dispatches').json()['dispatches']
        assert log[0]['fingerprint'] == 'test' and TOKEN not in json.dumps(log)
    with wdb.connect() as con:
        assert con.execute('SELECT COUNT(*) FROM alert_acks').fetchone()[0] == 0


def test_dispatch_audit_log_is_bounded_to_100_rows(wdb):
    alerts.log_dispatches([(datetime.now(UTC).isoformat(), f'fp{i}', 'telegram', 'critical', 't', 1, 'HTTP 200')
                           for i in range(130)])
    with wdb.connect() as con:
        assert con.execute('SELECT COUNT(*), MIN(fingerprint) FROM alert_dispatches').fetchone()[0] == 100
    assert alerts.dispatches(1)[0]['fingerprint'] == 'fp129'


def test_acknowledged_alert_is_marked_resolved_when_it_clears(wdb):
    burst_rows(wdb)
    fingerprint = alerts.collect()['alerts'][0]['fingerprint']
    alerts.acknowledge(fingerprint)
    with wdb.connect() as con:
        con.execute('DELETE FROM water_readings')
    water_mqtt.clear_cache()
    alerts.clear_cache()
    assert alerts.mark_resolved(alerts.collect()['alerts'], datetime.now(UTC)) == 1
    with wdb.connect() as con:
        assert con.execute('SELECT resolved_at IS NOT NULL FROM alert_acks').fetchone()[0] == 1


# ---------------------------------------------- read-only & concurrency ----

def test_water_and_alert_reads_never_write_measurements_and_are_fast(wdb, monkeypatch):
    from app.main import app
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    put_water(wdb, [(now - timedelta(days=7) + i * MINUTE, 0.3) for i in range(7 * 24 * 60)])
    with wdb.connect() as con:
        con.execute("INSERT INTO readings (mode,timestamp,energy_at,imported,exported,p,q,s,pf,quality,raw) "
                    "VALUES ('live',?,?,100,0,1.5,-1.8,2.3,0.65,'ok',NULL)", (now.isoformat(), now.isoformat()))
    before = measurement_digest(wdb)
    with TestClient(app) as client:
        for path in ('/api/water/live', '/api/water/history?days=7', '/api/water/history?days=30',
                     '/api/water/settings', '/api/alerts', '/api/alerts/settings', '/api/alerts/dispatches'):
            assert client.get(path).status_code == 200, path
            began = time.perf_counter()
            assert client.get(path).status_code == 200
            assert time.perf_counter() - began < 0.20, path
    alerts.tick()
    assert measurement_digest(wdb) == before


def test_no_database_is_locked_under_concurrent_ingestion(wdb):
    errors, stop = [], threading.Event()
    t0 = datetime(2026, 12, 1, tzinfo=UTC)

    def ingest():
        i = 0
        while not stop.is_set():
            t = t0 + i * MINUTE
            try:
                with store.LOCK, store.connect() as con:
                    con.execute("INSERT INTO readings (mode,timestamp,energy_at,imported,exported,p,q,s,pf,quality,raw) "
                                "VALUES ('live',?,?,?,0,1,0,1,1,'ok',NULL)", (t.isoformat(), t.isoformat(), 100 + i))
            except sqlite3.Error as error:
                errors.append(repr(error))
            i += 1

    def water():
        start = 1_800_000_000.0 - 1_800_000_000.0 % 60
        k = 0
        while not stop.is_set():
            try:
                aggregator = water_mqtt.WaterAggregator()
                aggregator.add(start + k * 60, 1.0)
                aggregator.add(start + k * 60 + 30, 1.0)
                water_mqtt.write_rows(aggregator.flush(start + k * 60 + 200))
                alerts.log_dispatches([(datetime.now(UTC).isoformat(), 'fp', 'webhook', 'warning', 't', 1, 'ok')])
            except sqlite3.Error as error:
                errors.append(repr(error))
            k += 1

    def read():
        while not stop.is_set():
            try:
                alerts.clear_cache()
                water_mqtt.clear_cache()
                alerts.collect()
                water_mqtt.live()
                water_mqtt.history(7)
            except sqlite3.Error as error:
                errors.append(repr(error))

    threads = [threading.Thread(target=f) for f in (ingest, water, read, read)]
    for thread in threads:
        thread.start()
    time.sleep(1.5)
    stop.set()
    for thread in threads:
        thread.join(10)
    assert errors == []
    with wdb.connect() as con:
        assert con.execute('SELECT COUNT(*) FROM water_readings').fetchone()[0] > 5


def test_env_opt_outs_keep_threads_off(wdb, monkeypatch):
    from app.main import app
    assert water_mqtt.collector_enabled() is False and alerts.dispatcher_enabled() is False
    with TestClient(app):
        assert not water_mqtt.COLLECTOR.running()
        assert not (alerts.DISPATCHER.thread and alerts.DISPATCHER.thread.is_alive())
    monkeypatch.setenv('ENERGY_WATER_COLLECTOR', '1')
    monkeypatch.setenv('ENERGY_ALERT_DISPATCHER', 'yes')
    assert water_mqtt.collector_enabled() and alerts.dispatcher_enabled()


def test_dispatcher_thread_waits_its_grace_period_and_stops(monkeypatch):
    ran = threading.Event()
    monkeypatch.setattr(alerts, 'STARTUP_GRACE_S', 0.05)
    monkeypatch.setattr(alerts, 'tick', lambda: ran.set() or {'sent': 0})
    dispatcher = alerts.Dispatcher()
    dispatcher.start()
    try:
        assert ran.wait(5)
    finally:
        dispatcher.stop()
    assert not dispatcher.thread.is_alive()


# ------------------------------------------------- subscribe-only MQTT ----

def publish_packet(topic, payload):
    body = struct.pack('!H', len(topic)) + topic.encode() + payload
    return bytes([0x30]) + pv_mqtt._remaining_length(len(body)) + body


def test_collector_against_a_local_broker_subscribes_and_never_publishes(wdb):
    server = socket.socket()
    server.bind(('127.0.0.1', 0))
    server.listen(1)
    port = server.getsockname()[1]
    received, done = bytearray(), threading.Event()

    def broker():
        conn, _ = server.accept()
        conn.settimeout(5)
        reader = pv_mqtt.PacketReader()
        try:
            while not done.is_set():
                try:
                    data = conn.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    break
                received.extend(data)
                for header, _body in reader.feed(data):
                    if header >> 4 == 1:
                        conn.sendall(b'\x20\x02\x00\x00')                     # CONNACK accepted
                    elif header >> 4 == 8:
                        conn.sendall(b'\x90\x03\x00\x01\x00')                 # SUBACK QoS 0
                        conn.sendall(publish_packet('campus/water', b'[0,0.8,0,0,0.22,0,0,0.33,0,5.38,0.17,0,0.55]'))
                        conn.sendall(publish_packet('other', b'[9,9,9,9,9]'))
        finally:
            conn.close()

    thread = threading.Thread(target=broker, daemon=True)
    thread.start()
    collector = water_mqtt.WaterCollector()
    collector.start(settings(host='127.0.0.1', port=port))
    try:
        deadline = time.time() + 10
        while collector.state['messages'] < 1 and time.time() < deadline:
            time.sleep(0.05)
        assert collector.state['messages'] == 1 and collector.state['flow_l_min'] == 0.22
        assert collector.state['campus_total_l_min'] == pytest.approx(7.45)
    finally:
        collector.stop()
        done.set()
        server.close()
    kinds = [header >> 4 for header, _ in pv_mqtt.PacketReader().feed(bytes(received))]
    assert kinds[:2] == [1, 8] and 3 not in kinds and set(kinds) <= {1, 8, 12, 14}
    assert b'forge-energie-eau-' in bytes(received) and b'forge-energie-pv-' not in bytes(received)


# ------------------------------------------------- neutral site defaults ----

def test_site_defaults_read_environment_and_ignore_invalid_values(monkeypatch):
    from app import site_defaults as sd
    monkeypatch.setenv('ENERGY_MQTT_HOST', 'mqtt.example.local')
    assert sd.host() == 'mqtt.example.local'
    monkeypatch.setenv('ENERGY_MQTT_HOST', 'bad host')
    assert sd.host() == ''                                   # Invalid: ignored, collectors stay unconfigured.
    monkeypatch.setenv('ENERGY_PV_TOPIC', 'site/pv')
    assert sd.topic('ENERGY_PV_TOPIC', 'campus/pv') == 'site/pv'
    monkeypatch.setenv('ENERGY_PV_TOPIC', 'site/#')
    assert sd.topic('ENERGY_PV_TOPIC', 'campus/pv') == 'campus/pv'
    monkeypatch.setenv('ENERGY_WATER_ARRAY_INDEX', '7')
    assert sd.integer('ENERGY_WATER_ARRAY_INDEX', 4, 0, 63) == 7
    for bad in ('99', 'x'):
        monkeypatch.setenv('ENERGY_WATER_ARRAY_INDEX', bad)
        assert sd.integer('ENERGY_WATER_ARRAY_INDEX', 4, 0, 63) == 4
    monkeypatch.setenv('ENERGY_WATER_JSON_KEYS', 'a, b; a')
    assert sd.keys('ENERGY_WATER_JSON_KEYS', ('x',)) == ['a', 'b']
    monkeypatch.setenv('ENERGY_WATER_JSON_KEYS', 'a b')
    assert sd.keys('ENERGY_WATER_JSON_KEYS', ('x',)) == ['x']


def test_unconfigured_collectors_stay_idle_without_socket(monkeypatch):
    from app import pv, pv_mqtt
    def no_socket(*args, **kwargs):
        raise AssertionError('an unconfigured collector must never open a socket')
    monkeypatch.setattr(socket, 'create_connection', no_socket)
    pv_settings = pv.PvSettings.model_validate(pv.DEFAULT_SETTINGS).model_dump(mode='json')
    assert pv_settings['pv_mqtt_host'] == '' and pv_settings['pv_mqtt_topic'] == 'campus/pv'
    collector = pv_mqtt.Collector()
    collector.start(pv_settings)
    snap = collector.snapshot()
    assert collector.thread is None and snap['collector_running'] is False
    assert snap['status'] == 'disabled' and snap['status_label'] == 'Non configuré' and snap['configured'] is False
    assert 'non configuré' in snap['last_error']
    collector.stop()
    water = water_mqtt.WaterCollector()
    water.start(dict(water_mqtt.DEFAULT_SETTINGS))
    assert not water.running() and water.snapshot()['status'] == 'disabled'
    assert 'non configuré' in water.state['last_error']
    water.stop()
    # Explicitly disabled stays labelled « Désactivé », distinct from « Non configuré ».
    off = pv_mqtt.Collector()
    off.start({**pv_settings, 'pv_enabled': False, 'pv_mqtt_host': 'mqtt.example.local'})
    assert off.snapshot()['status_label'] == 'Désactivé'
