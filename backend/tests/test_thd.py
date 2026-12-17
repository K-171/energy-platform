"""THD (PM5110 harmonics block): Node-RED decoding, ingestion hygiene, live diagnostics,
14-day statistics, and strict billing parity with and without THD keys."""
import json
import math
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import analytics, engineering, pdf, pv, store
from app.engine import CASA, UTC
from app.main import app
from app.models import Snapshot

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which('node')
MINUTE = timedelta(minutes=1)
# Confirmed on site: FC03, unit 1, address 21299, quantity 40 (registers 21300-21339).
CONFIRMED_WORDS = [0, 0, 0, 0, 0, 0, 0, 0, 65472, 0, 0, 0, 0, 0, 0, 0, 0, 0, 65472, 0, 0, 0, 16324, 29460, 16339,
                   13771, 16367, 64862, 16331, 54384, 16353, 40058, 16313, 23362, 16365, 43560, 32768, 32768, 16333,
                   31710]
THD_KEYS = ('thd_current_l1_pct', 'thd_current_l2_pct', 'thd_current_l3_pct',
            'thd_voltage_l1_l2_pct', 'thd_voltage_l2_l3_pct', 'thd_voltage_l3_l1_pct', 'thd_voltage_ll_avg_pct',
            'thd_voltage_l1_n_pct', 'thd_voltage_l2_n_pct', 'thd_voltage_l3_n_pct', 'thd_voltage_ln_avg_pct')
BILLING = 'mode,timestamp,energy_at,imported,exported,p,q,s,pf,quality,reactive_imported'


# ------------------------------------------------------------ Node-RED ----

FLOW_HARNESS = r'''
const assert = require('node:assert/strict');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
let time = input.base;
class Clock extends Date { static now() { return time; } }
const node = { warn() {}, status() {} };
const fn = body => new Function('msg', 'node', 'flow', 'Date', body);
const decode = fn(input.decode), snapshot = fn(input.snapshot);

function words(values) {
  const buffer = Buffer.alloc(values.length * 4);
  values.forEach((value, i) => buffer.writeFloatBE(value, i * 4));
  return Array.from({ length: buffer.length / 2 }, (_, i) => buffer.readUInt16BE(i * 2));
}

function minute(harmonics) {
  const cache = new Map();
  const flow = { get: key => cache.get(key), set: (key, value) => cache.set(key, value) };
  const block = (offset, topic, data) => {
    time = input.base + offset;
    return decode({ topic, payload: { data } }, node, flow, Clock);
  };
  block(0, 'currents', words([5, 4, 3]));
  block(1750, 'voltage_ll', words([399, 400, 401]));
  block(3500, 'voltage_ln', words([230, 230, 230]));
  block(5250, 'power', words([1, 2, 3, 12, 2, 3, 4, 4, 3, 4, 5, 13]));
  block(7000, 'energy', words([1000, 2, 999, 888, 50.25, 12.5]));
  block(8750, 'frequency', words([50]));
  block(10500, 'power_factor', words([.9375]));
  const decoded = harmonics ? block(14000, 'harmonics', harmonics) : null;
  time = input.base + 15750;
  return { decoded: decoded && decoded.payload, packet: snapshot({}, node, flow, Clock).payload };
}

const negative = input.confirmed.slice();
negative.splice(22, 2, ...words([-1.5]));         // THD U12 read as a negative float
negative.splice(0, 2, ...words([-0]));            // THD I1 read as -0.0
const nan = Array.from({ length: 40 }, (_, i) => (i % 2 ? 0 : 0xFFC0));
const run = {
  without: minute(null),
  confirmed: minute(input.confirmed),
  nan: minute(nan),
  negative: minute(negative),
};
assert.ok(Object.is(run.negative.decoded.measurements.thd_current_l1_pct, 0));   // -0.0 normalised to +0
assert.equal(decode({ topic: 'harmonics', payload: { data: input.confirmed.slice(0, 38) } }, node,
                    { get() {}, set() {} }, Clock), null);                       // wrong quantity rejected
console.log(JSON.stringify(run));
'''


@pytest.fixture
def flow():
    path = ROOT / 'sources' / 'forge_fonderie_pm5110_monitoring_import.json'
    return {node['id']: node for node in json.loads(path.read_text(encoding='utf-8'))}


