import importlib
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from app.engine import UTC
from app.main import app
from app.models import Snapshot


ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which('node')


@pytest.fixture
def flow():
    path = ROOT / 'sources' / 'forge_fonderie_pm5110_monitoring_import.json'
    return {node['id']: node for node in json.loads(path.read_text(encoding='utf-8'))}


def test_pm5110_import_preserves_separate_modbus_getters_and_shortens_poll(flow):
    getters = {key.removeprefix('ffpm5110_read_'): node for key, node in flow.items()
               if node['type'] == 'modbus-getter'}
    assert {key: (node['adr'], node['quantity']) for key, node in getters.items()} == {
        'currents': ('2999', '6'), 'voltage_ll': ('3019', '6'), 'voltage_ln': ('3027', '6'),
        'power': ('3053', '24'), 'energy': ('2699', '12'), 'frequency': ('3109', '2'),
        'power_factor': ('3191', '2'), 'demand': ('3769', '6'), 'harmonics': ('21299', '40'),
    }
    assert all(node['unitid'] == '1' and node['server'] == '9f467f957b517396' for node in getters.values())
    assert flow['ffpm5110_inject_poll']['repeat'] == '60'
    assert re.search(r'\bMAX_AGE_MS\s*=\s*45000\s*;', flow['ffpm5110_snapshot']['func'])
    delays = [flow[f'ffpm5110_wait_{block}'] for block in
              ('voltage_ll', 'voltage_ln', 'power', 'energy', 'frequency', 'power_factor', 'demand', 'harmonics',
               'snapshot')]
    assert all(node['timeoutUnits'] == 'milliseconds' for node in delays)
    times = [0, *(int(node['timeout']) for node in delays)]
    assert times[-2:] == [14000, 15750]   # THD read at +14 s, snapshot assembled at +15.75 s.
    assert all(1500 <= b - a <= 2000 for a, b in zip(times, times[1:]))
    assert 'ffpm5110_read_harmonics' in flow['ffpm5110_catch_errors']['scope']


NODE_HARNESS = r'''
const assert = require('node:assert/strict');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
let time = input.base;
class Clock extends Date { static now() { return time; } }
const cache = new Map();
const node = { warn() {}, status() {} };
const flow = {
  get: key => cache.get(key),
  set: (key, value) => cache.set(key, value),
};
// Node-RED exposes env.get() to function nodes (process environment fallback); the lab bridge uses HOME.
const env = { get: key => process.env[key] };
const run = fn => {
  const body = new Function('msg', 'node', 'flow', 'Date', 'env', fn);
  return (msg, node, flow, Date) => body(msg, node, flow, Date, env);
};
const decode = run(input.decode);
const snapshot = run(input.snapshot);
const bridge = run(input.bridge);
const makeRequest = run(input.makeRequest);

function words(values) {
  const buffer = Buffer.alloc(values.length * 4);
  values.forEach((value, i) => buffer.writeFloatBE(value, i * 4));
  return Array.from({ length: buffer.length / 2 }, (_, i) => buffer.readUInt16BE(i * 2));
}

function cycle(cycle, energy) {
  const at = input.base + cycle * 60000;
  const block = (offset, topic, values) => {
    time = at + offset;
    return decode({ topic, payload: { data: words(values) } }, node, flow, Clock);
  };
  block(0, 'currents', [5, 4, 3]);
  block(1750, 'voltage_ll', [399, 400, 401]);
  block(3500, 'voltage_ln', [230, 230, 230]);
  block(5250, 'power', [1, 2, 3, 12 + cycle, 2, 3, 4, 4, 3, 4, 5, 13 + cycle]);
  if (energy) assert.ok(block(7000, 'energy', energy));
  block(8750, 'frequency', [50]);
  block(10500, 'power_factor', [.9375]);
  time = at + 14000;
  const message = snapshot({}, node, flow, Clock);
  const envelope = bridge(message, node, flow, Clock);
  assert.deepEqual(envelope.snapshot, message.payload);
  assert.equal(envelope.filename, `${process.env.HOME}/.forge-energy/ingest-key.txt`);   // No hardcoded home path.
  const request = makeRequest({ ...envelope, payload: 'a'.repeat(32) }, node, flow, Clock);
  assert.equal(request.headers['X-Ingest-Key'], 'a'.repeat(32));
  return JSON.parse(request.payload);
}

console.log(JSON.stringify([
  cycle(0, [1000, 2, 999, 888, 50.25, 12.5]),
  cycle(1),
  cycle(2, [1001, 3, 999, 888, NaN, NaN]),
  cycle(3, [1002, 4]),
]));
'''


