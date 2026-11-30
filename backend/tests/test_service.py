import json
from datetime import datetime,timedelta
from fastapi.testclient import TestClient
import pytest
from app import store,analytics
from app.engine import UTC,CASA,D,parse_time
from app.main import app
from app.pdf import make_pdf


def put_rows(db,rows):
    with db.connect() as con:
        con.executemany(f'INSERT INTO readings ({store.READING_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?)',rows)


def test_hour_day_month_energy_and_invoice_totals(db):
    start=parse_time('2026-11-01T00:00:00Z')
    rows=[('live',(start+timedelta(minutes=i)).isoformat(),(start+timedelta(minutes=i)).isoformat(),1000+i,0,60,0,60,1,'ok',None) for i in range(61)]
    put_rows(db,rows)
    r=analytics.report('live',start,start+timedelta(hours=1))
    assert r['energy_kwh']==60
    assert r['periods']['HC']==60
    assert r['total_mad']==D('48.00') # independently 60 kWh x 0.80
    assert sum(p['energy_kwh'] for p in r['series'])==60
    assert r['average_kw']==60 and r['coverage_percent']==100
    month=analytics.report('live',start,start+timedelta(days=30))
    assert month['energy_kwh']==60 and month['coverage_percent']<1
    assert any(p['energy_kwh'] is None for p in month['series'])
    assert not month['cost_complete'] and month['average_kw'] is None


def test_reset_gap_and_unavailable_pf(db):
    start=parse_time('2026-11-01T10:00:00Z')
    rows=[('live',(start+timedelta(minutes=i)).isoformat(),(start+timedelta(minutes=i)).isoformat(),e,0,60,0,60,None,'partial',None) for i,e in [(0,100),(1,101),(2,1),(7,6),(8,7)]]
    put_rows(db,rows)
    r=analytics.report('live',start,start+timedelta(minutes=8))
    assert r['resets']==1 and r['gaps']==1
    assert r['energy_kwh']==7 and r['unallocated_energy_kwh']==5
    assert sum(r['periods'].values())==2
    assert r['billing_pf'] is None and r['pf_penalty'] is None


def snapshot(t,energy=100):
    return {'schema_version':1,'department':'forge_foundry','source':{'device':'PM5110'},'timestamp':t.isoformat(),'quality':'ok','missing_required_blocks':[],
            'unavailable_measurements':[],'measurements':{'imported_energy_kwh':energy,'active_power_total_kw':12,'power_factor_total':None},
            'block_status':{'energy':{'status':'fresh','last_read_at':t.isoformat()},'power':{'status':'fresh'},'power_factor':{'status':'fresh'}}}


def test_duplicates_rejected_without_double_energy(db):
    t=datetime.now(UTC)
    assert db.ingest(snapshot(t))['inserted']
    assert not db.ingest(snapshot(t))['inserted']
    assert db.metadata('live')['count']==1


def test_stale_energy_block_never_counts(db):
    t=datetime.now(UTC);s=snapshot(t);s['block_status']['energy']['status']='stale'
    db.ingest(s)
    with db.connect() as con:r=con.execute('SELECT imported FROM readings').fetchone()
    assert r[0] is None


def test_versions_are_immutable(db):
    c=db.default_tariff()
    with pytest.raises(ValueError):db.save_tariff(c)
    c['effective_at']='2026-11-01T00:00:00Z';db.save_tariff(c)
    assert len(db.versions())==2


def test_api_handlers_invoice_snapshot_and_backup(db,monkeypatch):
    """Handler integration without sockets; HTTP serving is separately smoke-tested."""
    from app.main import dashboard,create_invoice,download_invoice,export,update_tariff,health,backup
    from app.models import Tariff
    from pathlib import Path
    original=store.seed_demo
    monkeypatch.setattr(store,'seed_demo',lambda:original(2))
    store.seed_demo()
    today=datetime.now(CASA).date()
    assert health()['status']=='ok'
    view=dashboard('demo',today,today)
    assert view['selected']['status']=='Simulation de facture énergétique'
    inv=create_invoice('demo',today,today)
    assert download_invoice(inv['id']).body.startswith(b'%PDF')
    c=store.default_tariff();c['effective_at']='2026-01-01T00:00:00Z';c['rates']['HC']='99'
    update_tariff(Tariff.model_validate(c))
    with store.connect() as con:frozen=json.loads(con.execute('SELECT report FROM invoices WHERE id=?',(inv['id'],)).fetchone()[0])
    assert frozen['tariff_versions'][0]['rates']['HC']=='0.80'
    copied=backup();path=Path(copied.path)
    assert path.read_bytes().startswith(b'SQLite format 3')
    path.unlink()
    assert b'energie_repartie_kWh' in export('demo',today,today).body


