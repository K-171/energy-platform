from bisect import bisect_right
from collections import OrderedDict, defaultdict
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import logging
from heapq import merge
import math
from operator import itemgetter
import os
import threading
import tzdata
from . import store
from .engine import (
    CASA, D, RollingMean, UTC, charge_line, compensation, contractual_charges,
    counter_delta, electrical_check, equivalent_power_factor, load_duration_curve, money,
    parse_time, percentile, period_at, pf_surcharge, season_covers, specific_energy,
)

CACHE = OrderedDict()
CACHE_LOCK = threading.Lock()
# Accumulator states at a closed civil midnight, shared by every report with the same start.
CHECKPOINTS = OrderedDict()
CHECKPOINT_LIMIT = 4
CHECKPOINT_LOCK = threading.Lock()
CHECKPOINT_BUILDS = {}
PENDING = {}
LOGGER = logging.getLogger(__name__)
DEFAULT_MAX_FEEDER_KW = D('500.0')


def feeder_limit_kw():
    try:
        limit = D(os.environ.get('ENERGY_MAX_FEEDER_KW', DEFAULT_MAX_FEEDER_KW))
        if limit.is_finite() and limit > 0:
            return limit
    except InvalidOperation:
        pass
    LOGGER.warning('ENERGY_MAX_FEEDER_KW invalide. Plafond par défaut maintenu à 500 kW.')
    return DEFAULT_MAX_FEEDER_KW


def bucket_power_factor(bucket):
    if bucket['pq_n']:
        apparent = math.hypot(bucket['pf_p_sum'], bucket['pf_q_sum'])
        return bucket['pf_p_sum'] / apparent if apparent else None
    return bucket['pf_sum'] / bucket['pf_n'] if bucket['pf_n'] else None


def indicative_gap_cost(energy, start, configs):
    if not energy or not configs or parse_time(configs[0]['effective_at']) > start:
        return None
    # The counter delta does not locate consumption inside a gap.
    rates = [D(rate) * (1 if config['prices_include_vat'] else 1 + D(config['vat_rate']))
             for config in configs for rate in config['rates'].values()]
    return {'minimum': money(energy * min(rates)), 'maximum': money(energy * max(rates))}


def civil_month_fraction(start,end):
    cursor, total = start, D(0)
    while cursor<end:
        local=cursor.astimezone(CASA)
        y,m=local.year,local.month
        next_month=datetime(y+1,1,1,tzinfo=CASA) if m==12 else datetime(y,m+1,1,tzinfo=CASA)
        month_start=datetime(y,m,1,tzinfo=CASA).astimezone(UTC)
        month_end=next_month.astimezone(UTC)
        stop=min(end,month_end)
        total+=D((stop-cursor).total_seconds())/D((month_end-month_start).total_seconds())
        cursor=stop
    return total


@dataclass
class AuditSpan:
    start: datetime
    end: datetime
    config: dict
    energy: dict = field(default_factory=lambda: defaultdict(lambda: D(0)))
    metered_active: Decimal = D(0)
    metered_reactive: Decimal = D(0)
    p: float = 0.0
    q: float = 0.0
    peak_kva: float | None = None


def audit_spans(start, end, effective, versions):
    spans = []
    for i, config in enumerate(versions):
        cursor = max(start, effective[i])
        stop = min(end, effective[i + 1]) if i + 1 < len(effective) else end
        while cursor < stop:
            local = cursor.astimezone(CASA)
            year, month = local.year, local.month
            next_month = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=CASA)
            boundary = min(stop, next_month.astimezone(UTC))
            spans.append(AuditSpan(cursor, boundary, config))
            cursor = boundary
    return spans


def operating_at(config, local):
    minute = 60 * local.hour + local.minute
    return (local.weekday() in config['operating_days']
            and config['operating_start_minute'] <= minute < config['operating_end_minute'])


def annualize(amount, coverage_percent, seconds):
    if coverage_percent >= 80 and seconds >= 86400:
        return money(D(amount) * D(365 * 86400) / D(seconds))
    return None


def baseload_metrics(off_samples, off_energy, lines, allocated, coverage, seconds):
    # off_samples is sorted, so percentile() re-sorts in linear time and the count is a bisection.
    standby = percentile(off_samples, 0.10) if len(off_samples) >= 10 else None
    anomalies = None if standby is None else len(off_samples) - bisect_right(off_samples, max(2 * standby, standby + 5))
    off_kwh = sum(off_energy.values(), D(0))
    cost = total_cost = D(0)
    energy_lines = [line for line in lines if line['energy_kwh'] is not None]
    for line in energy_lines:
        total_cost += line['total']
        if line['energy_kwh']:
            off = off_energy.get((line['version_id'], line['period']), D(0))
            cost += money(line['total'] * off / line['energy_kwh'])
    return {'standby_kw': standby, 'off_hours_samples': len(off_samples),
            'standby_anomalies_count': anomalies, 'operating_energy_kwh': allocated - off_kwh,
            'off_hours_energy_kwh': off_kwh, 'off_hours_cost_mad': cost,
            'operating_cost_mad': total_cost - cost,
            'off_hours_share_percent': 100 * off_kwh / allocated if allocated else None,
            'annualized_off_hours_cost_mad': annualize(cost, coverage, seconds) if energy_lines else None,
            'annualization_note': 'Projection indicative sur 365 jours, à profil et tarifs constants.'}


def demand_metrics(fold, average):
    peak_p = fold.peak_p
    selected = []
    for item in merge(fold.peaks_base, sorted(fold.peaks)):
        if all(abs(item[1] - other[1]) >= timedelta(minutes=30) for other in selected):
            selected.append(item)
            if len(selected) == 5:
                break
    peaks = []
    for negative, instant, apparent in selected:
        span = fold.span_at(instant - timedelta(microseconds=1))
        code = period_at(span.config, instant - timedelta(microseconds=1)) if span else None
        peaks.append({'timestamp_local': instant.astimezone(CASA).isoformat(), 'power_10min_kw': -negative,
                      'apparent_10min_kva': apparent, 'period': code})
    return {'peak_10min_kw': peak_p, 'peak_10min_kva': fold.peak_s,
            'peak_instant_kw': fold.peak_instant,
            'load_factor': average / D(peak_p) if average is not None and average > 0 and peak_p and peak_p > 0 else None,
            'top_peaks': peaks, 'load_duration_curve': load_duration_curve(fold.duration_rows()),
            'method': 'Moyennes glissantes pondérées sur 10 min. Chaque fenêtre exclut les ruptures de mesure de plus de 120 s.'}


