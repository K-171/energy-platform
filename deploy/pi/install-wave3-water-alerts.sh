#!/usr/bin/env bash
# Forge Énergie - Wave 3 : sentinelle fuites eau (débitmètre Forge), centre d'alertes unifié et notifications push optionnelles.
# Incremental: frontend + backend/app/main.py (routes /api/water/* and /api/alerts/*) + two NEW modules,
# backend/app/water_mqtt.py and backend/app/alerts.py (pure standard library, nothing to pip install).
# Base required: the Wave 2.1 release (git 3181500). The water collector only SUBSCRIBES to the campus broker
# (campus broker, water topic) and writes its own table water_readings; the alert center reads the other tables
# on read-only connections and writes only alert_acks / alert_dispatches / app_settings. Push notifications stay
# DISABLED until an administrator enables them. PM5110 billing, PV, AI, /api/dashboard, /api/live and the default
# PDF/CSV exports are unchanged: closed-period billing and existing mqtt_live rows are fingerprinted before/after.
# Any failed check restores Wave 2.1 automatically.
# This script never touches the remote SSH tunnel service, SSH, /etc/dhcpcd.conf, the firewall or networking:
# its only system actions are restarting forge-energy.service and reading its journal.
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
root="$HOME/forge-energy"
backend="$root/backend/app"
dist="$root/frontend/dist"
data="$root/data"
python="$root/.venv/bin/python"
helper="$update/deploy/pi/pv_upgrade.py"
wave3="$update/deploy/pi/wave3_upgrade.py"
service=forge-energy.service
replaced=(main.py water_mqtt.py alerts.py)

if [[ $EUID -eq 0 || ! -x "$python" || "$(cd -- "$root" && pwd -P)" == "$update" ]]; then
    echo "Lancez ce script depuis le dossier d’extraction, avec le compte de la Pi." >&2
    exit 1
fi
payload_dist="$update/frontend/dist"
if [[ ! -f "$dist/index.html" || ! -f "$payload_dist/index.html" || ! -d "$payload_dist/assets" || ! -f "$helper" \
      || ! -f "$wave3" || ! -f "$update/deploy/pi/wave2_1_upgrade.py" || ! -f "$update/deploy/pi/wave2_upgrade.py" \
      || ! -f "$update/deploy/pi/wave1_upgrade.py" ]]; then
    echo 'Le dossier extrait ou l’installation en place est incomplet.' >&2
    exit 1
fi
for file in "${replaced[@]}"; do
    [[ -f "$update/backend/app/$file" ]] || { printf 'Fichier manquant dans le ZIP : %s\n' "$file" >&2; exit 1; }
