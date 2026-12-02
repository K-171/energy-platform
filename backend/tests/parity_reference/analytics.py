# Frozen copy of commit c400204, the parity oracle of test_performance_parity.py. Do not edit.
from bisect import bisect_right
from collections import OrderedDict, defaultdict
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import logging
import math
import os
import threading
import tzdata
from app import store
from .engine import (
    CASA, D, UTC, allocate_interval, charge_line, compensation, contractual_charges,
    electrical_check, energy_delta, equivalent_power_factor, load_duration_points, money,
    parse_time, percentile, period_at, pf_surcharge, rolling_power, specific_energy,
)

CACHE = OrderedDict()
CACHE_LOCK = threading.Lock()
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
    standby = percentile(off_samples, 0.10) if len(off_samples) >= 10 else None
    anomalies = None if standby is None else sum(p > max(2 * standby, standby + 5) for p in off_samples)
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


def demand_metrics(samples, end, average, span_at):
    rolling_p = rolling_power([(t, p) for t, p, _ in samples])
    rolling_s = rolling_power([(t, s) for t, _, s in samples])
    peak_p = max(rolling_p.values(), default=None)
    for instant, kva in rolling_s.items():
        span = span_at(instant - timedelta(microseconds=1))
        if span and instant - timedelta(minutes=10) >= span.start:
            if span.peak_kva is None or kva > span.peak_kva:
                span.peak_kva = kva
    selected = []
    for instant, power in sorted(rolling_p.items(), key=lambda item: (-item[1], item[0])):
        if all(abs(instant - other) >= timedelta(minutes=30) for other in selected):
            selected.append(instant)
            if len(selected) == 5:
                break
    peaks = []
    for instant in selected:
        span = span_at(instant - timedelta(microseconds=1))
        code = period_at(span.config, instant - timedelta(microseconds=1)) if span else None
        peaks.append({'timestamp_local': instant.astimezone(CASA).isoformat(), 'power_10min_kw': rolling_p[instant],
                      'apparent_10min_kva': rolling_s.get(instant), 'period': code})
    return {'peak_10min_kw': peak_p, 'peak_10min_kva': max(rolling_s.values(), default=None),
            'peak_instant_kw': max((p for t, p, _ in samples if p is not None and t < end), default=None),
            'load_factor': average / D(peak_p) if average is not None and average > 0 and peak_p and peak_p > 0 else None,
            'top_peaks': peaks, 'load_duration_curve': load_duration_points(samples),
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
    t0, a = first
    t1, b = last
    active, _ = energy_delta(a['imported'], b['imported'])
    reactive, _ = energy_delta(a['reactive_imported'], b['reactive_imported'])
    if active is None or reactive is None:
        return D(0), D(0)
    seconds = (t1 - t0).total_seconds()
    left, right = max(start, t0), min(end, t1)
    long_interval = seconds > 120
    if left >= right or (long_interval and (left != t0 or right != t1)):
        return D(0), D(0)
    for span in spans:
        a0, a1 = max(left, span.start), min(right, span.end)
        if a0 < a1 and (not long_interval or (a0 == t0 and a1 == t1)):
            portion = D((a1 - a0).total_seconds()) / D(seconds)
            span.metered_active += active * portion
            span.metered_reactive += reactive * portion
    portion = D((right - left).total_seconds()) / D(seconds)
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
                              'note': 'Approximation triphasée par les tensions et courants moyens. Écart rapporté à la puissance estimée.'}}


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


