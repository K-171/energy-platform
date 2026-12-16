"""Wave 2.1 (AI calibration patch) update helper.

Release check against the deployed Wave 2 release (git 73ba201), a baseline of the running service that also
records the current anomaly list, then — after the restart — a wait for a NEW AI computation and the full Wave 2
smoke suite (/api/ai/* < 0.25 s, honesty invariants, admin guards, Wave 1 < 0.5 s, dashboard 60 d < 0.7 s,
payload shapes, RSS ≤ +60 MB), plus the calibration checks: no anomaly measured against a zero-inflated
"0,00 kW / 0,00 kvar" baseline, stale rows pruned, load forecast holdout metrics printed.
Any failure exits non-zero: install-wave2-1-calibration.sh then restores Wave 2.
Reads only: no request here writes to the database.
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wave2_upgrade                                                         # noqa: E402
from pv_upgrade import digest, wait_health                                   # noqa: E402
from wave1_upgrade import baseline as service_baseline, timed_get            # noqa: E402
from wave2_upgrade import EXPECTED_WAVE1, FIRST_RUN_TIMEOUT_S                # noqa: E402

# Wave 2 release (Forge_Energie_Wave2_AI_Update.zip, git 73ba201): base of Wave 2.1.
EXPECTED_WAVE2 = {**EXPECTED_WAVE1, 'main.py': '9cf032b5961d', 'ml_engine.py': '181d371b5eda'}
ZERO_BASELINES = ('contre 0,00 kW', 'contre 0,00 kvar')


def check_release(backend: Path, payload: Path):
    wrong = [name for name, short in EXPECTED_WAVE2.items()
             if not (backend / name).is_file() or not digest((backend / name).read_bytes()).startswith(short)]
    if wrong:
        target = backend / 'ml_engine.py'
        if (target.is_file() and target.read_bytes().replace(b'\r\n', b'\n')
                == (payload / 'ml_engine.py').read_bytes().replace(b'\r\n', b'\n')):
            raise SystemExit('Wave 2.1 semble déjà installée (ml_engine.py identique au ZIP). Aucune modification.')
        raise SystemExit('Version installée différente de la version Wave 2 attendue (' + ', '.join(wrong)
                         + '). Aucune modification effectuée.')
    print('Version Wave 2 (73ba201) reconnue.')


def anomaly_census():
    payload = timed_get('ai/anomalies', 30)[0]
    events = payload.get('events') or []
    count = {}
    for event in events:
        count[event['category']] = count.get(event['category'], 0) + 1
    return {'events': len(events), 'active': sum(not e['acknowledged'] for e in events), 'by_category': count,
            # Acknowledged rows are audit history and are kept as they were written; only open alerts count.
            'zero_baseline': sum(not e['acknowledged'] and any(text in e['detail'] for text in ZERO_BASELINES)
                                 for e in events),
            'acknowledged_legacy': sum(e['acknowledged'] and any(text in e['detail'] for text in ZERO_BASELINES)
                                       for e in events)}


def baseline(output: Path):
    service_baseline(output)
    reference = json.loads(output.read_text())
    try:
        reference['anomalies'] = anomaly_census()
        status = timed_get('ai/status', 30)[0]
        reference['last_run_utc'] = status.get('last_run_utc')
        load = (timed_get('ai/forecast', 30)[0] or {}).get('load_model') or {}
        reference['load_metrics'] = load.get('metrics')
    except (HTTPError, OSError, ValueError) as error:
        reference['anomalies'] = None
        print(f'Anomalies Wave 2 non lues avant mise à jour : {error}')
    output.write_text(json.dumps(reference), encoding='utf-8')
    census = reference.get('anomalies')
    if census:
        print(f"Anomalies avant calibration : {census['events']} ({census['active']} active(s)) · "
              f"{json.dumps(census['by_category'], ensure_ascii=False)} · {census['zero_baseline']} active(s) mesurée(s) contre "
              f"une référence nulle.")


def wait_new_run(after, timeout=FIRST_RUN_TIMEOUT_S):
    """Wait for an AI run newer than the pre-update one (the cached status survives the restart)."""
    wait_health()
    began = time.monotonic()
    floor = datetime.fromisoformat(after) if after else None
    status = {}
    while time.monotonic() - began < timeout:
        try:
            status = timed_get('ai/status', 10)[0]
        except (HTTPError, OSError, ValueError):
            status = {}
        run = status.get('last_run_utc')
        if run and (floor is None or datetime.fromisoformat(run) > floor) and not status.get('worker', {}).get('busy'):
            print(f"Nouveau calcul IA terminé après {time.monotonic() - began:.0f} s d’attente "
                  f"(calcul {status.get('duration_ms', 0) / 1000:.1f} s, écriture {status.get('write_ms')} ms, "
                  f"{status.get('anomalies_pruned', 0)} anomalie(s) obsolète(s) non acquittée(s) supprimée(s)).")
            return status
        if status and not status.get('worker', {}).get('enabled', True):
            raise SystemExit('Moteur IA désactivé (ENERGY_AI_WORKER=0) : impossible de valider la mise à jour.')
        time.sleep(5)
    raise SystemExit(f'Aucun nouveau calcul IA terminé en {timeout} s (état : {json.dumps(status)[:300]}).')


def smoke(before: Path):
    reference = json.loads(before.read_text())
    wave2_upgrade.wait_first_run = lambda: wait_new_run(reference.get('last_run_utc'))
    wave2_upgrade.smoke(before)                     # Raises SystemExit on any Wave 2 check failure.

    failures, lines = [], []
    census = anomaly_census()
    old = reference.get('anomalies')
    if old:
        lines.append(f"  Anomalies : {old['events']} → {census['events']} ({census['active']} active(s)) · "
                     f"{json.dumps(census['by_category'], ensure_ascii=False)}")
    else:
        lines.append(f"  Anomalies : {census['events']} ({census['active']} active(s)) · "
                     f"{json.dumps(census['by_category'], ensure_ascii=False)}")
    if census['zero_baseline']:
        failures.append(f"{census['zero_baseline']} anomalie(s) active(s) encore mesurée(s) contre une référence nulle "
                        '(« contre 0,00 kW / kvar »)')
    if census['acknowledged_legacy']:
        lines.append(f"  {census['acknowledged_legacy']} ancienne(s) alerte(s) Wave 2 déjà acquittée(s) conservée(s) "
                     'comme historique (texte d’origine).')
    summary = timed_get('ai/anomalies', 30)[0].get('summary') or {}
    lines.append(f"  Heures actives (P > 0,3 kW) : {summary.get('active_hours')} sur {summary.get('covered_hours')} "
                 f"({summary.get('active_share_pct')} %) · norme cos φ inductif actif : {summary.get('inductive_pf_norm')}")

    forecast = timed_get('ai/forecast', 30)[0]
    load = forecast.get('load_model') or {}
    metrics, zero = load.get('metrics') or {}, load.get('reference_zero') or {}
    if not load.get('method', '').startswith('Moyenne pondérée'):
        failures.append(f"Prévision de charge : méthode inattendue « {load.get('method')} »")
    peak = max((p['load_kw'] or 0) for p in forecast.get('points', [])) if forecast.get('points') else 0
    before_metrics = reference.get('load_metrics') or {}
    lines.append(f"  Charge atelier ({load.get('status')}) : MAE {metrics.get('mae_kw')} kW · RMSE {metrics.get('rmse_kw')} kW · "
                 f"R² {metrics.get('r2')} sur {metrics.get('n_hours')} h (avant : RMSE {before_metrics.get('rmse_kw')} kW, "
                 f"R² {before_metrics.get('r2')}) · référence « 0 kW » RMSE {zero.get('rmse_kw')} kW · pic prévu 48 h "
                 f"{peak:.2f} kW")
    if metrics.get('rmse_kw') is not None and zero.get('rmse_kw') is not None and metrics['rmse_kw'] > zero['rmse_kw']:
        lines.append('  Attention : sur les 7 derniers jours, la prévision de charge fait moins bien qu’un « 0 kW » '
                     'constant (semaine atypique ?) : la page l’affiche tel quel.')

    print('\n'.join(lines))
    if failures:
        raise SystemExit('Contrôles Wave 2.1 en échec :\n  - ' + '\n  - '.join(failures))
    print('Contrôles Wave 2.1 réussis : références d’anomalies sur heures actives, prévision de charge par moyenne pondérée.')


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
