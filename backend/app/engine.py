"""Pure, reusable engineering/billing functions; no hardware or database dependencies.

Energy in kWh, power in kW/kVA/kvar, money in MAD. Financial arithmetic uses
Decimal and ROUND_HALF_UP at invoice-line level, never binary floats.
"""
from datetime import datetime, timedelta, timezone
from bisect import bisect_left, bisect_right
from collections import deque
from itertools import accumulate
from decimal import Decimal, ROUND_HALF_UP
from math import sqrt, tan, acos, isfinite
from zoneinfo import ZoneInfo
from importlib.resources import files

UTC = timezone.utc
with files('tzdata.zoneinfo').joinpath('Africa/Casablanca').open('rb') as _tzfile:
    CASA = ZoneInfo.from_file(_tzfile,key='Africa/Casablanca')
D = lambda x: Decimal(str(x))
CENT = Decimal('0.01')


def money(x):
    return D(x).quantize(CENT, rounding=ROUND_HALF_UP)


def parse_time(value):
    v = datetime.fromisoformat(value.replace('Z', '+00:00')) if isinstance(value, str) else value
    if v.tzinfo is None:
        raise ValueError('Timezone required')
    return v.astimezone(UTC)


def energy_delta(initial, final, *, rollover=None):
    if initial is None or final is None:
        return None, 'missing'
    a, b = D(initial), D(final)
    if not a.is_finite() or not b.is_finite() or a < 0 or b < 0:
        return None, 'invalid'
    if b < a:
        if rollover is not None and a > D(rollover) * D('.9') and b < D(rollover) * D('.1'):
            return D(rollover) - a + b, 'rollover_verified'
        return None, 'reset_or_rollover'
    return b - a, 'ok'


def counter_delta(a, b):
    """energy_delta for two indexes already converted to Decimal."""
    if not a.is_finite() or not b.is_finite() or a < 0 or b < 0:
        return None, 'invalid'
    if b < a:
        return None, 'reset_or_rollover'
    return b - a, 'ok'


def integrate_power(samples, max_gap_seconds=120):
    """Trapezoidal fallback. Missing spans are NOT silently filled."""
    total = D(0)
    for (t0, p0), (t1, p1) in zip(samples, samples[1:]):
        dt = (parse_time(t1) - parse_time(t0)).total_seconds()
        if p0 is None or p1 is None or dt <= 0 or dt > max_gap_seconds:
            raise ValueError('Interpolation impossible: intervalle manquant ou invalide.')
        total += (D(p0) + D(p1)) / 2 * D(dt) / 3600
    return {'energy_kwh': total, 'estimated': True, 'method': 'trapezoidal',
            'uncertainty': 'Interpolation linéaire; transitoires entre mesures inconnus.'}


def electrical_check(voltage_ll_v, current_a, displacement_pf):
    if not (voltage_ll_v >= 0 and current_a >= 0 and 0 <= displacement_pf <= 1):
        raise ValueError('Invalid electrical inputs')
    s = sqrt(3) * voltage_ll_v * current_a / 1000
    p = s * displacement_pf
    return {'p_kw': p, 'q_kvar': s * sqrt(1-displacement_pf**2), 's_kva': s}


def average_power(energy_kwh, hours):
    return None if hours <= 0 else D(energy_kwh) / D(hours)


def savings(reference, after, equivalent=False, production_before=None, production_after=None):
    if D(reference) <= 0:
        raise ValueError('La référence doit être positive.')
    if not equivalent:
        if production_before is None or production_after is None or min(D(production_before), D(production_after)) <= 0:
            return {'available': False, 'reason': 'Conditions de production non comparables; normalisation requise.'}
        reference = D(reference) * D(production_after) / D(production_before)
    delta = D(reference) - D(after)
    return {'available': True, 'energy_kwh': delta, 'percent': delta / D(reference) * 100}


def specific_energy(energy, production):
    return None if production is None or D(production) <= 0 else D(energy) / D(production)


def payback(investment, annual_net_savings):
    return None if D(annual_net_savings) <= 0 else D(investment) / D(annual_net_savings)


def compensation(p_kw, initial_dpf, target_dpf):
    if p_kw < 0 or not 0 < initial_dpf <= target_dpf <= 1:
        raise ValueError('Utiliser 0 < DPF initial <= DPF cible <= 1.')
    q0 = p_kw * tan(acos(initial_dpf))
    qc = p_kw * (tan(acos(initial_dpf)) - tan(acos(target_dpf)))
    return {'qc_kvar': qc, 's_before_kva': p_kw / initial_dpf,
            's_after_kva': sqrt(p_kw**2 + (q0-qc)**2), 'theoretical': True}


