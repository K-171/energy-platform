from contextlib import asynccontextmanager
from datetime import datetime, date, timedelta
from decimal import Decimal, DecimalException
from io import BytesIO, StringIO
import csv
import hashlib
import hmac
from ipaddress import IPv4Address, IPv4Interface
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
from typing import Literal
from fastapi import FastAPI, Request, Response, HTTPException, Depends
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from . import store, analytics, pv, pv_mqtt, pv_backfill
from .engine import UTC,CASA,D,parse_time,select_tariff,period_at,money,savings,compensation,payback,subscribed_power_curve
from .models import ActivityRequest, CompensationRequest, Snapshot, Tariff, ShiftRequest, ComparisonRequest, SubscribedPowerRequest
from .pdf import make_pdf
from functools import lru_cache

MODES={'demo','live'}
COOKIE=secrets.token_urlsafe(32)
LOCAL_CLIENTS={'127.0.0.1','::1','testclient'}
lan_config=os.environ.get('ENERGY_LAN_INTERFACE')
LAN_INTERFACE=IPv4Interface(lan_config) if lan_config else None


@asynccontextmanager
async def lifespan(app):
    store.init_db()
    store.maybe_prune_raw_snapshots()
    pv_started = start_pv()
    try:
        yield
    finally:
        if pv_started:
            pv_backfill.MAINTENANCE.stop()
            await run_in_threadpool(pv_mqtt.COLLECTOR.stop)


def start_pv():
    """PV monitoring is optional: any failure here leaves billing and the dashboard untouched."""
    try:
        pv.init_db()
        if not pv_mqtt.collector_enabled():
            return False
        pv_mqtt.COLLECTOR.start(pv.get_settings())
        pv_backfill.MAINTENANCE.start(pv_mqtt.COLLECTOR)
        return True
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Module PV non démarré; le reste de Forge Énergie fonctionne normalement.')
        return False


app=FastAPI(title='Forge Énergie',version='0.1.0',lifespan=lifespan)


def configured_hosts():
    return {host.strip().lower() for host in os.environ.get('ENERGY_ALLOWED_HOSTS','').split(',')
            if host.strip()}


def safe_origin(request):
    origin = request.headers.get('origin')
    allowed = {
        'http://127.0.0.1:8088', 'http://localhost:8088',
        'http://127.0.0.1:5173', 'http://localhost:5173',
    }
    server = request.scope.get('server')
    if server and server[0] == '127.0.0.1':
        allowed.add(f'http://127.0.0.1:{server[1]}')
        allowed.add(f'http://localhost:{server[1]}')
    if LAN_INTERFACE:
        allowed.add(f'http://{LAN_INTERFACE.ip}:8088')
        allowed.add(f'http://{LAN_INTERFACE.ip}')
    for host in configured_hosts():
        allowed.add(f'http://{host}')
        allowed.add(f'http://{host}:8088')
    return origin is None or origin in allowed


def is_local(request:Request):
    return request.client is not None and request.client.host in LOCAL_CLIENTS


def admin(request:Request):
    if LAN_INTERFACE and not is_local(request):
        raise HTTPException(403,'Accès administrateur local requis.')
    key=request.headers.get('x-admin-key','')
    cookie=request.cookies.get('forge_session','')
    if not safe_origin(request) or not (hmac.compare_digest(key,store.admin_secret()) or hmac.compare_digest(cookie,COOKIE)):
        raise HTTPException(403,'Session locale ou clé administrateur requise.')


def local_admin(request: Request):
    if not is_local(request):
        raise HTTPException(403, 'Accès administrateur local requis.')
    admin(request)


@app.middleware('http')
async def restrict_hosts(request,call_next):
    allowed={'127.0.0.1','localhost','testserver'}|configured_hosts()
    if LAN_INTERFACE:
        lan_host=str(LAN_INTERFACE.ip)
        if is_local(request):
            allowed.add(lan_host)
        else:
            try:
                peer=IPv4Address(request.client.host) if request.client else None
            except ValueError:
                peer=None
            if peer is None or peer not in LAN_INTERFACE.network:
                return Response('Réseau non autorisé',status_code=403)
            allowed={lan_host}|configured_hosts()
    host=request.headers.get('host','').split(':')[0].lower()
    if host not in allowed:return Response('Host non autorisé',status_code=400)
    if not safe_origin(request):return Response('Origine non autorisée',status_code=403)
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Cache-Control']='no-store' if request.url.path.startswith('/api/') else 'no-cache'
    return response


@app.get('/api/health')
def health():return {'status':'ok','app':'forge-energy','version':'0.1.0','timezone':'Africa/Casablanca'}


