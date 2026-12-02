"""Midnight checkpoints: same bytes as the reference, replaying only the last day."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from app import analytics
from app.engine import CASA
from parity_reference import analytics as reference
from test_performance_parity import SCENARIOS, assert_parity, exact, local, put, readings, tariff

ONE_DAY_ROWS = 24 * 60 + 130


@pytest.fixture
def folded(monkeypatch):
    """Number of rows folded by each call, to prove that closed days are not replayed."""
    counts = []
    feed = analytics.ReportFold.feed

    def spy(self, rows):
        counts.append(len(rows))
        return feed(self, rows)

    monkeypatch.setattr(analytics.ReportFold, 'feed', spy)
    analytics.CHECKPOINTS.clear()
    analytics.CACHE.clear()
    return counts


def one_row(at, imported=None, p=33.0, energy_at=None):
    return ('live', at.isoformat(), energy_at.isoformat() if energy_at else None, imported, 0.0,
            p, 10.0, 34.5, .9, 'ok', None, None)


def warm(db, folded, name='plain'):
    start, end = SCENARIOS[name](db)
    assert_parity(start, end)
    folded.clear()
    return start, end


@pytest.mark.parametrize('name', SCENARIOS)
def test_growing_period_matches_the_reference(db, folded, name):
    start, end = SCENARIOS[name](db)
    second = analytics.closed_boundary(start, start + timedelta(days=2, hours=12))
    third = analytics.closed_boundary(start, start + timedelta(days=3, hours=12))
    for step in (second + timedelta(seconds=41), second + timedelta(minutes=6), third + timedelta(minutes=4, seconds=7), end):
        assert_parity(start, step, heatmap=True)
    assert analytics.CHECKPOINTS
    folded.clear()
    assert_parity(start, end)
    assert len(folded) == 1 and folded[0] <= ONE_DAY_ROWS


def test_peak_window_and_index_interval_crossing_midnight(db, folded):
    start, midnight = local(2026, 11, 9), local(2026, 11, 11)
    rows = []
    for row in readings(start, midnight + timedelta(hours=2), seed=11):
        at = datetime.fromisoformat(row[1])
        if midnight - timedelta(minutes=5) <= at < midnight + timedelta(minutes=5):
            row = (*row[:5], 400.0, 100.0, 420.0, *row[8:])
        rows.append(row)
    put(db, rows)
    assert_parity(start, midnight - timedelta(minutes=2))
    for minutes in (0, 1, 3, 5, 7, 12, 90):
        report = assert_parity(start, midnight + timedelta(minutes=minutes, seconds=20), heatmap=True)
    peak = report['demand_analysis']['top_peaks'][0]
    assert peak['power_10min_kw'] > 350
    assert midnight < datetime.fromisoformat(peak['timestamp_local']) <= midnight + timedelta(minutes=6)


@pytest.mark.parametrize('with_index', [False, True])
def test_late_insert_in_a_closed_day_invalidates(db, folded, with_index):
    start, end = warm(db, folded)
    at = start + timedelta(days=1, hours=3, seconds=30)
    with db.connect() as con:
        before = con.execute('SELECT imported FROM readings WHERE energy_at<? ORDER BY energy_at DESC LIMIT 1',
                             (at.isoformat(),)).fetchone()[0]
    put(db, [one_row(at, before + .001 if with_index else None, 250.0, at if with_index else None)])
    assert_parity(start, end)
    assert max(folded) > 2 * 1440


def test_late_left_bracket_and_deleted_row_invalidate(db, folded):
    start, end = SCENARIOS['plain'](db)
    with db.connect() as con:
        con.execute('DELETE FROM readings WHERE timestamp<?', (start.isoformat(),))
    assert_parity(start, end)
    put(db, [one_row(start - timedelta(seconds=20), 999.0, 4.0, start - timedelta(seconds=21))])
    assert_parity(start, end)
    with db.connect() as con:
        con.execute('DELETE FROM readings WHERE rowid=(SELECT rowid FROM readings WHERE timestamp>? LIMIT 1)',
                    ((start + timedelta(hours=30)).isoformat(),))
    assert_parity(start, end)


@pytest.mark.parametrize('seconds', [2, 70, 4000])
def test_index_read_before_midnight_but_received_after(db, folded, seconds):
    start, end = warm(db, folded)
    midnight = analytics.closed_boundary(start, end)
    with db.connect() as con:
        con.execute('UPDATE readings SET energy_at=? WHERE timestamp=(SELECT MIN(timestamp) FROM readings WHERE timestamp>=?)',
                    ((midnight - timedelta(seconds=seconds)).isoformat(), midnight.isoformat()))
    assert_parity(start, end)


def test_tariff_and_feeder_changes_invalidate(db, folded, monkeypatch):
    start, end = warm(db, folded)
    tariff(db, start + timedelta(days=1, hours=2), rates={'HC': '2', 'HPL': '3', 'HP': '4'})
    assert_parity(start, end)
    monkeypatch.setenv('ENERGY_MAX_FEEDER_KW', '60')
    assert exact(analytics.report('live', start, end)) == exact(reference.report('live', start, end))


def test_activity_changes_update_the_report_without_replaying_closed_days(db, folded):
    start, end = warm(db, folded)
    row = db.add_activity({'activity_date': start.astimezone(CASA).date().isoformat(), 'label': 'TP',
                           'quantity': 12, 'unit': 'kg'})
    added = analytics.report('live', start, end)
    assert exact(added) == exact(reference.report('live', start, end))
    assert added['production_sec']['total_quantity'] == 12
    db.delete_activity(row['id'])
    assert exact(analytics.report('live', start, end)) == exact(reference.report('live', start, end))
    assert max(folded) <= ONE_DAY_ROWS


def test_new_reading_and_heatmap_toggle_replay_only_the_last_day(db, folded):
    start, end = warm(db, folded)
    put(db, [one_row(end - timedelta(seconds=1), p=180.0)])
    assert_parity(start, end)
    assert_parity(start, end, heatmap=True)
    assert_parity(start, end)
    assert len(folded) == 3 and max(folded) <= ONE_DAY_ROWS


def test_checkpoints_are_bounded_and_modes_stay_separate(db, folded):
    start, end = SCENARIOS['plain'](db)
    for hours in range(7):
        assert_parity(start + timedelta(hours=hours), end)
    assert len(analytics.CHECKPOINTS) == analytics.CHECKPOINT_LIMIT <= 6
    assert analytics.report('demo', start, end)['samples'] == 0
    assert_parity(start, end)


def test_states_are_never_mutated_by_replays(db, folded):
    start, end = warm(db, folded, 'tariff_changes')
    _, state = next(iter(analytics.CHECKPOINTS.values()))

    def frozen():
        return repr({**state, 'mean_p': state['mean_p'].intervals, 'mean_s': state['mean_s'].intervals})

    before = frozen()
    for minutes in (0, 5, 60):
        assert_parity(start, end - timedelta(minutes=minutes), heatmap=True)
    assert frozen() == before


def test_concurrent_reports_share_one_build(db, folded):
    start, end = SCENARIOS['plain'](db)
    expected = exact(reference.calculate_report('live', start, end, db.versions()))
    with ThreadPoolExecutor(4) as workers:
        reports = list(workers.map(lambda i: analytics.report('live', start, end, heatmap=bool(i % 2)), range(4)))
    assert {exact({k: v for k, v in r.items() if k != 'hourly_heatmap'}) for r in reports} == {expected}
    assert sum(count > 2 * 1440 for count in folded) == 1
    assert not analytics.CHECKPOINT_BUILDS


def test_failed_build_is_released(db, folded, monkeypatch):
    start, end = SCENARIOS['plain'](db)
    with monkeypatch.context() as patch:
        patch.setattr(analytics.ReportFold, 'snapshot', lambda self: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            analytics.report('live', start, end)
    assert not analytics.CHECKPOINT_BUILDS and not analytics.CHECKPOINTS
    assert_parity(start, end)