def select_tariff(versions, instant):
    instant = parse_time(instant)
    eligible = [v for v in versions if parse_time(v['effective_at']) <= instant]
    return max(eligible, key=lambda v: parse_time(v['effective_at'])) if eligible else None


def month_day(text):
    return int(text[:2]) * 100 + int(text[3:])


def season_covers(season, day):
    first, last = month_day(season['start']), month_day(season['end'])
    return first <= day <= last if first <= last else day >= first or day <= last


def period_at(config, instant):
    local = parse_time(instant).astimezone(CASA)
    day, minute = local.month * 100 + local.day, local.hour * 60 + local.minute
    for s in config['seasons']:
        if season_covers(s, day):
            for p in s['periods']:
                if p['start_minute'] <= minute < p['end_minute']:
                    return p['code']
    raise ValueError('Tariff schedule does not cover instant')


def allocate_interval(start, end, kwh, versions, max_gap=120, *, schedule=None):
    """Traverse absolute time: skipped/repeated civil hours are handled by zoneinfo.

    Long gaps remain unallocated. Short intervals crossing a tariff boundary are
    explicitly marked estimated: counter deltas alone do not locate the load.
    """
    start, end = parse_time(start), parse_time(end)
    seconds = (end-start).total_seconds()
    if seconds <= 0:
        raise ValueError('Interval must be positive')
    if seconds > max_gap:
        return [], D(kwh), 'gap'
    cursor, segments = start, []
    if schedule is None:
        ordered = sorted(versions, key=lambda v: parse_time(v['effective_at']))
        schedule = ([parse_time(v['effective_at']) for v in ordered], ordered)
    effective_dates, ordered = schedule
    while cursor < end:
        nxt = min(end, cursor.replace(second=0, microsecond=0) + timedelta(minutes=1))
        for change in effective_dates:
            if cursor < change < nxt:
                nxt = change
        index = bisect_right(effective_dates, cursor) - 1
        config = ordered[index] if index >= 0 else None
        code = period_at(config, cursor) if config else None
        fraction = D((nxt-cursor).total_seconds()) / D(seconds)
        segments.append({'start': cursor, 'end': nxt, 'config': config, 'code': code,
                         'energy': D(kwh)*fraction})
        cursor = nxt
    keys = {(s['config']['id'] if s['config'] else None, s['code']) for s in segments}
    unallocated = sum((s['energy'] for s in segments if s['code'] is None), D(0))
    return [s for s in segments if s['code'] is not None], unallocated, 'estimated_boundary' if len(keys)>1 else 'ok'


def charge_line(kwh, rate, vat_rate, includes_vat):
    gross_base = D(kwh) * D(rate)
    net = gross_base / (1+D(vat_rate)) if includes_vat else gross_base
    net = money(net)
    tax = money(net * D(vat_rate))
    return {'net': net, 'tax': tax, 'total': net+tax}


def contractual_charges(config, monthly_fraction, *, demand_kva=None, demand_verified=False, monthly_pf=None):
    """Fixed charges prorated by civil-month fraction, explicit departmental policy.

    Historical active kW is never substituted for verified billing apparent kVA.
    """
    fraction = D(monthly_fraction)
    subscription = D(0)
    if config.get('subscribed_kva') is not None and config.get('annual_kva_premium') is not None:
        subscription = D(config['annual_kva_premium']) / 12 * D(config['subscribed_kva']) * fraction
    exceedance, penalty = None, None
    if config.get('exceedance_method') == 'course' and demand_verified and demand_kva is not None:
        exceedance = D('1.5') * D(config['annual_kva_premium']) / 12 * max(D(0), D(demand_kva)-D(config['subscribed_kva'])) * fraction
    # PF surcharge requires the energy-charge basis and is computed only by a
    # caller supplying verified billing PF; the current feed cannot supply it.
    return {'subscription': money(subscription), 'other': money(D(config['fixed_monthly'])*fraction),
            'exceedance': money(exceedance) if exceedance is not None else None,
            'pf_penalty': penalty, 'pf_available': monthly_pf is not None}


def pf_surcharge(base, pf, threshold):
    return None if pf is None else money(2 * max(D(0), D(threshold)-D(pf)) * D(base))


def percentile(values, fraction):
    """Linear interpolation between adjacent ranks of a measured sample."""
    ordered = sorted(values)
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