@app.get('/api/calendar')
@lru_cache(maxsize=1)
def calendar_rules():
    """Make backend IANA rules authoritative even on browsers with old tzdata."""
    import tzdata
    cursor=datetime(2020,1,1,tzinfo=UTC)
    stop=datetime(2036,1,1,tzinfo=UTC)
    transitions=[];previous=None
    while cursor<stop:
        offset=int(cursor.astimezone(CASA).utcoffset().total_seconds())
        if offset!=previous:
            transitions.append({'at':cursor.isoformat(),'offset_seconds':offset})
            previous=offset
        cursor+=timedelta(hours=1)
    return {'timezone':'Africa/Casablanca','tzdata_version':tzdata.__version__,'transitions':transitions,'supported_from':'2020-01-01','supported_until':'2036-01-01'}


@app.post('/api/session')
def local_session(request:Request,response:Response):
    if not is_local(request) or request.headers.get('x-local-client')!='forge-energy':
        raise HTTPException(403,'Accès local requis.')
    response.set_cookie('forge_session',COOKIE,httponly=True,samesite='strict',max_age=3600*12)
    return {'authenticated':True}


def source(mode):
    if mode not in MODES:raise HTTPException(422,'Source inconnue.')
    if mode=='demo':store.seed_demo()
    return mode


def bounds(start_date=None,end_date=None):
    now=datetime.now(UTC).replace(second=0,microsecond=0)
    today=now.astimezone(CASA).date()
    a=start_date or today.replace(day=1)
    b=end_date or today
    start=datetime.combine(a,datetime.min.time(),CASA).astimezone(UTC)
    end=min(datetime.combine(b+timedelta(days=1),datetime.min.time(),CASA).astimezone(UTC),now)
    if start>=end or end-start>timedelta(days=93):raise HTTPException(422,'Choisissez une période passée de 1 à 93 jours.')
    return start,end


@app.get('/api/dashboard')
def dashboard(mode:str='demo',start_date:date|None=None,end_date:date|None=None,
              resolution:Literal['auto','minute']='auto',heatmap:bool=False,summary:bool=True):
    minute=resolution=='minute'
    if minute and (start_date is None or start_date!=end_date):
        raise HTTPException(422,'Sélectionnez une seule journée pour le détail à la minute.')
    start,end=bounds(start_date,end_date)
    source(mode)
    today=datetime.now(CASA).date()
    day_start=datetime.combine(today,datetime.min.time(),CASA).astimezone(UTC)
    month_start=datetime.combine(today.replace(day=1),datetime.min.time(),CASA).astimezone(UTC)
    now=datetime.now(UTC).replace(second=0,microsecond=0)
    snapshot=store.latest(mode)
    config=select_tariff(store.versions(),now)
    diagnostics = analytics.snapshot_diagnostics(snapshot, synthetic=mode == 'demo')
    selected = analytics.report(mode,start,end,heatmap=heatmap)
    latest_insights = analytics.diagnostic_insights(diagnostics)
    if latest_insights:
        selected = {**selected, 'audit_insights': analytics.ranked_insights([*selected['audit_insights'], *latest_insights])}
    return {'snapshot':snapshot,'selected':selected,'diagnostics':diagnostics,
            'minute_series':analytics.report(mode,start,end,minute=True)['series'] if minute else None,
            'today':analytics.report(mode,day_start,now) if summary else None,
            'month':analytics.report(mode,month_start,now) if summary else None,
            'current_period':period_at(config,now) if config else None,'current_tariff':config,
            'meta':store.metadata(mode),'server_time':datetime.now(UTC).isoformat()}


@app.get('/api/live')
def live_state(mode: str = 'live', pv: bool = False):
    """Latest reading and its diagnostics only; never computes a period report.

    ``pv=true`` adds the in-memory PV snapshot; the default payload is unchanged.
    """
    source(mode)
    now = datetime.now(UTC)
    snapshot = store.latest(mode)
    config = select_tariff(store.versions(), now)
    payload = {'snapshot': snapshot, 'diagnostics': analytics.snapshot_diagnostics(snapshot, synthetic=mode == 'demo'),
               'current_period': period_at(config, now) if config else None, 'server_time': now.isoformat()}
    if pv:
        payload['pv'] = pv_live()
    return payload


# ------------------------------------------------------------------ PV ----
# Photovoltaic monitoring is decoupled from billing: nothing below reads or
# writes PM5110 energy except the upstream coverage ratio (PV ÷ PM5110).