def pf_with_basis(active, reactive, p, q):
    metered = equivalent_power_factor(active, reactive)
    if metered is not None:
        return metered, 'metered_kvarh'
    indicative = equivalent_power_factor(p, q)
    return (indicative, 'indicative_pq') if indicative is not None else (None, None)


def tariff_penalties(spans, active, reactive, p, q):
    equivalent, basis = pf_with_basis(active, reactive, p, q)
    details = []
    for span in spans:
        config = span.config
        if config['pf_method'] != 'course' and config['exceedance_method'] != 'course':
            continue
        factor, factor_basis = pf_with_basis(span.metered_active, span.metered_reactive, span.p, span.q)
        # This call enables the course formula in the simulation only.
        charges = contractual_charges(config, civil_month_fraction(span.start, span.end),
                                      demand_kva=span.peak_kva, demand_verified=span.peak_kva is not None)
        net_energy = sum((charge_line(kwh, config['rates'][code], config['vat_rate'],
                                      config['prices_include_vat'])['net'] for code, kwh in span.energy.items()), D(0))
        net_power = sum((charge_line(1, amount, config['vat_rate'], config['prices_include_vat'])['net']
                         for amount in (charges['subscription'], charges['exceedance']) if amount is not None), D(0))
        exceedance = (charge_line(1, charges['exceedance'], config['vat_rate'], config['prices_include_vat'])['net']
                      if charges['exceedance'] is not None else None)
        base = net_energy + net_power
        penalty = pf_surcharge(base, factor, config['pf_threshold']) if config['pf_method'] == 'course' and base else None
        details.append({'version_id': config['id'], 'start_local': span.start.astimezone(CASA).isoformat(),
                        'end_local': span.end.astimezone(CASA).isoformat(), 'peak_10min_kva': span.peak_kva,
                        'equivalent_pf': factor, 'pf_basis': factor_basis, 'pf_base_mad': base,
                        'pf_penalty_mad': penalty, 'exceedance_mad': exceedance})

    def total_if_available(key):
        amounts = [line[key] for line in details if line[key] is not None]
        return sum(amounts, D(0)) if amounts else None

    return {'equivalent_pf': equivalent, 'pf_basis': basis, 'pf_penalty_mad': total_if_available('pf_penalty_mad'),
            'exceedance_mad': total_if_available('exceedance_mad'), 'indicative': True, 'amount_basis': 'HT',
            'spans': details, 'metered_active_kwh': active, 'metered_reactive_kvarh': reactive,
            'note': 'Simulation hors facture par mois civil et version tarifaire. Les charges de puissance sont proratisées. Les pointes sur 10 min et le PF calculé nécessitent une validation contractuelle.'}


def production_indicator(activities, energy, covered, has_intervals):
    if not activities:
        return None
    units = {row['unit'] for row in activities}
    if len(units) != 1:
        return {'available': False, 'reason': 'Les activités de la période utilisent des unités différentes.'}
    if not has_intervals:
        return {'available': False, 'reason': 'Aucun intervalle d’énergie exploitable pour les dates d’activité.'}
    quantity = sum((D(row['quantity']) for row in activities), D(0))
    return {'available': True, 'energy_per_unit': specific_energy(energy, quantity), 'total_quantity': quantity,
            'unit': units.pop(), 'entries_count': len(activities), 'coverage_percent': covered,
            'basis': 'Énergie connue sur la période divisée par les quantités enregistrées aux dates civiles sélectionnées.'}


def metered_pf_interval(start, end, first, last, spans):
    """Active and reactive energy between two (instant, active index, reactive index) anchors."""
    t0, active0, reactive0 = first
    t1, active1, reactive1 = last
    active, _ = counter_delta(active0, active1)
    reactive, _ = counter_delta(reactive0, reactive1)
    if active is None or reactive is None:
        return D(0), D(0)
    seconds = (t1 - t0).total_seconds()
    left, right = max(start, t0), min(end, t1)
    long_interval = seconds > 120
    if left >= right or (long_interval and (left != t0 or right != t1)):
        return D(0), D(0)
    total = D(seconds)
    for span in spans:
        a0, a1 = max(left, span.start), min(right, span.end)
        if a0 < a1 and (not long_interval or (a0 == t0 and a1 == t1)):
            portion = D((a1 - a0).total_seconds()) / total
            span.metered_active += active * portion
            span.metered_reactive += reactive * portion
    portion = D((right - left).total_seconds()) / total
    return active * portion, reactive * portion


def gap_carbon_factor(left, right, spans, span_at):
    # A known total spanning a factor change cannot be allocated by duration.
    if span_at(left) is None:
        return None
    factors = {D(span.config['co2_kg_per_kwh']) for span in spans
               if span.start < right and span.end > left}
    return factors.pop() if len(factors) == 1 else None


INSIGHT_SEVERITY = {'critical': 0, 'warning': 1, 'info': 2}


def insight(identifier, severity, category, title, detail, savings, basis, tab, **extra):
    return {'id': identifier, 'severity': severity, 'category': category, 'title': title,
            'detail': detail, 'estimated_annual_savings_mad': savings, 'basis': basis, 'target_tab': tab, **extra}


def ranked_insights(insights):
    def rank(item):
        value = item['estimated_annual_savings_mad']
        return (INSIGHT_SEVERITY[item['severity']], value is None, -D(value or 0), item['id'])

    return sorted(insights, key=rank)


