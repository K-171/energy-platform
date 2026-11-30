import json
import math
import sqlite3
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import analytics, pdf
from app.engine import CASA, D, UTC, parse_time
from app.main import app


def reading(at, index, *, p=0, q=0, s=0, pf=None, mode='live', raw=None):
    timestamp = at.isoformat()
    return (mode, timestamp, timestamp if index is not None else None,
            index, 0, p, q, s, pf, 'ok', raw)


def put_readings(db, *readings):
    with db.connect() as con:
        con.executemany(f'INSERT INTO readings ({db.READING_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?)', readings)


def snapshot(at, index):
    return {
        'schema_version': 1,
        'department': 'forge_foundry',
        'source': {'device': 'PM5110'},
        'timestamp': at.isoformat(),
        'quality': 'ok',
        'missing_required_blocks': [],
        'unavailable_measurements': [],
        'measurements': {'imported_energy_kwh': index, 'active_power_total_kw': 0},
        'block_status': {'energy': {'status': 'fresh', 'last_read_at': at.isoformat()},
                         'power': {'status': 'fresh'}},
    }


@pytest.mark.parametrize('mode', ['live', 'demo'])
@pytest.mark.parametrize('apparent', [0, None])
def test_latest_handles_zero_and_missing_apparent_power_without_raw(db, mode, apparent):
    at = datetime.now(UTC)
    put_readings(db, reading(at, 100, s=apparent, mode=mode))
    latest = db.latest(mode)
    assert latest['measurements']['apparent_power_total_kva'] == apparent
    if mode == 'live':
        assert latest['measurements']['frequency_hz'] is None
        assert latest['measurements'].get('current_l1_a') is None
        assert latest['block_status']['currents']['status'] == 'missing'
    else:
        assert latest['measurements']['current_l1_a'] == apparent


def test_utc_tariff_seed_and_legacy_version_order(db):
    assert db.versions()[0]['effective_at'] == '2020-01-01T00:00:00+00:00'
    # Model an existing Pi database without rewriting its immutable tariff.
    with db.connect() as con:
        legacy = db.default_tariff()
        legacy['effective_at'] = '2020-01-01T00:00:00Z'
        con.execute('UPDATE tariff_versions SET effective_at=?, config=?',
                    (legacy['effective_at'], json.dumps(legacy)))
    db.save_tariff(dict(legacy, effective_at='2020-01-01T00:00:00.100Z'))
    db.init_db()
    assert [(v['id'], v['effective_at']) for v in db.versions()] == [
        (1, '2020-01-01T00:00:00Z'),
        (2, '2020-01-01T00:00:00.100000+00:00'),
    ]
    with pytest.raises(ValueError):
        db.save_tariff(dict(legacy, effective_at='2020-01-01T01:00:00+01:00'))


def test_meter_pulses_survive_below_feeder_ceiling(db, monkeypatch):
    monkeypatch.delenv('ENERGY_MAX_FEEDER_KW', raising=False)
    start = parse_time('2026-11-01T00:00:00Z')
    end = start + timedelta(minutes=2)
    put_readings(db, reading(start, 100), reading(start + timedelta(minutes=1), 101),
                 reading(end, 121, p=None, q=None, s=None))
    report = analytics.report('live', start, end)
    assert report['energy_kwh'] == 1  # 60 kW average between two 0 kW snapshots.
    assert report['allocated_energy_kwh'] == 1
    assert report['total_mad'] == D('0.80')
    assert report['invalid'] == 1  # 1,200 kW inferred despite missing endpoint power.

    monkeypatch.setenv('ENERGY_MAX_FEEDER_KW', '60')
    assert analytics.report('live', start, end)['energy_kwh'] == 1
    monkeypatch.setenv('ENERGY_MAX_FEEDER_KW', '59')
    assert analytics.report('live', start, end)['invalid'] == 2
    monkeypatch.setenv('ENERGY_MAX_FEEDER_KW', 'NaN')
    assert analytics.report('live', start, end)['energy_kwh'] == 1