def pv_live():
    snapshot = pv_mqtt.COLLECTOR.snapshot()
    snapshot['today'] = pv.cached('today', 20, pv.today_stats)
    snapshot['calibration'] = pv.cached('calibration', 20, lambda: pv.get_meta('calibration'))
    snapshot['provenance'] = pv.PROVENANCE_NOTE
    snapshot['server_time'] = datetime.now(UTC).isoformat()
    return pv.json_safe(snapshot)


@app.get('/api/pv/live')
def pv_live_state():
    return pv_live()


@app.get('/api/pv/summary')
def pv_summary(start_date: date | None = None, end_date: date | None = None, include_estimated: bool | None = None,
               resolution: Literal['auto', 'minute'] = 'auto'):
    minute = resolution == 'minute'
    if minute and (start_date is None or start_date != end_date):
        raise HTTPException(422, 'Sélectionnez une seule journée pour le détail à la minute.')
    start, end = bounds(start_date, end_date)
    if include_estimated is None:
        include_estimated = pv.get_settings()['pv_include_estimated']
    return pv.json_safe(pv.summary(start, end, include_estimated=include_estimated, minute=minute))


@app.get('/api/pv/export.csv')
def pv_export(start_date: date | None = None, end_date: date | None = None, include_estimated: bool = True):
    start, end = bounds(start_date, end_date)
    result = pv.summary(start, end, include_estimated=include_estimated, with_pm5110=False)
    out = StringIO(); writer = csv.writer(out, delimiter=';')
    writer.writerow(['periode_Africa_Casablanca', 'pv_total_kWh', 'pv_mesure_kWh', 'pv_reconstitue_kWh',
                     'puissance_moyenne_kW', 'provenance'])
    labels = {'live': 'mesuré', 'estimated': 'reconstitué Open-Meteo', 'mixed': 'mesuré + reconstitué'}
    for point in result['series']:
        writer.writerow([point['timestamp'], round(point['pv_kwh'], 4), round(point['measured_kwh'], 4),
                         round(point['estimated_kwh'], 4), round(point['pv_kw'], 4), labels[point['source']]])
    return Response('\ufeff' + out.getvalue(), media_type='text/csv',
                    headers={'Content-Disposition': 'attachment; filename="forge-production-pv.csv"'})


def pv_job(function, **options):
    try:
        return pv.json_safe(function(live_sample=pv_mqtt.COLLECTOR.snapshot(), **options))
    except pv_backfill.Busy as error:
        raise HTTPException(409, str(error)) from None
    finally:
        pv.clear_cache()


@app.post('/api/pv/backfill', dependencies=[Depends(admin)])
def pv_backfill_run():
    return pv_job(pv_backfill.run_backfill)


@app.post('/api/pv/recalibrate', dependencies=[Depends(admin)])
def pv_recalibrate():
    return pv_job(pv_backfill.run_backfill, recalibrate=True)


@app.post('/api/pv/import-csv', dependencies=[Depends(admin)])
async def pv_import_csv(request: Request, naive_timezone: str = 'Africa/Casablanca'):
    body = await request.body()
    if len(body) > 25 * 1024 * 1024:
        raise HTTPException(413, 'Fichier CSV trop volumineux (25 Mo maximum).')
    if naive_timezone not in ('Africa/Casablanca', 'UTC'):
        raise HTTPException(422, 'Fuseau des horodatages sans décalage : Africa/Casablanca ou UTC.')
    try:
        text = body.decode('utf-8-sig')
        result = await run_in_threadpool(pv_backfill.import_csv, text, naive_timezone=naive_timezone)
    except (UnicodeDecodeError, ValueError) as error:
        raise HTTPException(422, str(error)) from None
    pv.clear_cache()
    return result


@app.get('/api/settings')
def get_app_settings():
    return {'pv': pv.get_settings()}


@app.put('/api/settings', dependencies=[Depends(admin)])
def put_app_settings(payload: dict):
    current = pv.get_settings()
    try:
        updated = pv.PvSettings.model_validate({**current, **(payload.get('pv') or {})})
    except ValueError as error:
        raise HTTPException(422, json.loads(error.json()) if hasattr(error, 'json') else str(error)) from None
    saved = pv.save_settings(updated)
    keys = ('pv_enabled', 'pv_mqtt_host', 'pv_mqtt_port', 'pv_mqtt_topic', 'pv_parse_mode', 'pv_array_index', 'pv_json_key')
    reloaded = any(saved[key] != current[key] for key in keys)
    if reloaded and pv_mqtt.collector_enabled():
        pv_mqtt.COLLECTOR.reload(saved)   # Hot reload of the broker / topic / parsing.
    if saved['pv_co2_factor_kg_kwh'] != current['pv_co2_factor_kg_kwh']:
        pv.rebuild_all()
    pv.clear_cache()
    return {'pv': saved, 'collector_reloaded': reloaded}