def audit_insights(report, versions, config, seconds):
    items = []
    coverage = report['coverage_percent']
    shift_energy = shift_saving = D(0)
    for line in report['lines']:
        if line['period'] != 'HP' or not line['energy_kwh']:
            continue
        tariff = versions[line['version_id']]
        hp = D(tariff['rates']['HP'])
        destination = min(D(tariff['rates'][code]) for code in ('HC', 'HPL'))
        if hp > destination:
            shifted = line['energy_kwh'] * D('0.30')
            shift_energy += shifted
            shift_saving += shifted * (hp - destination) * (
                1 if tariff['prices_include_vat'] else 1 + D(tariff['vat_rate']))
    if shift_energy:
        items.append(insight('shift_hp', 'info', 'load_shifting', 'Décaler une partie de la charge de pointe',
                             'Étudier le transfert des usages flexibles vers les heures pleines ou creuses les moins chères.',
                             annualize(shift_saving, coverage, seconds),
                             'Scénario de transfert de 30 % des kWh répartis en heures de pointe. Écart de coût TTC à profil constant.',
                             'optimization', shifted_energy_kwh=shift_energy, estimated_period_savings_mad=money(shift_saving)))

    baseload = report['baseload_audit']
    off_share = baseload['off_hours_share_percent']
    anomalies = baseload['standby_anomalies_count'] or 0
    if (off_share is not None and off_share > 15) or anomalies:
        cost = baseload['annualized_off_hours_cost_mad']
        items.append(insight('off_hours', 'warning', 'baseload', 'Examiner la consommation hors activité',
                             'Identifier les équipements nécessaires en veille et les usages dont l’arrêt peut être planifié.',
                             money(cost * D('0.20')) if cost is not None else None,
                             'Scénario indicatif de réduction de 20 % du coût d’énergie hors activité.', 'consumption'))

    load_factor = report['demand_analysis']['load_factor']
    if load_factor is not None and load_factor < D('0.35'):
        items.append(insight('low_load_factor', 'warning', 'demand', 'Réduire les pointes de puissance',
                             'Examiner les usages simultanés aux heures des pointes pour évaluer un séquencement des démarrages.',
                             None, 'Puissance moyenne divisée par la pointe observée sur 10 minutes.', 'optimization'))

    simulation = report['tariff_simulation']
    pf = simulation['equivalent_pf']
    if config and pf is not None and pf < D(config['pf_threshold']):
        active = report['average_kw'] or report['demand_analysis']['peak_10min_kw'] or report['demand_analysis']['peak_instant_kw']
        qc = None
        if active and active > 0 and float(pf) > 0:
            candidate = compensation(float(active), float(pf), float(config['pf_threshold']))['qc_kvar']
            if math.isfinite(candidate):
                qc = candidate
        penalty = simulation['pf_penalty_mad']
        pf_basis = ('index actifs et réactifs synchronisés' if simulation['pf_basis'] == 'metered_kvarh'
                    else 'mesures instantanées de P et Q')
        items.append(insight('low_pf', 'warning', 'power_factor', 'Contrôler le facteur de puissance',
                             'Le dimensionnement reste théorique. Vérifier le facteur de déplacement, les harmoniques et la résonance sur site.',
                             annualize(penalty, coverage, seconds) if penalty is not None else None,
                             f'PF sur {pf_basis}. Économie HT sous l’hypothèse de suppression de la pénalité simulée.',
                             'optimization', qc_kvar=qc))
    return ranked_insights(items)


THD_REFERENCE_PCT = 8.0     # EN 50160: THDu <= 8 % (10-minute means, 95 % of a week).
THD_CURRENT_MIN_KW = 0.3    # Current THD is meaningless on the idle workshop's near-zero currents.


def harmonics_diagnostics(measured, active):
    """Instantaneous THD (PM5110 add-on block, % of the fundamental). Never part of billing."""
    def triple(pattern):
        return [measured(pattern.format(i=i, j=j), 'harmonics') for i, j in ((1, 2), (2, 3), (3, 1))]
    ln = triple('thd_voltage_l{i}_n_pct')
    ll = triple('thd_voltage_l{i}_l{j}_pct')
    current = triple('thd_current_l{i}_pct')
    voltages = [value for value in (*ln, *ll) if value is not None]
    if not voltages and all(value is None for value in current):
        return {'available': False, 'reason': 'Non mesuré : aucun bloc THD (harmonics) exploitable dans le dernier relevé.'}
    worst = max(voltages) if voltages else None
    return {'available': True, 'instantaneous': True, 'reference_pct': THD_REFERENCE_PCT,
            'voltage_ln_pct': ln, 'voltage_ll_pct': ll,
            'voltage_ln_avg_pct': measured('thd_voltage_ln_avg_pct', 'harmonics'),
            'voltage_ll_avg_pct': measured('thd_voltage_ll_avg_pct', 'harmonics'),
            'voltage_max_pct': worst, 'voltage_ok': None if worst is None else worst <= THD_REFERENCE_PCT,
            'current_pct': current, 'current_min_kw': THD_CURRENT_MIN_KW,
            'current_significant': active is not None and active > THD_CURRENT_MIN_KW,
            'note': 'Valeurs instantanées du PM5110 (% du fondamental). La référence EN 50160 (THDu ≤ 8 %) porte sur des '
                    'moyennes 10 min pendant 95 % d’une semaine. Le THD courant n’est significatif qu’en charge '
                    f'(P > {THD_CURRENT_MIN_KW:g} kW).'}


def snapshot_diagnostics(snapshot, *, synthetic=False):
    if snapshot is None:
        return None
    measurements = snapshot.get('measurements', {})
    blocks = snapshot.get('block_status', {})

    def measured(key, block):
        value = measurements.get(key)
        if blocks.get(block, {}).get('status') == 'fresh' and type(value) in (int, float) and math.isfinite(value):
            return value
        return None

    def within(values, low, high):
        if any(value is not None and not low <= value <= high for value in values):
            return False
        return None if any(value is None for value in values) else True

    def unbalance(values, warning, critical):
        if any(value is None or value < 0 for value in values) or not sum(values):
            return {'percent': None, 'status': None}
        total = sum((D(value) for value in values), D(0))
        percent = 100 * max(abs(D(value) * len(values) - total) for value in values) / total
        return {'percent': percent, 'status': 'critical' if percent > critical else 'warning' if percent >= warning else 'ok'}

    ll = [measured(f'voltage_l{a}_l{b}_v', 'voltage_ll') for a, b in ((1, 2), (2, 3), (3, 1))]
    ln = [measured(f'voltage_l{i}_n_v', 'voltage_ln') for i in (1, 2, 3)]
    current = [measured(f'current_l{i}_a', 'currents') for i in (1, 2, 3)]
    phases = [measured(f'active_power_l{i}_kw', 'power') for i in (1, 2, 3)]
    frequency = measured('frequency_hz', 'frequency')
    pf = measured('power_factor_total', 'power_factor')
    active = measured('active_power_total_kw', 'power')
    expected = discrepancy = None
    if pf is not None and abs(pf) <= 1 and all(value is not None and value >= 0 for value in (*ll, *current)):
        expected = electrical_check(sum(ll) / 3, sum(current) / 3, abs(pf))['p_kw']
        if active is not None and expected > 0:
            discrepancy = 100 * abs(active - expected) / expected
    return {'timestamp': snapshot.get('timestamp'), 'synthetic': synthetic,
            'voltage_ll_unbalance': unbalance(ll, 2, 3), 'current_unbalance': unbalance(current, 10, 20),
            'en50160': {'voltage_ln_ok': within(ln, 207, 253), 'voltage_ll_ok': within(ll, 360, 440),
                        'frequency_ok': within([frequency], 49.5, 50.5), 'instantaneous': True,
                        'note': 'Contrôle instantané des seuils de tension et de fréquence. La conformité EN 50160 exige des mesures sur la durée.'},
            'commissioning': {'measured_kw': active, 'expected_kw': expected, 'discrepancy_percent': discrepancy,
                              'reversed_ct_suspected': active is not None and active > 0.5 and any(
                                  p is not None and p < 0 for p in phases),
                              'note': 'Approximation triphasée par les tensions et courants moyens. Écart rapporté à la puissance estimée.'},
            'harmonics': harmonics_diagnostics(measured, active)}