class RollingMean:
    """Resumable time-weighted trapezoidal mean, one observed interval at a time."""
    __slots__ = ('window', 'window_seconds', 'max_gap_seconds', 'intervals', 'area')

    def __init__(self, window_seconds=600, max_gap_seconds=120):
        self.window = timedelta(seconds=window_seconds)
        self.window_seconds, self.max_gap_seconds = window_seconds, max_gap_seconds
        self.intervals = deque()
        self.area = 0.0

    def copy(self):
        other = RollingMean(self.window_seconds, self.max_gap_seconds)
        other.intervals, other.area = self.intervals.copy(), self.area
        return other

    def push(self, left, first, right, last, seconds):
        intervals = self.intervals
        if first is None or last is None or not 0 < seconds <= self.max_gap_seconds:
            intervals.clear()
            self.area = 0.0
            return None
        full = (first + last) / 2 * seconds
        intervals.append((left, right, first, last, full))
        area = self.area + full
        boundary = right - self.window
        while intervals and intervals[0][1] <= boundary:
            area -= intervals.popleft()[4]
        self.area = area
        left, rightmost, first, last, _ = intervals[0]
        if left > boundary:
            return None
        excess = (boundary - left).total_seconds()
        on_boundary = first + (last - first) * excess / (rightmost - left).total_seconds()
        return (area - (first + on_boundary) / 2 * excess) / self.window_seconds


def rolling_power(samples, *, window_seconds=600, max_gap_seconds=120):
    """Time-weighted trapezoidal mean at observed window endpoints."""
    mean = RollingMean(window_seconds, max_gap_seconds)
    averages = {}
    for (left, first), (right, last) in zip(samples, samples[1:]):
        value = mean.push(left, first, right, last, (right - left).total_seconds())
        if value is not None:
            averages[right] = value
    return averages


def load_duration_points(samples, max_points=60):
    """Duration-weighted ranks over covered, adjacent samples only."""
    weights = [0.0] * len(samples)
    for i, (a, b) in enumerate(zip(samples, samples[1:])):
        duration = (b[0] - a[0]).total_seconds()
        if a[1] is not None and b[1] is not None and 0 < duration <= 120:
            weights[i] += duration / 2
            weights[i + 1] += duration / 2
    ordered = sorted(((row[1], row[2], weight) for row, weight in zip(samples, weights) if weight),
                     key=lambda row: row[0], reverse=True)
    return load_duration_curve(ordered, max_points)


def load_duration_curve(ordered, max_points=60):
    """Ranks of (power, apparent power, weight) rows already sorted by decreasing power."""
    count = min(len(ordered), max_points)
    if count < 2:
        return []
    weights = [row[2] for row in ordered]
    total = sum(weights)
    cumulative = list(accumulate(weights))
    index = 0
    points = []
    for rank in range(count):
        fraction = rank / (count - 1)
        index = min(bisect_left(cumulative, fraction * total, index), len(ordered) - 1)
        if rank == count - 1:
            index = len(ordered) - 1
        p, s, _ = ordered[index]
        points.append({'percent_time': 100 * fraction, 'power_kw': p, 'apparent_power_kva': s})
    return points


def equivalent_power_factor(active, reactive):
    active, reactive = D(active), D(reactive)
    if active < 0 or not (active or reactive):
        return None
    return active / (active * active + reactive * reactive).sqrt()


def subscribed_power_curve(peak_kva, premium, *, existing_kva=None):
    """Monthly charges on the supplied premium's tax basis."""
    peak_kva, premium = D(peak_kva), D(premium)
    candidates = {peak_kva * D(percent) / 100 for percent in range(50, 151, 5)}
    if existing_kva is not None:
        candidates.add(D(existing_kva))
    curve = []
    for candidate in sorted(candidates):
        config = {'subscribed_kva': candidate, 'annual_kva_premium': premium,
                  'fixed_monthly': 0, 'exceedance_method': 'course'}
        charges = contractual_charges(config, 1, demand_kva=peak_kva, demand_verified=True)
        curve.append({'subscribed_kva': candidate, 'monthly_subscription_mad': charges['subscription'],
                      'monthly_exceedance_mad': charges['exceedance'],
                      'total_monthly_mad': charges['subscription'] + charges['exceedance']})
    optimal = min(curve, key=lambda point: (point['total_monthly_mad'], abs(point['subscribed_kva'] - peak_kva)))
    return {'curve': curve, 'optimal_kva': optimal['subscribed_kva']}
