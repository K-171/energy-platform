#!/usr/bin/env bash
# Forge Énergie - Wave 3.1 : simplification de l'interface (menu groupé, onglets, notes de méthode repliables).
# Frontend ONLY: replaces ~/forge-energy/frontend/dist. backend/, the SQLite database and forge-energy.service are
# never touched: FastAPI serves frontend/dist from disk on every request, so no restart and no sudo are needed and
# the PM5110, PV and water collectors keep running without interruption.
# Order: back up dist, copy the new hashed assets, swap index.html atomically (rename), verify on
# http://127.0.0.1:8088 that / serves the new index.html, that every referenced JS/CSS asset answers 200 with the
# expected bytes and that /api/health, /api/water/live, /api/alerts and /api/ai/status still answer 200; only then
# remove the obsolete hashed assets. Any failed check restores the previous frontend/dist immediately.
# This script never touches the remote SSH tunnel service, SSH, /etc/dhcpcd.conf, the firewall or networking.
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
root="$HOME/forge-energy"
dist="$root/frontend/dist"
payload_dist="$update/frontend/dist"
python="$root/.venv/bin/python"
[[ -x "$python" ]] || python=$(command -v python3)

if [[ $EUID -eq 0 || ! -d "$root" || "$(cd -- "$root" && pwd -P)" == "$update" ]]; then
    echo "Lancez ce script depuis le dossier d’extraction, avec le compte de la Pi (sans sudo)." >&2
    exit 1
fi
if [[ ! -f "$dist/index.html" || ! -d "$dist/assets" || ! -f "$payload_dist/index.html" || ! -d "$payload_dist/assets" ]]; then
    echo 'Le dossier extrait ou l’interface en place (~/forge-energy/frontend/dist) est incomplet.' >&2
    exit 1