def test_bucket_pf_uses_paired_p_and_q_and_falls_back_only_when_unavailable(db):
    start = parse_time('2026-11-01T00:00:00Z')
    put_readings(
        db, reading(start, None, p=3, q=-4, pf=-.6),
        reading(start + timedelta(minutes=1), None, p=60, q=45, pf=.8),
        reading(start + timedelta(minutes=2), None, p=0, q=0, pf=.1),
        reading(start + timedelta(minutes=3), None, p=900, q=None, pf=.99),
        reading(start + timedelta(hours=1), None, p=None, q=None, pf=.8),
        reading(start + timedelta(hours=1, minutes=1), None, p=3, q=None, pf=.6),
    )
    points = analytics.report('live', start, start + timedelta(hours=2))['series']
    assert points[0]['pf'] == pytest.approx(63 / math.sqrt(63**2 + 41**2))
    assert points[1]['pf'] == pytest.approx(.7)
    minutes = analytics.report('live', start, start + timedelta(minutes=4), minute=True)['series']
    assert minutes[2]['pf'] is None


def test_gap_reconciles_in_api_and_pdf_but_never_changes_the_bill(db, monkeypatch):
    day = datetime.now(CASA).date() - timedelta(days=2)
    start = datetime.combine(day, datetime.min.time(), CASA).astimezone(UTC)
    put_readings(db, *(reading(start + timedelta(seconds=seconds), index)
                       for seconds, index in [(0, 100), (60, 101), (241, 104), (301, 105)]))
    query = {'mode': 'live', 'start_date': day.isoformat(), 'end_date': day.isoformat()}
    text_blocks = []
    original_build = pdf.SimpleDocTemplate.build

    def build(document, flowables, *args, **kwargs):
        for flowable in flowables:
            rows = getattr(flowable, '_cellvalues', [[flowable]])
            text_blocks.extend(cell.getPlainText() for row in rows for cell in row
                               if hasattr(cell, 'getPlainText'))
        return original_build(document, flowables, *args, **kwargs)

    monkeypatch.setattr(pdf.SimpleDocTemplate, 'build', build)
    with TestClient(app) as client:
        response = client.get('/api/report', params=query)
        assert response.status_code == 200
        report = response.json()
        energy = report['energy_reconciliation']
        assert [D(energy[field]) for field in ('known_index_kwh', 'allocated_kwh', 'unallocated_kwh',
                                               'long_gap_kwh', 'other_unallocated_kwh')] == [5, 2, 3, 3, 0]
        assert D(report['total_mad']) == D('1.60')
        assert not report['cost_complete']
        assert {k: D(v) for k, v in energy['indicative_cost_mad'].items()} == {
            'minimum': D('2.40'), 'maximum': D('4.80'),
        }
        invoice = client.post('/api/invoices', params=query, headers={'X-Admin-Key': db.admin_secret()})
        assert invoice.status_code == 200
        download = client.get(invoice.json()['url'])
        assert download.status_code == 200 and download.content.startswith(b'%PDF')
    assert 'Dont intervalles de plus de 120 s' in text_blocks
    assert any('2,40 à 4,80 MAD TTC' in block and 'non facturée' in block for block in text_blocks)

    # A frozen invoice created before Phase 1 can still be rendered.
    with db.connect() as con:
        old_report = json.loads(con.execute('SELECT report FROM invoices').fetchone()[0])
    old_report.pop('energy_reconciliation')
    assert pdf.make_pdf(old_report, 'FE-ANCIENNE').startswith(b'%PDF')


def test_untimed_cost_range_uses_tariff_vat_conventions(db):
    start = parse_time('2026-11-01T00:00:00Z')
    before = dict(db.default_tariff(), rates={'HC': '1', 'HPL': '1.25', 'HP': '1.50'}, vat_rate='.2')
    after = dict(before, effective_at=start.isoformat(), prices_include_vat=True,
                 rates={'HC': '.81', 'HPL': '1.50', 'HP': '1.79'})
    result = analytics.indicative_gap_cost(D('1.5'), start, [before, after])
    assert result == {'minimum': D('1.22'), 'maximum': D('2.70')}


def test_unallocated_without_a_tariff_is_separate_from_long_gaps(db):
    start = parse_time('2019-12-31T22:00:00Z')
    end = start + timedelta(minutes=1)
    put_readings(db, reading(start, 100), reading(end, 101))
    report = analytics.report('live', start, end)
    energy = report['energy_reconciliation']
    assert energy['known_index_kwh'] == energy['other_unallocated_kwh'] == 1
    assert energy['allocated_kwh'] == energy['long_gap_kwh'] == 0
    assert energy['indicative_cost_mad'] is None