@pytest.mark.skipif(NODE is None, reason='Les fonctions Node-RED nécessitent Node.js.')
def test_flow_decodes_confirmed_thd_words_and_never_flips_quality(db, flow):
    payload = {'base': int((datetime.now(UTC) - timedelta(minutes=10)).timestamp() * 1000),
               'decode': flow['ffpm5110_decode']['func'], 'snapshot': flow['ffpm5110_snapshot']['func'],
               'confirmed': CONFIRMED_WORDS}
    run = subprocess.run([NODE, '-e', FLOW_HARNESS], input=json.dumps(payload),
                         capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)

    decoded = result['confirmed']['decoded']['measurements']
    assert set(decoded) == set(THD_KEYS)   # NaN ground slots, thd-vs-RMS, 21320 and 21336 stay unnamed.
    expected = {'thd_current_l1_pct': 0, 'thd_current_l2_pct': 0, 'thd_current_l3_pct': 0,
                'thd_voltage_l1_l2_pct': 1.534762, 'thd_voltage_l2_l3_pct': 1.650079, 'thd_voltage_l3_l1_pct': 1.874920,
                'thd_voltage_ll_avg_pct': 1.592421, 'thd_voltage_l1_n_pct': 1.762588,
                'thd_voltage_l2_n_pct': 1.448097, 'thd_voltage_l3_n_pct': 1.856755, 'thd_voltage_ln_avg_pct': 1.605343}
    assert decoded == pytest.approx(expected, abs=1e-6)
    assert result['confirmed']['decoded']['unavailable'] == []
    assert all(value is None for value in result['nan']['decoded']['measurements'].values())
    assert result['negative']['decoded']['measurements']['thd_voltage_l1_l2_pct'] is None

    without, confirmed, nan = (result[name]['packet'] for name in ('without', 'confirmed', 'nan'))
    assert without['block_status']['harmonics']['status'] == 'missing'
    assert confirmed['block_status']['harmonics']['status'] == 'fresh'
    for packet in (without, confirmed, nan, result['negative']['packet']):
        assert packet['quality'] == 'ok' and packet['missing_required_blocks'] == []
        assert packet['unavailable_measurements'] == []          # Null THD never listed as unavailable.
        core = {k: v for k, v in packet['measurements'].items() if not k.startswith('thd_')}
        assert core == {k: v for k, v in without['measurements'].items()}
    assert not any(key.startswith('thd_') for key in without['measurements'])

    # Every variant is accepted by /api/ingest's model and stored with identical billing columns.
    for i, name in enumerate(('without', 'confirmed', 'nan', 'negative')):
        packet = json.loads(json.dumps(result[name]['packet']))
        shift = timedelta(minutes=i)
        packet['timestamp'] = (datetime.fromisoformat(packet['timestamp'].replace('Z', '+00:00')) + shift).isoformat()
        packet['block_status']['energy']['last_read_at'] = (datetime.fromisoformat(
            packet['block_status']['energy']['last_read_at'].replace('Z', '+00:00')) + shift).isoformat()
        assert db.ingest(Snapshot.model_validate(packet).model_dump(mode='json')) == {'inserted': True}
    with db.connect() as con:
        rows = [tuple(r) for r in con.execute('SELECT imported,exported,p,q,s,pf,quality,reactive_imported '
                                              'FROM readings ORDER BY timestamp')]
    assert len(set(rows)) == 1


# ------------------------------------------------------------ ingestion ----

def snapshot(t, index, thd=None, *, p=12.0):
    m = {'imported_energy_kwh': 1000 + index * 0.2, 'exported_energy_kwh': 0.0,
         'imported_reactive_energy_kvarh': 50 + index * 0.05, 'active_power_total_kw': p + index % 7,
         'reactive_power_total_kvar': -2.0, 'apparent_power_total_kva': p + 1 + index % 7, 'power_factor_total': 0.93,
         'current_l1_a': 20.0, 'current_l2_a': 21.0, 'current_l3_a': 19.0, 'voltage_l1_l2_v': 400.0,
         'voltage_l2_l3_v': 401.0, 'voltage_l3_l1_v': 399.0, 'frequency_hz': 50.0}
    blocks = {name: {'status': 'fresh', 'age_seconds': 0, 'last_read_at': t.isoformat()} for name in store.BLOCKS}
    if thd is not None:
        m.update(thd)
        blocks['harmonics'] = {'status': 'fresh', 'age_seconds': 2, 'last_read_at': t.isoformat()}
    return {'schema_version': 1, 'department': 'forge_foundry', 'source': {'device': 'Schneider PowerLogic PM5110'},
            'timestamp': t.isoformat(), 'quality': 'ok', 'missing_required_blocks': [], 'unavailable_measurements': [],
            'measurements': m, 'block_status': blocks}


