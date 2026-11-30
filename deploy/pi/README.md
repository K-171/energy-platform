# Forge Énergie on the Raspberry Pi

The Pi serves the compiled dashboard, runs the ingestion API, and stores readings and invoices in SQLite. Node-RED reads the PM5110 and sends snapshots to the API over Pi loopback. A viewing computer can connect over SSH without participating in collection.

## Prepare the Pi

Copy `Forge_Energie_Pi.zip` to the Pi account home folder with SCP. Run these commands as the `pi` user.

```bash
mkdir -p "$HOME/forge-energy"
python3 -m zipfile -e "$HOME/Forge_Energie_Pi.zip" "$HOME/forge-energy"
cd "$HOME/forge-energy"
bash deploy/pi/prepare.sh
```

The installer selects the executable for the Debian userspace architecture. `armhf` means 32-bit ARM even when `uname -m` prints `aarch64`. The installer adds a Python 3.12 environment within Forge Énergie. If Pillow needs to build from source and reports missing JPEG or zlib headers, install `build-essential libjpeg-dev zlib1g-dev` using `apt-get`, then rerun the preparation script.

## Bring over the laptop database

From PowerShell in the existing laptop `energy-platform` folder, make a consistent copy while the laptop server is collecting readings. Keep it running through the cutover.

```powershell
$forgeBackup = Join-Path $env:TEMP ('forge-pi-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.sqlite3')
& .\.runtime-venv\Scripts\python.exe .\deploy\pi\backup_sqlite.py .\data\energy.sqlite3 $forgeBackup
if ($LASTEXITCODE -eq 0) { scp $forgeBackup pi@200.200.200.161:forge-energy/import.sqlite3 }
```

The key used by the working lab branch should already be at `/home/pi/.forge-energy/ingest-key.txt`. With the backup uploaded, start the service on the Pi.

```bash
cd "$HOME/forge-energy"
bash deploy/pi/install-service.sh "$HOME/forge-energy/import.sqlite3"
```

The script verifies the database and refuses to replace an existing Pi database. If the database import succeeded but the service setup failed, rerun `bash deploy/pi/install-service.sh` without the backup argument. Keep the laptop database available until the Pi has received fresh readings. Readings arriving on the laptop after the backup will still be there if a later reconciliation is needed.

## Switch Node-RED and verify live acquisition

1. Wait for the Pi health check to return `"status":"ok"`.
2. In **Forge - PM5110 monitoring**, open the HTTP request node currently called **POST Forge Énergie via SSH**. Set its URL to `http://127.0.0.1:8088/api/ingest`. Rename it **POST Forge Énergie sur le Pi** and deploy modified nodes.
3. Check **FORGE LIVE : réception API** for `statusCode: 200` and `inserted: true` on two consecutive snapshots. Match their timestamps to the Pi API log.

```bash
systemctl is-enabled forge-energy.service
systemctl is-active forge-energy.service
sudo journalctl -u forge-energy.service -n 20 --no-pager
```

After a successful cutover, stop the laptop Uvicorn server and close the old reverse SSH tunnel. Wait for another successful snapshot with both closed. This proves collection runs independently on the Pi. To view the dashboard from PowerShell, open a forward tunnel and keep it open while viewing.

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8088:127.0.0.1:8088 pi@200.200.200.161
```

Open `http://127.0.0.1:8088` and select **Mode acquisition**. Closing this viewing tunnel ends browser access from the laptop. The Pi service continues to collect readings as long as Node-RED and the PM5110 are available.

## Rollback and boot verification

For a failed cutover, point the HTTP request node back to `http://127.0.0.1:18088/api/ingest` while the laptop server and its reverse tunnel are running. The separate Forge Énergie Pi service can be stopped with `sudo systemctl disable --now forge-energy.service`.

The installer enables Forge Énergie at boot. Check how the existing Node-RED process starts before planning a reboot. The lab's Node-RED instance may have a different service name or a manual launcher. Confirm both components resume after a coordinated restart before relying on unattended collection.
