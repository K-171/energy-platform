"""PV update helper: billing fingerprints (before/after), live PV checks, backfill and latency.

Run with PYTHONPATH pointing at the backend whose code must be fingerprinted.
Read-only on the campus hosts: the PV collector only subscribes to MQTT.
"""
import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter, sleep
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

API = 'http://127.0.0.1:8088/api/'
CLIENT = build_opener(ProxyHandler({}))
# Backend files of the Phase 5 release (newlines normalised). Any other content: stop, change nothing.
EXPECTED = {
    '__init__.py': '01ba4719c80b',
    'analytics.py': '587add1a4ef8',
    'engine.py': '20292d382c4a',
    'main.py': '6864627b269c',
    'models.py': '036be7c766bb',
    'pdf.py': '5f45509ea622',
    'store.py': '05d5304eb84e',
}


def digest(data: bytes):
    return hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest()


# PV release (Forge_Energie_PV_Update.zip), the base of the PV polish update.
EXPECTED_PV = {**EXPECTED, 'main.py': '4338aef09bcc', 'pdf.py': 'ae215a1564a2', 'pv.py': '54982d02cbbb',
               'pv_backfill.py': '03896e748a7d', 'pv_mqtt.py': '86f943ed047f'}
RELEASES = {'phase5': ('Phase 5', EXPECTED), 'pv': ('PV (production photovoltaïque)', EXPECTED_PV)}


def check_release(backend: Path, release='phase5'):
    label, expected = RELEASES[release]
    wrong = [name for name, short in expected.items()
             if not (backend / name).is_file() or not digest((backend / name).read_bytes()).startswith(short)]
    if wrong:
        raise SystemExit(f'Version installée différente de la version {label} attendue (' + ', '.join(wrong)
                         + '). Aucune modification effectuée.')
    print(f'Version {label} reconnue.')


def live_rows(data_dir: Path, output: Path, cutoff=None):
    """Fingerprint of every mqtt_live row older than the cutoff: they must never change."""
    import sqlite3
    con = sqlite3.connect(f'file:{data_dir / "energy.sqlite3"}?mode=ro', uri=True)
    if cutoff is None:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=3)).replace(microsecond=0).isoformat()
    rows = con.execute("SELECT timestamp, forge_pv_kw, campus_avg_pv_kw, campus_total_pv_kw, active_inverters, "
                       "energy_kwh, quality, interval_s FROM pv_readings WHERE source='mqtt_live' AND timestamp<? "
                       "ORDER BY timestamp", (cutoff,)).fetchall()
    con.close()
    result = {'cutoff': cutoff, 'count': len(rows),
              'sha256': hashlib.sha256(json.dumps(rows).encode()).hexdigest(),
              'first': rows[0][0] if rows else None, 'last': rows[-1][0] if rows else None}
    output.write_text(json.dumps(result), encoding='utf-8')
    return result


def compare_live(data_dir: Path, before: Path):
    reference = json.loads(before.read_text())
    now = live_rows(data_dir, before.with_name('live-rows-after.json'), reference['cutoff'])
    if (now['count'], now['sha256']) != (reference['count'], reference['sha256']):
        raise SystemExit(f"Relevés mqtt_live modifiés : {reference['count']} -> {now['count']} lignes.")
    print(f"Relevés PV mqtt_live intacts : {now['count']} minute(s) mesurée(s) avant {reference['cutoff']} "
          f"({now['first']} -> {now['last']}), empreinte identique.")


def fingerprint(output: Path):
    """Exact billing outputs of closed periods: report JSON, invoice id basis and PDF bytes."""
    os.environ['ENERGY_PV_COLLECTOR'] = '0'
    from reportlab import rl_config
    from app import analytics, store
    from app.engine import CASA, UTC
    from app.pdf import make_pdf
    rl_config.invariant = 1
    yesterday = datetime.now(CASA).date() - timedelta(days=1)
    result = {}
    with store.connect() as con:
        first = con.execute("SELECT MIN(timestamp), MAX(timestamp), COUNT(*) FROM readings WHERE mode='live'").fetchone()
        result['live_readings'] = {'first': first[0], 'last': first[1]}
        print(f'Relevés PM5110 en acquisition : {first[2]} (premier {first[0]}, dernier {first[1]})')
        invoices = con.execute('SELECT id, report FROM invoices ORDER BY created_at DESC LIMIT 5').fetchall()
    for days in (1, 7, 30, 60):
        first_day = yesterday - timedelta(days=days - 1)
        start = datetime.combine(first_day, datetime.min.time(), CASA).astimezone(UTC)
        end = datetime.combine(yesterday + timedelta(days=1), datetime.min.time(), CASA).astimezone(UTC)
        analytics.CACHE.clear()
        analytics.CHECKPOINTS.clear()
        report = analytics.report('live', start, end)
        exact = json.dumps(report, default=str, ensure_ascii=False)
        frozen = json.dumps(report, default=str, ensure_ascii=False, sort_keys=True)
        result[f'report_{days}d'] = {'json': hashlib.sha256(exact.encode()).hexdigest(),
                                     'invoice_basis': hashlib.sha256(frozen.encode()).hexdigest(),
                                     'pdf': hashlib.sha256(make_pdf(json.loads(frozen), 'FE-PARITY')).hexdigest(),
                                     'energy_kwh': str(report['energy_kwh']), 'total_mad': str(report['total_mad'])}
    for invoice_id, frozen in invoices:
        result['invoice_' + invoice_id] = hashlib.sha256(make_pdf(json.loads(frozen), invoice_id)).hexdigest()
    output.write_text(json.dumps(result, indent=1), encoding='utf-8')
    return result


