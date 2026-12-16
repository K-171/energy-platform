"""Wave 2 (physics-backed AI & ML engine) update helper.

Release check against the deployed Wave 1 release (git 1d694d8), a baseline of the running service, a wait
for the first background AI computation, then smoke tests on http://127.0.0.1:8088: every /api/ai/* read
endpoint (warm < 0.25 s, scientific-honesty invariants), admin guards, Wave 1 endpoints (< 0.5 s), the 60-day
dashboard (< 0.7 s), unchanged default payload shapes and the memory budget. Any failure exits non-zero:
install-wave2-ai.sh then restores the previous release.
Reads only: no request here writes to the database (the admin-only routes are probed WITHOUT a key).
"""
import argparse
import json
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pv_upgrade import API, CLIENT, digest, wait_health                   # noqa: E402
from wave1_upgrade import (EXPECTED_POLISH, baseline, casablanca_today, check, dashboard_path,  # noqa: E402
                           payload_shape, service_rss_mb, timed_get)

# Wave 1 release (Forge_Energie_Wave1_EMS_Update.zip, git 1d694d8): base of Wave 2.
EXPECTED_WAVE1 = {**EXPECTED_POLISH, 'main.py': 'af2af0bf797a', 'engineering.py': 'ece6a42aa25a'}
AI_BUDGET_S = 0.25
ENGINEERING_BUDGET_S = 0.5
DASHBOARD_BUDGET_S = 0.7
RSS_BUDGET_MB = 60.0
WRITE_BUDGET_MS = 50.0
FIRST_RUN_TIMEOUT_S = 420


def check_release(backend: Path, payload: Path):
    wrong = [name for name, short in EXPECTED_WAVE1.items()
             if not (backend / name).is_file() or not digest((backend / name).read_bytes()).startswith(short)]
    if wrong:
        installed = all((backend / name).is_file() and (backend / name).read_bytes().replace(b'\r\n', b'\n')
                        == (payload / name).read_bytes().replace(b'\r\n', b'\n') for name in ('main.py', 'ml_engine.py'))
        if installed:
            raise SystemExit('Wave 2 semble déjà installée (main.py et ml_engine.py identiques au ZIP). Aucune modification.')
        raise SystemExit('Version installée différente de la version Wave 1 attendue (' + ', '.join(wrong)
                         + '). Aucune modification effectuée.')
    if (backend / 'ml_engine.py').exists():
        raise SystemExit('ml_engine.py existe déjà sans correspondre au ZIP. Aucune modification effectuée.')
    print('Version Wave 1 (1d694d8) reconnue.')


def wait_first_run(timeout=FIRST_RUN_TIMEOUT_S):
    """The worker starts 20 s after the service, then computes for a few seconds on the Pi."""
    wait_health()
    began = time.monotonic()
    status = {}
    while time.monotonic() - began < timeout:
        try:
            status = timed_get('ai/status', 10)[0]
        except (HTTPError, OSError, ValueError):
            status = {}
        if status.get('last_run_utc') and not status.get('worker', {}).get('busy'):
            print(f"Premier calcul IA terminé après {time.monotonic() - began:.0f} s d’attente "
                  f"(calcul {status.get('duration_ms', 0) / 1000:.1f} s, écriture {status.get('write_ms')} ms).")
            return status
        if status and not status.get('worker', {}).get('enabled', True):
            raise SystemExit('Moteur IA désactivé (ENERGY_AI_WORKER=0) : impossible de valider la mise à jour.')
        time.sleep(5)
    raise SystemExit(f'Aucun calcul IA terminé en {timeout} s (état : {json.dumps(status)[:300]}).')


def unauthorized(method, path, body=None):
    """True when the route refuses an anonymous call with 401/403 (nothing is written)."""
    data = None if body is None else json.dumps(body).encode()
    request = Request(API + path, data=data, method=method, headers={'Content-Type': 'application/json'})
    try:
        with CLIENT.open(request, timeout=30):
            return False
    except HTTPError as error:
        return error.code in (401, 403)


