import calendar
import json
import logging
import math
import os
import secrets
import sqlite3
import threading
from time import monotonic
from contextlib import contextmanager, closing
from datetime import datetime, timedelta
from pathlib import Path
from .engine import CASA, UTC, parse_time
from .models import DEFAULT_CO2_FACTOR, DEFAULT_OPERATING_DAYS, DEFAULT_OPERATING_START, DEFAULT_OPERATING_END

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get('ENERGY_DATA_DIR', str(ROOT/'data')))
DB = DATA/'energy.sqlite3'
LOCK = threading.RLock()
LOGGER = logging.getLogger(__name__)
_next_raw_prune = {}
BLOCKS = ('currents', 'voltage_ll', 'voltage_ln', 'power', 'energy', 'frequency', 'power_factor', 'demand')
READING_COLUMNS = 'mode,timestamp,energy_at,imported,exported,p,q,s,pf,quality,raw'


@contextmanager
def connect():
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def tariff_audit_defaults():
    return {'operating_days': list(DEFAULT_OPERATING_DAYS), 'operating_start_minute': DEFAULT_OPERATING_START,
            'operating_end_minute': DEFAULT_OPERATING_END, 'co2_kg_per_kwh': str(DEFAULT_CO2_FACTOR)}


def default_tariff():
    return {'effective_at': '2020-01-01T00:00:00+00:00', 'provider': 'Fournisseur à confirmer',
            'contract': 'Contrat ENSAM à renseigner', 'source': 'Jeu de démonstration pédagogique : montants et horaires fictifs, sans valeur contractuelle.',
            'synthetic': True, 'rates': {'HC':'0.80','HPL':'1.20','HP':'1.60'},
            'prices_include_vat': False, 'vat_rate': '0', 'fixed_monthly': '0',
            'fixed_allocation': 'Aucune charge partagée imputée', 'subscribed_kva': None,
            'annual_kva_premium': None, 'exceedance_method': 'disabled', 'pf_method':'disabled', 'pf_threshold':'0.9',
            **tariff_audit_defaults(),
            'seasons': [{'name':'Calendrier de démonstration', 'start':'01-01','end':'12-31', 'periods':[
                {'code':'HC','start_minute':0,'end_minute':420},
                {'code':'HPL','start_minute':420,'end_minute':1080},
                {'code':'HP','start_minute':1080,'end_minute':1320},
                {'code':'HC','start_minute':1320,'end_minute':1440}]}]}


