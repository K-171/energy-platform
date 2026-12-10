#!/usr/bin/env bash
# Forge Énergie - production photovoltaïque (Huawei SUN2000 .160 via MQTT PvEnsam[9]).
# Additive update: new PV tables and modules; PM5110 readings and billing untouched.
# Read-only on campus hosts (.240, .160, 51.83.73.70): the collector only subscribes.
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
root="$HOME/forge-energy"
backend="$root/backend/app"
dist="$root/frontend/dist"
python="$root/.venv/bin/python"
helper="$update/deploy/pi/pv_upgrade.py"
service=forge-energy.service
replaced=(main.py pdf.py)
added=(pv.py pv_mqtt.py pv_backfill.py)

if [[ $EUID -eq 0 || ! -x "$python" || "$(cd -- "$root" && pwd -P)" == "$update" ]]; then
    echo "Lancez ce script depuis le dossier d’extraction, avec le compte de la Pi." >&2
    exit 1
fi
payload_dist="$update/frontend/dist"
if [[ ! -f "$dist/index.html" || ! -f "$payload_dist/index.html" || ! -d "$payload_dist/assets" || ! -f "$helper" ]]; then
    echo 'Le dossier extrait ou l’installation en place est incomplet.' >&2
    exit 1
fi
for file in "${replaced[@]}" "${added[@]}"; do
    [[ -f "$update/backend/app/$file" ]] || { printf 'Fichier manquant dans le ZIP : %s\n' "$file" >&2; exit 1; }
done
mapfile -d '' -t assets < <(cd -- "$payload_dist" && find . -type f ! -path './index.html' -print0)
(( ${#assets[@]} > 0 ))

exec 9>"$root/.pv-upgrade.lock"
flock -n 9 || { echo 'Une mise à jour PV est déjà en cours.' >&2; exit 1; }
systemctl is-active --quiet "$service"
"$python" "$helper" check-release "$backend"
sudo -v

backup=$(mktemp -d "$root/.pv-backup.XXXXXX")
mkdir -- "$backup/backend" "$backup/dist"
for file in "${replaced[@]}"; do cp -p -- "$backend/$file" "$backup/backend/"; done
cp -a -- "$dist/." "$backup/dist/"
"$python" "$update/deploy/pi/backup_sqlite.py" "$root/data/energy.sqlite3" "$backup/energy.sqlite3"

echo '1/5 Empreintes de facturation avant mise à jour (périodes closes)…'
(cd "$root/backend" && ENERGY_DATA_DIR="$root/data" PYTHONPATH="$root/backend" "$python" "$helper" fingerprint "$backup/billing-before.json")

atomic_copy() {
    local source=$1 destination=$2 temporary
    mkdir -p -- "${destination%/*}" || return 1
    temporary=$(mktemp "$destination.pv.XXXXXX") || return 1
    if cp -p -- "$source" "$temporary" && mv -f -- "$temporary" "$destination"; then return 0; fi
    rm -f -- "$temporary"; return 1
}

temporary_index=$(mktemp "$dist/.pv-index.XXXXXX")
restore() {
    local status=$? file failed=0
    trap - EXIT
    trap '' HUP INT TERM
    set +e
    if (( status != 0 )); then
        printf 'Échec de la mise à jour PV. Restauration à partir de %s\n' "$backup" >&2
        for file in "${replaced[@]}"; do atomic_copy "$backup/backend/$file" "$backend/$file" || failed=1; done
        for file in "${added[@]}"; do rm -f -- "$backend/$file"; done
        for file in "${assets[@]}"; do
            if [[ -f "$backup/dist/$file" ]]; then atomic_copy "$backup/dist/$file" "$dist/$file" || failed=1
            else rm -f -- "$dist/$file" || failed=1; fi
        done
        atomic_copy "$backup/dist/index.html" "$dist/index.html" || failed=1
        # The PV tables are additive and ignored by the previous version; the database stays live.
        sudo systemctl restart "$service" || failed=1
        (( failed )) && printf 'Restauration incomplète. Sauvegarde : %s\n' "$backup" >&2
    fi
    rm -f -- "$temporary_index"
    exit "$status"
}
trap restore EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

echo '2/5 Installation des modules PV et de l’interface…'
install -m 644 -- "$payload_dist/index.html" "$temporary_index"
for file in "${assets[@]}"; do atomic_copy "$payload_dist/$file" "$dist/$file"; done
for file in "${added[@]}" "${replaced[@]}"; do atomic_copy "$update/backend/app/$file" "$backend/$file"; done
sudo systemctl restart "$service"

echo '3/5 Vérification du flux MQTT PvEnsam[9] (jusqu’à 2 min 30)…'
PYTHONPATH="$root/backend" "$python" "$helper" live-check
mv -f -- "$temporary_index" "$dist/index.html"

echo '4/5 Non-régression de la facturation PM5110…'
(cd "$root/backend" && ENERGY_DATA_DIR="$root/data" PYTHONPATH="$root/backend" "$python" "$helper" fingerprint "$backup/billing-after.json" > /dev/null)
"$python" "$helper" compare "$backup/billing-before.json" "$backup/billing-after.json"

echo '5/5 Calibration, historique depuis le 12/11 et latence…'
PYTHONPATH="$root/backend" "$python" "$helper" backfill "$root/data" || echo 'ATTENTION : reconstitution reportée (Open-Meteo ?). Relancez-la depuis Paramètres.'
PYTHONPATH="$root/backend" "$python" "$helper" benchmark || echo "ATTENTION : mesure de latence impossible."
printf 'Production PV installée. Sauvegarde disponible dans %s\n' "$backup"
