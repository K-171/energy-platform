#!/usr/bin/env bash
set -euo pipefail
umask 077

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
# Optional site configuration (broker, topics…): KEY=VALUE lines, ENERGY_* names only, never sourced
# as shell code. See .env.example. Absent file = neutral defaults (MQTT collectors « Non configuré »).
site_env="$HOME/.forge-energy/forge.env"
if [[ -f "$site_env" ]]; then
    while IFS='=' read -r name value || [[ -n $name ]]; do
        [[ $name =~ ^ENERGY_[A-Z0-9_]+$ && $name != ENERGY_INGEST_KEY && $name != ENERGY_DATA_DIR ]] || continue
        value=${value%$'\r'}
        export "$name=$value"
    done < "$site_env"
fi
key_file="$HOME/.forge-energy/ingest-key.txt"
if [[ ! -s "$key_file" ]]; then
    echo "Missing acquisition key file: $key_file" >&2
    exit 1
fi
ENERGY_INGEST_KEY=$(tr -d '\r\n' < "$key_file")
if [[ ! $ENERGY_INGEST_KEY =~ ^[A-Za-z0-9_-]{30,}$ ]]; then
    echo 'Invalid acquisition key format.' >&2
    exit 1
fi
export ENERGY_INGEST_KEY
export ENERGY_DATA_DIR="$root/data"
bind_host=127.0.0.1
if [[ -n ${ENERGY_LAN_INTERFACE:-} ]]; then
    bind_host=0.0.0.0
fi
cd "$root"
exec "$root/.venv/bin/python" -m uvicorn app.main:app --app-dir backend \
    --host "$bind_host" --port 8088 --loop asyncio --http h11 \
    --proxy-headers --forwarded-allow-ips=127.0.0.1
