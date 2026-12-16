# Forge Énergie · live lab test

Run the dashboard on Windows for this test. The Pi runs Node-RED and reads the PM5110. An SSH reverse tunnel carries each snapshot from the Pi to the laptop API. The Pi has Python 3.9.2, so this test uses the app's existing Windows Python environment.

Extract the lab kit into the existing `energy-platform` folder. It includes the launcher, Node-RED branch, and backend update for the lab port. The Node-RED editor is already listening at `http://<PI_LAN_IP>:1880`.

## 1. Start the dashboard on Windows

In PowerShell, from `energy-platform`, run the lab launcher and keep its window open.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\lab\Start-Forge-Lab.ps1
```

Open `http://127.0.0.1:8089`. If this port is busy, add `-Port 8090` to the launcher command and use `8090` as the laptop port in the SSH command below. The launcher generates a dedicated acquisition key in `data\lab-ingest-key.txt`.

## 2. Connect the Pi to the laptop API

From the Pi's SSH shell, prepare the destination directory.

```bash
install -d -m 700 "$HOME/.forge-energy"
```

From a second PowerShell, in `energy-platform`, copy the key file and open the tunnel. Keep this SSH window open.

```powershell
scp .\data\lab-ingest-key.txt <PI_USER>@<PI_LAN_IP>:.forge-energy/ingest-key.txt
ssh -o ExitOnForwardFailure=yes -R 127.0.0.1:18088:127.0.0.1:8089 <PI_USER>@<PI_LAN_IP>
```

At the new Pi prompt, verify that the tunnel reaches the API.

```bash
chmod 600 "$HOME/.forge-energy/ingest-key.txt"
curl -fsS --max-time 5 http://127.0.0.1:18088/api/health
```

Expect `"status":"ok"` and `"app":"forge-energy"`. The Node-RED bridge reads the key from `$HOME/.forge-energy/ingest-key.txt` of the Node-RED user. If Node-RED runs under a different user, check its user and file access before wiring the branch.

## 3. Connect the existing snapshots in Node-RED

1. Open `http://<PI_LAN_IP>:1880` and select **Forge - PM5110 monitoring**.
2. Open the debug sidebar and look for **LIVE PM5110 JSON SNAPSHOT**. Check that `measurements.imported_energy_kwh` is present and that `block_status.energy.status` is `fresh`.
3. On that tab, use **Import → select a file → current flow** and choose `lab/Forge_Energie_Lab_Bridge.json`.
4. Add a wire from the output of **Build ONE PM5110 snapshot per minute** to the input of **Forge : transmettre le snapshot PM5110**. The output can feed both the original Debug node and the new branch.
5. Use **Deploy → Modified Nodes**. After the next scheduled snapshot, the **FORGE LIVE : réception API** debug message should show `statusCode: 200` and `inserted: true`.

If the PM5110 tab is absent, first identify which Modbus client the existing RS485 acquisition uses. `sources/forge_fonderie_pm5110_monitoring_import.json` is the original acquisition template. Its Modbus getter nodes must point to the existing serial client before that acquisition tab is deployed.

## 4. Check live measurements and billing

Switch **Mode démonstration** to **Mode acquisition** in the dashboard. Check the snapshot timestamp, instantaneous power, and imported energy index against Node-RED. Let at least two fresh index readings arrive at distinct timestamps. Energy for the interval is the difference between those indices. An idle load can show zero difference. The calculation covers the data collected during the test and uses the configured demonstration tariff.

| Result | Check |
| --- | --- |
| Tunnel health fails | Check the laptop Uvicorn window and the SSH reverse tunnel. |
| No bridge output | Check the wire, the scheduled snapshot, and the Node-RED debug sidebar for a key file read error. |
| HTTP 401 | Check that the key file copied to the Pi came from this launcher. |
| HTTP 422 | Check the reported snapshot structure and timestamps. |
| HTTP 200 with `inserted: false` | A repeated timestamp or repeated energy-block timestamp was ignored. Wait for the next fresh read. |

To end the test, disconnect the bridge wire in Node-RED and deploy modified nodes. Then close the SSH tunnel and stop Uvicorn with `Ctrl+C`. The laptop keeps the collected measurements in its SQLite database.
