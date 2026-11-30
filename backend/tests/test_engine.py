from copy import deepcopy
from datetime import datetime,timedelta
from decimal import Decimal
from math import isclose
import pytest
from pydantic import ValidationError
from app.engine import *
from app.models import Tariff
from app.store import default_tariff
from app.analytics import civil_month_fraction


def config(**changes):
    c=default_tariff();c['id']=1;c.update(changes);return c


@pytest.mark.parametrize('a,b,expected,status',[(100,103.25,'3.25','ok'),(None,2,None,'missing'),(5,4,None,'reset_or_rollover'),(-1,2,None,'invalid'),(float('nan'),2,None,'invalid'),(2,2,'0','ok')])
def test_counter_delta(a,b,expected,status):
    value,flag=energy_delta(a,b)
    assert flag==status
    assert value==(D(expected) if expected is not None else None)


def test_verified_rollover_only():
    assert energy_delta(999,2,rollover=1000)==(D(3),'rollover_verified')
    assert energy_delta(200,2,rollover=1000)[0] is None


def test_integrate_irregular_samples_independent_exact_area():
    r=integrate_power([('2026-01-01T00:00:00Z',60),('2026-01-01T00:00:30Z',120),('2026-01-01T00:02:00Z',60)])
    assert r['energy_kwh']==D(3) # 90 kW mean x 120 s / 3600
    assert r['estimated']


@pytest.mark.parametrize('samples',[[('2026-01-01T00:00:00Z',None),('2026-01-01T00:01:00Z',60)],[('2026-01-01T00:00:00Z',60),('2026-01-01T00:10:00Z',60)]])
def test_integration_refuses_unknown_spans(samples):
    with pytest.raises(ValueError):integrate_power(samples)


def test_power_units_and_independent_triangle():
    p=electrical_check(400,100,.8)
    assert isclose(p['s_kva'],69.2820323027551)
    assert isclose(p['p_kw']**2+p['q_kvar']**2,p['s_kva']**2)


def test_average_is_not_peak():
    assert average_power(120,4)==30
    assert average_power(1,0) is None


def test_savings_requires_equivalent_production():
    assert not savings(1000,900)['available']
    normalized=savings(1000,900,production_before=100,production_after=90)
    assert normalized['energy_kwh']==0
    assert savings(1000,900,True)['percent']==10


def test_unavailable_production_payback_and_pf():
    assert specific_energy(100,None) is None
    assert specific_energy(100,10)==10
    assert payback(100,0) is None
    assert payback(1000,200)==5
    assert pf_surcharge(1000,None,.9) is None
    assert pf_surcharge(1000,.85,.9)==100


def test_compensation_changes_apparent_not_active_power():
    r=compensation(100,.8,.95)
    assert isclose(r['s_before_kva'],125)
    assert isclose(r['s_after_kva'],100/.95)
    assert r['qc_kvar']>0


def test_local_tariff_midnight_and_peak():
    c=config()
    assert period_at(c,datetime(2026,11,9,18,tzinfo=CASA))=='HP'
    assert period_at(c,datetime(2026,11,9,22,tzinfo=CASA))=='HC'


def test_boundary_estimation_conserves_energy():
    boundary=datetime(2026,11,9,18,tzinfo=CASA)
    segments,unknown,status=allocate_interval(boundary-timedelta(seconds=30),boundary+timedelta(seconds=30),2,[config()])
    assert status=='estimated_boundary' and unknown==0
    assert [s['energy'] for s in segments]==[D(1),D(1)]
    assert [s['code'] for s in segments]==['HPL','HP']


def test_long_gap_retains_energy_without_tariff_allocation():
    segments,unknown,status=allocate_interval('2026-11-09T10:00:00Z','2026-11-09T10:05:00Z',5,[config()])
    assert not segments and unknown==5 and status=='gap'


def test_subminute_tariff_revision():
    first=config()
    second=config(id=2,effective_at='2026-11-09T10:00:30Z',rates={'HC':'1','HPL':'2','HP':'3'})
    parts,unknown,status=allocate_interval('2026-11-09T10:00:00Z','2026-11-09T10:01:00Z',10,[first,second])
    assert sum(p['energy'] for p in parts)==10 and unknown==0
    assert [p['config']['id'] for p in parts]==[1,2]
    assert parts[0]['energy']==parts[1]['energy']==5


def test_missing_tariff_is_unallocated():
    parts,unknown,_=allocate_interval('2019-01-01T00:00:00Z','2019-01-01T00:01:00Z',1,[config()])
    assert unknown==1 and not parts


def test_seasonal_schedule():
    c=config();winter=deepcopy(c['seasons'][0]);winter.update(start='10-01',end='03-31',name='Hiver')
    summer=deepcopy(winter);summer.update(start='04-01',end='09-30',name='Été')
    summer['periods']=[{'code':'HC','start_minute':0,'end_minute':1440}]
    c['seasons']=[winter,summer]
    assert period_at(c,'2026-07-01T17:00:00Z')=='HC'
    assert period_at(c,datetime(2026,11,1,18,tzinfo=CASA))=='HP'


def test_casablanca_ramadan_transitions_are_absolute_time_safe():
    # Discover both real transitions from installed IANA data rather than
    # inventing or hardcoding Ramadan dates. Evaluate each one-minute interval.
    cursor=datetime(2026,1,1,tzinfo=UTC);transitions=[]
    while cursor.year==2026:
        nxt=cursor+timedelta(hours=1)
        if cursor.astimezone(CASA).utcoffset()!=nxt.astimezone(CASA).utcoffset():transitions.append(nxt)
        cursor=nxt
    assert len(transitions)>=2
    for t in transitions:
        parts,unknown,_=allocate_interval(t-timedelta(seconds=30),t+timedelta(seconds=30),D(1),[config()])
        assert sum(p['energy'] for p in parts)+unknown==1
        assert sum((p['end']-p['start']).total_seconds() for p in parts)==60


def test_vat_inclusive_equals_exclusive_no_double_tax():
    assert charge_line(100,'1.2','.2',True)==charge_line(100,1,'.2',False)=={'net':D(100),'tax':D(20),'total':D(120)}
    assert money('1.005')==D('1.01')


def test_contract_charges_require_verified_demand():
    c=config(subscribed_kva='100',annual_kva_premium='120',exceedance_method='course')
    assert contractual_charges(c,1,demand_kva=120)['exceedance'] is None
    r=contractual_charges(c,1,demand_kva=120,demand_verified=True)
    assert r['subscription']==1000 and r['exceedance']==300
    assert contractual_charges(config(),1)['subscription']==0


def test_prorating_uses_actual_civil_month_length():
    assert civil_month_fraction(datetime(2026,2,1,tzinfo=CASA).astimezone(UTC),datetime(2026,3,1,tzinfo=CASA).astimezone(UTC))==1


def test_config_validation_rejects_overlapping_schedule():
    c=default_tariff();c['seasons'][0]['periods'][1]['start_minute']=419
    with pytest.raises(ValidationError):Tariff.model_validate(c)


@pytest.mark.parametrize('field,value',[('vat_rate','NaN'),('fixed_monthly','-1'),('effective_at','2026-01-01T00:00:00')])
def test_invalid_contract_inputs(field,value):
    c=default_tariff();c[field]=value
    with pytest.raises(ValidationError):Tariff.model_validate(c)