def thd_values(index):
    values = {key: 1.5 + (index % 5) * 0.1 for key in THD_KEYS if 'voltage' in key}
    values.update({f'thd_current_l{i}_pct': 12.0 + i for i in (1, 2, 3)})
    if index % 11 == 0:
        values['thd_voltage_l1_n_pct'] = float('nan')     # Unavailable Float32 pattern.
    if index % 13 == 0:
        values['thd_current_l2_pct'] = -0.5               # Corrupt read.
    if index % 17 == 0:
        values['thd_voltage_l3_n_pct'] = None
    return values


def test_sanitize_touches_only_thd_keys():
    plain = snapshot(datetime.now(UTC), 1)
    plain['measurements']['voltage_l1_n_v'] = float('nan')
    assert store.sanitize_harmonics(plain) is plain                    # No THD: same object, same bytes.
    mixed = snapshot(datetime.now(UTC), 1, {'thd_voltage_l1_n_pct': float('inf'), 'thd_current_l1_pct': -0.0,
                                            'thd_current_l2_pct': True, 'thd_current_l3_pct': 'x',
                                            'thd_voltage_l2_n_pct': 2.5})
    clean = store.sanitize_harmonics(mixed)['measurements']
    assert clean['thd_voltage_l1_n_pct'] is None and clean['thd_current_l2_pct'] is None
    assert clean['thd_current_l3_pct'] is None and clean['thd_voltage_l2_n_pct'] == 2.5
    assert clean['thd_current_l1_pct'] == 0.0 and math.copysign(1, clean['thd_current_l1_pct']) == 1
    assert {k: v for k, v in clean.items() if not k.startswith('thd_')} == \
        {k: v for k, v in mixed['measurements'].items() if not k.startswith('thd_')}


def test_http_ingest_with_nan_thd_stores_valid_json_and_keeps_quality(db, monkeypatch):
    monkeypatch.setenv('ENERGY_INGEST_KEY', 'k' * 32)
    t = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=5)
    body = json.dumps(snapshot(t, 3, {'thd_voltage_l1_n_pct': 1.7, 'thd_voltage_l2_n_pct': -1.0}))
    body = body.replace('"thd_voltage_l2_n_pct": -1.0', '"thd_voltage_l2_n_pct": NaN')   # Raw JSON NaN literal.
    assert 'NaN' in body
    response = TestClient(app).post('/api/ingest', content=body,
                                    headers={'x-ingest-key': 'k' * 32, 'content-type': 'application/json'})
    assert response.status_code == 200 and response.json() == {'inserted': True}
    with db.connect() as con:
        quality, valid, kept, nulled = con.execute(
            "SELECT quality, json_valid(raw), json_extract(raw, '$.measurements.thd_voltage_l1_n_pct'), "
            "json_type(raw, '$.measurements.thd_voltage_l2_n_pct') FROM readings").fetchone()
    assert (quality, valid, kept, nulled) == ('ok', 1, 1.7, 'null')


def build_site(base, monkeypatch, with_thd, first, count):
    base.mkdir()
    monkeypatch.setattr(store, 'DATA', base)
    monkeypatch.setattr(store, 'DB', base / 'site.sqlite3')
    analytics.CACHE.clear()
    analytics.CHECKPOINTS.clear()
    store.init_db()
    with store.connect() as con:   # The seeded tariff's created_at is wall-clock: pin it, it is not THD-related.
        con.execute("UPDATE tariff_versions SET created_at='2026-01-01T00:00:00+00:00'")
    for i in range(count):
        t = first + i * MINUTE
        packet = snapshot(t, i, thd_values(i) if with_thd else None)
        assert store.ingest(Snapshot.model_validate(packet).model_dump(mode='json')) == {'inserted': True}


def pdf_text(report, monkeypatch):
    blocks = []
    build = pdf.SimpleDocTemplate.build

    def walk(item):
        if isinstance(item, (list, tuple)):
            for child in item:
                walk(child)
        elif hasattr(item, 'getPlainText'):
            blocks.append(item.getPlainText())
        elif hasattr(item, '_cellvalues'):
            walk(item._cellvalues)
        elif hasattr(item, '_content'):
            walk(item._content)

    def capture(document, story, *args, **kwargs):
        walk(story)
        return build(document, story, *args, **kwargs)

    monkeypatch.setattr(pdf.SimpleDocTemplate, 'build', capture)
    pdf.make_pdf(json.loads(json.dumps(report, default=str)), 'FE-THD')
    monkeypatch.setattr(pdf.SimpleDocTemplate, 'build', build)
    return blocks