def test_startup_prunes_without_seeding_demo_and_keeps_lazy_preview(db, monkeypatch):
    day = datetime.now(UTC) - timedelta(days=20)
    put_readings(db, reading(day, 100, raw='{}'), reading(day + timedelta(minutes=1), 101, raw='{}'))
    calls = []
    seed = db.seed_demo

    def seed_preview():
        calls.append(True)
        return seed(days=1)

    monkeypatch.setattr(db, 'seed_demo', seed_preview)
    with TestClient(app) as client:
        assert db.metadata('demo')['count'] == 0 and not calls
        assert client.get('/api/dashboard?mode=live&summary=false').status_code == 200
        assert not calls
        with db.connect() as con:
            assert [row[0] for row in con.execute('SELECT raw FROM readings ORDER BY timestamp')] == [None, '{}']
        assert client.get('/api/dashboard?mode=demo&summary=false').status_code == 200
        assert calls == [True] and db.metadata('demo')['count'] > 0


@pytest.mark.parametrize(('header', 'status'), [('not-a-number', 400), ('-1', 400), ('1_000', 400), ('65537', 413)])
def test_ingest_guards_bad_content_length(db, monkeypatch, header, status):
    monkeypatch.setenv('ENERGY_INGEST_KEY', 'test-key')
    with TestClient(app) as client:
        response = client.post('/api/ingest', headers={'X-Ingest-Key': 'test-key', 'Content-Length': header},
                               json=snapshot(datetime.now(UTC), 100))
    assert response.status_code == status
    assert db.metadata('live')['count'] == 0


def test_raw_retention_preserves_numeric_data_latest_snapshot_and_demo(db):
    t = datetime.now(UTC) - timedelta(days=20)
    old = reading(t, 100, p=3, q=-4, s=5, pf=.6, raw='{"old": true}')
    latest = reading(t + timedelta(minutes=1), 101, raw='{"latest": true}')
    demo = reading(t, 200, mode='demo', raw='{"demo": true}')
    fresh = reading(datetime.now(UTC) - timedelta(days=2), 102, raw='{"fresh": true}')
    put_readings(db, old, latest, demo)
    assert db.prune_old_raw_snapshots() == 1
    assert db.latest('live') == {'latest': True}
    assert db.latest('demo') == {'demo': True}
    put_readings(db, fresh)
    assert db.prune_old_raw_snapshots() == 1
    assert db.prune_old_raw_snapshots() == 0
    with db.connect() as con:
        rows = [tuple(row) for row in con.execute(f'SELECT {db.READING_COLUMNS} FROM readings ORDER BY mode DESC, timestamp')]
    assert rows == [(*old[:-1], None), (*latest[:-1], None), fresh, demo]


def test_ingestion_retries_raw_prune_at_most_daily_and_keeps_committed_samples(db, monkeypatch):
    start = datetime.now(UTC) - timedelta(minutes=5)
    clock = [100.]
    calls = []
    prune = db.prune_old_raw_snapshots

    def record(days):
        calls.append(days)
        if len(calls) == 1:
            raise sqlite3.OperationalError('temporary failure')
        return prune(days)

    monkeypatch.setattr(db, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(db, 'prune_old_raw_snapshots', record)
    monkeypatch.setenv('ENERGY_RAW_RETENTION_DAYS', '7')
    put_readings(db, reading(datetime.now(UTC) - timedelta(days=8), 99, raw='{}'))
    assert db.ingest(snapshot(start, 100))['inserted']
    clock[0] += 86_399
    assert db.ingest(snapshot(start + timedelta(minutes=1), 101))['inserted']
    assert calls == [7]
    clock[0] += 1
    assert db.ingest(snapshot(start + timedelta(minutes=2), 102))['inserted']
    assert calls == [7, 7] and db.metadata('live')['count'] == 4
    with db.connect() as con:
        assert con.execute('SELECT raw FROM readings ORDER BY timestamp LIMIT 1').fetchone()[0] is None


def test_comparison_api_normalizes_by_production(db):
    payload = {'baseline_kwh': '100', 'after_kwh': '40', 'equivalent_conditions': False}
    with TestClient(app) as client:
        assert client.post('/api/compare', json=payload).json()['available'] is False
        response = client.post('/api/compare', json=dict(payload, baseline_production='20', after_production='10'))
        assert response.status_code == 200
        assert response.json()['available'] and D(response.json()['energy_kwh']) == 10
        assert D(response.json()['percent']) == 20
        assert client.post('/api/compare', json=dict(payload, baseline_production=0)).status_code == 422