def diagnostic_insights(diagnostics):
    if diagnostics is None:
        return []
    items = []
    for key, title in (('voltage_ll_unbalance', 'Déséquilibre des tensions entre phases'),
                       ('current_unbalance', 'Déséquilibre des courants entre phases')):
        status = diagnostics[key]['status']
        if status in ('warning', 'critical'):
            items.append(insight(key, status, 'electrical', title,
                                 'Contrôler la répartition des charges et la chaîne de mesure.',
                                 None, 'Écart maximal à la moyenne sur le dernier relevé.', 'electrical'))
    if diagnostics['commissioning']['reversed_ct_suspected']:
        items.append(insight('reversed_ct', 'critical', 'electrical', 'Polarité des TC à vérifier',
                             'Une phase présente une puissance active négative alors que le total est positif. Faire vérifier la polarité et l’ordre des phases.',
                             None, 'Contrôle de mise en service sur le dernier relevé.', 'electrical'))
    return items


def heatmap_points(start, end, hours):
    cursor = start.replace(minute=0, second=0, microsecond=0)
    while cursor < end:
        energy, seconds = hours.get(cursor, (None, 0))
        yield {'timestamp': cursor.astimezone(CASA).isoformat(),
               'energy_kwh': energy, 'coverage_percent': seconds / 36}
        cursor += timedelta(hours=1)


def report(mode,start,end,*,minute=False,heatmap=False):
    start,end=parse_time(start),parse_time(end)
    vs=store.versions()
    revision=store.report_revision(mode,start,end)
    versions=tuple((v['id'],v['created_at']) for v in vs)
    max_feeder_kw = feeder_limit_kw()
    activities = store.list_activities(start.astimezone(CASA).date(),
                                       (end - timedelta(microseconds=1)).astimezone(CASA).date()) if mode == 'live' else []
    activity_revision = tuple(row['id'] for row in activities)
    key=(str(store.DB.resolve()),mode,start,end,revision,versions,minute,heatmap,max_feeder_kw,activity_revision)
    with CACHE_LOCK:
        if key in CACHE:
            CACHE.move_to_end(key)
            return CACHE[key]
        pending=PENDING.get(key)
        owner=pending is None
        if owner:
            pending=Future()
            PENDING[key]=pending
    if not owner:
        return pending.result()
    try:
        result=calculate_report(mode,start,end,vs,minute=minute,heatmap=heatmap,max_feeder_kw=max_feeder_kw,
                                activities=activities)
        with CACHE_LOCK:
            CACHE[key]=result
            while len(CACHE)>32:
                CACHE.popitem(last=False)
        pending.set_result(result)
        return result
    except BaseException as error:
        pending.set_exception(error)
        raise
    finally:
        with CACHE_LOCK:
            PENDING.pop(key,None)


MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
MICROSECOND = timedelta(microseconds=1)
TEN_MINUTES = timedelta(minutes=10)


def utc_time(text):
    value = datetime.fromisoformat(text)
    return value if value.tzinfo is UTC else parse_time(text)


class TariffView:
    """Constants of one immutable tariff version, converted once."""
    __slots__ = ('id', 'config', 'rates', 'gross', 'co2', 'days')

    def __init__(self, config):
        self.id, self.config = config['id'], config
        self.rates = {code: D(rate) for code, rate in config['rates'].items()}
        self.gross = 1 if config['prices_include_vat'] else 1 + D(config['vat_rate'])
        self.co2 = D(config['co2_kg_per_kwh'])
        self.days = {}

    def day_codes(self, day):
        """Tariff period of each civil minute of a month-day, None where the schedule has no period."""
        if day not in self.days:
            codes = [None] * 1440
            filled = [False] * 1440
            for season in self.config['seasons']:
                if season_covers(season, day):
                    for period in season['periods']:
                        for minute in range(period['start_minute'], min(period['end_minute'], 1440)):
                            if not filled[minute]:
                                codes[minute], filled[minute] = period['code'], True
            self.days[day] = codes
        return self.days[day]


class HourCell:
    """Civil-time lookups shared by every instant of one UTC hour."""
    __slots__ = ('start', 'stop', 'local', 'regular', 'bucket', 'tariffs')

    def __init__(self, start):
        self.start, self.stop = start, start + HOUR
        self.local = start.astimezone(CASA)
        last = (start + timedelta(minutes=59)).astimezone(CASA)
        # Offsets are whole hours and only change on a whole hour; otherwise use the per-instant path.
        self.regular = self.local.minute == 0 and self.local.utcoffset() == last.utcoffset()
        self.bucket = None
        self.tariffs = {}

    def tariff(self, view):
        """(period codes, operating flags) for the 60 minutes of this hour."""
        found = self.tariffs.get(view.id)
        if found is None:
            local, config = self.local, view.config
            if self.regular:
                base = 60 * local.hour
                codes = view.day_codes(local.month * 100 + local.day)[base:base + 60]
                if local.weekday() in config['operating_days']:
                    first, last = config['operating_start_minute'], config['operating_end_minute']
                    operating = [first <= minute < last for minute in range(base, base + 60)]
                else:
                    operating = [False] * 60
            else:
                codes = [None] * 60  # Resolved per instant by period_at().
                operating = [operating_at(config, (self.start + i * MINUTE).astimezone(CASA)) for i in range(60)]
            found = self.tariffs[view.id] = codes, operating
        return found


