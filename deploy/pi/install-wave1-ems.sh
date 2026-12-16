#!/usr/bin/env bash
# Forge Énergie - Wave 1 : analyses d'ingénierie (cos φ, monotone, BESS, CUSUM) & santé matérielle Pi.
# Incremental: frontend + backend/app/main.py + backend/app/engineering.py (new, read-only analytics).
# Base required: the PV polish release. PM5110 billing, /api/dashboard, /api/live and the default PDF/CSV
# exports are unchanged; closed-period billing and existing mqtt_live rows are fingerprinted before/after.
# Any failed check restores the previous release automatically.
# This script never touches the remote SSH tunnel service, SSH, /etc/dhcpcd.conf, the firewall or networking:
# its only system action is restarting forge-energy.service.
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
root="$HOME/forge-energy"
backend="$root/backend/app"
dist="$root/frontend/dist"
data="$root/data"
python="$root/.venv/bin/python"
helper="$update/deploy/pi/pv_upgrade.py"
wave1="$update/deploy/pi/wave1_upgrade.py"
service=forge-energy.service
replaced=(main.py engineering.py)

if [[ $EUID -eq 0 || ! -x "$python" || "$(cd -- "$root" && pwd -P)" == "$update" ]]; then
    echo "Lancez ce script depuis le dossier d’extraction, avec le compte de la Pi." >&2
    exit 1
fi
payload_dist="$update/frontend/dist"
if [[ ! -f "$dist/index.html" || ! -f "$payload_dist/index.html" || ! -d "$payload_dist/assets" || ! -f "$helper" || ! -f "$wave1" ]]; then
    echo 'Le dossier extrait ou l’installation en place est incomplet.' >&2
    exit 1
fi
for file in "${replaced[@]}"; do
    [[ -f "$update/backend/app/$file" ]] || { printf 'Fichier manquant dans le ZIP : %s\n' "$file" >&2; exit 1; }
done
mapfile -d '' -t assets < <(cd -- "$payload_dist" && find . -type f ! -path './index.html' -print0)
(( ${#assets[@]} > 0 ))

exec 9>"$root/.wave1-upgrade.lock"
flock -n 9 || { echo 'Une mise à jour Wave 1 est déjà en cours.' >&2; exit 1; }
systemctl is-active --quiet "$service" || { echo 'Le service forge-energy doit être actif avant la mise à jour.' >&2; exit 1; }
"$python" "$wave1" check-release "$backend" "$update/backend/app"
# Pure standard library: nothing to install in the venv.
sudo -v

backup=$(mktemp -d "$root/.wave1-backup.XXXXXX")
mkdir -- "$backup/backend" "$backup/dist"
for file in "${replaced[@]}"; do
    if [[ -f "$backend/$file" ]]; then cp -p -- "$backend/$file" "$backup/backend/"; fi
done
cp -a -- "$dist/." "$backup/dist/"
"$python" "$update/deploy/pi/backup_sqlite.py" "$data/energy.sqlite3" "$backup/energy.sqlite3"

echo '1/6 Empreintes avant mise à jour : facturation (périodes closes), relevés PV mqtt_live, mémoire du service…'
(cd "$root/backend" && ENERGY_DATA_DIR="$data" PYTHONPATH="$root/backend" "$python" "$helper" fingerprint "$backup/billing-before.json")
"$python" "$helper" live-rows "$data" "$backup/live-rows-before.json"
"$python" "$wave1" baseline "$backup/service-before.json"

atomic_copy() {
    local source=$1 destination=$2 temporary
    mkdir -p -- "${destination%/*}" || return 1
    temporary=$(mktemp "$destination.wave1.XXXXXX") || return 1
    if cp -p -- "$source" "$temporary" && mv -f -- "$temporary" "$destination"; then return 0; fi
    rm -f -- "$temporary"; return 1
}

temporary_index=$(mktemp "$dist/.wave1-index.XXXXXX")
restore() {
    local status=$? file failed=0
    trap - EXIT
    trap '' HUP INT TERM
    set +e
    if (( status != 0 )); then
        printf 'Échec de la mise à jour. Restauration automatique à partir de %s\n' "$backup" >&2
        for file in "${replaced[@]}"; do
            if [[ -f "$backup/backend/$file" ]]; then atomic_copy "$backup/backend/$file" "$backend/$file" || failed=1
            else rm -f -- "$backend/$file" || failed=1; fi        # engineering.py did not exist before.
        done
        rm -rf -- "$backend/__pycache__"/engineering.*.pyc
        for file in "${assets[@]}"; do
            if [[ -f "$backup/dist/$file" ]]; then atomic_copy "$backup/dist/$file" "$dist/$file" || failed=1
            else rm -f -- "$dist/$file" || failed=1; fi
        done
        atomic_copy "$backup/dist/index.html" "$dist/index.html" || failed=1
        sudo systemctl restart "$service" || failed=1
        if (( ! failed )); then
            PYTHONPATH="$root/backend" "$python" -c 'import sys; sys.path.insert(0, sys.argv[1]); import pv_upgrade; pv_upgrade.wait_health()' \
                "$update/deploy/pi" && "$python" "$wave1" check-release "$backend" "$update/backend/app" > /dev/null 2>&1 \
                && echo 'Version précédente (Finitions PV) restaurée et en service.' >&2 || failed=1
        fi
        (( failed )) && printf 'Restauration incomplète. Sauvegarde : %s\n' "$backup" >&2
    fi
    rm -f -- "$temporary_index"
    exit "$status"
}
trap restore EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

echo '2/6 Installation de l’interface, de backend/app/main.py et backend/app/engineering.py…'
install -m 644 -- "$payload_dist/index.html" "$temporary_index"
for file in "${assets[@]}"; do atomic_copy "$payload_dist/$file" "$dist/$file"; done
for file in "${replaced[@]}"; do atomic_copy "$update/backend/app/$file" "$backend/$file"; done
sudo systemctl restart "$service"

echo '3/6 Santé du service…'
"$python" -c 'import sys; sys.path.insert(0, sys.argv[1]); import pv_upgrade; pv_upgrade.wait_health()' "$update/deploy/pi"
systemctl is-active --quiet "$service"
echo 'Service forge-energy actif et /api/health = ok.'

echo '4/6 Non-régression : facturation PM5110 (périodes closes) et relevés mqtt_live…'
(cd "$root/backend" && ENERGY_DATA_DIR="$data" PYTHONPATH="$root/backend" "$python" "$helper" fingerprint "$backup/billing-after.json" > /dev/null)
"$python" "$helper" compare "$backup/billing-before.json" "$backup/billing-after.json"
"$python" "$helper" compare-live "$data" "$backup/live-rows-before.json"

echo '5/6 Points d’accès Wave 1 sur http://127.0.0.1:8088, latences (< 0,5 s ; tableau de bord 60 j < 0,7 s) et mémoire (≤ +60 Mo)…'
"$python" "$wave1" smoke "$backup/service-before.json"

echo '6/6 Activation de la nouvelle interface…'
mv -f -- "$temporary_index" "$dist/index.html"
printf 'Wave 1 installée. Sauvegarde disponible dans %s\n' "$backup"