done
mapfile -d '' -t assets < <(cd -- "$payload_dist" && find . -type f ! -path './index.html' -print0)
(( ${#assets[@]} > 0 ))

exec 9>"$root/.wave3-upgrade.lock"
flock -n 9 || { echo 'Une mise à jour Wave 3 est déjà en cours.' >&2; exit 1; }
systemctl is-active --quiet "$service" || { echo 'Le service forge-energy doit être actif avant la mise à jour.' >&2; exit 1; }
"$python" "$wave3" check-release "$backend" "$update/backend/app"
environment=$(systemctl show -p Environment --value "$service")
for flag in ENERGY_AI_WORKER=0 ENERGY_WATER_COLLECTOR=0 ENERGY_ALERT_DISPATCHER=0; do
    if grep -q "$flag" <<<"$environment"; then
        printf '%s est défini dans le service : la mise à jour ne pourrait pas être validée. Aucune modification.\n' "$flag" >&2
        exit 1
    fi
done
# Pure standard library: nothing to install in the venv.
sudo -v

backup=$(mktemp -d "$root/.wave3-backup.XXXXXX")
mkdir -- "$backup/backend" "$backup/dist"
for file in "${replaced[@]}"; do
    if [[ -f "$backend/$file" ]]; then cp -p -- "$backend/$file" "$backup/backend/"; fi
done
cp -a -- "$dist/." "$backup/dist/"
"$python" "$update/deploy/pi/backup_sqlite.py" "$data/energy.sqlite3" "$backup/energy.sqlite3"

echo '1/7 Empreintes avant mise à jour : facturation (périodes closes), relevés PV mqtt_live, mémoire, état IA…'
(cd "$root/backend" && ENERGY_DATA_DIR="$data" PYTHONPATH="$root/backend" "$python" "$helper" fingerprint "$backup/billing-before.json")
"$python" "$helper" live-rows "$data" "$backup/live-rows-before.json"
"$python" "$wave3" baseline "$backup/service-before.json"

atomic_copy() {
    local source=$1 destination=$2 temporary
    mkdir -p -- "${destination%/*}" || return 1
    temporary=$(mktemp "$destination.wave3.XXXXXX") || return 1
    if cp -p -- "$source" "$temporary" && mv -f -- "$temporary" "$destination"; then return 0; fi
    rm -f -- "$temporary"; return 1
}

temporary_index=$(mktemp "$dist/.wave3-index.XXXXXX")
restore() {
    local status=$? file failed=0
    trap - EXIT
    trap '' HUP INT TERM
    set +e
    if (( status != 0 )); then
        printf 'Échec de la mise à jour. Restauration automatique à partir de %s\n' "$backup" >&2
        for file in "${replaced[@]}"; do
            if [[ -f "$backup/backend/$file" ]]; then atomic_copy "$backup/backend/$file" "$backend/$file" || failed=1
            else rm -f -- "$backend/$file" || failed=1; fi
        done
        rm -f -- "$backend/__pycache__"/main.*.pyc "$backend/__pycache__"/water_mqtt.*.pyc "$backend/__pycache__"/alerts.*.pyc
        for file in "${assets[@]}"; do
            if [[ -f "$backup/dist/$file" ]]; then atomic_copy "$backup/dist/$file" "$dist/$file" || failed=1
            else rm -f -- "$dist/$file" || failed=1; fi
        done
        atomic_copy "$backup/dist/index.html" "$dist/index.html" || failed=1
        sudo systemctl restart "$service" || failed=1
        if (( ! failed )); then
            PYTHONPATH="$root/backend" "$python" -c 'import sys; sys.path.insert(0, sys.argv[1]); import pv_upgrade; pv_upgrade.wait_health()' \
                "$update/deploy/pi" && "$python" "$wave3" check-release "$backend" "$update/backend/app" > /dev/null 2>&1 \
                && echo 'Version précédente (Wave 2.1) restaurée et en service. Les tables eau / alertes ajoutées restent en base, inutilisées.' >&2 \
                || failed=1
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

echo '2/7 Installation de l’interface, de backend/app/main.py et des modules water_mqtt.py et alerts.py…'
install -m 644 -- "$payload_dist/index.html" "$temporary_index"
for file in "${assets[@]}"; do atomic_copy "$payload_dist/$file" "$dist/$file"; done
for file in "${replaced[@]}"; do atomic_copy "$update/backend/app/$file" "$backend/$file"; done
restarted_at=$(date '+%Y-%m-%d %H:%M:%S')
sudo systemctl restart "$service"

echo '3/7 Santé du service…'
"$python" -c 'import sys; sys.path.insert(0, sys.argv[1]); import pv_upgrade; pv_upgrade.wait_health()' "$update/deploy/pi"
systemctl is-active --quiet "$service"
echo 'Service forge-energy actif et /api/health = ok.'

echo '4/7 Calcul IA après redémarrage puis contrôles sur http://127.0.0.1:8088 : IA (< 0,25 s), Wave 1 (< 0,5 s),'
echo '    tableau de bord 60 j (< 0,7 s), réception du topic eau et première minute eau enregistrée,'
echo '    /api/water/* et /api/alerts/* (< 0,20 s), push désactivé sans secret exposé, droits, mémoire (≤ +60 Mo)…'
"$python" "$wave3" smoke "$backup/service-before.json"

echo '5/7 Non-régression après les écritures eau / alertes / IA : facturation PM5110 (périodes closes) et relevés mqtt_live…'
(cd "$root/backend" && ENERGY_DATA_DIR="$data" PYTHONPATH="$root/backend" "$python" "$helper" fingerprint "$backup/billing-after.json" > /dev/null)
"$python" "$helper" compare "$backup/billing-before.json" "$backup/billing-after.json"
"$python" "$helper" compare-live "$data" "$backup/live-rows-before.json"

echo '6/7 Journal du service depuis le redémarrage : aucun « database is locked » ni erreur IA / eau / alertes…'
journal=$(sudo journalctl -u "$service" --since "$restarted_at" --no-pager -o cat 2>/dev/null || true)
if grep -qi 'database is locked' <<<"$journal"; then
    echo 'Contention SQLite détectée (« database is locked ») depuis le redémarrage.' >&2
    exit 1
fi
errors='Composant IA .* en échec|Recalcul IA en échec|Moteur IA non démarré|Collecteur eau non démarré|Erreur inattendue du collecteur eau|Écriture eau impossible|Répartiteur d.alertes non démarré|Passe du répartiteur d.alertes en échec|Domaine d.alertes .* indisponible'
if grep -Eq "$errors" <<<"$journal"; then
    grep -E "$errors" <<<"$journal" | tail -n 5 >&2
    echo 'Une erreur IA, eau ou alertes a été journalisée depuis le redémarrage.' >&2
    exit 1
fi
echo 'Aucune contention SQLite ni erreur des modules IA, eau et alertes.'

echo '7/7 Activation de la nouvelle interface…'
mv -f -- "$temporary_index" "$dist/index.html"
printf 'Wave 3 installée. Notifications push désactivées par défaut (Paramètres & tarifs). Sauvegarde : %s\n' "$backup"
