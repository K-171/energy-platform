#!/usr/bin/env bash
set -euo pipefail
umask 077

update=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
root="$HOME/forge-energy"
python="$root/.venv/bin/python"
dist="$root/frontend/dist"
service=forge-energy.service
if [[ $EUID -eq 0 || ! -x "$python" || "$update" == "$root" ]]; then
    echo 'Run from the extracted update folder as the Pi account.' >&2
    exit 1
fi

systemctl is-active --quiet "$service"
sudo -v
backup=$(mktemp -d "$root/.minute-backup.XXXXXX")
cp -p "$root/backend/app/main.py" "$root/backend/app/analytics.py" "$dist/index.html" "$backup/"
temporary_index=$(mktemp "$dist/.minute-index.XXXXXX")

restore() {
    status=$?
    trap - EXIT
    if (( status != 0 )); then
        echo "Update failed. Restoring files from $backup." >&2
        cp -p "$backup/main.py" "$backup/analytics.py" "$root/backend/app/"
        cp -p "$backup/index.html" "$temporary_index"
        mv -f -- "$temporary_index" "$dist/index.html"
        sudo systemctl restart "$service"
    fi
    rm -f -- "$temporary_index"
    exit "$status"
}
trap restore EXIT

install -m 644 "$update/backend/app/main.py" "$update/backend/app/analytics.py" "$root/backend/app/"
install -m 644 "$update/frontend/dist"/assets/* "$dist/assets/"
install -m 644 "$update/frontend/dist/index.html" "$temporary_index"
sudo systemctl restart "$service"

curl --noproxy '*' -fsS --max-time 4 --retry 10 --retry-connrefused --retry-delay 1 \
    http://127.0.0.1:8088/api/health
(
    cd "$root/backend"
    "$python" - <<'PY'
from datetime import datetime, timedelta
import json
from urllib.request import ProxyHandler, build_opener

from app.engine import CASA

day = (datetime.now(CASA).date() - timedelta(days=1)).isoformat()
url = f'http://127.0.0.1:8088/api/dashboard?mode=live&start_date={day}&end_date={day}&resolution=minute'
client = build_opener(ProxyHandler({}))
with client.open(url, timeout=45) as response:
    dashboard = json.load(response)
points = dashboard.get('minute_series')
if not isinstance(points, list) or not points:
    raise RuntimeError('The dashboard did not return minute data.')
print(f'\nMinute view verified for {day}: {len(points)} points.')
PY
)
mv -f -- "$temporary_index" "$dist/index.html"
printf 'Minute view installed. Previous files saved in %s\n' "$backup"