def calculate_report(mode,start,end,vs,*,minute=False,heatmap=False,max_feeder_kw=None,activities=()):
    if max_feeder_kw is None:
        max_feeder_kw = feeder_limit_kw()
    allocation_schedule=([parse_time(v['effective_at']) for v in vs],vs)
    spans = audit_spans(start, end, *allocation_schedule)
    span_starts = [span.start for span in spans]

    def span_at(instant):
        index = bisect_right(span_starts, instant) - 1
        return spans[index] if index >= 0 and instant < spans[index].end else None

    readings=store.rows(mode,start,end)
    valid=sorted((r for r in readings if r['imported'] is not None and r['energy_at'] is not None),
                 key=lambda r: r['energy_at'])
    series=defaultdict(lambda:{'energy':D(0),'cost':D(0),'duration':0.,
                              'p_sum':0.,'p_n':0,'q_sum':0.,'q_n':0,
                              's_sum':0.,'s_n':0,'pf_sum':0.,'pf_n':0,
                              'pf_p_sum':0.,'pf_q_sum':0.,'pq_n':0})
    line_energy=defaultdict(lambda:D(0))
    off_energy = defaultdict(lambda: D(0))
    off_samples, power_samples = [], []
    p_sum = q_sum = 0.0
    metered_active = metered_reactive = carbon = carbon_unknown = D(0)
    has_carbon = False
    reactive_anchor = None
    samples = missing_pf = known_intervals = 0
    heatmap_hours=defaultdict(lambda: (D(0), 0.0))
    period_totals={c:D(0) for c in ['HC','HPL','HP']}
    gap_energy,other_unallocated,energy,seconds,estimated_energy=D(0),D(0),D(0),0.,D(0)
    gaps,resets,invalid,unresolved_boundary_intervals=0,0,0,0
    hourly=(end-start)<=timedelta(days=2)
    def bucket(t):
        local=t.astimezone(CASA)
        if minute:
            return local.replace(second=0,microsecond=0).isoformat()
        return local.replace(minute=0,second=0,microsecond=0).isoformat() if hourly else local.date().isoformat()
    cursor=start
    step=timedelta(minutes=1) if minute else timedelta(hours=1)
    while cursor<end:
        series[bucket(cursor)]
        cursor+=step
    for r in readings:
        t=parse_time(r['timestamp'])
        if start <= t <= end:
            power_samples.append((t, r['p'], r['s']))
        if start<=t<end:
            samples += 1
            missing_pf += r['pf'] is None
            b=series[bucket(t)]
            span = span_at(t)
            if r['p'] is not None:
                b['p_sum']+=r['p'];b['p_n']+=1
                if span and not operating_at(span.config, t.astimezone(CASA)):
                    off_samples.append(r['p'])
            if r['q'] is not None:
                b['q_sum']+=r['q'];b['q_n']+=1
            if r['s'] is not None:
                b['s_sum']+=r['s'];b['s_n']+=1
            if r['pf'] is not None:
                b['pf_sum']+=r['pf'];b['pf_n']+=1
            if r['p'] is not None and r['q'] is not None:
                b['pf_p_sum']+=r['p'];b['pf_q_sum']+=r['q'];b['pq_n']+=1
                p_sum += r['p']
                q_sum += r['q']
                if span:
                    span.p += r['p']
                    span.q += r['q']
    for a,b in zip(valid,valid[1:]):
        t0,t1=parse_time(a['energy_at']),parse_time(b['energy_at'])
        if t1<=start or t0>=end:
            continue
        delta,status=energy_delta(a['imported'],b['imported'])
        if delta is None:
            resets+=status=='reset_or_rollover';invalid+=status=='invalid'
            reactive_anchor = None
            continue
        full_seconds=(t1-t0).total_seconds()
        if full_seconds<=0:
            reactive_anchor = None
            continue
        # Endpoint snapshots can miss a short load pulse.
        if delta * 3600 > max_feeder_kw * D(full_seconds):
            invalid+=1
            reactive_anchor = None
            continue
        if a['reactive_imported'] is not None:
            reactive_anchor = (t0, a)
        if b['reactive_imported'] is not None and reactive_anchor is not None:
            active, reactive = metered_pf_interval(start, end, reactive_anchor, (t1, b), spans)
            metered_active += active
            metered_reactive += reactive
        left,right=max(t0,start),min(t1,end)
        portion=D((right-left).total_seconds())/D(full_seconds)
        e=delta*portion
        if full_seconds>120 and portion!=1:
            gaps+=1;unresolved_boundary_intervals+=1
            continue
        energy+=e
        known_intervals += 1
        # Missing spans retain known total energy, but no time-of-use assignment.
        if full_seconds>120:
            gaps+=1;gap_energy+=e
            factor = gap_carbon_factor(left, right, spans, span_at)
            if factor is None:
                carbon_unknown += e
            else:
                carbon += e * factor
                has_carbon = True
            continue
        seconds+=(right-left).total_seconds()
        if heatmap:
            cursor = left
            while cursor < right:
                hour = cursor.replace(minute=0, second=0, microsecond=0)
                stop = min(right, hour + timedelta(hours=1))
                span = (stop - cursor).total_seconds()
                hour_energy, hour_seconds = heatmap_hours[hour]
                heatmap_hours[hour] = (hour_energy + delta * D(span) / D(full_seconds),
                                       hour_seconds + span)
                cursor = stop
        segments,unknown,allocation_status=allocate_interval(left,right,e,vs,schedule=allocation_schedule)
        other_unallocated+=unknown
        carbon_unknown += unknown
        boundary_estimated=portion!=1 or allocation_status=='estimated_boundary'
        if boundary_estimated:
            estimated_energy+=e
        for seg in segments:
            code,config,amount=seg['code'],seg['config'],seg['energy']
            line_energy[(config['id'],code)]+=amount
            period_totals[code]+=amount
            span_at(seg['start']).energy[code] += amount
            if not operating_at(config, seg['start'].astimezone(CASA)):
                off_energy[(config['id'],code)] += amount
            carbon += amount * D(config['co2_kg_per_kwh'])
            has_carbon = True
            # Per-minute traversal also guarantees civil-hour/day aggregation.
            bucket_row=series[bucket(seg['start'])]
            bucket_row['energy']+=amount
            bucket_row['duration']+=(seg['end']-seg['start']).total_seconds()
            # Charts use unrounded totals; invoice rounding is applied once per line.
            bucket_row['cost']+=amount*D(config['rates'][code])*(1 if config['prices_include_vat'] else 1+D(config['vat_rate']))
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
    included=[r for r in valid if start<=parse_time(r['energy_at'])<=end]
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
            'initial_index':included[0]['imported'] if included else None,'initial_index_at':included[0]['energy_at'] if included else None,
            'final_index':included[-1]['imported'] if included else None,'final_index_at':included[-1]['energy_at'] if included else None,
            'gaps':gaps,'resets':resets,'invalid':invalid,'unresolved_boundary_intervals':unresolved_boundary_intervals,'samples':samples,
            'missing_pf':missing_pf,
            'series':points,'limitations':limitations,'tariff_versions':vs,
            'method':'Différences d’index importés; temps UTC; horaires civils Africa/Casablanca; arrondi HALF_UP par ligne à 0,01 MAD.',
            'monthly_demand_kva':None,'billing_pf':None,'pf_penalty':None,'exceedance_charge':None,
            'co2_kg': carbon if has_carbon else None, 'co2_unattributed_kwh': carbon_unknown,
            'co2_basis': 'Estimation des émissions avec le facteur configuré pour chaque version tarifaire.',
            'production_sec': production_indicator(activities, energy, coverage, known_intervals > 0)}
    result['baseload_audit'] = baseload_metrics(off_samples, off_energy, lines, allocated, coverage, requested_seconds)
    result['demand_analysis'] = demand_metrics(power_samples, end, average, span_at)
    result['tariff_simulation'] = tariff_penalties(spans, metered_active, metered_reactive, p_sum, q_sum)
    result['audit_insights'] = audit_insights(result, by_id, used_configs[-1] if used_configs else None, requested_seconds)
    if heatmap:
        result['hourly_heatmap'] = list(heatmap_points(start, end, heatmap_hours))
    return result