def new_bucket():
    return {'energy': D(0), 'cost': D(0), 'duration': 0.,
            'p_sum': 0., 'p_n': 0, 'q_sum': 0., 'q_n': 0,
            's_sum': 0., 's_n': 0, 'pf_sum': 0., 'pf_n': 0,
            'pf_p_sum': 0., 'pf_q_sum': 0., 'pq_n': 0}


class ReportFold:
    """Ordered accumulation of readings. The sequence of additions defines the exact result."""

    def __init__(self, start, end, versions, *, minute=False, heatmap=False, max_feeder_kw=None):
        self.start, self.end, self.minute, self.heatmap = start, end, minute, heatmap
        self.max_feeder_kw = max_feeder_kw
        self.hourly = (end - start) <= timedelta(days=2)
        self.effective = [parse_time(v['effective_at']) for v in versions]
        self.views = [TariffView(v) for v in versions]
        self.spans = audit_spans(start, end, self.effective, versions)
        self.span_starts = [span.start for span in self.spans]
        self.cells = {}
        self.recent_cell = None
        self.series = defaultdict(new_bucket)
        self.line_energy = defaultdict(lambda: D(0))
        self.off_energy = defaultdict(lambda: D(0))
        self.heat = defaultdict(lambda: (D(0), 0.0))
        self.period_totals = {c: D(0) for c in ['HC', 'HPL', 'HP']}
        self.p_sum = self.q_sum = 0.0
        self.metered_active = self.metered_reactive = self.carbon = self.carbon_unknown = D(0)
        self.has_carbon = False
        self.samples = self.missing_pf = self.known_intervals = 0
        self.gap_energy = self.other_unallocated = self.energy = self.estimated_energy = D(0)
        self.seconds = 0.
        self.gaps = self.resets = self.invalid = self.unresolved = 0
        self.first_index = self.final_index = (None, None)
        self.last = None            # Last indexed reading: (instant, active, reactive, energy_at).
        self.reactive_anchor = None
        self.sample = None          # Last power sample: (instant, p, s, duration weight so far).
        self.mean_p, self.mean_s = RollingMean(), RollingMean()
        self.peak_p = self.peak_s = self.peak_instant = None
        # *_base lists are sorted and never mutated; the others hold rows added since.
        self.peaks_base, self.peaks = [], []
        self.duration_base, self.duration = [], []
        self.off_base, self.off_samples = [], []

    def span_at(self, instant):
        index = bisect_right(self.span_starts, instant) - 1
        return self.spans[index] if index >= 0 and instant < self.spans[index].end else None

    def cell(self, instant):
        recent = self.recent_cell
        if recent is not None and recent.start <= instant < recent.stop:
            return recent
        start = instant.replace(minute=0, second=0, microsecond=0)
        found = self.cells.get(start)
        if found is None:
            found = self.cells[start] = HourCell(start)
            if found.regular and not self.minute:
                found.bucket = self.series[found.local.isoformat() if self.hourly else found.local.date().isoformat()]
        self.recent_cell = found
        return found

    def bucket(self, cell, instant):
        if cell.bucket is not None:
            return cell.bucket
        if cell.regular:
            return self.series[cell.local.replace(minute=instant.minute).isoformat()]
        local = instant.astimezone(CASA)
        if self.minute:
            return self.series[local.replace(second=0, microsecond=0).isoformat()]
        return self.series[local.replace(minute=0, second=0, microsecond=0).isoformat() if self.hourly
                           else local.date().isoformat()]

    def create_buckets(self):
        cursor, step = self.start, MINUTE if self.minute else HOUR
        while cursor < self.end:
            self.bucket(self.cell(cursor), cursor)
            cursor += step

    SCALARS = ('p_sum', 'q_sum', 'metered_active', 'metered_reactive', 'carbon', 'carbon_unknown', 'has_carbon',
               'samples', 'missing_pf', 'known_intervals', 'gap_energy', 'other_unallocated', 'energy',
               'estimated_energy', 'seconds', 'gaps', 'resets', 'invalid', 'unresolved', 'first_index',
               'final_index', 'last', 'reactive_anchor', 'sample', 'peak_p', 'peak_s', 'peak_instant')

    def snapshot(self):
        """Immutable state from which the same additions can continue in the same order."""
        return {'scalars': {name: getattr(self, name) for name in self.SCALARS},
                'series': {key: dict(value) for key, value in self.series.items()
                           if value['duration'] or any(value[n] for n in ('p_n', 'q_n', 's_n', 'pf_n'))},
                'line_energy': dict(self.line_energy), 'off_energy': dict(self.off_energy),
                'heat': dict(self.heat), 'period_totals': dict(self.period_totals),
                'spans': {span.start: (dict(span.energy), span.metered_active, span.metered_reactive,
                                       span.p, span.q, span.peak_kva) for span in self.spans},
                'mean_p': self.mean_p.copy(), 'mean_s': self.mean_s.copy(),
                'peaks': sorted(self.peaks_base + self.peaks),
                'duration': sorted(self.duration_base + self.duration, key=itemgetter(0), reverse=True),
                'off': self.off_sorted()}

    def restore(self, state):
        for name, value in state['scalars'].items():
            setattr(self, name, value)
        for key, value in state['series'].items():
            self.series[key].update(value)
        for name in ('line_energy', 'off_energy', 'heat', 'period_totals'):
            getattr(self, name).update(state[name])
        for span in self.spans:
            if span.start in state['spans']:
                energy, span.metered_active, span.metered_reactive, span.p, span.q, span.peak_kva = state['spans'][span.start]
                span.energy.update(energy)
        self.mean_p, self.mean_s = state['mean_p'].copy(), state['mean_s'].copy()
        self.peaks_base, self.duration_base, self.off_base = state['peaks'], state['duration'], state['off']

    def follows(self, rows):
        """True when these rows continue the energy sequence already folded."""
        if self.last is None:
            return True
        return all(row[1] >= self.last[3] for row in rows if row[2] is not None and row[1] is not None)

    def feed(self, rows):
        self.feed_samples(rows)
        self.feed_indexes(rows)

    def feed_samples(self, rows):
        start, end = self.start, self.end
        cell, cell_start, cell_stop = None, end, start
        view_by_id = {view.id: view for view in self.views}
        for text, _, _, p, q, s, pf, _ in rows:
            t = utc_time(text)
            if start <= t <= end:
                self.add_sample(t, p, s)
            if not start <= t < end:
                continue
            self.samples += 1
            self.missing_pf += pf is None
            if not cell_start <= t < cell_stop:
                cell = self.cell(t)
                cell_start, cell_stop = cell.start, cell.stop
            b = cell.bucket or self.bucket(cell, t)
            span = self.span_at(t)
            if p is not None:
                b['p_sum'] += p
                b['p_n'] += 1
                if span and not cell.tariff(view_by_id[span.config['id']])[1][t.minute]:
                    self.off_samples.append(p)
            if q is not None:
                b['q_sum'] += q
                b['q_n'] += 1
            if s is not None:
                b['s_sum'] += s
                b['s_n'] += 1
            if pf is not None:
                b['pf_sum'] += pf
                b['pf_n'] += 1
            if p is not None and q is not None:
                b['pf_p_sum'] += p
                b['pf_q_sum'] += q
                b['pq_n'] += 1
                self.p_sum += p
                self.q_sum += q
                if span:
                    span.p += p
                    span.q += q

    def add_sample(self, t, p, s):
        if p is not None and t < self.end and (self.peak_instant is None or p > self.peak_instant):
            self.peak_instant = p
        weight = 0.0
        if self.sample is not None:
            t0, p0, s0, weight0 = self.sample
            seconds = (t - t0).total_seconds()
            if p0 is not None and p is not None and 0 < seconds <= 120:
                weight = seconds / 2
                weight0 += weight
            if weight0:
                self.duration.append((p0, s0, weight0))
            mean_p = self.mean_p.push(t0, p0, t, p, seconds)
            mean_s = self.mean_s.push(t0, s0, t, s, seconds)
            if mean_s is not None:
                if self.peak_s is None or mean_s > self.peak_s:
                    self.peak_s = mean_s
                span = self.span_at(t - MICROSECOND)
                if span and t - TEN_MINUTES >= span.start and (span.peak_kva is None or mean_s > span.peak_kva):
                    span.peak_kva = mean_s
            if mean_p is not None:
                if self.peak_p is None or mean_p > self.peak_p:
                    self.peak_p = mean_p
                self.peaks.append((-mean_p, t, mean_s))
        self.sample = t, p, s, weight

    def duration_rows(self):
        rows = self.duration_base + self.duration
        if self.sample is not None and self.sample[3]:
            rows.append(self.sample[1:])
        rows.sort(key=itemgetter(0), reverse=True)
        return rows

    def off_sorted(self):
        return sorted(self.off_base + self.off_samples)

    def feed_indexes(self, rows):
        start, end = self.start, self.end
        entries = sorted((row for row in rows if row[2] is not None and row[1] is not None), key=itemgetter(1))
        for _, text, imported, _, _, _, _, reactive in entries:
            t1 = utc_time(text)
            current = t1, D(imported), None if reactive is None else D(reactive), text
            if start <= t1 <= end:
                if self.first_index[1] is None:
                    self.first_index = imported, text
                self.final_index = imported, text
            if self.last is not None and t1 > start and self.last[0] < end:
                self.add_interval(self.last, current)
            self.last = current

    def add_interval(self, a, b):
        start, end = self.start, self.end
        t0, active0, reactive0, _ = a
        t1, active1, reactive1, _ = b
        delta, status = counter_delta(active0, active1)
        if delta is None:
            self.resets += status == 'reset_or_rollover'
            self.invalid += status == 'invalid'
            self.reactive_anchor = None
            return
        full_seconds = (t1 - t0).total_seconds()
        if full_seconds <= 0:
            self.reactive_anchor = None
            return
        full = D(full_seconds)
        # Endpoint snapshots can miss a short load pulse.
        if delta * 3600 > self.max_feeder_kw * full:
            self.invalid += 1
            self.reactive_anchor = None
            return
        if reactive0 is not None:
            self.reactive_anchor = t0, active0, reactive0
        if reactive1 is not None and self.reactive_anchor is not None:
            active, reactive = metered_pf_interval(start, end, self.reactive_anchor, (t1, active1, reactive1), self.spans)
            self.metered_active += active
            self.metered_reactive += reactive
        left, right = max(t0, start), min(t1, end)
        whole = left is t0 and right is t1 or left == t0 and right == t1
        seconds = full_seconds if whole else (right - left).total_seconds()
        length = full if whole else D(seconds)
        portion = 1 if whole else length / full
        e = delta if whole else delta * portion
        if full_seconds > 120 and portion != 1:
            self.gaps += 1
            self.unresolved += 1
            return
        self.energy += e
        self.known_intervals += 1
        # Missing spans retain known total energy, but no time-of-use assignment.
        if full_seconds > 120:
            self.gaps += 1
            self.gap_energy += e
            factor = gap_carbon_factor(left, right, self.spans, self.span_at)
            if factor is None:
                self.carbon_unknown += e
            else:
                self.carbon += e * factor
                self.has_carbon = True
            return
        self.seconds += seconds
        if self.heatmap:
            self.add_heat(left, right, delta, full)
        segments, single = self.segments(left, right, e, length)
        keys = {(view.id if view else None, code) for _, _, _, view, code, _ in segments} if not single else ()
        # Summed first: the order of Decimal additions defines the last digits.
        unknown = [segment[5] for segment in segments if segment[3] is None]
        if unknown:
            unknown = sum(unknown, D(0))
            self.other_unallocated += unknown
            self.carbon_unknown += unknown
        if portion != 1 or len(keys) > 1:
            self.estimated_energy += e
        for cell, cursor, stop, view, code, amount in segments:
            if view is None:
                continue
            key = view.id, code
            self.line_energy[key] += amount
            self.period_totals[code] += amount
            self.span_at(cursor).energy[code] += amount
            if not cell.tariff(view)[1][cursor.minute]:
                self.off_energy[key] += amount
            self.carbon += amount * view.co2
            self.has_carbon = True
            # Per-minute traversal also guarantees civil-hour/day aggregation.
            b = cell.bucket or self.bucket(cell, cursor)
            b['energy'] += amount
            b['duration'] += (stop - cursor).total_seconds()
            # Charts use unrounded totals; invoice rounding is applied once per line.
            b['cost'] += amount * view.rates[code] * view.gross

    def segments(self, left, right, energy, length):
        """Traverse absolute time minute by minute, as engine.allocate_interval does."""
        effective = self.effective
        found = []
        cursor = left
        while cursor < right:
            stop = min(right, cursor.replace(second=0, microsecond=0) + MINUTE)
            index = bisect_right(effective, cursor)
            if index < len(effective) and effective[index] < stop:
                stop = effective[index]
            view = self.views[index - 1] if index else None
            cell = self.cell(cursor)
            code = None
            if view is not None:
                code = cell.tariff(view)[0][cursor.minute] or period_at(view.config, cursor)
            single = cursor is left and stop == right
            amount = energy if single else energy * (D((stop - cursor).total_seconds()) / length)
            found.append((cell, cursor, stop, view, code, amount))
            cursor = stop
        return found, len(found) == 1

    def add_heat(self, left, right, delta, full):
        cursor = left
        while cursor < right:
            hour = cursor.replace(minute=0, second=0, microsecond=0)
            stop = min(right, hour + HOUR)
            span = (stop - cursor).total_seconds()
            hour_energy, hour_seconds = self.heat[hour]
            self.heat[hour] = hour_energy + delta * D(span) / full, hour_seconds + span
            cursor = stop


