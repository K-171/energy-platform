#!/usr/bin/env bash
set -euo pipefail
umask 077

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
account=$(id -un)
python="$root/.venv/bin/python"
key_file="$HOME/.forge-energy/ingest-key.txt"
if [[ $EUID -eq 0 || ! -x "$python" || ! -s "$key_file" ]]; then
    echo 'Run as the Node-RED account after prepare.sh, with the acquisition key already copied.' >&2
    exit 1
fi
chmod 600 "$key_file"
mkdir -p "$root/data"
if [[ $# -gt 1 ]]; then
    echo 'Usage: install-service.sh [path-to-laptop-sqlite-backup]' >&2
    exit 1
fi
if [[ $# -eq 1 ]]; then
    "$python" "$root/deploy/pi/backup_sqlite.py" "$1" "$root/data/energy.sqlite3"
fi

staging=$(mktemp -d)
trap 'rm -rf -- "$staging"' EXIT
unit="$staging/forge-energy.service"
cat > "$unit" <<EOF
[Unit]
Description=Forge Energie dashboard and PM5110 acquisition API
After=network.target

[Service]
Type=simple
User=$account
WorkingDirectory=$root
ExecStart=/bin/bash "$root/deploy/pi/run-forge.sh"
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
systemd-analyze verify "$unit"
sudo install -m 644 "$unit" /etc/systemd/system/forge-energy.service
sudo systemctl daemon-reload
sudo systemctl enable --now forge-energy.service
curl -fsS --max-time 4 --retry 8 --retry-connrefused --retry-delay 1 \
    http://127.0.0.1:8088/api/health
printf '\nForge Energie Pi service enabled.\n'
