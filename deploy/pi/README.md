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

## Installer la mise à jour de l’audit

1. Sur le PC, depuis le dossier `energy-platform`, transférer le fichier ZIP vers le Pi.

   ```powershell
   scp ".\output\Forge_Energie_Audit_Update.zip" pi@200.200.200.161:~/
   ssh pi@200.200.200.161
   ```

2. Sur le Pi, extraire le ZIP dans un nouveau dossier, puis lancer le script avec le compte `pi`.

   ```bash
   forge_update=$(mktemp -d) &&
   python3 -m zipfile -e "$HOME/Forge_Energie_Audit_Update.zip" "$forge_update" &&
   bash "$forge_update/deploy/pi/install-audit-upgrade.sh"
   ```

   Le script enregistre une copie SQLite cohérente et les fichiers déployés dans `~/forge-energy/.audit-backup.*`. Il redémarre `forge-energy.service`, vérifie l’API et le nombre de relevés, puis publie la nouvelle page. En cas d’échec, la restauration remet l’application précédente en service sur la base active. La copie de secours reste disponible pour une récupération manuelle.

3. Dans l’éditeur Node-RED, exporter le flow actif **Forge - PM5110 monitoring** en lieu sûr. Utiliser `sources/forge_fonderie_pm5110_monitoring_import.json` du ZIP comme modèle. Appliquer les modifications aux nœuds existants, dans le flow actif.

   - Copier le code des fonctions **Decode + validate / cache blocks** et **Build ONE PM5110 snapshot per minute**.
   - Reprendre les délais du modèle et régler la lecture d’énergie à **12 mots**, à l’adresse de départ **2699**. Garder le client série existant sur `/dev/ttyUSB0`, l’unité **1** et les adresses des autres lectures.
   - Conserver le nœud HTTP POST du Pi vers `http://127.0.0.1:8088/api/ingest` et tout le câblage qui ajoute `X-Ingest-Key`. Le fichier `lab/Forge_Energie_Lab_Bridge.json` concerne le tunnel du PC.

   Si le modèle est importé dans un onglet temporaire pour servir de référence, retirer cet onglet avant de déployer. Déployer uniquement les nœuds modifiés du flow actif pour éviter deux interrogations concurrentes du compteur.

4. Dans **FORGE LIVE : réception API**, vérifier deux cycles consécutifs avec `statusCode: 200` et `inserted: true`. Vérifier l’index actif et, si le firmware les fournit, les index réactifs dans le snapshot. Une valeur réactive `null` est normale si le compteur renvoie NaN. Si le compteur répond par une exception Modbus à la lecture de 12 mots, ramener cette lecture à **4 mots** pour maintenir les index actifs. Le décodeur accepte ce format.

## Sécuriser l’éditeur Node-RED sur le réseau de l’atelier

Dans l’objet exporté par `~/.node-red/settings.js`, régler `uiHost: "127.0.0.1"` pour limiter l’écoute web de Node-RED au Pi. Sauvegarder le fichier et redémarrer le processus Node-RED en place (`pm2 restart node-red` si ce nom apparaît dans `pm2 list`). Ouvrir ensuite un tunnel SSH depuis le PC, puis accéder à [l’éditeur local](http://127.0.0.1:1880/).

```powershell
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:1880:127.0.0.1:1880 pi@200.200.200.161
```

Si l’éditeur doit être joignable sur le LAN, activer `adminAuth` dans ce même fichier. Générer le hachage bcrypt avec `node-red admin hash-pw`, puis remplacer le texte indicatif ci-dessous par le hachage obtenu.

```js
adminAuth: {
  type: "credentials",
  users: [{ username: "forge-admin", password: "<hachage bcrypt>", permissions: "*" }]
},
```

Redémarrer Node-RED et vérifier que l’éditeur exige une connexion depuis un navigateur hors session. Utiliser le tunnel SSH ou un accès HTTPS pour les connexions d’administration. `adminAuth` protège l’éditeur et l’API d’administration. Les éventuelles routes créées par les nœuds HTTP nécessitent leurs propres règles d’accès. Voir la [configuration de Node-RED](https://nodered.org/docs/user-guide/runtime/configuration) et le [guide de sécurisation](https://nodered.org/docs/user-guide/runtime/securing-node-red).

## Installer la production photovoltaïque

Prérequis : la Pi exécute la version Phase 5 (le script le vérifie par empreinte et s’arrête sans rien modifier sinon) et dispose d’un accès Internet sortant vers `51.83.73.70:1883` et `open-meteo.com`.

```powershell
scp ".\output\Forge_Energie_PV_Update.zip" pi@200.200.200.161:~/
ssh pi@200.200.200.161
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_PV_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-pv.sh"
```

Le script sauvegarde la base et les fichiers dans `~/forge-energy/.pv-backup.*`, calcule les empreintes de facturation (JSON des rapports 1/7/30/60 jours clos, base de facture, PDF) avant et après, redémarre le service, attend la première minute PV `mqtt_live`, lance la calibration et la reconstitution depuis le 12/11, puis mesure la latence du tableau de bord 60 jours. Toute différence de facturation déclenche la restauration automatique. Une coupure Internet n’est pas une erreur : la PV s’affiche « Hors ligne » et la reconstitution peut être relancée depuis Paramètres.

## Finitions PV (mise à jour incrémentale)

S’installe sur la version PV ci-dessus (vérifiée par empreinte). Seuls l’interface et `backend/app/pv.py` changent : facteur CO₂ unique (PV = même facteur que l’empreinte PM5110, sauf facteur PV saisi), excédent vers le campus, libellés « période » et « campus », ligne Huawei dans « État de l’installation ».

```powershell
scp ".\output\Forge_Energie_PV_Polish_Update.zip" pi@200.200.200.161:~/
ssh pi@200.200.200.161
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_PV_Polish_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-pv-polish.sh"
```

Le script prend l’empreinte de la facturation et de toutes les minutes `mqtt_live` déjà enregistrées, installe, redémarre, relance `POST /api/pv/recalibrate`, puis vérifie que facturation et relevés mesurés sont identiques. Toute différence restaure la version précédente.