def with_previous(rows, previous):
    if previous and all(row[0] != previous[0] for row in rows):
        return sorted([previous, *rows], key=itemgetter(0))
    return rows


def closed_boundary(start, end):
    """Civil midnight opening the last day of the period, or None for a single day."""
    day = (end - MICROSECOND).astimezone(CASA).date()
    boundary = datetime(day.year, day.month, day.day, tzinfo=CASA).astimezone(UTC)
    return boundary if boundary > start else None


def build_checkpoint(mode, make_fold, start, boundary, base, revision):
    """State at the boundary, extended from an older closed midnight when one is still valid."""
    with CHECKPOINT_LOCK:
        older = [(key[-1], entry) for key, entry in CHECKPOINTS.items() if key[:-1] == base and key[-1] < boundary]
    for instant, (known_revision, state) in sorted(older, key=itemgetter(0), reverse=True):
        if store.closed_revision(mode, start, instant) != known_revision:
            continue
        fold = make_fold()
        fold.restore(state)
        rows = store.reading_tuples(mode, instant, boundary, inclusive=False)
        if fold.follows(rows):
            break
    else:
        fold = make_fold()
        previous = store.reading_before(mode, start)
        if previous and previous[0] >= boundary.isoformat():
            return None
        rows = with_previous(store.reading_tuples(mode, start, boundary, inclusive=False), previous)
    fold.feed(rows)
    # An index dated after the boundary would depend on readings not folded yet.
    if fold.last is not None and fold.last[0] > boundary:
        return None
    return revision, fold.snapshot()