def test_admin_auth_and_cross_origin_rejection(db):
    from app.main import admin,local_session,COOKIE
    from fastapi import HTTPException,Response
    from starlette.requests import Request
    def request(headers):
        return Request({'type':'http','method':'POST','path':'/api/session','headers':[(k.lower().encode(),v.encode()) for k,v in headers.items()],'client':('127.0.0.1',1234)})
    with pytest.raises(HTTPException):admin(request({}))
    admin(request({'x-admin-key':store.admin_secret()}))
    with pytest.raises(HTTPException):admin(request({'x-admin-key':store.admin_secret(),'origin':'https://untrusted.example'}))
    response=Response()
    local_session(request({'x-local-client':'forge-energy'}),response)
    assert 'HttpOnly' in response.headers['set-cookie'] and 'SameSite=strict' in response.headers['set-cookie']


def test_periods_refuse_future_or_excessive_ranges():
    from app.main import bounds
    from datetime import date
    from fastapi import HTTPException
    with pytest.raises(HTTPException):bounds(date(2026,1,1),date(2026,12,1))


def test_workshop_lan_keeps_administration_and_ingestion_local(db, monkeypatch):
    import asyncio
    from ipaddress import IPv4Interface
    import httpx
    from app import main

    monkeypatch.setattr(main, 'LAN_INTERFACE', IPv4Interface('200.200.200.161/24'))
    monkeypatch.setenv('ENERGY_INGEST_KEY', 'test-acquisition-key')
    origin = 'http://200.200.200.161:8088'

    async def check():
        transport = httpx.ASGITransport(app=app, client=('200.200.200.135', 1234))
        async with httpx.AsyncClient(transport=transport, base_url=origin) as viewer:
            assert (await viewer.get('/api/dashboard?mode=live')).status_code == 200
            response = await viewer.post('/api/optimize/shift', headers={'Origin': origin},
                                         json={'energy_kwh': 10, 'from_period': 'HP', 'to_period': 'HC'})
            assert response.status_code == 200
            assert (await viewer.get('/api/health', headers={'Origin': 'http://untrusted.example'})).status_code == 403
            assert (await viewer.get('/api/health', headers={'Host': 'localhost'})).status_code == 400
            assert (await viewer.get('/api/backup', headers={'X-Admin-Key': db.admin_secret()})).status_code == 403
            assert (await viewer.post('/api/session', headers={'X-Local-Client': 'forge-energy'})).status_code == 403
            assert (await viewer.post('/api/ingest', headers={'X-Ingest-Key': 'test-acquisition-key'})).status_code == 403

        transport = httpx.ASGITransport(app=app, client=('198.51.100.2', 1234))
        async with httpx.AsyncClient(transport=transport, base_url=origin) as outside:
            response = await outside.get('/api/health', headers={'X-Forwarded-For': '200.200.200.135'})
            assert response.status_code == 403

        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1:8088') as local:
            response = await local.post('/api/session', headers={'X-Local-Client': 'forge-energy'})
            assert response.status_code == 200
            response = await local.post('/api/ingest', headers={'X-Ingest-Key': 'test-acquisition-key'},
                                        json=snapshot(datetime.now(UTC)))
            assert response.json()['inserted'] is True

    asyncio.run(check())


def test_simulation_is_physically_consistent(db):
    db.seed_demo(days=1)
    s=db.latest('demo')['measurements']
    assert abs(s['active_power_total_kw']**2+s['reactive_power_total_kvar']**2-s['apparent_power_total_kva']**2)<1e-7
    assert abs(sum(s[f'active_power_l{i}_kw'] for i in [1,2,3])-s['active_power_total_kw'])<1e-8
    for i in [1,2,3]:
        assert abs(s[f'current_l{i}_a']*s[f'voltage_l{i}_n_v']/1000-s[f'apparent_power_l{i}_kva'])<1e-8