fi
mapfile -d '' -t assets < <(cd -- "$payload_dist" && find . -type f ! -path './index.html' -print0)
(( ${#assets[@]} > 0 ))

# HTTP checks against the running service (standard library only, no proxy).
http_check() {
    "$python" - "$@" <<'PY'
import os, re, sys, time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

BASE = os.environ.get('FORGE_UPDATE_URL', 'http://127.0.0.1:8088').rstrip('/')  # override only for rehearsals
client = build_opener(ProxyHandler({}))

def get(path, timeout=20):
    with client.open(BASE + path, timeout=timeout) as response:
        return response.status, response.read()

def apis(paths):
    failures = []
    for path in paths:
        try:
            status, body = get(path)
            if status != 200:
                failures.append(f'{path} : HTTP {status}')
        except (HTTPError, URLError, OSError) as error:
            failures.append(f'{path} : {error}')
    return failures

mode = sys.argv[1]
if mode == 'precheck':
    failures = apis(['/api/health', '/api/water/live', '/api/alerts', '/api/ai/status'])
    if failures:
        sys.exit('Forge Énergie (Wave 3) ne répond pas correctement sur 127.0.0.1:8088 :\n  - ' + '\n  - '.join(failures)
                 + '\nLa Wave 3 doit être installée et en service. Aucune modification.')
    print('Service Wave 3 en ligne : /api/health, /api/water/live, /api/alerts et /api/ai/status répondent 200.')
    sys.exit(0)

expected_index, dist = Path(sys.argv[2]).read_bytes(), Path(sys.argv[3])
failures = []
for attempt in range(5):
    failures = []
    try:
        status, served = get('/')
        if status != 200 or served != expected_index:
            failures.append('/ ne sert pas le nouvel index.html')
    except (HTTPError, URLError, OSError) as error:
        failures.append(f'/ : {error}')
        served = b''
    refs = sorted(set(re.findall(rb'(?:src|href)="(/[^"?#]+)"', expected_index)))
    if not refs:
        failures.append('index.html ne référence aucun fichier')
    for ref in refs:
        path = ref.decode()
        try:
            status, body = get(path)
            local = dist / path.lstrip('/')
            if status != 200:
                failures.append(f'{path} : HTTP {status}')
            elif local.is_file() and body != local.read_bytes():
                failures.append(f'{path} : contenu servi différent du fichier installé')
        except (HTTPError, URLError, OSError) as error:
            failures.append(f'{path} : {error}')
    failures += apis(['/api/health', '/api/water/live', '/api/alerts', '/api/ai/status'])
    if not failures:
        print(f'Nouvelle interface servie sur http://127.0.0.1:8088/ : index.html et {len(refs)} fichier(s) référencé(s) en 200 ; '
              'API santé, eau, alertes et IA en 200.')
        sys.exit(0)
    time.sleep(1)
sys.exit('Contrôle de la nouvelle interface en échec :\n  - ' + '\n  - '.join(failures))
PY
}

exec 9>"$root/.wave3-1-ux-upgrade.lock"
flock -n 9 || { echo 'Une mise à jour Wave 3.1 est déjà en cours.' >&2; exit 1; }
if cmp -s "$dist/index.html" "$payload_dist/index.html"; then
    echo 'Wave 3.1 semble déjà installée (index.html identique au ZIP). Aucune modification.'
    exit 0
fi

echo '1/5 Vérification du service en place (Wave 3) sur http://127.0.0.1:8088…'
[[ -f "$root/backend/app/water_mqtt.py" && -f "$root/backend/app/alerts.py" ]] \
    || { echo 'La Wave 3 (water_mqtt.py, alerts.py) n’est pas installée. Aucune modification.' >&2; exit 1; }
http_check precheck

echo '2/5 Sauvegarde de l’interface actuelle…'
backup=$(mktemp -d "$root/.wave3-1-ux-backup.XXXXXX")
mkdir -p -- "$backup/dist"
cp -a -- "$dist/." "$backup/dist/"
mapfile -d '' -t previous < <(cd -- "$dist" && find . -type f -print0)
echo "Sauvegarde : $backup/dist (${#previous[@]} fichier(s))."

atomic_copy() {
    local source=$1 destination=$2 temporary
    mkdir -p -- "${destination%/*}" || return 1
    temporary=$(mktemp "$destination.wave31.XXXXXX") || return 1
    if install -m 644 -- "$source" "$temporary" && mv -f -- "$temporary" "$destination"; then return 0; fi
    rm -f -- "$temporary"; return 1
}

restore() {
    local status=$? file failed=0
    trap - EXIT
    trap '' HUP INT TERM
    set +e
    if (( status != 0 )); then
        printf 'Échec de la mise à jour. Restauration immédiate de l’interface depuis %s\n' "$backup/dist" >&2
        for file in "${previous[@]}"; do
            [[ "$file" == ./index.html ]] && continue
            atomic_copy "$backup/dist/$file" "$dist/$file" || failed=1
        done
        atomic_copy "$backup/dist/index.html" "$dist/index.html" || failed=1
        for file in "${assets[@]}"; do
            [[ -f "$backup/dist/$file" ]] || rm -f -- "$dist/$file" || failed=1
        done
        find "$dist" -maxdepth 2 -name '*.wave31.*' -type f -delete 2>/dev/null
        if (( ! failed )) && http_check verify "$backup/dist/index.html" "$dist" > /dev/null; then
            echo 'Interface précédente (Wave 3) restaurée et servie. Le service n’a jamais été redémarré.' >&2
        else
            printf 'Restauration à vérifier. Sauvegarde intacte : %s\n' "$backup/dist" >&2
        fi
    fi
    exit "$status"
}
trap restore EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

echo '3/5 Copie des nouveaux fichiers puis bascule atomique d’index.html (sans redémarrage)…'
for file in "${assets[@]}"; do atomic_copy "$payload_dist/$file" "$dist/$file"; done
atomic_copy "$payload_dist/index.html" "$dist/index.html"

echo '4/5 Contrôle de l’interface et des API sur http://127.0.0.1:8088…'
http_check verify "$payload_dist/index.html" "$dist"

echo '5/5 Nettoyage des anciens fichiers d’interface (versions hachées obsolètes)…'
declare -A keep=()
for file in "${assets[@]}"; do keep["$file"]=1; done
removed=0
for file in "${previous[@]}"; do
    if [[ "$file" == ./assets/* && -z "${keep[$file]:-}" ]]; then rm -f -- "$dist/$file"; removed=$((removed + 1)); fi
done
http_check verify "$payload_dist/index.html" "$dist" > /dev/null
echo "$removed ancien(s) fichier(s) retiré(s) (copie conservée dans la sauvegarde)."
systemctl is-active --quiet forge-energy.service && echo 'forge-energy.service toujours actif, jamais redémarré.'
printf 'Wave 3.1 installée. Rechargez la page dans le navigateur. Sauvegarde : %s\n' "$backup/dist"
