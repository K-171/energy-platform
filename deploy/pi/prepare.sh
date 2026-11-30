#!/usr/bin/env bash
set -euo pipefail
umask 077

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
case "$(dpkg --print-architecture)" in
    armhf) target=armv7-unknown-linux-gnueabihf ;;
    arm64) target=aarch64-unknown-linux-gnu ;;
    *) echo 'Expected a Raspberry Pi OS armhf or arm64 installation.' >&2; exit 1 ;;
esac

mkdir -p "$root/.runtime/uv" "$root/data"
uv="$root/.runtime/uv/uv"
if [[ ! -x "$uv" ]]; then
    archive="uv-$target.tar.gz"
    release=https://releases.astral.sh/github/uv/releases/download/0.13.7
    staging=$(mktemp -d)
    trap 'rm -rf -- "$staging"' EXIT
    curl -fLSs --retry 2 --connect-timeout 10 -o "$staging/$archive" "$release/$archive"
    curl -fLSs --retry 2 --connect-timeout 10 -o "$staging/checksum" "$release/$archive.sha256"
    checksum=$(awk 'NR==1 { print $1 }' "$staging/checksum")
    [[ $checksum =~ ^[[:xdigit:]]{64}$ ]]
    (cd "$staging" && printf '%s  %s\n' "$checksum" "$archive" | sha256sum -c -)
    tar -xzf "$staging/$archive" -C "$staging"
    install -m 755 "$staging/uv-$target/uv" "$uv"
fi

export UV_PYTHON_INSTALL_DIR="$root/.runtime/python"
export UV_CACHE_DIR="$root/.runtime/cache"
python="$root/.venv/bin/python"
if [[ ! -x "$python" ]]; then
    "$uv" venv --python 3.12 --managed-python "$root/.venv"
fi
"$python" -c 'import sys, sqlite3, ssl; assert sys.version_info[:2] == (3, 12), sys.version; print(sys.version)'

if ! "$uv" pip install --python "$python" -r "$root/backend/requirements.txt"; then
    echo 'Dependency installation failed. If the error is a Pillow build missing libjpeg or zlib, run:' >&2
    echo '  sudo apt-get update && sudo apt-get install -y build-essential libjpeg-dev zlib1g-dev' >&2
    echo 'Then run this preparation script again.' >&2
    exit 1
fi
(cd "$root/backend" && "$python" -B -c 'from app.main import health; print(health())')
echo 'Forge Energie runtime ready. Run install-service.sh to start the Pi service.'
