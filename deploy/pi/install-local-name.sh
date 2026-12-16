#!/usr/bin/env bash
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
root="$HOME/forge-energy"
python="$root/.venv/bin/python"
interface=${1:?Usage: install-local-name.sh <PI_LAN_IP>/<prefix> [name.local]}
domain=${2:-forge-energie.local}
unit=forge-energy-web.service
name_unit=forge-energy-name.service
account=$(id -un)

if [[ $EUID -eq 0 || ! -x "$python" || "$update" == "$root" ]]; then
    echo 'Run from the extracted update folder as the Pi account.' >&2
    exit 1
fi
address=$("$python" -c 'from ipaddress import IPv4Interface; import sys; print(IPv4Interface(sys.argv[1]).ip)' "$interface")
network=$("$python" -c 'from ipaddress import IPv4Interface; import sys; print(IPv4Interface(sys.argv[1]).network)' "$interface")
"$python" -c 'import re,sys; assert re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local",sys.argv[1]), "Expected a name such as forge-energie.local"' "$domain"
if ! ip -o -4 addr show | awk '{split($4, address, "/"); print address[1]}' | grep -Fx "$address" >/dev/null; then
    echo "The Pi does not currently have address $address." >&2
    exit 1
fi
systemctl is-active --quiet forge-energy.service
systemctl is-active --quiet avahi-daemon
sudo -v

backup=$(mktemp -d "$root/.local-name-backup.XXXXXX")
paths=(
    "$root/backend/app/main.py"
    "$root/deploy/pi/run-forge.sh"
    /etc/systemd/system/forge-energy.service.d/local-name.conf
    /etc/forge-energy/nginx.conf
    /etc/systemd/system/forge-energy-web.service
    /etc/systemd/system/forge-energy-name.service
    /etc/avahi/hosts
)
for path in "${paths[@]}"; do
    if sudo test -e "$path"; then
        sudo cat "$path" > "$backup/$(basename "$path").old"
    fi
done
web_active=0
web_enabled=0
name_active=0
name_enabled=0
nginx_new=0
changed=0
avahi_stage=
systemctl is-active --quiet "$unit" && web_active=1
systemctl is-enabled --quiet "$unit" 2>/dev/null && web_enabled=1
systemctl is-active --quiet "$name_unit" && name_active=1
systemctl is-enabled --quiet "$name_unit" 2>/dev/null && name_enabled=1
[[ -x /usr/sbin/nginx ]] || nginx_new=1

restore() {
    status=$?
    trap - EXIT
    if (( status != 0 )); then
        set +e
        if (( nginx_new )) && [[ -x /usr/sbin/nginx ]]; then
            sudo systemctl disable --now nginx.service
        fi
        if (( changed )); then
            echo "Setup failed. Restoring files from $backup." >&2
            sudo systemctl disable --now "$unit" 2>/dev/null
            sudo systemctl disable --now "$name_unit" 2>/dev/null
            for path in "${paths[@]}"; do
                old="$backup/$(basename "$path").old"
                if [[ -f $old ]]; then
                    mode=644
                    [[ $path == "$root/deploy/pi/run-forge.sh" ]] && mode=755
                    if [[ $path == "$root/"* ]]; then
                        install -m "$mode" "$old" "$path"
                    else
                        sudo install -m "$mode" "$old" "$path"
                    fi
                else
                    sudo rm -f -- "$path"
                fi
            done
            sudo systemctl daemon-reload
            sudo systemctl restart forge-energy.service
            sudo systemctl reload-or-restart avahi-daemon
            (( web_enabled )) && sudo systemctl enable "$unit"
            (( web_active )) && sudo systemctl start "$unit"
            (( name_enabled )) && sudo systemctl enable "$name_unit"
            (( name_active )) && sudo systemctl start "$name_unit"
        fi
    fi
    if [[ -n $avahi_stage ]]; then
        sudo rm -f -- "$avahi_stage"
    fi
    exit "$status"
}
trap restore EXIT