def init_db():
    with LOCK, connect() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS readings (
          mode TEXT NOT NULL, timestamp TEXT NOT NULL, energy_at TEXT,
          imported REAL, exported REAL, p REAL, q REAL, s REAL, pf REAL,
          quality TEXT NOT NULL, raw TEXT, PRIMARY KEY(mode,timestamp));
        CREATE INDEX IF NOT EXISTS ix_energy ON readings(mode,energy_at);
        CREATE TABLE IF NOT EXISTS tariff_versions (id INTEGER PRIMARY KEY AUTOINCREMENT,
          effective_at TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, config TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS invoices (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, report TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS activity_logs (
          id INTEGER PRIMARY KEY AUTOINCREMENT, activity_date TEXT NOT NULL, label TEXT NOT NULL,
          quantity REAL NOT NULL, unit TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ix_activity_date ON activity_logs(activity_date);
        ''')
        con.execute('BEGIN IMMEDIATE')
        columns = {column['name'] for column in con.execute('PRAGMA table_info(readings)')}
        if 'reactive_imported' not in columns:
            con.execute('ALTER TABLE readings ADD COLUMN reactive_imported REAL')
        if not con.execute('SELECT 1 FROM tariff_versions').fetchone():
            config = default_tariff()
            con.execute('INSERT INTO tariff_versions(effective_at,created_at,config) VALUES(?,?,?)',
                        (config['effective_at'], datetime.now(UTC).isoformat(), json.dumps(config)))
    secret_path = DATA/'local-secret.txt'
    if not secret_path.exists():
        secret_path.write_text(secrets.token_urlsafe(40), encoding='utf-8')


def admin_secret():
    return (DATA/'local-secret.txt').read_text(encoding='utf-8').strip()


def versions():
    with connect() as con:
        configs = [{**tariff_audit_defaults(), **json.loads(r['config']), 'id': r['id'], 'created_at': r['created_at']}
                   for r in con.execute('SELECT * FROM tariff_versions')]
    # Existing databases may still contain the original version with a Z suffix.
    return sorted(configs, key=lambda config: parse_time(config['effective_at']))


def save_tariff(config):
    # Immutable versions: no destructive replacement of historical rates.
    effective = parse_time(config['effective_at']).isoformat()
    config['effective_at'] = effective
    with LOCK, connect() as con:
        times = con.execute('SELECT effective_at FROM tariff_versions').fetchall()
        if any(parse_time(r[0]) == parse_time(effective) for r in times):
            raise ValueError('Cette date possède déjà une version; choisissez une nouvelle date d’effet.')
        con.execute('INSERT INTO tariff_versions(effective_at,created_at,config) VALUES(?,?,?)',
                    (effective, datetime.now(UTC).isoformat(), json.dumps(config)))


def simulated_values(t):
    local = t.astimezone(CASA)
    h = local.hour + local.minute/60
    n = int(t.timestamp()/60)
    weekday = local.weekday() < 5
    operating = weekday and (7.5 <= h < 12 or 13 <= h < 18.5)
    weekend_factor = 1 if local.weekday() < 5 else .75
    p = (61 + 17*math.sin(h*1.7) + 9*math.sin(n*.21) + 6*math.sin(n*.07)) if operating else (5+2*math.sin(h*.7))*weekend_factor
    if operating and n % 89 < 7:
        p += 52
    p *= 1 + .06*math.sin(local.timetuple().tm_yday*.2)
    pf = .87+.035*math.sin(n*.009) if operating else .76+.025*math.sin(n*.013)
    q = p * math.tan(math.acos(pf))
    s = math.hypot(p, q)
    return p, q, s, None if n%997 < 3 else pf


def seed_demo(days=60):
    with LOCK, connect() as con:
        last = con.execute("SELECT * FROM readings WHERE mode='demo' ORDER BY timestamp DESC LIMIT 1").fetchone()
        end = datetime.now(UTC).replace(second=0, microsecond=0)
        start = parse_time(last['timestamp'])+timedelta(minutes=1) if last else end-timedelta(days=days)
        energy = last['imported'] if last and last['imported'] is not None else None
        if energy is None:
            prior = con.execute("SELECT imported,timestamp FROM readings WHERE mode='demo' AND imported IS NOT NULL ORDER BY timestamp DESC LIMIT 1").fetchone()
            energy = prior[0] if prior else 124500.0
            if prior and last:
                cursor=parse_time(prior['timestamp'])
                while cursor<parse_time(last['timestamp']):
                    nxt=cursor+timedelta(minutes=1)
                    energy+=(simulated_values(cursor)[0]+simulated_values(nxt)[0])/120
                    cursor=nxt
        previous_p = simulated_values(start-timedelta(minutes=1))[0]
        batch = []
        t = start
        while t <= end:
            p,q,s,pf = simulated_values(t)
            energy += (previous_p+p)/120
            n = int(t.timestamp()/60)
            energy_missing = n%10080 in (2,3,4,5)
            quality = 'incomplete' if energy_missing else 'partial' if pf is None else 'ok'
            iso = t.isoformat()
            batch.append(('demo',iso,None if energy_missing else iso,None if energy_missing else round(energy,6),0,p,q,s,pf,quality,None))
            previous_p = p
            t += timedelta(minutes=1)
        if batch:
            con.executemany(f'INSERT OR IGNORE INTO readings ({READING_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?)',batch)
        return len(batch)


def latest(mode):
    with connect() as con:
        r = con.execute('SELECT * FROM readings WHERE mode=? ORDER BY timestamp DESC LIMIT 1',(mode,)).fetchone()
    if not r:
        return None
    r = dict(r)
    if r['raw']:
        return json.loads(r['raw'])
    p,q,s,pf = r['p'],r['q'],r['s'],r['pf']
    values = {'active_power_total_kw':p,'reactive_power_total_kvar':q,'apparent_power_total_kva':s,
              'power_factor_total':pf, 'frequency_hz':None,
              'imported_energy_kwh':r['imported'],'exported_energy_kwh':r['exported'],
              'maximum_demand_kw':None,'maximum_demand_meter_local_time':None}
    if mode == 'live':
        blocks = {name: {'status': 'missing', 'age_seconds': None, 'last_read_at': None} for name in BLOCKS}
        for name, available, read_at in (
            ('power', any(value is not None for value in (p, q, s)), None),
            ('energy', any(r[key] is not None for key in ('imported', 'exported', 'reactive_imported')), r['energy_at']),
            ('power_factor', pf is not None, None),
        ):
            if available:
                age = (parse_time(r['timestamp']) - parse_time(read_at)).total_seconds() if read_at else None
                blocks[name] = {'status': 'fresh', 'age_seconds': age, 'last_read_at': read_at}
        values['imported_reactive_energy_kvarh'] = r['reactive_imported']
        return {'schema_version': 1, 'department': 'forge_foundry', 'timestamp': r['timestamp'],
                'quality': 'incomplete' if r['quality'] == 'incomplete' else 'partial',
                'source': {'device': 'Schneider PowerLogic PM5110', 'protocol': 'Modbus RTU',
                           'modbus_unit_id': 1, 'measurement_scope': 'Périmètre du compteur à confirmer'},
                'measurements': values, 'block_status': blocks,
                'missing_required_blocks': [name for name in ('currents', 'voltage_ll', 'power', 'energy')
                                            if blocks[name]['status'] == 'missing'],
                'unavailable_measurements': [name for name, value in values.items() if value is None]}
    t = parse_time(r['timestamp'])
    values['frequency_hz'] = 50 + .035 * math.sin(t.timestamp() / 90)
    shares = [.345,.328,.327]
    phase_voltages = [230+1.2*math.sin(t.timestamp()/600+i) for i in range(3)]
    for i,share in enumerate(shares,1):
        values[f'active_power_l{i}_kw']=p*share if p is not None else None
        values[f'reactive_power_l{i}_kvar']=q*share if q is not None else None
        values[f'apparent_power_l{i}_kva']=s*share if s is not None else None
        values[f'current_l{i}_a']=s*share*1000/phase_voltages[i-1] if s is not None else None
        values[f'voltage_l{i}_n_v']=phase_voltages[i-1]
    for a,b in [(1,2),(2,3),(3,1)]:
        va,vb=phase_voltages[a-1],phase_voltages[b-1]
        values[f'voltage_l{a}_l{b}_v']=math.sqrt(va*va+vb*vb+va*vb)
    blocks = {k:{'status':'fresh','age_seconds':0,'last_read_at':r['timestamp']}
              for k in BLOCKS}
    if r['imported'] is None:
        blocks['energy']['status']='missing'
    return {'schema_version':1,'department':'forge_foundry','timestamp':r['timestamp'],'quality':r['quality'],
            'source':{'device':'Schneider PowerLogic PM5110','protocol':'simulation déterministe','modbus_unit_id':1,
                      'measurement_scope':'Département simulé; périmètre réel à vérifier'},
            'measurements':values,'block_status':blocks,
            'missing_required_blocks':['energy'] if r['imported'] is None else [],
            'unavailable_measurements':[k for k,v in values.items() if v is None]}


def prune_old_raw_snapshots(days=14):
    """Remove expired live JSON while keeping all readings and the latest snapshot."""
    if days < 1:
        raise ValueError('La conservation des relevés bruts doit durer au moins un jour.')
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    with LOCK, connect() as con:
        return con.execute('''
            UPDATE readings SET raw = NULL
            WHERE mode = 'live' AND raw IS NOT NULL AND timestamp < ?
              AND timestamp < (SELECT MAX(timestamp) FROM readings WHERE mode = 'live')
        ''', (cutoff,)).rowcount


def maybe_prune_raw_snapshots():
    with LOCK:
        now = monotonic()
        if now < _next_raw_prune.get(DB, 0):
            return
        _next_raw_prune[DB] = now + 24 * 60 * 60
        setting = os.environ.get('ENERGY_RAW_RETENTION_DAYS', '14')
        try:
            days = int(setting)
            if not 1 <= days <= datetime.now(UTC).toordinal() - 1:
                raise ValueError
        except ValueError:
            LOGGER.warning('ENERGY_RAW_RETENTION_DAYS invalide. Conservation brute maintenue à 14 jours.')
            days = 14
        try:
            prune_old_raw_snapshots(days)
        except sqlite3.Error:
            LOGGER.exception('Échec du nettoyage des relevés bruts. Les mesures restent conservées.')


def harmonic_percent(value):
    """THD add-on value: a finite, non-negative percentage, otherwise null (never rejects the minute)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return value + 0.0   # -0.0 -> 0.0


def sanitize_harmonics(snapshot):
    """Null out unusable THD keys before the raw JSON is stored.

    A NaN written into ``raw`` would make SQLite's json_extract fail on the whole
    14-day window. Only ``thd_*`` keys are touched, so snapshots without THD are
    stored byte for byte as before, and no billing column ever depends on them.
    """
    measurements = snapshot.get('measurements') or {}
    if not any(key.startswith('thd_') for key in measurements):
        return snapshot
    return {**snapshot, 'measurements': {key: harmonic_percent(value) if key.startswith('thd_') else value
                                         for key, value in measurements.items()}}


def ingest(snapshot):
    snapshot = sanitize_harmonics(snapshot)
    now = datetime.now(UTC)
    t = parse_time(snapshot['timestamp'])
    if t > now+timedelta(minutes=5):
        raise ValueError('Mesure datée dans le futur.')
    m, blocks = snapshot['measurements'], snapshot['block_status']
    def number(key, block, nonnegative=False):
        value = m.get(key)
        if blocks.get(block,{}).get('status') != 'fresh' or value is None:
            return None
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or (nonnegative and value<0):
            raise ValueError('Valeur invalide: '+key)
        return value
    energy_at = blocks.get('energy',{}).get('last_read_at')
    energy = number('imported_energy_kwh','energy',True)
    reactive = number('imported_reactive_energy_kvarh','energy',True)
    if energy is not None or reactive is not None:
        if not energy_at:
            raise ValueError('Horodatage du bloc énergie requis.')
        et = parse_time(energy_at)
        if not 0 <= (t-et).total_seconds() <= 90:
            raise ValueError('Bloc énergie incohérent ou périmé.')
        energy_at=et.isoformat()
    else:
        energy_at=None
    pf=number('power_factor_total','power_factor')
    if pf is not None and abs(pf)>1:
        raise ValueError('Facteur de puissance hors limites.')
    row=('live',t.isoformat(),energy_at,energy,number('exported_energy_kwh','energy',True),
         number('active_power_total_kw','power'),number('reactive_power_total_kvar','power'),
         number('apparent_power_total_kva','power',True),pf,snapshot['quality'],json.dumps(snapshot),reactive)
    with LOCK, connect() as con:
        prev=con.execute("SELECT energy_at FROM readings WHERE mode='live' AND energy_at IS NOT NULL ORDER BY energy_at DESC LIMIT 1").fetchone()
        if con.execute("SELECT 1 FROM readings WHERE mode='live' AND (timestamp=? OR (energy_at IS NOT NULL AND energy_at=?))",(row[1],energy_at)).fetchone():
            con.execute('INSERT INTO events(timestamp,kind,detail) VALUES(?,?,?)',(now.isoformat(),'duplicate','Échantillon ignoré'))
            return {'inserted':False,'reason':'duplicate'}
        if prev and energy_at and parse_time(energy_at)<=parse_time(prev['energy_at']):
            raise ValueError('Mesure reçue hors ordre: importer les historiques séparément.')
        prior_active = con.execute("SELECT imported FROM readings WHERE mode='live' AND imported IS NOT NULL ORDER BY energy_at DESC LIMIT 1").fetchone() if energy is not None else None
        if prior_active and energy<prior_active['imported']:
            con.execute('INSERT INTO events(timestamp,kind,detail) VALUES(?,?,?)',(now.isoformat(),'reset','Index décroissant: intervalle exclu'))
        con.execute(f'INSERT INTO readings ({READING_COLUMNS},reactive_imported) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',row)
    maybe_prune_raw_snapshots()
    return {'inserted':True}


def report_revision(mode, start, end):
    with connect() as con:
        # Inserts are immutable. New readings beyond the report's right bracket
        # cannot change a historical report, while late historical inserts can.
        revision = con.execute(
            'SELECT MAX(rowid) FROM readings WHERE mode=? AND timestamp<=?',
            (mode, (end + timedelta(minutes=2)).isoformat())
        ).fetchone()[0]
        previous = con.execute(
            'SELECT rowid FROM readings WHERE mode=? AND energy_at<? '
            'AND imported IS NOT NULL ORDER BY energy_at DESC LIMIT 1',
            (mode, start.isoformat())
        ).fetchone()
    return revision, previous[0] if previous else None


def rows(mode,start,end):
    with connect() as con:
        # Include bracketing readings for explicitly flagged boundary interpolation.
        fields='timestamp, energy_at, imported, p, q, s, pf, reactive_imported'
        previous=con.execute(f'SELECT {fields} FROM readings WHERE mode=? AND energy_at<? AND imported IS NOT NULL ORDER BY energy_at DESC LIMIT 1',(mode,start.isoformat())).fetchone()
        selected=con.execute(f'SELECT {fields} FROM readings WHERE mode=? AND timestamp>=? AND timestamp<=? ORDER BY timestamp',(mode,start.isoformat(),(end+timedelta(minutes=2)).isoformat())).fetchall()
        unique={r['timestamp']:dict(r) for r in ([previous] if previous else [])+selected}
        return [unique[k] for k in sorted(unique)]


READING_FIELDS = 'timestamp, energy_at, imported, p, q, s, pf, reactive_imported'


def reading_before(mode, start):
    """Last indexed reading before the period, used as its left bracket."""
    with connect() as con:
        row = con.execute(f'SELECT {READING_FIELDS} FROM readings WHERE mode=? AND energy_at<? '
                          'AND imported IS NOT NULL ORDER BY energy_at DESC LIMIT 1',
                          (mode, start.isoformat())).fetchone()
    return tuple(row) if row else None


def closed_revision(mode, start, boundary):
    """Changes when any reading before the boundary is inserted or removed, even late."""
    with connect() as con:
        count, newest = con.execute('SELECT COUNT(*), MAX(rowid) FROM readings WHERE mode=? AND timestamp<?',
                                    (mode, boundary.isoformat())).fetchone()
        previous = con.execute('SELECT rowid FROM readings WHERE mode=? AND energy_at<? '
                               'AND imported IS NOT NULL ORDER BY energy_at DESC LIMIT 1',
                               (mode, start.isoformat())).fetchone()
    return count, newest, previous[0] if previous else None


def reading_tuples(mode, first, last, *, inclusive=True):
    """Readings as plain tuples in READING_FIELDS order, sorted by timestamp."""
    with connect() as con:
        con.row_factory = None
        return con.execute(f'SELECT {READING_FIELDS} FROM readings WHERE mode=? AND timestamp>=? '
                           f'AND timestamp{"<=" if inclusive else "<"}? ORDER BY timestamp',
                           (mode, first.isoformat(), last.isoformat())).fetchall()


def metadata(mode):
    with connect() as con:
        r=con.execute('SELECT COUNT(*) count, MIN(timestamp) first, MAX(timestamp) last FROM readings WHERE mode=?',(mode,)).fetchone()
    return dict(r)


def list_activities(start_date=None, end_date=None):
    with connect() as con:
        return [dict(row) for row in con.execute('''
            SELECT id, activity_date, label, quantity, unit, created_at FROM activity_logs
            WHERE activity_date BETWEEN ? AND ? ORDER BY activity_date, id
        ''', (start_date.isoformat() if start_date else '0001-01-01',
              end_date.isoformat() if end_date else '9999-12-31'))]


def add_activity(activity):
    row = dict(activity, created_at=datetime.now(UTC).isoformat())
    with LOCK, connect() as con:
        cursor = con.execute('''
            INSERT INTO activity_logs (activity_date, label, quantity, unit, created_at)
            VALUES (:activity_date, :label, :quantity, :unit, :created_at)
        ''', row)
        return dict(row, id=cursor.lastrowid)


def delete_activity(activity_id):
    with LOCK, connect() as con:
        return con.execute('DELETE FROM activity_logs WHERE id = ?', (activity_id,)).rowcount == 1


def backup(destination):
    with LOCK, connect() as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)
        dst.commit()
