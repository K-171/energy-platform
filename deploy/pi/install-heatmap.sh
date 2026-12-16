#!/usr/bin/env bash
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
root="$HOME/forge-energy"
backend="$root/backend/app"
dist="$root/frontend/dist"
python="$root/.venv/bin/python"
service=forge-energy.service
if [[ $EUID -eq 0 || ! -x "$python" || "$update" == "$root" ]]; then
    echo 'Run from the extracted update folder as the Pi account.' >&2
    exit 1
fi

systemctl is-active --quiet "$service"
sudo -v
backup=$(mktemp -d "$root/.heatmap-backup.XXXXXX")
cp -p "$backend/main.py" "$backend/analytics.py" "$dist/index.html" "$backup/"
temporary_index=$(mktemp "$dist/.heatmap-index.XXXXXX")

restore() {
    status=$?
    trap - EXIT
    if (( status != 0 )); then
        echo "Update failed. Restoring files from $backup." >&2
        cp -p "$backup/main.py" "$backup/analytics.py" "$backend/"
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
install -m 644 "$update/backend/app/main.py" "$update/backend/app/analytics.py" "$backend/"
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
for attempt in range(12):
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
url = base + f'dashboard?mode=live&start_date={day}&end_date={day}&heatmap=true&resolution=minute'
with client.open(url, timeout=60) as response:
    data = json.load(response)
hours = data['selected']['hourly_heatmap']
minutes = data['minute_series']
if not hours or len(minutes) != len(hours) * 60:
    raise RuntimeError('Hourly and minute series are missing or inconsistent.')
print(f'Heatmap verified for {day}: {len(hours)} hours, {len(minutes)} minutes.')
PY
)
mv -f -- "$temporary_index" "$dist/index.html"
printf 'Heatmap installed. Previous files saved in %s\n' "$backup"