def compare(before: Path, after: Path):
    a, b = json.loads(before.read_text()), json.loads(after.read_text())
    a.pop('live_readings'); b.pop('live_readings')
    differences = [key for key in a if a[key] != b.get(key)]
    if differences:
        raise SystemExit('Régression de facturation détectée : ' + ', '.join(differences))
    for key in sorted(k for k in a if k.startswith('report_')):
        print(f"  {key}: {a[key]['energy_kwh']} kWh, {a[key]['total_mad']} MAD - JSON, base facture et PDF identiques")
    print(f'Facturation identique bit à bit ({len(a)} empreintes, dont {sum(k.startswith("invoice_") for k in a)} facture(s) figée(s)).')


def get(path, timeout=30):
    with CLIENT.open(API + path, timeout=timeout) as response:
        return json.load(response)


def post(path, key, timeout=600):
    request = Request(API + path, data=b'', method='POST', headers={'X-Admin-Key': key})
    with CLIENT.open(request, timeout=timeout) as response:
        return json.load(response)


def wait_health():
    for _ in range(30):
        try:
            if get('health', 3).get('status') == 'ok':
                return
        except (URLError, OSError, ValueError):
            pass
        sleep(1)
    raise SystemExit('Forge Énergie ne répond pas après le redémarrage.')


def live_check(seconds=150):
    """Waits for the first persisted live minute. Offline is reported, not fatal (resilience by design)."""
    wait_health()
    state = {}
    for _ in range(seconds // 5):
        state = get('pv/live')
        if state.get('rows_written', 0) >= 1:
            break
        sleep(5)
    print(f"PV live : {state.get('status_label')} - Forge {state.get('forge_pv_kw')} kW, moyenne campus "
          f"{state.get('campus_avg_pv_kw')} kW, {state.get('messages')} message(s), {state.get('rows_written')} minute(s) écrite(s).")
    if not state.get('rows_written'):
        print('ATTENTION : aucun relevé PV persisté (Internet ou broker indisponible ?). Le reste de Forge Énergie fonctionne.')
    return state


def backfill(data_dir: Path):
    key = (data_dir / 'local-secret.txt').read_text(encoding='utf-8').strip()
    for _ in range(60):
        try:
            report = post('pv/recalibrate', key)
            break
        except HTTPError as error:
            if error.code != 409:
                raise
            sleep(5)   # The automatic first calibration is running: wait for it.
    else:
        raise SystemExit('Reconstitution PV toujours occupée après 5 minutes.')
    print(f"Historique PV depuis le {report['backfill_start']} : {report['days']} jour(s), "
          f"{report['slots_written']} quart(s) d'heure reconstitué(s), k_eff = {report['k_eff_kwp']} kWp "
          f"({report['calibration_mode']}).")
    print(f"  mesuré : {report['measured_kwh']:.3f} kWh · reconstitué : {report['estimated_kwh']:.3f} kWh"
          f" · premier relevé mesuré : {report['first_measured_utc']}")
    if report.get('weather_error'):
        print('  ATTENTION : ' + report['weather_error'])
    return report


def benchmark():
    from app.engine import CASA
    today = datetime.now(CASA).date()
    start = today - timedelta(days=59)
    path = f'dashboard?mode=live&start_date={start}&end_date={today}&summary=false'
    timings = []
    for _ in range(4):
        began = perf_counter()
        get(path, 120)
        timings.append(perf_counter() - began)
    began = perf_counter()
    summary = get(f'pv/summary?start_date={start}&end_date={today}', 120)
    pv_time = perf_counter() - began
    print('Tableau de bord 60 jours : ' + ' / '.join(f'{t:.3f} s' for t in timings) + ' (premier appel à froid)')
    print(f'Synthèse PV 60 jours : {pv_time:.3f} s - {summary["pv_kwh"]:.1f} kWh dont {summary["measured_kwh"]:.1f} mesurés, '
          f'couverture {summary["coverage_percent"]} %')
    if min(timings[1:]) > 0.7:
        print('ATTENTION : tableau de bord 60 jours au-dessus de 0,7 s.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    release = sub.add_parser('check-release')
    release.add_argument('backend', type=Path)
    release.add_argument('--release', choices=sorted(RELEASES), default='phase5')
    rows_ = sub.add_parser('live-rows'); rows_.add_argument('data_dir', type=Path); rows_.add_argument('output', type=Path)
    cl = sub.add_parser('compare-live'); cl.add_argument('data_dir', type=Path); cl.add_argument('before', type=Path)
    sub.add_parser('fingerprint').add_argument('output', type=Path)
    cmp_ = sub.add_parser('compare'); cmp_.add_argument('before', type=Path); cmp_.add_argument('after', type=Path)
    sub.add_parser('live-check')
    sub.add_parser('backfill').add_argument('data_dir', type=Path)
    sub.add_parser('benchmark')
    args = parser.parse_args()
    if args.action == 'check-release':
        check_release(args.backend, args.release)
    elif args.action == 'live-rows':
        r = live_rows(args.data_dir, args.output)
        print(f"Relevés PV mqtt_live avant mise à jour : {r['count']} minute(s) (avant {r['cutoff']}).")
    elif args.action == 'compare-live':
        compare_live(args.data_dir, args.before)
    elif args.action == 'fingerprint':
        fingerprint(args.output)
    elif args.action == 'compare':
        compare(args.before, args.after)
    elif args.action == 'live-check':
        live_check()
    elif args.action == 'backfill':
        backfill(args.data_dir)
    else:
        benchmark()
    sys.exit(0)
