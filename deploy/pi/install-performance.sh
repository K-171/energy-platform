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
backup=$(mktemp -d "$root/.performance-backup.XXXXXX")
for file in "${files[@]}"; do
    cp -p "$backend/$file" "$backup/"
done
cp -p "$dist/index.html" "$backup/"
temporary_index=$(mktemp "$dist/.performance-index.XXXXXX")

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
from time import perf_counter, sleep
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

def dashboard(start, end, options=''):
    url = base + f'dashboard?mode=live&start_date={start}&end_date={end}&summary=false' + options
    began = perf_counter()
    with client.open(url, timeout=120) as response:
        data = json.load(response)
    if data['today'] is not None or data['month'] is not None:
        raise RuntimeError('The dashboard still calculates unused day/month reports.')
    return data, perf_counter() - began

today = datetime.now(CASA).date()
yesterday = today - timedelta(days=1)
_, cold = dashboard(yesterday, yesterday, '&heatmap=true&resolution=minute')
second, warm = dashboard(yesterday, yesterday, '&heatmap=true&resolution=minute')
hours = second['selected']['hourly_heatmap']
minutes = second['minute_series']
if not hours or len(minutes) != len(hours) * 60:
    raise RuntimeError('Hourly and minute series are missing or inconsistent.')
print(f'Historical day verified: {len(hours)} hours, {len(minutes)} minutes.')
print(f'First request: {cold:.3f} s. Cached request: {warm:.3f} s.')
start = today - timedelta(days=6)
for options in ('', '&heatmap=true'):
    _, elapsed = dashboard(start, today, options)
    print(f'7-day view ready in {elapsed:.3f} s.')
PY
)
mv -f -- "$temporary_index" "$dist/index.html"
printf 'Performance update installed. Previous files saved in %s\n' "$backup"