def test_billing_parity_with_and_without_thd_keys(tmp_path, monkeypatch):
    day = datetime.now(CASA).date() - timedelta(days=1)
    midnight = datetime(day.year, day.month, day.day, tzinfo=CASA).astimezone(UTC)
    first, count = midnight + timedelta(hours=8), 360
    client = TestClient(app)
    outputs = []
    for with_thd in (False, True):
        build_site(tmp_path / ('thd' if with_thd else 'plain'), monkeypatch, with_thd, first, count)
        with store.connect() as con:
            billing = [tuple(r) for r in con.execute(f'SELECT {BILLING} FROM readings ORDER BY rowid')]
            assert con.execute('SELECT MIN(json_valid(raw)) FROM readings').fetchone()[0] == 1
            thd_rows = con.execute("SELECT COUNT(*) FROM readings WHERE json_type(raw, "
                                   "'$.measurements.thd_voltage_l2_n_pct') IS NOT NULL").fetchone()[0]
        assert thd_rows == (count if with_thd else 0)
        report = analytics.report('live', midnight, midnight + timedelta(days=1))
        api = client.get('/api/report', params={'mode': 'live', 'start_date': day.isoformat(),
                                                'end_date': day.isoformat()})
        assert api.status_code == 200
        outputs.append((billing, json.dumps(report, default=str, sort_keys=True), api.content,
                        pdf_text(report, monkeypatch)))
    plain, thd = outputs
    assert plain[0] == thd[0] and len(plain[0]) == count                  # readings billing columns
    assert all(row[9] == 'ok' for row in thd[0])                          # NaN THD never turns a minute partial
    assert plain[1] == thd[1]                                             # report object
    assert plain[2] == thd[2]                                             # /api/report bytes
    assert plain[3] == thd[3] and len(plain[3]) > 20                      # PDF text


# ---------------------------------------------------------- diagnostics ----

def test_live_diagnostics_harmonics_and_current_load_gate(db):
    t = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    thd = {'thd_voltage_l1_n_pct': 1.7, 'thd_voltage_l2_n_pct': 9.2, 'thd_voltage_l3_n_pct': None,
           'thd_voltage_ln_avg_pct': 1.6, 'thd_current_l1_pct': 80.0, 'thd_current_l2_pct': float('nan')}
    idle = analytics.snapshot_diagnostics(snapshot(t, 0, thd, p=0.2))['harmonics']
    assert idle['available'] is True and idle['instantaneous'] is True and idle['reference_pct'] == 8.0
    assert idle['voltage_ln_pct'] == [1.7, 9.2, None] and idle['voltage_ln_avg_pct'] == 1.6
    assert idle['voltage_max_pct'] == 9.2 and idle['voltage_ok'] is False
    assert idle['current_pct'] == [80.0, None, None] and idle['current_significant'] is False
    loaded = analytics.snapshot_diagnostics(snapshot(t, 3, {'thd_voltage_l1_n_pct': 2.0}, p=5.0))['harmonics']
    assert loaded['current_significant'] is True and loaded['voltage_ok'] is True

    stale = snapshot(t, 0, thd)
    stale['block_status']['harmonics']['status'] = 'stale'
    assert analytics.snapshot_diagnostics(stale)['harmonics']['available'] is False
    plain = analytics.snapshot_diagnostics(snapshot(t, 0))['harmonics']
    assert plain['available'] is False and 'Non mesuré' in plain['reason']

    db.ingest(snapshot(t, 0, thd, p=4.0))
    live = TestClient(app).get('/api/live', params={'mode': 'live'}).json()
    assert set(live) == {'snapshot', 'diagnostics', 'current_period', 'server_time'}
    assert live['snapshot']['measurements']['thd_voltage_l2_n_pct'] == 9.2
    assert live['snapshot']['measurements']['thd_current_l2_pct'] is None      # NaN sanitised at ingest
    assert live['diagnostics']['harmonics']['voltage_ok'] is False
    demo = TestClient(app).get('/api/live', params={'mode': 'demo'}).json()
    assert demo['diagnostics'] is None or demo['diagnostics']['harmonics']['available'] is False


# --------------------------------------------------------- 14-day stats ----

@pytest.fixture
def edb(db):
    pv.init_db()
    pv.clear_cache()
    engineering.clear_cache()
    yield db
    engineering.clear_cache()


def put_raw(db, rows):
    """rows: (instant, p, measurements dict)."""
    with db.connect() as con:
        con.executemany(f'INSERT INTO readings ({BILLING},raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                        [('live', t.isoformat(), t.isoformat(), 1000 + i, 0.0, p, 1.0, math.hypot(p, 1.0),
                          p / math.hypot(p, 1.0), 'ok', None, json.dumps({'measurements': m}))
                         for i, (t, p, m) in enumerate(rows)])


