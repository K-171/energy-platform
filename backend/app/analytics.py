from collections import OrderedDict, defaultdict
from concurrent.futures import Future
from datetime import datetime, timedelta
from decimal import InvalidOperation
import logging
import math
import os
import threading
import tzdata
from . import store
from .engine import D, CASA, UTC, parse_time, energy_delta, allocate_interval, charge_line, money, contractual_charges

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
    key=(str(store.DB.resolve()),mode,start,end,revision,versions,minute,heatmap,max_feeder_kw)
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
        result=calculate_report(mode,start,end,vs,minute=minute,heatmap=heatmap,max_feeder_kw=max_feeder_kw)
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


def calculate_report(mode,start,end,vs,*,minute=False,heatmap=False,max_feeder_kw=None):
    if max_feeder_kw is None:
        max_feeder_kw = feeder_limit_kw()
    allocation_schedule=([parse_time(v['effective_at']) for v in vs],vs)
    readings=store.rows(mode,start,end)
    valid=[r for r in readings if r['imported'] is not None and r['energy_at'] is not None]
    series=defaultdict(lambda:{'energy':D(0),'cost':D(0),'duration':0.,
                              'p_sum':0.,'p_n':0,'q_sum':0.,'q_n':0,
                              's_sum':0.,'s_n':0,'pf_sum':0.,'pf_n':0,
                              'pf_p_sum':0.,'pf_q_sum':0.,'pq_n':0})
    line_energy=defaultdict(lambda:D(0))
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
        if start<=t<end:
            b=series[bucket(t)]
            if r['p'] is not None:
                b['p_sum']+=r['p'];b['p_n']+=1
            if r['q'] is not None:
                b['q_sum']+=r['q'];b['q_n']+=1
            if r['s'] is not None:
                b['s_sum']+=r['s'];b['s_n']+=1
            if r['pf'] is not None:
                b['pf_sum']+=r['pf'];b['pf_n']+=1
            if r['p'] is not None and r['q'] is not None:
                b['pf_p_sum']+=r['p'];b['pf_q_sum']+=r['q'];b['pq_n']+=1
    for a,b in zip(valid,valid[1:]):
        t0,t1=parse_time(a['energy_at']),parse_time(b['energy_at'])
        if t1<=start or t0>=end:
            continue
        delta,status=energy_delta(a['imported'],b['imported'])
        if delta is None:
            resets+=status=='reset_or_rollover';invalid+=status=='invalid'
            continue
        full_seconds=(t1-t0).total_seconds()
        if full_seconds<=0:
            continue
        # Endpoint snapshots can miss a short load pulse.
        if delta * 3600 > max_feeder_kw * D(full_seconds):
            invalid+=1
            continue
        left,right=max(t0,start),min(t1,end)
        portion=D((right-left).total_seconds())/D(full_seconds)
        e=delta*portion
        if full_seconds>120 and portion!=1:
            gaps+=1;unresolved_boundary_intervals+=1
            continue
        energy+=e
        # Missing spans retain known total energy, but no time-of-use assignment.
        if full_seconds>120:
            gaps+=1;gap_energy+=e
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
        boundary_estimated=portion!=1 or allocation_status=='estimated_boundary'
        if boundary_estimated:
            estimated_energy+=e
        for seg in segments:
            code,config,amount=seg['code'],seg['config'],seg['energy']
            line_energy[(config['id'],code)]+=amount
            period_totals[code]+=amount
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
                 'Dépassement et pénalité PF indisponibles : demande contractuelle et énergie réactive absentes.',
                 'Aucune charge commune imputée sauf politique explicitement configurée.']
    if gaps: limitations.append(f'{gaps} intervalle(s) de plus de 120 s sans répartition tarifaire.')
    if unresolved_boundary_intervals:limitations.append(f'{unresolved_boundary_intervals} long(s) intervalle(s) à une limite de période : consommation intérieure inconnue, exclue du total connu sans interpolation.')
    if invalid:limitations.append(f'{invalid} intervalle(s) suspect(s) exclus (index invalide ou puissance moyenne déduite supérieure au plafond de {max_feeder_kw:g} kW).')
    if estimated_energy: limitations.append('Proratisation à puissance moyenne aux limites sans index exact; incertitude non quantifiable sans mesures supplémentaires.')
    requested_seconds=(end-start).total_seconds()
    result={'mode':mode,'status':'Simulation de facture énergétique' if mode=='demo' or synthetic else 'Facture énergétique estimative',
            'start':start.isoformat(),'end':end.isoformat(),'timezone':'Africa/Casablanca','tzdata_version':tzdata.__version__,
            'start_local':start.astimezone(CASA).isoformat(),'end_local':end.astimezone(CASA).isoformat(),
            'energy_kwh':energy,'allocated_energy_kwh':allocated,'unallocated_energy_kwh':unallocated,
            'energy_reconciliation':reconciliation,
            'estimated_boundary_kwh':estimated_energy,'periods':period_totals,'lines':lines,'net_mad':net,'tax_mad':tax,'total_mad':net+tax,
            'cost_complete':unallocated==0 and not gaps and resets==0 and invalid==0 and seconds>=requested_seconds-120,
            'coverage_percent':min(100,seconds/requested_seconds*100) if requested_seconds else 0,
            'average_kw':energy*3600/D(requested_seconds) if requested_seconds>0 and not gaps and not resets and not invalid and seconds>=requested_seconds-120 else None,
            'initial_index':included[0]['imported'] if included else None,'initial_index_at':included[0]['energy_at'] if included else None,
            'final_index':included[-1]['imported'] if included else None,'final_index_at':included[-1]['energy_at'] if included else None,
            'gaps':gaps,'resets':resets,'invalid':invalid,'unresolved_boundary_intervals':unresolved_boundary_intervals,'samples':len([r for r in readings if start<=parse_time(r['timestamp'])<end]),
            'missing_pf':sum(r['pf'] is None for r in readings if start<=parse_time(r['timestamp'])<end),
            'series':points,'limitations':limitations,'tariff_versions':vs,
            'method':'Différences d’index importés; temps UTC; horaires civils Africa/Casablanca; arrondi HALF_UP par ligne à 0,01 MAD.',
            'monthly_demand_kva':None,'billing_pf':None,'pf_penalty':None,'exceedance_charge':None,'production_sec':None}
    if heatmap:
        result['hourly_heatmap'] = list(heatmap_points(start, end, heatmap_hours))
    return result
