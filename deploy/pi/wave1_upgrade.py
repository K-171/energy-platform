"""Wave 1 (engineering EMS & hardware health) update helper.

Release check against the PV polish release, a baseline of the running service (RSS after a warm
60-day dashboard, shape of the default /api/live and /api/dashboard payloads), then smoke tests of every
new endpoint on http://127.0.0.1:8088 with latency and memory budgets. Any failure exits non-zero:
install-wave1-ems.sh then restores the previous release.
Reads only: no request here writes to the database (engineering settings are not saved).
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pv_upgrade import API, CLIENT, EXPECTED_PV, digest, get, wait_health   # noqa: E402

# PV polish release (Forge_Energie_PV_Polish_Update.zip, git aed7baa): base of Wave 1.
EXPECTED_POLISH = {**EXPECTED_PV, 'pv.py': 'a7ae3181364a'}
SERVICE = 'forge-energy.service'
ENGINEERING_BUDGET_S = 0.5
DASHBOARD_BUDGET_S = 0.7
RSS_BUDGET_MB = 60.0


def casablanca_today():
    # The backend is importable (PYTHONPATH), but keep this helper independent of app imports.
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo('Africa/Casablanca')).date()


def check_release(backend: Path, payload: Path):
    wrong = [name for name, short in EXPECTED_POLISH.items()
             if not (backend / name).is_file() or not digest((backend / name).read_bytes()).startswith(short)]
    if wrong:
        installed = all((backend / name).is_file() and (backend / name).read_bytes().replace(b'\r\n', b'\n')
                        == (payload / name).read_bytes().replace(b'\r\n', b'\n') for name in ('main.py', 'engineering.py'))
        if installed:
            raise SystemExit('Wave 1 semble déjà installée (main.py et engineering.py identiques au ZIP). Aucune modification.')
        raise SystemExit('Version installée différente de la version « Finitions PV » attendue (' + ', '.join(wrong)
                         + '). Aucune modification effectuée.')
    print('Version « Finitions PV » (aed7baa) reconnue.')


def service_rss_mb():
    """Resident memory of the forge-energy main process, read from /proc (no privilege needed)."""
    pid = subprocess.run(['systemctl', 'show', '-p', 'MainPID', '--value', SERVICE],
                         capture_output=True, text=True, check=True).stdout.strip()
    if not pid or pid == '0':
        raise SystemExit('Service forge-energy sans processus principal.')
    for line in Path(f'/proc/{pid}/status').read_text().splitlines():
        if line.startswith('VmRSS:'):
            return int(pid), int(line.split()[1]) / 1024
    raise SystemExit(f'VmRSS introuvable pour le processus {pid}.')


def timed_get(path, timeout=120):
    began = perf_counter()
    result = get(path, timeout)
    return result, perf_counter() - began


def post_json(path, body, timeout=120):
    request = Request(API + path, data=json.dumps(body).encode(), method='POST',
                      headers={'Content-Type': 'application/json'})
    began = perf_counter()
    with CLIENT.open(request, timeout=timeout) as response:
        result = json.load(response)
    return result, perf_counter() - began


def dashboard_path(today):
    return f'dashboard?mode=live&start_date={today - timedelta(days=59)}&end_date={today}&summary=false'


def payload_shape(today):
    """Top-level keys of the default payloads: Wave 1 must not change them."""
    return {'live': sorted(get('live', 30)), 'dashboard': sorted(get(dashboard_path(today), 120))}


def baseline(output: Path):
    today = casablanca_today()
    wait_health()
    for _ in range(2):                       # Same warm state as after the update: a fair RSS comparison.
        timed_get(dashboard_path(today))
    pid, rss = service_rss_mb()
    result = {'pid': pid, 'rss_mb': round(rss, 1), 'shape': payload_shape(today),
              'at': datetime.now(timezone.utc).isoformat()}
    output.write_text(json.dumps(result), encoding='utf-8')
    print(f'Référence avant mise à jour : processus {pid}, RSS {rss:.1f} Mo après tableau de bord 60 jours.')


def check(condition, message, failures):
    if not condition:
        failures.append(message)
    return condition


def smoke(before: Path):
    reference = json.loads(before.read_text())
    today = casablanca_today()
    start = today - timedelta(days=59)
    period = f'mode=live&start_date={start}&end_date={today}'
    wait_health()
    failures, lines = [], []

    endpoints = [
        ('Qualité réseau 60 j', f'engineering/power-quality?{period}', ('available', 'capabilities', 'voltage_unbalance')),
        ('Monotone & puissance souscrite 60 j', f'engineering/demand-contract?{period}', ('available',)),
        ('CUSUM ISO 50001 60 j', f'engineering/cusum?{period}', ('available', 'days')),
        ('Santé matérielle', 'system/health', ('status', 'badges', 'thresholds')),
        ('Hypothèses d’ingénierie', 'engineering/settings', ('engineering', 'defaults')),
    ]
    results = {}
    for label, path, keys in endpoints:
        try:
            first, cold = timed_get(path)
            warm = min(timed_get(path)[1] for _ in range(2))
        except (HTTPError, OSError, ValueError) as error:
            failures.append(f'{label} : {error}')
            continue
        results[path.split('?')[0]] = first
        missing = [key for key in keys if key not in first]
        check(not missing, f'{label} : champs absents {missing}', failures)
        check(warm < ENGINEERING_BUDGET_S, f'{label} : {warm:.3f} s ≥ {ENGINEERING_BUDGET_S} s', failures)
        lines.append(f'  {label:<38} {cold:6.3f} s à froid · {warm:6.3f} s ensuite')

    health = results.get('system/health', {})
    if health:
        lines.append(f"  Pi : CPU {health.get('cpu_temp_c')} °C · RAM {health.get('ram_used_pct')} % · disque "
                     f"{health.get('disk_used_pct')} % · PM5110 {health.get('pm5110_age_s')} s · état {health.get('status')}")
    quality = results.get('engineering/power-quality', {})
    if quality.get('available'):
        bank = quality['capacitor_bank']
        thd = quality.get('harmonics') or {}
        thd_text = (f"THDu P95 {thd['voltage'].get('p95_pct')} %" if thd.get('available') and thd['voltage'].get('available')
                    else 'THD : mesuré' if thd.get('available') else 'THD : non mesuré')
        lines.append(f"  cos φ ONEE {quality['energy_weighted']['cos_phi_onee']} · réactif dominant "
                     f"{quality['energy_weighted']['dominant_reactive']} · Qc {bank['qc_kvar']} kvar · {thd_text}")
    if quality:
        # Missing registers must stay explicit: never a synthesized or zero-filled value. THD is announced
        # as measured only with real samples from the poller's harmonics block.
        cap = quality['capabilities']['harmonics_thd']
        check((cap['available'] is False and 'Non mesuré' in cap.get('reason', ''))
              or (cap['available'] is True and cap.get('samples', 0) > 0), 'THD annoncé sans relevé', failures)

    bess_body = {'mode': 'live', 'start_date': str(today - timedelta(days=29)), 'end_date': str(today),
                 'strategy': 'autoconsommation_pv'}
    try:
        bess, cold = post_json('engineering/simulate-bess', bess_body)
        warm = min(post_json('engineering/simulate-bess', {**bess_body, 'strategy': s})[1]
                   for s in ('autoconsommation_pv', 'ecretage_pointe', 'arbitrage_hc_hp'))
        check('available' in bess, 'Simulateur BESS : réponse incomplète', failures)
        if bess.get('available'):
            physics = bess['physics']
            check(abs(physics['conservation_error_kwh']) < 1e-6,
                  f"BESS : bilan énergétique faux ({physics['conservation_error_kwh']} kWh)", failures)
            check(10 - 1e-6 <= physics['soc_min_observed_pct'] and physics['soc_max_observed_pct'] <= 90 + 1e-6,
                  'BESS : SoC hors bornes', failures)
            check(physics['max_battery_power_kw'] <= 3 + 1e-9, 'BESS : puissance hors bornes', failures)
        check(warm < ENGINEERING_BUDGET_S, f'Simulateur BESS 30 j : {warm:.3f} s ≥ {ENGINEERING_BUDGET_S} s', failures)
        lines.append(f"  {'Simulateur BESS 30 j (3 stratégies)':<38} {cold:6.3f} s à froid · {warm:6.3f} s ensuite")
        long_body = {**bess_body, 'start_date': str(start)}
        post_json('engineering/simulate-bess', long_body)
        lines.append(f"  {'Simulateur BESS 60 j (information)':<38} {post_json('engineering/simulate-bess', long_body)[1]:6.3f} s")
    except (HTTPError, OSError, ValueError) as error:
        failures.append(f'Simulateur BESS : {error}')

    try:
        rejected = False
        post_json('engineering/simulate-bess', {**bess_body, 'capacity_kwh': 500})
    except HTTPError as error:
        rejected = error.code == 422
    check(rejected, 'Simulateur BESS : capacité hors bornes acceptée', failures)

    timings = [timed_get(dashboard_path(today))[1] for _ in range(4)]
    check(min(timings[1:]) < DASHBOARD_BUDGET_S,
          f'Tableau de bord 60 jours : {min(timings[1:]):.3f} s ≥ {DASHBOARD_BUDGET_S} s', failures)
    lines.append('  Tableau de bord 60 j : ' + ' / '.join(f'{t:.3f} s' for t in timings) + ' (premier appel à froid)')

    shape = payload_shape(today)
    check(shape == reference['shape'], '/api/live ou /api/dashboard : structure par défaut modifiée', failures)

    pid, rss = service_rss_mb()
    delta = rss - reference['rss_mb']
    check(delta <= RSS_BUDGET_MB, f'Mémoire : +{delta:.1f} Mo > +{RSS_BUDGET_MB:.0f} Mo', failures)
    lines.append(f"  Mémoire du service : {reference['rss_mb']:.1f} → {rss:.1f} Mo ({delta:+.1f} Mo, budget +{RSS_BUDGET_MB:.0f} Mo)")

    print('\n'.join(lines))
    if failures:
        raise SystemExit('Contrôles Wave 1 en échec :\n  - ' + '\n  - '.join(failures))
    print('Contrôles Wave 1 réussis : points d’accès, latences, mémoire et structure des réponses par défaut.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    release = sub.add_parser('check-release')
    release.add_argument('backend', type=Path)
    release.add_argument('payload', type=Path)
    sub.add_parser('baseline').add_argument('output', type=Path)
    sub.add_parser('smoke').add_argument('before', type=Path)
    args = parser.parse_args()
    if args.action == 'check-release':
        check_release(args.backend, args.payload)
    elif args.action == 'baseline':
        baseline(args.output)
    else:
        smoke(args.before)
    sys.exit(0)