def window():
    end = datetime.now(UTC).replace(second=0, microsecond=0)
    return end - timedelta(hours=4), end


def test_phase_thd_statistics_load_gate_and_capability(edb):
    start, end = window()
    rows = []
    for i in range(200):
        loaded = i % 2 == 0
        m = {'thd_voltage_l1_n_pct': 1.0 + i / 100, 'thd_voltage_l2_n_pct': 2.0, 'thd_voltage_l3_n_pct': 1.5,
             'thd_voltage_l1_l2_pct': 1.2, 'thd_voltage_l2_l3_pct': 1.3, 'thd_voltage_l3_l1_pct': 1.4,
             'thd_current_l1_pct': 15.0 if loaded else 250.0, 'thd_current_l2_pct': 12.0 if loaded else 300.0,
             'thd_current_l3_pct': 'bad' if i == 4 else (10.0 if loaded else 0.0)}
        rows.append((start + i * MINUTE, 6.0 if loaded else 0.25, m))
    put_raw(edb, rows)
    result = engineering.power_quality('live', start, end)
    thd = result['harmonics']
    assert thd['available'] is True and thd['current_min_kw'] == 0.3 and thd['idle_samples'] == 100
    v = thd['voltage']
    assert v['basis'] == 'phase-neutre V1/V2/V3' and v['status'] == 'ok'
    assert [p['phase'] for p in v['phases']] == ['V1', 'V2', 'V3'] and v['samples'] == 200
    assert v['max_pct'] == 2.99 and v['max_phase'] == 'V1'
    assert v['p95_pct'] == pytest.approx(2.8905, abs=0.01)
    c = thd['current']
    assert c['max_pct'] == 15.0 and c['p95_pct'] == 15.0        # Idle 250-300 % never reaches the statistics.
    assert {p['phase']: p['samples'] for p in c['phases']} == {'I1': 100, 'I2': 100, 'I3': 99}
    caps = result['capabilities']['harmonics_thd']
    assert caps['available'] is True and caps['samples'] == 200
    assert result['available'] is True and result['capacitor_bank']['harmonic_risk'] is False
    assert 'Distorsion harmonique faible' in result['note'] and 'THDu P95 2,9 %' in result['note']


def test_phase_thd_high_distortion_recommends_detuned_bank(edb):
    start, end = window()
    put_raw(edb, [(start + i * MINUTE, 8.0, {'thd_voltage_l1_l2_pct': 6.5, 'thd_voltage_l2_l3_pct': 6.0,
                                             'thd_voltage_l3_l1_pct': 6.2, 'thd_current_l1_pct': 35.0})
                  for i in range(60)])
    result = engineering.power_quality('live', start, end)
    v = result['harmonics']['voltage']
    assert v['basis'] == 'composée U12/U23/U31' and v['status'] == 'warning'   # L-L fallback, 5 % < p95 ≤ 8 %
    assert result['capacitor_bank']['harmonic_risk'] is True
    assert 'désaccordée' in result['note'] and '189 Hz' in result['note']


def test_phase_thd_absent_or_idle_only_stays_not_measured(edb):
    start, end = window()
    put_raw(edb, [(start + i * MINUTE, 6.0, {'voltage_l1_l2_v': 400.0}) for i in range(30)])
    result = engineering.power_quality('live', start, end)
    assert result['harmonics']['available'] is False
    caps = result['capabilities']['harmonics_thd']
    assert caps['available'] is False and 'Non mesuré' in caps['reason']
    assert result['capacitor_bank']['harmonic_risk'] is None and '(THD non mesuré)' in result['note']

    engineering.clear_cache()
    later = end + timedelta(minutes=1)
    put_raw(edb, [(later - timedelta(minutes=10) + i * MINUTE + timedelta(seconds=30), 0.2,
                   {'thd_current_l1_pct': 400.0}) for i in range(5)])
    with edb.connect() as con:
        idle = engineering.phase_thd(con, 'live', start, later)
    assert idle['available'] is False and 'uniquement à vide' in idle['reason']


def test_phase_thd_ignores_rows_older_than_raw_retention(edb):
    old = datetime.now(UTC) - timedelta(days=30)
    put_raw(edb, [(old + i * MINUTE, 6.0, {'thd_voltage_l1_n_pct': 3.0}) for i in range(10)])
    with edb.connect() as con:
        assert engineering.phase_thd(con, 'live', old, old + timedelta(hours=1)) == engineering.THD_UNAVAILABLE