def ai_checks(results, failures, lines):
    forecast = results.get('ai/forecast') or {}
    if check(forecast.get('available') is True, 'Prévision 48 h indisponible', failures):
        pm, lm = forecast['pv_model'], forecast['load_model']
        check(len(forecast['points']) == 48, f"Prévision : {len(forecast['points'])} heures au lieu de 48", failures)
        check(pm['mode'] in ('ridge', 'provisional_physical'), f"Mode PV inattendu {pm['mode']}", failures)
        model, physical = pm['validation']['model'], pm['validation']['physical']
        if pm['mode'] == 'ridge':
            check(pm['n_val'] > 0 and model['n'] == pm['n_val'], 'Ridge sans validation hors échantillon', failures)
            check(model['rmse_kw'] <= physical['rmse_kw'], 'Ridge retenu alors que moins précis que P_phys', failures)
        check(all(p['pv_kw'] is None or 0 <= p['pv_kw'] <= pm['k_eff_kwp'] * 1.35 + 1e-6 for p in forecast['points']),
              'Prévision PV hors de [0, 1,35·k_eff]', failures)
        check(all(not p['hp'] for s in forecast['slots'] for p in forecast['points']
                  if s['start_utc'] <= p['start_utc'] < s['end_utc']), 'Créneau solaire en heures de pointe', failures)
        weather = forecast.get('weather') or {}
        lines.append(f"  PV : {pm['mode']} ({pm['status']}), {pm['n_samples']} h de jour · validation MAE "
                     f"{model.get('mae_kw')} kW, RMSE {model.get('rmse_kw')} kW, R² {model.get('r2')}, n = {model.get('n')}"
                     f" · physique RMSE {physical.get('rmse_kw')} kW")
        metrics = lm.get('metrics') or {}
        lines.append(f"  Atelier : {lm['status']} · MAE {metrics.get('mae_kw')} kW, RMSE {metrics.get('rmse_kw')} kW sur "
                     f"{metrics.get('n_hours')} h · météo {weather.get('source')} · {len(forecast['slots'])} créneau(x) solaire(s)")
    anomalies = results.get('ai/anomalies') or {}
    summary = anomalies.get('summary') or {}
    if check('events' in anomalies and summary.get('last_scan_utc'), 'Balayage d’anomalies absent', failures):
        lines.append(f"  Anomalies : {summary.get('total_active')} active(s) · {summary.get('phantom_events')} charge(s) "
                     f"fantôme(s) · {summary.get('estimated_annual_waste_mad')} MAD/an estimés")
    health = results.get('ai/pv-health') or {}
    check(health.get('status') in ('insufficient_history', 'normal', 'soiling_probable', 'inverter_fault', 'no_data'),
          f"Santé PV : statut inattendu {health.get('status')}", failures)
    if health.get('status') == 'insufficient_history':
        check('jours mesurés' in (health.get('message') or ''), 'Santé PV : message X/14 absent', failures)
    lines.append(f"  Santé PV : {health.get('status')} · {health.get('measured_days')}/{health.get('required_days')} "
                 f"jour(s) mesuré(s)")
    regimes = results.get('ai/regimes') or {}
    if regimes.get('available'):
        conservation = regimes['conservation']
        check(abs(conservation['hours_error']) < 0.01 and abs(conservation['energy_error_kwh']) < 0.01,
              f'NILM : conservation temps/énergie violée {conservation}', failures)
        lines.append(f"  NILM : {regimes['n_clusters']} régime(s), silhouette {regimes['silhouette']}, "
                     f"{regimes['n_blocks']} blocs de 10 min")
    brief = results.get('ai/brief') or {}
    check(bool(brief.get('summary')), 'Synthèse IA vide', failures)


