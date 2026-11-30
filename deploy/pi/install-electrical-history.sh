#!/usr/bin/env bash
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
root="$HOME/forge-energy"
backend="$root/backend/app"
dist="$root/frontend/dist"
python="$root/.venv/bin/python"
service=forge-energy.service
files=(main.py analytics.py engine.py store.py)

if [[ $EUID -eq 0 || ! -x "$python" || "$update" == "$root" ]]; then
    echo 'Run from the extracted update folder as the Pi account.' >&2
    exit 1
fi
systemctl is-active --quiet "$service"
sudo -v
backup=$(mktemp -d "$root/.electrical-backup.XXXXXX")
for file in "${files[@]}"; do
    cp -p "$backend/$file" "$backup/"
done
cp -p "$dist/index.html" "$backup/"
temporary_index=$(mktemp "$dist/.electrical-index.XXXXXX")

restore() {
    status=$?
    trap - EXIT
    if (( status != 0 )); then
        echo "Update failed. Restoring files from $backup." >&2
        for file in "${files[@]}"; do
            cp -p "$backup/$file" "$backend/"
        done
        cp -p "$backup/index.html" "$temporary_index"
        mv -f -- "$temporary_index" "$dist/index.html"
        sudo systemctl restart "$service"
    fi
    rm -f -- "$temporary_index"
    exit "$status"
}
trap restore EXIT

install -m 644 "$update/frontend/dist"/assets/* "$dist/assets/"
install -m 644 "$update/frontend/dist/index.html" "$temporary_index"
for file in "${files[@]}"; do
    install -m 644 "$update/backend/app/$file" "$backend/"
done
sudo systemctl restart "$service"

(
    cd "$root/backend"
    "$python" - <<'PY'
import json
from datetime import datetime, timedelta
from time import sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from app.engine import CASA

base = 'http://127.0.0.1:8088/api/'
client = build_opener(ProxyHandler({}))
for attempt in range(15):
    try:
        with client.open(base + 'health', timeout=3) as response:
            if json.load(response)['status'] == 'ok':
                break
    except URLError:
        pass
    sleep(1)
else:
    raise RuntimeError('Forge Energie did not become ready after restarting.')

day = (datetime.now(CASA).date() - timedelta(days=1)).isoformat()
url = base + f'dashboard?mode=live&start_date={day}&end_date={day}&resolution=minute&summary=false'
with client.open(url, timeout=120) as response:
    data = json.load(response)
hourly = data['selected']['series']
minutes = data['minute_series']
fields = {'power_kw', 'reactive_power_kvar', 'apparent_power_kva', 'pf'}
if not hourly or not minutes:
    raise RuntimeError('Hourly or minute series is missing.')
if not all(fields <= set(point) for point in hourly + minutes):
    raise RuntimeError('Electrical history fields are missing from the dashboard.')
print(f'Electrical history verified for {day}: {len(hourly)} hours, {len(minutes)} minutes.')
PY
)
mv -f -- "$temporary_index" "$dist/index.html"
printf 'Electrical history installed. Previous files saved in %s\n' "$backup"