def checkpoint_state(mode, make_fold, start, boundary, base):
    key = (*base, boundary)
    revision = store.closed_revision(mode, start, boundary)
    while True:
        with CHECKPOINT_LOCK:
            entry = CHECKPOINTS.get(key)
            if entry is not None and entry[0] == revision:
                CHECKPOINTS.move_to_end(key)
                return entry[1]
            pending = CHECKPOINT_BUILDS.get(key)
            if pending is None:
                pending = CHECKPOINT_BUILDS[key] = Future()
                break
        pending.exception()
        with CHECKPOINT_LOCK:
            entry = CHECKPOINTS.get(key)
            if entry is None or entry[0] != revision:
                return None
    entry = None
    try:
        entry = build_checkpoint(mode, make_fold, start, boundary, base, revision)
        with CHECKPOINT_LOCK:
            # A state for an earlier midnight of the same period is superseded.
            for other in [k for k in CHECKPOINTS if k[:-1] == base and k[-1] <= boundary]:
                del CHECKPOINTS[other]
            if entry is not None:
                CHECKPOINTS[key] = entry
            while len(CHECKPOINTS) > CHECKPOINT_LIMIT:
                CHECKPOINTS.popitem(last=False)
        return entry[1] if entry is not None else None
    finally:
        with CHECKPOINT_LOCK:
            CHECKPOINT_BUILDS.pop(key, None)
        pending.set_result(None)


def fold_readings(mode, make_fold, base):
    """Fold a period, replaying only its last day when the closed days are checkpointed."""
    fold = make_fold()
    start, limit = fold.start, fold.end + timedelta(minutes=2)
    boundary = None if fold.minute else closed_boundary(start, fold.end)
    if boundary is not None:
        state = checkpoint_state(mode, make_fold, start, boundary, (*base, fold.hourly))
        if state is not None:
            fold.restore(state)
            rows = store.reading_tuples(mode, boundary, limit)
            if fold.follows(rows):
                fold.feed(rows)
                return fold
            fold = make_fold()
    fold.feed(with_previous(store.reading_tuples(mode, start, limit), store.reading_before(mode, start)))
    return fold