def smoke(before: Path):
    reference = json.loads(before.read_text())
    today = casablanca_today()
    status = wait_first_run()
    failures, lines = [], []
    components = status.get('components') or {}
    broken = [f"{name}: {state.get('error')}" for name, state in components.items() if not state.get('ok')]
    check(not broken and len(components) == 5, 'Composants IA en échec : ' + '; '.join(broken), failures)
    check(status.get('write_ms') is not None and status['write_ms'] < WRITE_BUDGET_MS,
          f"Transaction d’écriture IA : {status.get('write_ms')} ms ≥ {WRITE_BUDGET_MS:.0f} ms", failures)
    lines.append('  Composants : ' + ', '.join(f"{n} {s.get('ms')} ms" for n, s in components.items()))

    results = {}
    for path in ('ai/status', 'ai/forecast', 'ai/anomalies', 'ai/pv-health', 'ai/regimes', 'ai/brief', 'ai/settings'):
        try:
            first, cold = timed_get(path, 30)
            warm = min(timed_get(path, 30)[1] for _ in range(3))
        except (HTTPError, OSError, ValueError) as error:
            failures.append(f'/api/{path} : {error}')
            continue
        results[path] = first
        check(first.get('status') != 'pending', f'/api/{path} : résultat encore en attente', failures)
        check(warm < AI_BUDGET_S, f'/api/{path} : {warm:.3f} s ≥ {AI_BUDGET_S} s', failures)
        lines.append(f'  /api/{path:<16} {cold:6.3f} s à froid · {warm:6.3f} s ensuite')
    ai_checks(results, failures, lines)

    for method, path, body in (('POST', 'ai/recompute', {}), ('POST', 'ai/anomalies/999999999/ack', {}),
                               ('PUT', 'ai/regimes/labels', {'labels': {'1': 'Test'}}),
                               ('PUT', 'ai/settings', {'ai': {'ai_cleaning_cost_mad': 1}})):
        check(unauthorized(method, path, body), f'{method} /api/{path} accepté sans clé administrateur', failures)

    period = f'mode=live&start_date={today - timedelta(days=59)}&end_date={today}'
    for path in (f'engineering/power-quality?{period}', f'engineering/demand-contract?{period}',
                 f'engineering/cusum?{period}', 'system/health'):
        try:
            timed_get(path)
            warm = min(timed_get(path)[1] for _ in range(2))
        except (HTTPError, OSError, ValueError) as error:
            failures.append(f"{path.split('?')[0]} : {error}")
            continue
        check(warm < ENGINEERING_BUDGET_S, f"{path.split('?')[0]} : {warm:.3f} s ≥ {ENGINEERING_BUDGET_S} s", failures)
        lines.append(f"  {path.split('?')[0]:<32} {warm:6.3f} s (Wave 1, à chaud)")

    timings = [timed_get(dashboard_path(today))[1] for _ in range(4)]
    check(min(timings[1:]) < DASHBOARD_BUDGET_S,
          f'Tableau de bord 60 jours : {min(timings[1:]):.3f} s ≥ {DASHBOARD_BUDGET_S} s', failures)
    lines.append('  Tableau de bord 60 j : ' + ' / '.join(f'{t:.3f} s' for t in timings) + ' (premier appel à froid)')
    check(payload_shape(today) == reference['shape'], '/api/live ou /api/dashboard : structure par défaut modifiée', failures)

    pid, rss = service_rss_mb()
    delta = rss - reference['rss_mb']
    check(delta <= RSS_BUDGET_MB, f'Mémoire : +{delta:.1f} Mo > +{RSS_BUDGET_MB:.0f} Mo', failures)
    lines.append(f"  Mémoire du service : {reference['rss_mb']:.1f} → {rss:.1f} Mo ({delta:+.1f} Mo, budget +{RSS_BUDGET_MB:.0f} Mo)")

    print('\n'.join(lines))
    if failures:
        raise SystemExit('Contrôles Wave 2 en échec :\n  - ' + '\n  - '.join(failures))
    print('Contrôles Wave 2 réussis : moteur IA, honnêteté des métriques, latences, droits, mémoire et structure des réponses.')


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