@pytest.mark.skipif(NODE is None, reason='Les fonctions Node-RED nécessitent Node.js.')
def test_node_red_snapshot_reaches_ingestion_when_energy_cycle_fails(db, flow):
    bridge = json.loads((ROOT / 'lab' / 'Forge_Energie_Lab_Bridge.json').read_text(encoding='utf-8'))
    payload = {
        'base': int((datetime.now(UTC) - timedelta(minutes=4)).timestamp() * 1000),
        'decode': flow['ffpm5110_decode']['func'], 'snapshot': flow['ffpm5110_snapshot']['func'],
        'bridge': bridge[0]['func'], 'makeRequest': bridge[2]['func'],
    }
    run = subprocess.run([NODE, '-e', NODE_HARNESS], input=json.dumps(payload),
                         capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert run.returncode == 0, run.stderr
    first, failed, nan, fallback = json.loads(run.stdout)
    assert first['measurements']['imported_energy_kwh'] == 1000
    assert first['measurements']['exported_energy_kwh'] == 2
    assert first['measurements']['imported_reactive_energy_kvarh'] == 50.25
    assert first['measurements']['exported_reactive_energy_kvarh'] == 12.5
    assert failed['block_status']['energy']['status'] == 'stale'
    assert failed['block_status']['energy']['last_read_at'] == first['block_status']['energy']['last_read_at']
    assert failed['quality'] == 'incomplete' and 'energy' in failed['missing_required_blocks']
    assert 'imported_energy_kwh' not in failed['measurements']
    assert 'imported_reactive_energy_kvarh' not in failed['measurements']
    assert failed['measurements']['active_power_total_kw'] == 13
    assert failed['measurements']['current_l1_a'] == 5
    for packet in (nan, fallback):
        assert packet['block_status']['energy']['status'] == 'fresh'
        assert packet['measurements']['imported_reactive_energy_kvarh'] is None
        assert packet['measurements']['exported_reactive_energy_kvarh'] is None
    for packet in (first, failed, nan, fallback):
        validated = Snapshot.model_validate(packet)
        assert db.ingest(validated.model_dump(mode='json')) == {'inserted': True}
    with db.connect() as con:
        readings = con.execute('SELECT imported, reactive_imported, p FROM readings ORDER BY timestamp').fetchall()
        assert [tuple(r) for r in readings] == [(1000, 50.25, 12), (None, None, 13), (1001, None, 14), (1002, None, 15)]
        assert not con.execute("SELECT 1 FROM events WHERE kind='duplicate'").fetchone()


@pytest.fixture
def installer(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'deploy' / 'pi'))
    return importlib.import_module('audit_upgrade')


def test_legacy_rollback_code_can_resume_ingestion_on_additive_schema(db, installer, tmp_path):
    old_store = tmp_path / 'store.py'
    rollback_store = tmp_path / 'restored-store.py'
    old_store.write_text(
        "def insert(con, row):\n"
        "    con.execute('INSERT INTO readings VALUES(?,?,?,?,?,?,?,?,?,?,?)', row)\n"
        "def seed(con, rows):\n"
        "    con.executemany('INSERT OR IGNORE INTO readings VALUES(?,?,?,?,?,?,?,?,?,?,?)', rows)\n",
        encoding='utf-8',
    )
    installer.prepare_rollback_store(old_store, rollback_store)
    assert 'INTO readings VALUES' in old_store.read_text(encoding='utf-8')
    legacy = {}
    exec(compile(rollback_store.read_bytes(), str(rollback_store), 'exec'), legacy)
    at = datetime.now(UTC).isoformat()
    later = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    live = ('live', later, later, 123, 0, 1, 0, 1, 1, 'ok', None)
    with db.connect() as con:
        con.execute('INSERT INTO readings(mode,timestamp,quality,reactive_imported) VALUES(?,?,?,?)',
                    ('live', at, 'ok', 5))
        legacy['insert'](con, live)
        legacy['seed'](con, [('demo', *live[1:])])
        assert [tuple(r) for r in con.execute('SELECT mode, reactive_imported FROM readings ORDER BY timestamp, mode DESC')] == [
            ('live', 5), ('live', None), ('demo', None)
        ]

    old_store.write_text('sql = "INSERT INTO readings VALUES(?)"', encoding='utf-8')
    with pytest.raises(ValueError, match='historique non reconnue'):
        installer.prepare_rollback_store(old_store, rollback_store)


def test_upgrade_smoke_check_uses_real_dashboard_contract_and_rejects_data_loss(db, installer):
    with TestClient(app) as client:
        assert client.get('/api/health').json()['status'] == 'ok'
        response = client.get('/api/dashboard?mode=live&summary=false')
    assert response.status_code == 200
    dashboard = response.json()
    assert installer.verify_dashboard(dashboard, 0) == 0
    with pytest.raises(ValueError, match='Nombre de relevés'):
        installer.verify_dashboard(dashboard, 1)
    dashboard['selected'].pop('demand_analysis')
    with pytest.raises(ValueError, match='champs'):
        installer.verify_dashboard(dashboard, 0)


def test_upgrade_verifier_waits_for_health_then_checks_live_dashboard(db, installer, monkeypatch):
    with TestClient(app) as client:
        dashboard = client.get('/api/dashboard?mode=live&summary=false').json()
    calls = []

    class Loopback:
        def open(self, url, timeout):
            calls.append((url, timeout))
            if len(calls) == 1:
                raise URLError('redémarrage')
            payload = {'status': 'ok'} if url.endswith('/health') else dashboard
            return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(installer, 'build_opener', lambda _: Loopback())
    monkeypatch.setattr(installer, 'sleep', lambda _: None)
    installer.verify(0)
    assert calls[:2] == [('http://127.0.0.1:8088/api/health', 3)] * 2
    assert calls[2][0].startswith('http://127.0.0.1:8088/api/dashboard?mode=live&summary=false&')
