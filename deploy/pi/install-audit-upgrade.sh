#!/usr/bin/env bash
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
root="$HOME/forge-energy"
backend="$root/backend/app"
dist="$root/frontend/dist"
python="$root/.venv/bin/python"
helper="$update/deploy/pi/audit_upgrade.py"
service=forge-energy.service
files=(__init__.py analytics.py engine.py main.py models.py pdf.py store.py)

if [[ $EUID -eq 0 || ! -x "$python" || "$(cd -- "$root" && pwd -P)" == "$update" ]]; then
    echo "Lancez ce script depuis le dossier d’extraction, avec le compte de la Pi." >&2
    exit 1
fi

payload_dist="$update/frontend/dist"
if [[ ! -f "$dist/index.html" || ! -f "$payload_dist/index.html" || ! -d "$payload_dist/assets" || ! -f "$helper" ]]; then
    echo 'Le dossier extrait ou l’installation en place est incomplet.' >&2
    exit 1
fi
if [[ -n $(find "$payload_dist" -type l -print -quit) ]]; then
    echo 'Le dossier frontend du ZIP contient un lien symbolique inattendu.' >&2
    exit 1
fi
for file in "${files[@]}"; do
    if [[ ! -f "$backend/$file" || ! -f "$update/backend/app/$file" ]]; then
        printf 'Fichier backend manquant : %s\n' "$file" >&2
        exit 1
    fi
done
mapfile -d '' -t assets < <(cd -- "$payload_dist" && find . -type f ! -path './index.html' -print0)
(( ${#assets[@]} > 0 ))

exec 9>"$root/.audit-upgrade.lock"
if ! flock -n 9; then
    echo 'Une mise à jour de l’audit est déjà en cours.' >&2
    exit 1
fi
systemctl is-active --quiet "$service"
sudo -v

backup=$(mktemp -d "$root/.audit-backup.XXXXXX")
mkdir -- "$backup/backend" "$backup/dist"
for file in "${files[@]}"; do
    cp -p -- "$backend/$file" "$backup/backend/"
done
cp -a -- "$dist/." "$backup/dist/"
"$python" "$helper" prepare-rollback "$backup/backend/store.py" "$backup/rollback-store.py"
minimum_readings=$("$python" "$helper" backup "$root/data/energy.sqlite3" "$backup/energy.sqlite3")
[[ $minimum_readings =~ ^[0-9]+$ ]]

atomic_copy() {
    local source=$1 destination=$2 temporary
    mkdir -p -- "${destination%/*}" || return 1
    temporary=$(mktemp "$destination.audit.XXXXXX") || return 1
    if cp -p -- "$source" "$temporary" && mv -f -- "$temporary" "$destination"; then
        return 0
    fi
    rm -f -- "$temporary"
    return 1
}

temporary_index=$(mktemp "$dist/.audit-index.XXXXXX")
restore() {
    local status=$? file source failed=0
    trap - EXIT
    trap '' HUP INT TERM
    set +e
    if (( status != 0 )); then
        printf 'Échec de la mise à jour. Restauration à partir de %s\n' "$backup" >&2
        for file in "${files[@]}"; do
            source="$backup/backend/$file"
            if [[ $file == store.py ]]; then
                # The previous backend must be able to insert into the additive schema.
                source="$backup/rollback-store.py"
            fi
            atomic_copy "$source" "$backend/$file" || failed=1
        done
        for file in "${assets[@]}"; do
            if [[ -f "$backup/dist/$file" ]]; then
                atomic_copy "$backup/dist/$file" "$dist/$file" || failed=1
            else
                rm -f -- "$dist/$file" || failed=1
            fi
        done
        atomic_copy "$backup/dist/index.html" "$dist/index.html" || failed=1
        # The live database stays in place, including readings acquired after backup.
        sudo systemctl restart "$service" || failed=1
        if (( failed )); then
            printf 'Restauration incomplète. Sauvegarde disponible dans %s\n' "$backup" >&2
        fi
    fi
    rm -f -- "$temporary_index"
    exit "$status"
}
trap restore EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

install -m 644 -- "$payload_dist/index.html" "$temporary_index"
for file in "${assets[@]}"; do
    atomic_copy "$payload_dist/$file" "$dist/$file"
done
for file in "${files[@]}"; do
    atomic_copy "$update/backend/app/$file" "$backend/$file"
done
sudo systemctl restart "$service"
PYTHONPATH="$root/backend" "$python" "$helper" verify "$minimum_readings"
mv -f -- "$temporary_index" "$dist/index.html"
printf 'Mise à jour de l’audit installée. Sauvegarde disponible dans %s\n' "$backup"