packages=()
(( nginx_new )) && packages+=(nginx-light)
command -v avahi-resolve-host-name >/dev/null || packages+=(avahi-utils)
if (( ${#packages[@]} )); then
    sudo apt-get update
    sudo apt-get install -y --no-install-recommends "${packages[@]}"
fi
if (( nginx_new )); then
    sudo systemctl disable --now nginx.service
fi

if resolved=$(timeout 4 avahi-resolve-host-name -4 "$domain" 2>/dev/null); then
    if [[ $(awk '{print $2}' <<< "$resolved") != "$address" ]]; then
        echo "The name $domain is already published for another IP address." >&2
        exit 1
    fi
fi

changed=1
if (( web_active )); then
    sudo systemctl stop "$unit"
fi
if (( name_active )); then
    sudo systemctl stop "$name_unit"
fi
if [[ -n $(ss -H -ltn 'sport = :80') ]]; then
    echo 'Port 80 is occupied by another service.' >&2
    exit 1
fi

sudo install -d -m 755 /etc/forge-energy /etc/systemd/system/forge-energy.service.d
sudo install -d -m 755 /run/forge-energy-web
"$python" - "$update" "$backup" "$domain" "$address" "$network" "$interface" <<'PY'
from pathlib import Path
import shlex
import subprocess
import sys

update, backup = map(Path, sys.argv[1:3])
domain, address, network, interface = sys.argv[3:]
template = (update / 'deploy/pi/nginx-forge.conf.template').read_text()
for key, value in {'DOMAIN': domain, 'ADDRESS': address, 'NETWORK': network}.items():
    template = template.replace('@' + key + '@', value)
(backup / 'nginx.conf').write_text(template)

environment = subprocess.check_output(
    ['systemctl', 'show', 'forge-energy.service', '-p', 'Environment', '--value'], text=True)
names = {domain}
for entry in shlex.split(environment):
    if entry.startswith('ENERGY_ALLOWED_HOSTS='):
        names.update(name.strip() for name in entry.split('=', 1)[1].split(',') if name.strip())
(backup / 'local-name.conf').write_text(
    '[Service]\nEnvironment=ENERGY_LAN_INTERFACE=' + interface +
    '\nEnvironment="ENERGY_ALLOWED_HOSTS=' + ','.join(sorted(names)) + '"\n')

previous = backup / 'hosts.old'
lines = previous.read_text().splitlines() if previous.exists() else []
retained = []
for line in lines:
    fields = line.split('#', 1)[0].split()
    if len(fields) < 2 or fields[1].lower() != domain:
        retained.append(line)
(backup / 'hosts').write_text('\n'.join(retained) + '\n')
PY

cat > "$backup/forge-energy-web.service" <<EOF
[Unit]
Description=Forge Energie local HTTP entry
Wants=network-online.target forge-energy.service
After=network-online.target forge-energy.service

[Service]
Type=simple
RuntimeDirectory=forge-energy-web
RuntimeDirectoryMode=0755
ExecStart=/usr/sbin/nginx -c /etc/forge-energy/nginx.conf -g "daemon off;"
KillSignal=SIGQUIT
Restart=on-failure
RestartSec=3
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
cat > "$backup/forge-energy-name.service" <<EOF
[Unit]
Description=Forge Energie local mDNS name
Wants=avahi-daemon.service
After=avahi-daemon.service

[Service]
Type=simple
User=$account
ExecStart=/usr/bin/avahi-publish --address --no-reverse --no-fail $domain $address
Restart=always
RestartSec=3
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
systemd-analyze verify "$backup/forge-energy-web.service"
systemd-analyze verify "$backup/forge-energy-name.service"
sudo install -m 644 "$backup/nginx.conf" /etc/forge-energy/nginx.conf
sudo /usr/sbin/nginx -t -c /etc/forge-energy/nginx.conf
install -m 644 "$update/backend/app/main.py" "$root/backend/app/main.py"
install -m 755 "$update/deploy/pi/run-forge.sh" "$root/deploy/pi/run-forge.sh"
sudo install -m 644 "$backup/local-name.conf" /etc/systemd/system/forge-energy.service.d/local-name.conf
sudo install -m 644 "$backup/forge-energy-web.service" /etc/systemd/system/forge-energy-web.service
sudo install -m 644 "$backup/forge-energy-name.service" /etc/systemd/system/forge-energy-name.service
avahi_stage=$(sudo mktemp /etc/avahi/.forge-hosts.XXXXXX)
sudo install -m 644 "$backup/hosts" "$avahi_stage"
sudo mv -f -- "$avahi_stage" /etc/avahi/hosts
avahi_stage=
sudo systemctl daemon-reload
sudo systemctl restart forge-energy.service
sudo systemctl enable --now "$unit"
sudo systemctl reload-or-restart avahi-daemon
sudo systemctl enable --now "$name_unit"

"$python" - "$address" "$domain" <<'PY'
import json
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
import sys

address, domain = sys.argv[1:]
client = build_opener(ProxyHandler({}))
headers = {'Host': domain, 'Origin': 'http://' + domain}
base = 'http://' + address
for attempt in range(20):
    try:
        with client.open(Request(base + '/api/health', headers=headers), timeout=3) as response:
            if json.load(response)['status'] == 'ok':
                break
    except URLError:
        pass
    sleep(1)
else:
    raise RuntimeError('The local HTTP entry did not become ready.')

with client.open(Request(base + '/', headers=headers), timeout=10) as response:
    if b'id="root"' not in response.read():
        raise RuntimeError('The HTTP entry did not serve the Forge Energie interface.')

checks = [
    (base + '/api/session', dict(headers, **{'X-Forwarded-For': '127.0.0.1',
                                          'X-Local-Client': 'forge-energy'})),
    ('http://' + address + ':8088/api/session', {
        'Host': address + ':8088', 'X-Forwarded-For': '127.0.0.1',
        'X-Local-Client': 'forge-energy'}),
]
for url, request_headers in checks:
    try:
        client.open(Request(url, headers=request_headers, data=b'{}'), timeout=5)
    except HTTPError as error:
        if error.code == 403:
            continue
        raise
    raise RuntimeError('A network request was accepted as a local administrator.')
print('Local HTTP name verified. Network administration remains restricted.')
PY

resolved=
for attempt in {1..10}; do
    resolved=$(timeout 3 avahi-resolve-host-name -4 "$domain" 2>"$backup/name-resolve.log") || true
    [[ $(awk '{print $2}' <<< "$resolved") == "$address" ]] && break
    sleep 1
done
if [[ $(awk '{print $2}' <<< "$resolved") != "$address" ]]; then
    echo 'Avahi did not resolve the configured local name.' >&2
    cat "$backup/name-resolve.log" >&2
    sudo journalctl --no-pager -u "$name_unit" -u avahi-daemon -n 40 >&2 || true
    exit 1
fi
printf 'Local name installed: http://%s/\nPrevious files saved in %s\n' "$domain" "$backup"
