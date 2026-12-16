"""Wave 3 (water leak watchdog, alert center, optional push notifications) update helper.

Release check against the deployed Wave 2.1 release (git 3181500), a baseline of the running service, then —
after the restart — a wait for a NEW AI computation (so latencies are measured with an idle worker), the full
Wave 2 smoke suite (AI < 0.25 s, Wave 1 < 0.5 s, 60-day dashboard < 0.7 s, payload shapes, admin guards, RSS),
then the Wave 3 checks on http://127.0.0.1:8088: live reception of the campus water topic (Forge flowmeter),
at least one persisted water minute, /api/water/* and /api/alerts/* warm reads < 0.20 s, push notifications
still disabled by default with no secret in any response, admin guards on every write route, the alert
dispatcher alive, and the memory budget (RSS ≤ +60 MB) measured once the collector has run.
Any failure exits non-zero: install-wave3-water-alerts.sh then restores Wave 2.1.
Reads only: no request here writes to the database (admin routes are probed WITHOUT a key), and nothing is
ever published on the campus broker (the collector is subscribe-only).
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wave2_upgrade                                                         # noqa: E402
import wave2_1_upgrade                                                       # noqa: E402
from pv_upgrade import digest, wait_health                                   # noqa: E402
from wave1_upgrade import baseline as service_baseline, check, service_rss_mb, timed_get  # noqa: E402
from wave2_upgrade import unauthorized                                       # noqa: E402
from wave2_1_upgrade import EXPECTED_WAVE2                                   # noqa: E402

# Wave 2.1 release (Forge_Energie_Wave2_1_Calibration_Update.zip, git 3181500): base of Wave 3.
EXPECTED_WAVE21 = {**EXPECTED_WAVE2, 'ml_engine.py': '8e51ff7fce44'}
NEW_FILES = ('water_mqtt.py', 'alerts.py')
WATER_BUDGET_S = 0.20
# One minute flush on the Pi microSD: the first WAL page allocation for water_readings, in the same second as the
# PV collector's flush, measured 57 ms on the Pi microSD (laptop SSD: ~6 ms). 250 ms still flags a real stall while
# staying far below the 10 s SQLite busy timeout.
WATER_WRITE_BUDGET_MS = 250.0
RSS_BUDGET_MB = 60.0
RECEPTION_TIMEOUT_S = 150
FIRST_ROW_TIMEOUT_S = 150
SECRET_KEYS = ('telegram_bot_token', 'webhook_url', 'webhook_secret')


def same(a: Path, b: Path):
    return a.is_file() and b.is_file() and a.read_bytes().replace(b'\r\n', b'\n') == b.read_bytes().replace(b'\r\n', b'\n')


def check_release(backend: Path, payload: Path):
    wrong = [name for name, short in EXPECTED_WAVE21.items()
             if not (backend / name).is_file() or not digest((backend / name).read_bytes()).startswith(short)]
    if wrong:
        if all(same(backend / name, payload / name) for name in ('main.py', *NEW_FILES)):
            raise SystemExit('Wave 3 semble déjà installée (main.py, water_mqtt.py et alerts.py identiques au ZIP). '
                             'Aucune modification.')
        raise SystemExit('Version installée différente de la version Wave 2.1 attendue (' + ', '.join(wrong)
                         + '). Aucune modification effectuée.')
    existing = [name for name in NEW_FILES if (backend / name).exists()]
    if existing:
        raise SystemExit(', '.join(existing) + ' existe déjà sans correspondre au ZIP. Aucune modification effectuée.')
    print('Version Wave 2.1 (3181500) reconnue.')


def baseline(output: Path):
    service_baseline(output)                       # RSS after a warm 60-day dashboard + default payload shapes.
    reference = json.loads(output.read_text())
    try:
        reference['last_run_utc'] = timed_get('ai/status', 30)[0].get('last_run_utc')
        reference['anomalies'] = wave2_1_upgrade.anomaly_census()
    except (HTTPError, OSError, ValueError) as error:
        reference['anomalies'] = None
        print(f'État IA non lu avant mise à jour : {error}')
    output.write_text(json.dumps(reference), encoding='utf-8')


def wait_water(failures, lines):
    """Live reception of the water topic (Forge flowmeter) and the first persisted minute."""
    began = time.monotonic()
    state = {}
    while time.monotonic() - began < RECEPTION_TIMEOUT_S:
        try:
            state = timed_get('water/live', 10)[0]
        except (HTTPError, OSError, ValueError):
            state = {}
        if state.get('status') == 'live' and state.get('messages', 0) >= 2:
            break
        time.sleep(3)
    reception = time.monotonic() - began
    source = (state.get('source') or {}).get('label')
    if state.get('status') != 'live':
        detail = (f"statut {state.get('status_label')}, {state.get('messages')} message(s), "
                  f"{state.get('parse_errors')} erreur(s) de lecture, dernière erreur : {state.get('last_error')}")
        if os.environ.get('FORGE_WATER_OFFLINE_OK') == '1':
            lines.append(f'  ATTENTION : flux eau non reçu en {RECEPTION_TIMEOUT_S} s ({detail}) — accepté '
                         '(FORGE_WATER_OFFLINE_OK=1). Le collecteur réessaiera seul avec reconnexion progressive.')
            return state
        failures.append(f'Flux eau non reçu en {RECEPTION_TIMEOUT_S} s sur {source} ({detail}). '
                        'Broker du campus injoignable ? Relancez plus tard, ou FORGE_WATER_OFFLINE_OK=1 pour accepter.')
        return state
    lines.append(f"  Flux eau reçu en {reception:.0f} s : Forge {state.get('flow_l_min')} L/min · campus "
                 f"{state.get('campus_total_l_min')} L/min · part Forge {state.get('forge_share_pct')} % · "
                 f"{state.get('messages')} message(s), {state.get('parse_errors')} erreur(s) de lecture · {source}")
    check(state.get('parse_errors', 0) == 0 or state['parse_errors'] < state['messages'],
          f"Messages eau illisibles : {state.get('parse_errors')} sur {state.get('messages')}", failures)
    while time.monotonic() - began < RECEPTION_TIMEOUT_S + FIRST_ROW_TIMEOUT_S and not state.get('rows_written'):
        time.sleep(5)
        try:
            state = timed_get('water/live', 10)[0]
        except (HTTPError, OSError, ValueError):
            pass
    check(state.get('rows_written', 0) >= 1, 'Aucune minute eau enregistrée dans water_readings', failures)
    write_ms = state.get('last_write_ms')
    check(write_ms is None or write_ms < WATER_WRITE_BUDGET_MS,
          f'Écriture d’une minute eau : {write_ms} ms ≥ {WATER_WRITE_BUDGET_MS:.0f} ms', failures)
    guard = state.get('leak_watchdog') or {}
    lines.append(f"  Minutes eau écrites : {state.get('rows_written')} (dernière transaction {write_ms} ms, budget {WATER_WRITE_BUDGET_MS:.0f} ms) · "
                 f"volume du jour {state.get('today_volume_l')} L ≈ {state.get('today_cost_mad')} MAD (tarif indicatif) · "
                 f"sentinelle : {guard.get('label')}")
    return state


def no_secret(payload):
    """True when no raw secret key is present anywhere in a JSON payload."""
    if isinstance(payload, dict):
        return all(key not in SECRET_KEYS and no_secret(value) for key, value in payload.items())
    if isinstance(payload, list):
        return all(no_secret(value) for value in payload)
    return True


def smoke(before: Path):
    reference = json.loads(before.read_text())
    wait_health()
    # Latencies are measured once the post-restart AI run is over (idle worker), exactly as for Wave 2.1.
    wave2_upgrade.wait_first_run = lambda: wave2_1_upgrade.wait_new_run(reference.get('last_run_utc'))
    wave2_upgrade.smoke(before)                     # Raises SystemExit on any Wave 1 / Wave 2 check failure.

    failures, lines = [], []
    wait_water(failures, lines)

    timings = {}
    for path in ('water/live', 'water/history?days=1', 'water/history?days=7', 'water/history?days=30',
                 'water/settings', 'alerts', 'alerts/settings', 'alerts/dispatches'):
        try:
            first, cold = timed_get(path, 30)
            warm = min(timed_get(path, 30)[1] for _ in range(3))
        except (HTTPError, OSError, ValueError) as error:
            failures.append(f'/api/{path} : {error}')
            continue
        timings[path] = first
        check(warm < WATER_BUDGET_S, f'/api/{path} : {warm:.3f} s ≥ {WATER_BUDGET_S} s', failures)
        lines.append(f'  /api/{path:<22} {cold:6.3f} s à froid · {warm:6.3f} s ensuite')

    feed = timings.get('alerts') or {}
    settings = (timings.get('alerts/settings') or {}).get('alerts') or {}
    check(settings.get('enabled') is False, 'Notifications push activées par défaut (attendu : désactivées)', failures)
    check(all(no_secret(timings.get(p)) for p in ('alerts', 'alerts/settings', 'alerts/dispatches')),
          'Un secret de notification apparaît dans une réponse GET', failures)
    status = feed.get('dispatcher_status') or {}
    check(status.get('running') is True, 'Répartiteur d’alertes arrêté (ENERGY_ALERT_DISPATCHER=0 ?)', failures)
    check(not status.get('last_error'), f"Répartiteur d’alertes en erreur : {status.get('last_error')}", failures)
    check(not feed.get('errors'), f"Domaine(s) d’alertes indisponible(s) : {feed.get('errors')}", failures)
    if feed:
        lines.append(f"  Centre d’alertes : {feed.get('active_count')} active(s) · {feed.get('critical_count')} critique(s) · "
                     f"{feed.get('warning_count')} avertissement(s) · par domaine {json.dumps(feed.get('by_domain'))} · "
                     f"push {'actif' if status.get('enabled') else 'désactivé (aucun trafic sortant)'} · "
                     f"dernière passe {json.dumps(status.get('last_pass'), ensure_ascii=False)}")
        for item in (feed.get('alerts') or [])[:5]:
            lines.append(f"    [{item['severity']}] {item['domain']} · {item['title']} — {item['detail'][:110]}")
    history = timings.get('water/history?days=7') or {}
    lines.append(f"  Historique eau 7 j : {history.get('volume_l')} L · {history.get('measured_minutes')} min mesurées · "
                 f"MNF {history.get('mnf_l_min')} L/min · collecte démarrée le {history.get('collection_started_utc')}")

    for method, path, body in (('PUT', 'water/settings', {'water': {'burst_threshold_l_min': 99}}),
                               ('PUT', 'alerts/settings', {'alerts': {'enabled': True}}),
                               ('POST', 'alerts/test', {}),
                               ('POST', 'alerts/water%3Aprobe%3Ax/ack', {})):
        check(unauthorized(method, path, body), f'{method} /api/{path} accepté sans clé administrateur', failures)

    pid, rss = service_rss_mb()
    delta = rss - reference['rss_mb']
    check(delta <= RSS_BUDGET_MB, f'Mémoire avec collecteur eau et répartiteur : +{delta:.1f} Mo > +{RSS_BUDGET_MB:.0f} Mo',
          failures)
    lines.append(f"  Mémoire du service (collecteur eau + répartiteur actifs) : {reference['rss_mb']:.1f} → {rss:.1f} Mo "
                 f"({delta:+.1f} Mo, budget +{RSS_BUDGET_MB:.0f} Mo)")

    print('\n'.join(lines))
    if failures:
        raise SystemExit('Contrôles Wave 3 en échec :\n  - ' + '\n  - '.join(failures))
    print('Contrôles Wave 3 réussis : flux eau reçu et enregistré, eau et alertes rapides, push désactivé par défaut '
          'sans secret exposé, droits administrateur, mémoire.')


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