@app.get('/api/report')
def get_report(mode:str='demo',start_date:date|None=None,end_date:date|None=None):
    source(mode)
    return analytics.report(mode,*bounds(start_date,end_date))


@app.get('/api/tariffs')
def tariffs():return {'versions':store.versions()}


@app.post('/api/tariffs',dependencies=[Depends(admin)])
def update_tariff(config:Tariff):
    try:store.save_tariff(config.model_dump(mode='json'))
    except ValueError as e:raise HTTPException(409,str(e))
    return {'versions':store.versions()}


@app.post('/api/ingest')
async def ingest(request:Request):
    if LAN_INTERFACE and not is_local(request):
        raise HTTPException(403,'Acquisition locale requise.')
    key=request.headers.get('x-ingest-key','')
    if not hmac.compare_digest(key,os.environ.get('ENERGY_INGEST_KEY',store.admin_secret())):
        raise HTTPException(401,'Clé d’acquisition requise.')
    try:
        length = request.headers.get('content-length', '0')
        if not length.isascii() or not length.isdecimal():
            raise ValueError
        content_length = int(length)
    except ValueError:
        raise HTTPException(400, 'Longueur du relevé invalide.') from None
    if content_length > 65536:
        raise HTTPException(413, 'Relevé trop volumineux.')
    body=await request.body()
    if len(body)>65536:raise HTTPException(413,'Relevé trop volumineux.')
    try:
        snapshot=Snapshot.model_validate_json(body)
        # Strictly retain numeric/null values, never NaN or invented values.
        return await run_in_threadpool(store.ingest, snapshot.model_dump(mode='json'))
    except ValueError as e:raise HTTPException(422,str(e))


@app.post('/api/optimize/shift')
def shift(payload:ShiftRequest):
    config=select_tariff(store.versions(),datetime.now(UTC))
    if not config:raise HTTPException(422,'Aucun tarif applicable.')
    delta=payload.energy_kwh*(D(config['rates'][payload.from_period])-D(config['rates'][payload.to_period]))
    net=delta/(1+D(config['vat_rate'])) if config['prices_include_vat'] else delta
    return {'energy_kwh':payload.energy_kwh,'savings_net_mad':money(net),'savings_total_mad':money(net*(1+D(config['vat_rate']))),
            'version_id':config['id'],'synthetic':config['synthetic'],'scope':'Charges d’énergie uniquement; demande, pénalités et contraintes de production exclues.'}


@app.post('/api/optimize/compensation')
def simulate_compensation(payload: CompensationRequest):
    result = compensation(payload.p_kw, payload.initial_pf, payload.target_pf)
    if not all(math.isfinite(result[key]) for key in ('qc_kvar', 's_before_kva', 's_after_kva')):
        raise HTTPException(422, 'Les paramètres électriques sont hors limites.')
    try:
        capex = None if payload.capex_mad_per_kvar is None else D(result['qc_kvar']) * payload.capex_mad_per_kvar
        annual_savings = payload.annual_savings_mad
        payback_years = payback(capex, annual_savings) if capex is not None and annual_savings is not None else None
        rounded_capex = money(capex) if capex is not None else None
        if any(value is not None and not math.isfinite(float(value)) for value in (annual_savings, payback_years)):
            raise HTTPException(422, 'Les montants de la simulation sont hors limites.')
    except DecimalException:
        raise HTTPException(422, 'Les montants de la simulation sont hors limites.') from None
    return {**result, 'capex_mad': rounded_capex, 'annual_savings_mad': annual_savings,
            'payback_years': payback_years, 'indicative': True,
            'note': 'Estimation théorique à partir du facteur de déplacement. Vérifier les harmoniques et la résonance avant dimensionnement. Le retour simple repose sur l’économie annuelle saisie.'}


@app.post('/api/optimize/subscribed-power')
def simulate_subscribed_power(payload: SubscribedPowerRequest):
    config = select_tariff(store.versions(), datetime.now(UTC))
    premium = payload.annual_kva_premium
    amount_basis = 'supplied_premium'
    if premium is None:
        if config is None or config['annual_kva_premium'] is None:
            raise HTTPException(422, 'Renseignez une prime annuelle en MAD par kVA et par an.')
        premium = D(config['annual_kva_premium'])
        amount_basis = 'TTC' if config['prices_include_vat'] else 'HT'
    existing_kva = config['subscribed_kva'] if config else None
    result = subscribed_power_curve(payload.peak_kva, premium, existing_kva=existing_kva)
    return {**result, 'annual_kva_premium': premium, 'peak_kva': payload.peak_kva,
            'indicative': True, 'amount_basis': amount_basis,
            'note': 'Scénario mensuel sur une pointe supposée constante. Les montants suivent la base fiscale de la prime saisie. Vérifier les conditions du contrat avant de modifier la puissance souscrite.'}