def calculate_report(mode,start,end,vs,*,minute=False,heatmap=False,max_feeder_kw=None,activities=()):
    if max_feeder_kw is None:
        max_feeder_kw = feeder_limit_kw()

    def make_fold():
        # The heatmap grid is folded with every multi-day report, so toggling it reuses the checkpoint.
        fold = ReportFold(start, end, vs, minute=minute, heatmap=heatmap or not minute, max_feeder_kw=max_feeder_kw)
        fold.create_buckets()
        return fold

    base = (str(store.DB.resolve()), mode, start, tuple((v['id'], v['created_at']) for v in vs), max_feeder_kw)
    fold = fold_readings(mode, make_fold, base)
    hourly, series = fold.hourly, fold.series
    line_energy, off_energy, period_totals = fold.line_energy, fold.off_energy, fold.period_totals
    energy, seconds, gaps, resets, invalid = fold.energy, fold.seconds, fold.gaps, fold.resets, fold.invalid
    unresolved_boundary_intervals, estimated_energy = fold.unresolved, fold.estimated_energy
    gap_energy, other_unallocated = fold.gap_energy, fold.other_unallocated
    samples, missing_pf = fold.samples, fold.missing_pf
    carbon, carbon_unknown, has_carbon = fold.carbon, fold.carbon_unknown, fold.has_carbon
    by_id={v['id']:v for v in vs}
    lines=[]
    for (version,code),e in sorted(line_energy.items()):
        config=by_id[version]
        amount=charge_line(e,config['rates'][code],config['vat_rate'],config['prices_include_vat'])
        lines.append({'version_id':version,'period':code,'energy_kwh':e,'rate':config['rates'][code],
                      'prices_include_vat':config['prices_include_vat'],'vat_rate':config['vat_rate'],**amount})
    # Prorate each immutable contract version over its effective civil-month span.
    for i,config in enumerate(vs):
        left=max(start,parse_time(config['effective_at']))
        right=min(end,parse_time(vs[i+1]['effective_at'])) if i+1<len(vs) else end
        if right<=left:
            continue
        charges=contractual_charges(config,civil_month_fraction(left,right))
        for name in ['subscription','other']:
            if charges[name]:
                c=charge_line(1,charges[name],config['vat_rate'],config['prices_include_vat'])
                lines.append({'version_id':config['id'],'period':name,'energy_kwh':None,'rate':None,
                              'vat_rate':config['vat_rate'],'prices_include_vat':config['prices_include_vat'],**c})
    net=sum((l['net'] for l in lines),D(0));tax=sum((l['tax'] for l in lines),D(0))
    points=[{'timestamp':k,'energy_kwh':v['energy'] if v['duration'] else None,
             'cost_mad':(v['cost'] if minute else money(v['cost'])) if v['duration'] else None,
             'power_kw':v['p_sum']/v['p_n'] if v['p_n'] else None,
             'reactive_power_kvar':v['q_sum']/v['q_n'] if v['q_n'] else None,
             'apparent_power_kva':v['s_sum']/v['s_n'] if v['s_n'] else None,
             'pf':bucket_power_factor(v)} for k,v in sorted(series.items(),key=lambda kv:parse_time(kv[0]) if minute or hourly else kv[0])]
    used_configs=[v for i,v in enumerate(vs) if parse_time(v['effective_at'])<end and (i==len(vs)-1 or parse_time(vs[i+1]['effective_at'])>start)]
    unallocated = gap_energy + other_unallocated
    allocated = sum(period_totals.values(), D(0))
    reconciliation = {'known_index_kwh': energy, 'allocated_kwh': allocated, 'unallocated_kwh': unallocated,
                      'long_gap_kwh': gap_energy, 'other_unallocated_kwh': other_unallocated,
                      'indicative_cost_mad': indicative_gap_cost(unallocated, start, used_configs)
                      if not other_unallocated else None}
    synthetic=any(v['synthetic'] for v in used_configs)
    limitations=['Tarifs et horaires de démonstration fictifs.' if synthetic else 'Configuration déclarée par l’utilisateur; validation contractuelle à conserver.',
                 'Périmètre du compteur et rapports TC à confirmer sur site.',
                 'Dépassement et pénalité PF hors facture sans demande et facteur de puissance validés pour la facturation.',
                 'Aucune charge commune imputée sauf politique explicitement configurée.']
    if gaps: limitations.append(f'{gaps} intervalle(s) de plus de 120 s sans répartition tarifaire.')
    if unresolved_boundary_intervals:limitations.append(f'{unresolved_boundary_intervals} long(s) intervalle(s) à une limite de période : consommation intérieure inconnue, exclue du total connu sans interpolation.')
    if invalid:limitations.append(f'{invalid} intervalle(s) suspect(s) exclus (index invalide ou puissance moyenne déduite supérieure au plafond de {max_feeder_kw:g} kW).')
    if estimated_energy: limitations.append('Proratisation à puissance moyenne aux limites sans index exact; incertitude non quantifiable sans mesures supplémentaires.')
    requested_seconds=(end-start).total_seconds()
    coverage = min(100, seconds / requested_seconds * 100) if requested_seconds else 0
    average = (energy * 3600 / D(requested_seconds)
               if requested_seconds > 0 and not gaps and not resets and not invalid and seconds >= requested_seconds - 120 else None)
    result={'mode':mode,'status':'Simulation de facture énergétique' if mode=='demo' or synthetic else 'Facture énergétique estimative',
            'start':start.isoformat(),'end':end.isoformat(),'timezone':'Africa/Casablanca','tzdata_version':tzdata.__version__,
            'start_local':start.astimezone(CASA).isoformat(),'end_local':end.astimezone(CASA).isoformat(),
            'energy_kwh':energy,'allocated_energy_kwh':allocated,'unallocated_energy_kwh':unallocated,
            'energy_reconciliation':reconciliation,
            'estimated_boundary_kwh':estimated_energy,'periods':period_totals,'lines':lines,'net_mad':net,'tax_mad':tax,'total_mad':net+tax,
            'cost_complete':unallocated==0 and not gaps and resets==0 and invalid==0 and seconds>=requested_seconds-120,
            'coverage_percent':coverage,'average_kw':average,
            'initial_index':fold.first_index[0],'initial_index_at':fold.first_index[1],
            'final_index':fold.final_index[0],'final_index_at':fold.final_index[1],
            'gaps':gaps,'resets':resets,'invalid':invalid,'unresolved_boundary_intervals':unresolved_boundary_intervals,'samples':samples,
            'missing_pf':missing_pf,
            'series':points,'limitations':limitations,'tariff_versions':vs,
            'method':'Différences d’index importés; temps UTC; horaires civils Africa/Casablanca; arrondi HALF_UP par ligne à 0,01 MAD.',
            'monthly_demand_kva':None,'billing_pf':None,'pf_penalty':None,'exceedance_charge':None,
            'co2_kg': carbon if has_carbon else None, 'co2_unattributed_kwh': carbon_unknown,
            'co2_basis': 'Estimation des émissions avec le facteur configuré pour chaque version tarifaire.',
            'production_sec': production_indicator(activities, energy, coverage, fold.known_intervals > 0)}
    result['baseload_audit'] = baseload_metrics(fold.off_sorted(), off_energy, lines, allocated, coverage, requested_seconds)
    result['demand_analysis'] = demand_metrics(fold, average)
    result['tariff_simulation'] = tariff_penalties(fold.spans, fold.metered_active, fold.metered_reactive, fold.p_sum, fold.q_sum)
    result['audit_insights'] = audit_insights(result, by_id, used_configs[-1] if used_configs else None, requested_seconds)
    if heatmap:
        result['hourly_heatmap'] = list(heatmap_points(start, end, fold.heat))
    return result