def test_gap_crossing_report_boundary_is_not_invented(db):
    start=parse_time('2026-11-01T10:00:00Z')
    put_rows(db,[('live',(start+timedelta(minutes=i)).isoformat(),(start+timedelta(minutes=i)).isoformat(),e,0,60,0,60,1,'ok',None) for i,e in [(0,100),(10,110)]])
    r=analytics.report('live',start+timedelta(minutes=5),start+timedelta(minutes=10))
    assert r['energy_kwh']==0 and r['unresolved_boundary_intervals']==1
    assert not r['cost_complete']


def test_corrupted_positive_index_jump_is_quarantined(db):
    start=parse_time('2026-11-01T10:00:00Z')
    put_rows(db,[('live',(start+timedelta(minutes=i)).isoformat(),(start+timedelta(minutes=i)).isoformat(),e,0,60,0,60,1,'ok',None) for i,e in [(0,100),(1,100000)]])
    r=analytics.report('live',start,start+timedelta(minutes=1))
    assert r['energy_kwh']==0 and r['invalid']==1 and not r['cost_complete']


def test_midperiod_revision_total_and_historical_simulation_status(db):
    start=parse_time('2026-11-01T00:00:00Z')
    c=store.default_tariff();c.update(effective_at=(start+timedelta(minutes=30)).isoformat(),provider='Fournisseur fourni',contract='Contrat fourni',synthetic=False)
    c['rates']['HC']='1.20';db.save_tariff(c)
    put_rows(db,[('live',(start+timedelta(minutes=i)).isoformat(),(start+timedelta(minutes=i)).isoformat(),1000+i,0,60,0,60,1,'ok',None) for i in range(61)])
    r=analytics.report('live',start,start+timedelta(hours=1))
    assert r['total_mad']==60 # independently: 30 x 0.8 + 30 x 1.2
    assert r['status']=='Simulation de facture énergétique' # first half synthetic
    after=analytics.report('live',start+timedelta(minutes=30),start+timedelta(hours=1))
    assert after['status']=='Facture énergétique estimative'


def test_historical_cache_survives_new_live_data_and_refreshes_late_data(db):
    start=parse_time('2026-11-01T10:00:00Z')
    end=start+timedelta(minutes=1)
    put_rows(db,[
        ('live',t.isoformat(),t.isoformat(),energy,0,60,0,60,1,'ok',None)
        for t,energy in [(start,100),(end,101)]
    ])
    original=analytics.report('live',start,end)
    future=end+timedelta(days=1)
    put_rows(db,[('live',future.isoformat(),future.isoformat(),200,0,60,0,60,1,'ok',None)])
    assert analytics.report('live',start,end) is original

    late=start+timedelta(seconds=30)
    put_rows(db,[('live',late.isoformat(),late.isoformat(),100.5,0,30,0,60,1,'ok',None)])
    corrected=analytics.report('live',start,end)
    assert corrected is not original
    assert corrected['samples']==2
    assert corrected['series'][0]['power_kw']==45
    assert corrected['energy_kwh']==original['energy_kwh']

    tariff=db.default_tariff()
    tariff['effective_at']=start.isoformat()
    tariff['rates']={code:'2' for code in ['HC','HPL','HP']}
    db.save_tariff(tariff)
    assert analytics.report('live',start,end)['total_mad']==D('2.00')


