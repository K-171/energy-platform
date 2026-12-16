#!/usr/bin/env bash
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
root="$HOME/forge-energy"
interface=${1:?Usage: install-lan.sh <Pi IPv4 address>/<subnet prefix>}
override=/etc/systemd/system/forge-energy.service.d/lan.conf
if [[ $EUID -eq 0 || ! -x "$root/.venv/bin/python" || "$update" == "$root" ]]; then
    echo 'Run from the extracted update folder as the Pi account.' >&2
    exit 1
fi

address=$("$root/.venv/bin/python" -c 'from ipaddress import IPv4Interface; import sys; print(IPv4Interface(sys.argv[1]).ip)' "$interface")
if ! ip -o -4 addr show | awk '{split($4, address, "/"); print address[1]}' | grep -Fx "$address" >/dev/null; then
    echo "The Pi does not currently have address $address." >&2
    exit 1
fi
systemctl is-active --quiet forge-energy.service
sudo -v

backup=$(mktemp -d "$root/.lan-backup.XXXXXX")
cp -p "$root/backend/app/main.py" "$backup/main.py"
cp -p "$root/deploy/pi/run-forge.sh" "$backup/run-forge.sh"
if [[ -f $override ]]; then
    sudo cat "$override" > "$backup/lan.conf"
fi
printf '[Service]\nEnvironment=ENERGY_LAN_INTERFACE=%s\n' "$interface" > "$backup/new-lan.conf"

restore() {
    echo "Update failed. Restoring the previous service configuration from $backup." >&2
    cp -p "$backup/main.py" "$root/backend/app/main.py"
    cp -p "$backup/run-forge.sh" "$root/deploy/pi/run-forge.sh"
    if [[ -f $backup/lan.conf ]]; then
        sudo install -m 644 "$backup/lan.conf" "$override"
    else
        sudo rm -f -- "$override"
    fi
    sudo systemctl daemon-reload
    sudo systemctl restart forge-energy.service
}
trap restore ERR
cp -- "$update/backend/app/main.py" "$root/backend/app/main.py"
cp -- "$update/deploy/pi/run-forge.sh" "$root/deploy/pi/run-forge.sh"
sudo install -d -m 755 "$(dirname "$override")"
sudo install -m 644 "$backup/new-lan.conf" "$override"
sudo systemctl daemon-reload
sudo systemctl restart forge-energy.service

for host in 127.0.0.1 "$address"; do
    curl --noproxy '*' -fsS --max-time 4 --retry 8 --retry-connrefused --retry-delay 1 \
        "http://$host:8088/api/health"
    printf '\n'
done
trap - ERR
printf 'Forge Energie is available on the workshop network at http://%s:8088/\n' "$address"
