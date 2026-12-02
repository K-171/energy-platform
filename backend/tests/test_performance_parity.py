"""Optimised reports must equal the frozen pre-optimisation implementation, byte for byte."""
import hashlib
import json
import random
from datetime import datetime, timedelta

import pytest

from app import analytics, pdf
from app.engine import CASA, UTC
from parity_reference import analytics as reference

DAY = timedelta(days=1)


def local(*args):
    return datetime(*args, tzinfo=CASA).astimezone(UTC)


def exact(report):
    return json.dumps(report, default=str, ensure_ascii=False)


def invoice_id(report):
    return hashlib.sha256(json.dumps(report, default=str, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def assert_parity(start, end, **options):
    expected = reference.calculate_report('live', start, end, analytics.store.versions(), **options)
    analytics.CACHE.clear()
    actual = analytics.report('live', start, end, **options)
    assert exact(actual) == exact(expected)
    assert invoice_id(actual) == invoice_id(expected)
    return actual


def readings(start, end, *, seed=1, energy=1000.0, reactive=None, step=60, gaps=(), resets=(), drop=0.0, jitter=True):
    """Live-like rows: jittered minute timestamps, energy block read a few seconds earlier."""
    rng = random.Random(seed)
    rows, t, varh = [], start, 500.0
    while t < end:
        at = t + timedelta(microseconds=rng.randrange(400_000)) if jitter else t
        t += timedelta(seconds=step) + (timedelta(milliseconds=rng.randrange(-40, 60)) if jitter else timedelta())
        hour = at.astimezone(CASA).hour
        p = (55 if 8 <= hour < 18 else 4) + 30 * rng.random() ** 3
        q = p * (.4 + .3 * rng.random())
        energy += p / 60
        varh += q / 60
        if any(at >= r for r in resets):
            resets = tuple(r for r in resets if at < r)
            energy, varh = 5.0, 2.0
        if any(a <= at < b for a, b in gaps):
            continue
        missing = rng.random() < drop
        read = None if missing else (at - timedelta(milliseconds=rng.randrange(20_000))).isoformat()
        rows.append(('live', at.isoformat(), read, None if missing else round(energy, 4), 0.0,
                     None if rng.random() < drop else p, None if rng.random() < drop else q,
                     None if rng.random() < drop else (p * p + q * q) ** .5,
                     None if rng.random() < drop else .85, 'ok', None,
                     None if reactive is None or missing or rng.random() > reactive else round(varh, 4)))
    return rows


def put(db, rows):
    with db.connect() as con:
        con.executemany(f'INSERT INTO readings ({db.READING_COLUMNS},reactive_imported) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', rows)


def tariff(db, at, **changes):
    db.save_tariff({**db.default_tariff(), 'effective_at': at.isoformat(), **changes})


COURSE = dict(subscribed_kva='60', annual_kva_premium='360', fixed_monthly='120', pf_method='course',
              exceedance_method='course', fixed_allocation='Quote-part documentée')


def scenario_plain(db):
    start = local(2026, 11, 9)
    put(db, readings(start - timedelta(minutes=5), start + 4 * DAY))
    return start, start + 4 * DAY


def scenario_tariff_changes(db):
    start = local(2026, 11, 9)
    tariff(db, start + timedelta(hours=30, seconds=17, microseconds=250), prices_include_vat=True, vat_rate='.2',
           rates={'HC': '.8113', 'HPL': '1.2077', 'HP': '1.6391'}, co2_kg_per_kwh='.712')
    tariff(db, start + 2 * DAY, **COURSE, vat_rate='.14')
    tariff(db, start + 3 * DAY + timedelta(hours=9, minutes=3), operating_days=[0, 2, 5], operating_start_minute=0,
           operating_end_minute=1440, seasons=[
               {'name': 'Hiver', 'start': '10-15', 'end': '03-31', 'periods': [
                   {'code': 'HP', 'start_minute': 0, 'end_minute': 613}, {'code': 'HC', 'start_minute': 613, 'end_minute': 1440}]},
               {'name': 'Été', 'start': '04-01', 'end': '10-14', 'periods': [{'code': 'HPL', 'start_minute': 0, 'end_minute': 1440}]}])
    put(db, readings(start - timedelta(minutes=5), start + 4 * DAY + timedelta(hours=7), seed=2, reactive=1))
    return start, start + 4 * DAY + timedelta(hours=7)


def scenario_resets(db):
    start = local(2026, 11, 9)
    put(db, readings(start, start + 4 * DAY, seed=3, reactive=1,
                     resets=(start + timedelta(hours=11), start + 3 * DAY + timedelta(seconds=40))))
    return start, start + 4 * DAY


def scenario_long_gaps(db):
    start = local(2026, 11, 9)
    midnight = start + 3 * DAY
    put(db, readings(start - timedelta(hours=1), start + 4 * DAY, seed=4, reactive=.3, gaps=(
        (start - timedelta(minutes=20), start + timedelta(minutes=14)),
        (start + timedelta(hours=20), start + timedelta(hours=27)),
        (midnight - timedelta(minutes=4), midnight + timedelta(minutes=3)))))
    return start, start + 4 * DAY


def scenario_missing_values(db):
    start = local(2026, 11, 9)
    put(db, readings(start, start + 4 * DAY, seed=5, reactive=.5, drop=.08))
    return start, start + 4 * DAY


def scenario_sparse_reactive(db):
    start = local(2026, 11, 9)
    tariff(db, start - DAY, **COURSE)
    put(db, readings(start, start + 4 * DAY, seed=6, reactive=.02))
    return start, start + 4 * DAY


def scenario_month_boundary(db):
    start = local(2026, 11, 28)
    tariff(db, start - DAY, **COURSE)
    put(db, readings(start, start + 5 * DAY, seed=7, reactive=1))
    return start, start + 5 * DAY - timedelta(hours=3, seconds=11)


def scenario_before_first_tariff(db):
    start = local(2026, 11, 9)
    with db.connect() as con:
        con.execute('DELETE FROM tariff_versions')
    tariff(db, start + DAY + timedelta(hours=5, seconds=31))
    put(db, readings(start, start + 4 * DAY, seed=8))
    return start, start + 4 * DAY


def scenario_exact_minutes(db):
    start = local(2026, 11, 9)
    put(db, readings(start, start + 4 * DAY, seed=9, jitter=False, reactive=1))
    return start, start + 4 * DAY


def casablanca_changes():
    cursor, stop, found = datetime(2026, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), []
    while cursor < stop:
        if cursor.astimezone(CASA).utcoffset() != (cursor - timedelta(hours=1)).astimezone(CASA).utcoffset():
            found.append(cursor)
        cursor += timedelta(hours=1)
    return found


CHANGES = casablanca_changes()


def scenario_clock_change(db, change, days_before):
    day = change.astimezone(CASA).date() - timedelta(days=days_before)
    start = local(day.year, day.month, day.day)
    put(db, readings(start, start + 4 * DAY, seed=10, reactive=1))
    return start, start + 4 * DAY


SCENARIOS = {name[9:]: value for name, value in globals().items()
             if name.startswith('scenario_') and name != 'scenario_clock_change'}
for index, change in enumerate(CHANGES):
    for days in (0, 2, 3):
        SCENARIOS[f'clock_change_{index}_day_{days}'] = lambda db, c=change, d=days: scenario_clock_change(db, c, d)


def test_the_year_contains_both_clock_changes():
    assert len(CHANGES) >= 2


@pytest.mark.parametrize('name', SCENARIOS)
def test_reports_match_the_reference(db, name):
    start, end = SCENARIOS[name](db)
    assert_parity(start, end, heatmap=True)
    assert_parity(start, end)
    # Hourly buckets, minute buckets, and limits that fall inside an interval.
    assert_parity(start + timedelta(hours=7, seconds=13), start + timedelta(hours=44, seconds=41), heatmap=True)
    assert_parity(start, start + DAY, minute=True)


@pytest.mark.parametrize('limit', ['3', '40', '70'])
def test_feeder_limit_parity(db, monkeypatch, limit):
    monkeypatch.setenv('ENERGY_MAX_FEEDER_KW', limit)
    start, end = scenario_plain(db)
    expected = reference.report('live', start, end)
    assert exact(analytics.report('live', start, end)) == exact(expected)
    assert expected['invalid'] > 0


def test_demo_mode_and_empty_period_parity(db):
    db.seed_demo(3)
    end = datetime.now(UTC).replace(second=0, microsecond=0)
    start = end - timedelta(days=3)
    expected = reference.report('demo', start, end, heatmap=True)
    assert exact(analytics.report('demo', start, end, heatmap=True)) == exact(expected)
    assert_parity(local(2026, 3, 1), local(2026, 3, 4), heatmap=True)


@pytest.mark.parametrize('name', ['tariff_changes', 'month_boundary', 'long_gaps'])
def test_pdf_text_parity(db, monkeypatch, name):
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
    start, end = SCENARIOS[name](db)
    texts = []
    for report in (reference.calculate_report('live', start, end, db.versions()), analytics.report('live', start, end)):
        blocks.clear()
        pdf.make_pdf(json.loads(json.dumps(report, default=str)), 'FE-PARITE')
        texts.append(list(blocks))
    assert texts[0] == texts[1] and len(texts[0]) > 50