def test_concurrent_report_requests_share_calculation_and_retry_failures(db,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    start=parse_time('2026-11-01T10:00:00Z')
    end=start+timedelta(hours=1)
    original_revision=store.report_revision
    original_calculate=analytics.calculate_report
    barrier=Barrier(4)
    calls=[]

    def revision(*args):
        result=original_revision(*args)
        barrier.wait(timeout=5)
        return result

    def calculate(*args,**kwargs):
        calls.append(1)
        return original_calculate(*args,**kwargs)

    monkeypatch.setattr(store,'report_revision',revision)
    monkeypatch.setattr(analytics,'calculate_report',calculate)
    with ThreadPoolExecutor(max_workers=4) as workers:
        reports=list(workers.map(lambda _:analytics.report('live',start,end),range(4)))
    assert len(calls)==1
    assert all(report is reports[0] for report in reports)

    monkeypatch.setattr(store,'report_revision',original_revision)
    analytics.CACHE.clear()
    def fail(*args,**kwargs):
        raise ValueError('Temporary calculation failure')
    monkeypatch.setattr(analytics,'calculate_report',fail)
    with pytest.raises(ValueError,match='Temporary'):
        analytics.report('live',start,end)
    monkeypatch.setattr(analytics,'calculate_report',original_calculate)
    assert analytics.report('live',start,end)['samples']==0


def test_dashboard_can_skip_unused_day_and_month_reports(db,monkeypatch):
    original_report=analytics.report
    calls=[]
    def report(*args,**kwargs):
        calls.append(args)
        return original_report(*args,**kwargs)
    monkeypatch.setattr(analytics,'report',report)
    with TestClient(app) as client:
        result=client.get('/api/dashboard?mode=live&summary=false')
        assert result.status_code==200
        assert result.json()['today'] is None and result.json()['month'] is None
        assert len(calls)==1
        calls.clear()
        assert client.get('/api/dashboard?mode=live').status_code==200
        assert len(calls)==3


def test_electrical_history_preserves_signed_reactive_power_zero_and_missing_values(db):
    start=parse_time('2026-11-01T10:00:00Z')
    rows=[]
    for minute,p,q,s,pf in [(0,3,-4,5,.6),(1,0,0,0,None),(3,None,None,None,None)]:
        timestamp=(start+timedelta(minutes=minute)).isoformat()
        rows.append(('live',timestamp,timestamp,100,0,p,q,s,pf,'partial',None))
    put_rows(db,rows)
    hourly=analytics.report('live',start,start+timedelta(hours=1))['series'][0]
    assert hourly['power_kw']==1.5
    assert hourly['reactive_power_kvar']==-2
    assert hourly['apparent_power_kva']==2.5
    assert hourly['pf']==.6
    minutes=analytics.report('live',start,start+timedelta(hours=1),minute=True)['series']
    assert minutes[0]['reactive_power_kvar']==-4
    assert minutes[1]['reactive_power_kvar']==0
    assert minutes[1]['apparent_power_kva']==0
    assert minutes[1]['pf'] is None
    assert minutes[2]['reactive_power_kvar'] is None
    assert minutes[3]['apparent_power_kva'] is None


def test_local_name_proxy_preserves_lan_and_admin_boundaries(db,monkeypatch):
    import asyncio
    import httpx
    from ipaddress import IPv4Interface
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    from app import main

    monkeypatch.setattr(main,'LAN_INTERFACE',IPv4Interface('200.200.200.161/24'))
    monkeypatch.setenv('ENERGY_ALLOWED_HOSTS','forge-energie.local')
    proxy=ProxyHeadersMiddleware(app,trusted_hosts=['127.0.0.1'])
    origin='http://forge-energie.local'

    async def check():
        transport=httpx.ASGITransport(app=proxy,client=('127.0.0.1',1234))
        headers={'X-Forwarded-For':'200.200.200.135','Origin':origin}
        async with httpx.AsyncClient(transport=transport,base_url=origin,headers=headers) as viewer:
            assert (await viewer.get('/api/health')).status_code==200
            assert (await viewer.get('/api/dashboard?mode=live&summary=false')).status_code==200
            assert (await viewer.get('/api/health',headers={'Host':'FORGE-ENERGIE.LOCAL'})).status_code==200
            assert (await viewer.get('/api/health',headers={'Host':'untrusted.local'})).status_code==400
            assert (await viewer.get('/api/health',headers={'Origin':'http://untrusted.local'})).status_code==403
            assert (await viewer.post('/api/session',headers={'X-Local-Client':'forge-energy'})).status_code==403
            assert (await viewer.get('/api/backup',headers={'X-Admin-Key':db.admin_secret()})).status_code==403
            assert (await viewer.post('/api/ingest')).status_code==403
            assert (await viewer.get('/api/health',headers={'X-Forwarded-For':'198.51.100.2'})).status_code==403

        # Direct LAN callers cannot impersonate loopback with forwarded headers.
        transport=httpx.ASGITransport(app=proxy,client=('200.200.200.135',1234))
        async with httpx.AsyncClient(transport=transport,base_url=origin) as direct:
            forged={'X-Forwarded-For':'127.0.0.1','X-Local-Client':'forge-energy'}
            assert (await direct.get('/api/health',headers=forged)).status_code==200
            assert (await direct.post('/api/session',headers=forged)).status_code==403

        transport=httpx.ASGITransport(app=proxy,client=('127.0.0.1',1234))
        async with httpx.AsyncClient(transport=transport,base_url='http://127.0.0.1:8088') as local:
            assert (await local.post('/api/session',headers={'X-Local-Client':'forge-energy'})).status_code==200

    asyncio.run(check())