@app.get('/api/activities')
def activities(start_date: date | None = None, end_date: date | None = None):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(422, 'La date de début doit précéder ou égaler la date de fin.')
    return {'activities': store.list_activities(start_date, end_date)}


@app.post('/api/activities', status_code=201, dependencies=[Depends(local_admin)])
def create_activity(payload: ActivityRequest):
    return store.add_activity(payload.model_dump(mode='json'))


@app.delete('/api/activities/{activity_id}', status_code=204, dependencies=[Depends(local_admin)])
def remove_activity(activity_id: int):
    if not 0 < activity_id <= 2**63 - 1 or not store.delete_activity(activity_id):
        raise HTTPException(404, 'Activité introuvable.')
    return Response(status_code=204)


@app.post('/api/compare')
def compare(payload:ComparisonRequest):
    return savings(payload.baseline_kwh,payload.after_kwh,payload.equivalent_conditions,payload.baseline_production,payload.after_production)


@app.get('/api/export.csv')
def export(mode:str='demo',start_date:date|None=None,end_date:date|None=None):
    source(mode)
    report=analytics.report(mode,*bounds(start_date,end_date))
    out=StringIO();writer=csv.writer(out,delimiter=';')
    writer.writerow(['date_Africa_Casablanca','energie_repartie_kWh','cout_estime_MAD','puissance_moyenne_kW','source'])
    for r in report['series']:writer.writerow([r['timestamp'],r['energy_kwh'],r['cost_mad'],r['power_kw'],mode])
    return Response('\ufeff'+out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="forge-consommation.csv"'})


@app.post('/api/invoices',dependencies=[Depends(admin)])
def create_invoice(mode:str='demo',start_date:date|None=None,end_date:date|None=None):
    source(mode)
    report=analytics.report(mode,*bounds(start_date,end_date))
    if not report['samples']:raise HTTPException(422,'Aucune mesure pour cette période.')
    frozen=json.dumps(report,default=str,ensure_ascii=False,sort_keys=True)
    invoice_id='FE-'+hashlib.sha256(frozen.encode()).hexdigest()[:12].upper()
    with store.connect() as con:
        con.execute('INSERT OR IGNORE INTO invoices VALUES(?,?,?)',(invoice_id,datetime.now(UTC).isoformat(),frozen))
    return {'id':invoice_id,'url':'/api/invoices/'+invoice_id+'.pdf','status':report['status']}


@app.get('/api/invoices/{invoice_id}.pdf')
def download_invoice(invoice_id:str,pv:bool=False,include_estimated:bool=True):
    with store.connect() as con:r=con.execute('SELECT report FROM invoices WHERE id=?',(invoice_id,)).fetchone()
    if not r:raise HTTPException(404,'Facture introuvable.')
    report=json.loads(r[0])
    # Optional PV annex: the frozen billing report itself is never modified.
    data=make_pdf(report,invoice_id,pv=pv_annex(report,include_estimated) if pv else None)
    return Response(data,media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="{invoice_id}.pdf"'})


def pv_annex(report, include_estimated):
    try:
        start, end = parse_time(report['start']), parse_time(report['end'])
        annex = pv.summary(start, end, include_estimated=include_estimated, with_series=False, with_pm5110=False)
        energy = D(report['energy_kwh'])
        annex['pm5110_kwh'] = energy
        annex['coverage_percent'] = D(annex['pv_kwh']) / energy * 100 if energy > 0 else None
        return pv.json_safe(annex)
    except Exception:
        import logging
        logging.getLogger(__name__).exception('Annexe PV indisponible pour ce PDF.')
        return None


@app.get('/api/backup',dependencies=[Depends(admin)])
def backup():
    # SQLite online backup yields a consistent copy even with WAL ingestion.
    import tempfile
    path=Path(tempfile.gettempdir())/('forge-'+secrets.token_hex(8)+'.sqlite3')
    store.backup(path)
    from starlette.background import BackgroundTask
    return FileResponse(path,filename='forge-energy-backup.sqlite3',background=BackgroundTask(path.unlink))


DIST=store.ROOT/'frontend'/'dist'
if DIST.exists():
    app.mount('/',StaticFiles(directory=DIST,html=True),name='frontend')
