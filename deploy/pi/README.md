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
if ($LASTEXITCODE -eq 0) { scp $forgeBackup <PI_USER>@<PI_LAN_IP>:forge-energy/import.sqlite3 }
```

The key used by the working lab branch should already be at `~/.forge-energy/ingest-key.txt`. With the backup uploaded, start the service on the Pi.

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
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8088:127.0.0.1:8088 <PI_USER>@<PI_LAN_IP>
```

Open `http://127.0.0.1:8088` and select **Mode acquisition**. Closing this viewing tunnel ends browser access from the laptop. The Pi service continues to collect readings as long as Node-RED and the PM5110 are available.

## Configuration du site (broker MQTT, topics)

Le dépôt ne contient ni adresse de broker ni topic réel. Deux façons équivalentes de configurer la Pi, sans toucher au code :

1. **Interface** : *Paramètres & tarifs → Sources (PV & Eau)* (clé administrateur), champs « Broker MQTT », « Topic », « Indice ». Ces valeurs sont stockées dans SQLite (`app_settings`) et priment toujours.
2. **Fichier d’environnement** lu par `run-forge.sh` au démarrage du service (modèle : `.env.example` à la racine du dépôt) :

```bash
install -m 600 /dev/null ~/.forge-energy/forge.env
cat >> ~/.forge-energy/forge.env <<'EOF'
ENERGY_MQTT_HOST=<MQTT_BROKER_HOST>
ENERGY_PV_TOPIC=<PV_TOPIC>
ENERGY_WATER_TOPIC=<WATER_TOPIC>
EOF
sudo systemctl restart forge-energy.service
```

Sans l’un ni l’autre, les collecteurs PV et eau restent inactifs (« Non configuré ») ; la facturation PM5110, l’IA et le reste de l’application fonctionnent normalement.

## Rollback and boot verification

For a failed cutover, point the HTTP request node back to `http://127.0.0.1:18088/api/ingest` while the laptop server and its reverse tunnel are running. The separate Forge Énergie Pi service can be stopped with `sudo systemctl disable --now forge-energy.service`.

The installer enables Forge Énergie at boot. Check how the existing Node-RED process starts before planning a reboot. The lab's Node-RED instance may have a different service name or a manual launcher. Confirm both components resume after a coordinated restart before relying on unattended collection.

## Installer la mise à jour de l’audit

1. Sur le PC, depuis le dossier `energy-platform`, transférer le fichier ZIP vers le Pi.

   ```powershell
   scp ".\output\Forge_Energie_Audit_Update.zip" <PI_SSH_HOST>:~/
   ssh <PI_SSH_HOST>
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
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:1880:127.0.0.1:1880 <PI_USER>@<PI_LAN_IP>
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

Prérequis : la Pi exécute la version Phase 5 (le script le vérifie par empreinte et s’arrête sans rien modifier sinon) et dispose d’un accès Internet sortant vers `<MQTT_BROKER_HOST>:1883` et `open-meteo.com`.

```powershell
scp ".\output\Forge_Energie_PV_Update.zip" <PI_SSH_HOST>:~/
ssh <PI_SSH_HOST>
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
scp ".\output\Forge_Energie_PV_Polish_Update.zip" <PI_SSH_HOST>:~/
ssh <PI_SSH_HOST>
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_PV_Polish_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-pv-polish.sh"
```

Le script prend l’empreinte de la facturation et de toutes les minutes `mqtt_live` déjà enregistrées, installe, redémarre, relance `POST /api/pv/recalibrate`, puis vérifie que facturation et relevés mesurés sont identiques. Toute différence restaure la version précédente.

## Wave 1 : analyses d’ingénierie & santé matérielle (mise à jour incrémentale)

S’installe sur la version « Finitions PV » ci-dessus (vérifiée par empreinte des fichiers `backend/app`, sinon arrêt sans modification). Changent : l’interface, `backend/app/main.py` (nouvelles routes, routes existantes inchangées) et `backend/app/engineering.py` (nouveau, bibliothèque standard uniquement, connexions SQLite en lecture seule `PRAGMA query_only = ON`). Aucune dépendance ajoutée au venv.

Nouveaux points d’accès : `GET /api/engineering/power-quality`, `GET /api/engineering/demand-contract`, `POST /api/engineering/simulate-bess`, `GET /api/engineering/cusum`, `GET|PUT /api/engineering/settings` (écriture réservée à la session administrateur locale) et `GET /api/system/health`. Pas de nouvel élément de menu : les sections apparaissent dans « Supervision électrique », « Optimisation » et « Paramètres & tarifs ».

```powershell
scp ".\output\Forge_Energie_Wave1_EMS_Update.zip" <PI_SSH_HOST>:~/
ssh <PI_SSH_HOST>
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_Wave1_EMS_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-wave1-ems.sh"
```

Le script :

1. vérifie la version « Finitions PV », sauvegarde fichiers et base dans `~/forge-energy/.wave1-backup.*` ;
2. prend les empreintes de facturation (rapports clos 1/7/30/60 jours et factures figées : JSON, base de facture, PDF), l’empreinte de toutes les minutes `mqtt_live`, la structure de `/api/live` et `/api/dashboard`, et la mémoire RSS du service après un tableau de bord 60 jours ;
3. installe, redémarre `forge-energy.service` et attend `/api/health` ;
4. compare facturation et `mqtt_live` (identiques bit à bit) ;
5. teste chaque nouveau point d’accès sur `http://127.0.0.1:8088` (réponse < 0,5 s une fois chaud, bilan énergétique et bornes du simulateur BESS, THD annoncé « non mesuré » tant qu’aucun relevé harmonique n’existe, rejet d’une capacité hors bornes), le tableau de bord 60 jours (< 0,7 s une fois chaud) et la mémoire (≤ +60 Mo) ;
6. active la nouvelle interface.

Tout contrôle en échec restaure automatiquement la version précédente (fichiers, `engineering.py` supprimé, interface) et redémarre le service. Le script ne touche ni au service de tunnel SSH distant, ni à SSH, ni à `/etc/dhcpcd.conf`, ni au pare-feu ou au réseau.

Limites affichées telles quelles : les harmoniques (THD) ne sont relevées que si le flow PM5110 importé contient le bloc `harmonics` (registres 21300–21339, lu à +14 s) ; elles restent alors limitées, comme les tensions et courants par phase ne sont disponibles que dans les 14 jours de relevés bruts conservés ; sur les données actuelles le réactif est surtout capacitif (Q < 0), la page le signale et ne recommande alors aucun condensateur.

## Wave 2 : moteur IA physique « Intelligence IA » (mise à jour incrémentale)

S’installe sur la version Wave 1 ci-dessus (git `1d694d8`, vérifiée par empreinte des fichiers `backend/app`, sinon arrêt sans modification). Changent : l’interface (nouvelle entrée de menu « Intelligence IA » entre « Production solaire » et « Analyse des coûts »), `backend/app/main.py` (nouvelles routes `/api/ai/*`, routes existantes inchangées) et `backend/app/ml_engine.py` (nouveau, bibliothèque standard uniquement : ridge par Cholesky, médiane/MAD, Theil-Sen, k-means++ déterministe). Aucune dépendance ajoutée au venv.

Un seul fil de calcul, démarré 20 s après le service puis toutes les 30 min (priorité basse) : il lit `readings` et `pv_readings` sur une connexion dédiée en lecture seule (`timeout=10`, `PRAGMA query_only = ON`), calcule tout en mémoire, puis écrit en une transaction brève (≈ 1 ms mesurée) uniquement dans ses tables `ai_cache`, `ai_anomalies` et `app_settings`. Les pages lisent ces résultats précalculés (< 0,25 s). Désactivation possible avec `ENERGY_AI_WORKER=0` dans l’environnement du service. Météo : Open-Meteo (délai ≤ 8 s) avec repli sur la dernière prévision en cache ; hors ligne, aucune production n’est extrapolée.

Points d’accès : `GET /api/ai/status|forecast|anomalies|pv-health|regimes|brief|settings` ; réservés à la session administrateur locale : `POST /api/ai/recompute` (verrou : 409 si un calcul est en cours), `POST /api/ai/anomalies/{id}/ack`, `PUT /api/ai/regimes/labels`, `PUT /api/ai/settings` (coût de nettoyage PV, crochet LLM optionnel désactivé par défaut).

```powershell
scp ".\output\Forge_Energie_Wave2_AI_Update.zip" <PI_SSH_HOST>:~/
ssh <PI_SSH_HOST>
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_Wave2_AI_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-wave2-ai.sh"
```

Le script :

1. vérifie la version Wave 1 (`1d694d8`), sauvegarde fichiers et base dans `~/forge-energy/.wave2-backup.*` ;
2. prend les empreintes de facturation (rapports clos 1/7/30/60 jours et factures figées : JSON, base de facture, PDF), l’empreinte de toutes les minutes `mqtt_live`, la structure de `/api/live` et `/api/dashboard`, et la mémoire RSS du service ;
3. installe, redémarre `forge-energy.service` et attend `/api/health` ;
4. attend le premier calcul IA (≈ 20 s + quelques secondes), puis vérifie sur `http://127.0.0.1:8088` : les 5 composants sans erreur, la transaction d’écriture < 50 ms, chaque `/api/ai/*` < 0,25 s une fois chaud, l’honnêteté des métriques (validation chronologique hors échantillon, ridge retenu seulement s’il bat le modèle physique, PV borné à [0 ; 1,35·k_eff], aucun créneau en heures de pointe, conservation temps/énergie du NILM), le refus des routes d’écriture sans clé administrateur, les points d’accès Wave 1 (< 0,5 s), le tableau de bord 60 jours (< 0,7 s) et la mémoire (≤ +60 Mo) ;
5. compare facturation et `mqtt_live` (identiques bit à bit) **après** l’écriture des tables IA ;
6. vérifie dans le journal du service l’absence de « database is locked » et d’erreur du moteur IA depuis le redémarrage ;
7. active la nouvelle interface.

Tout contrôle en échec restaure automatiquement la version Wave 1 (fichiers, `ml_engine.py` supprimé, interface) et redémarre le service ; les tables `ai_*` éventuellement créées restent dans la base, inutilisées par la Wave 1 (la sauvegarde de la base avant mise à jour est dans le dossier `.wave2-backup.*`). Le script ne touche ni au service de tunnel SSH distant, ni à SSH, ni à `/etc/dhcpcd.conf`, ni au pare-feu ou au réseau.

Limites affichées telles quelles : la santé PV exige 14 jours de mesures MQTT avant de conclure à un encrassement (avant : « Tendance indicative — X/14 jours mesurés… ») ; le PV Forge est raccordé en amont du PM5110, donc l’économie d’un créneau solaire sur la facture PM5110 provient uniquement du déplacement hors heures de pointe ; la valeur MAD de la perte PV n’est donnée que si un point de contrôle PV existe.

## Wave 2.1 : calibration du moteur IA (mise à jour incrémentale)

S’installe sur la version Wave 2 ci-dessus (git `73ba201`, vérifiée par empreinte des fichiers `backend/app`, sinon arrêt sans modification). Changent uniquement : l’interface et `backend/app/ml_engine.py` (`main.py` inchangé, bibliothèque standard uniquement).

Corrections, constatées sur les 33 jours réels de la Pi (≈ 90 % d’heures à 0,00 kW, séances de TP à 1,5–2,2 kW, deux signatures réactives normales : capacitive ≈ −1,88 kvar et inductive ≈ +1,17 kvar) :

- **Pointes inhabituelles** : référence calculée sur les seules heures actives (P > 0,3 kW), par créneau s’il compte ≥ 6 heures actives, sinon par type de jour, sinon sur toutes les heures actives ; σ_P = max(1,4826·MAD ; 0,35 kW) ; alerte si P > max(2,5 kW ; médiane active + 3,5·σ_P). Le texte indique la référence active (« 5,65 kW … contre 1,89 kW en heure active »), jamais « contre 0,00 kW ».
- **Dérives réactives / cos φ** : mêmes références actives ; ≥ 2 heures actives consécutives et |Q| > max(2,5 kvar ; médiane active + 4·max(1,4826·MAD ; 0,45)), ou dégradation inductive soutenue (Q > 0,5 kvar, cos φ < 0,75 et nettement sous la norme inductive active). Les séances capacitives normales ne sont plus signalées (la Wave 1 décrit déjà ce profil).
- **Charges fantômes** : inchangées.
- **Purge** : à chaque balayage réussi, les anomalies non acquittées absentes du balayage courant sont supprimées dans la même transaction brève ; les anomalies acquittées restent comme historique. Les fausses alertes Wave 2 disparaissent donc au premier calcul après l’installation.
- **Prévision de charge** : moyenne pondérée par l’ancienneté (demi-vie 14 j) au lieu de la médiane, qui valait 0,00 kW partout sur un atelier intermittent ; même validation chronologique sur 7 jours, avec la RMSE d’une prévision « 0 kW » affichée pour comparaison.
- **Interface** : au plus 6 anomalies affichées, bouton « Afficher les N autres anomalies » / « Réduire la liste ».

```powershell
scp ".\output\Forge_Energie_Wave2_1_Calibration_Update.zip" <PI_SSH_HOST>:~/
ssh <PI_SSH_HOST>
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_Wave2_1_Calibration_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-wave2-1-calibration.sh"
```

Le script suit les mêmes 7 étapes que la Wave 2 (sauvegarde dans `~/forge-energy/.wave2-1-backup.*`, empreintes de facturation et `mqtt_live`, mémoire, installation, redémarrage, contrôles, comparaison bit à bit, journal sans « database is locked », activation de l’interface). Il relève en plus le nombre d’anomalies avant la mise à jour, attend un **nouveau** calcul IA, puis affiche le nombre d’anomalies après, les anomalies obsolètes supprimées, la part d’heures actives et les métriques de validation de la prévision de charge (avant / après / référence « 0 kW »). Il échoue (et restaure la Wave 2) si une anomalie active est encore mesurée « contre 0,00 kW / kvar ». Tout contrôle en échec restaure automatiquement `ml_engine.py` et l’interface de la Wave 2, puis redémarre le service. Le script ne touche ni au service de tunnel SSH distant, ni à SSH, ni à `/etc/dhcpcd.conf`, ni au pare-feu ou au réseau.

## Wave 3 : sentinelle fuites eau `<WATER_TOPIC>[4]`, centre d’alertes et notifications push (mise à jour incrémentale)

S’installe sur la version Wave 2.1 ci-dessus (git `3181500`, vérifiée par empreinte des fichiers `backend/app`, sinon arrêt sans modification). Changent : l’interface, `backend/app/main.py` (routes `/api/water/*` et `/api/alerts/*`, démarrage/arrêt des deux tâches de fond) et deux **nouveaux** modules `backend/app/water_mqtt.py` et `backend/app/alerts.py`. Bibliothèque standard uniquement : rien à installer dans le venv. `readings`, `pv_readings`, `pv_daily_checkpoints`, `pv_mqtt.py`, `engineering.py`, `ml_engine.py`, la facturation, `/api/dashboard`, `/api/live` et les exports PDF/CSV par défaut sont inchangés.

- **Collecteur eau** : client MQTT distinct du PV (`forge-energie-eau-…`), **abonnement seul** au topic `<WATER_TOPIC>` de `<MQTT_BROKER_HOST>:1883` (jamais de PUBLISH), reconnexion progressive. Le débit Forge (`<WATER_TOPIC>[4]`, L/min) est intégré en minutes (maintien d’ordre zéro adaptatif, messages retenus jamais intégrés) et écrit une fois par minute dans la seule table `water_readings`, en transaction brève (`timeout=10`, ≈ 6 ms sur SSD, 57 ms mesurés sur la carte microSD de la Pi). Mode alternatif `json_keys` (somme de clés d’un objet JSON, ex. `flow_1 + flow_2`).
- **Sentinelle** : fuite nocturne si débit ≥ 0,20 L/min sans interruption ≥ 15 min entre 20 h et 7 h ou un jour non ouvré du tarif (Africa/Casablanca) ; surdébit si ≥ 15 L/min pendant ≥ 3 min à toute heure. Projection en L/h, m³/mois et MAD/mois (tarif eau **indicatif**, 12 MAD/m³ par défaut). Seuils réglables dans « Paramètres & tarifs → Source eau ».
- **Centre d’alertes** (cloche de l’en-tête) : eau, IA, solaire et système réunis, lus en lecture seule ; acquittement administrateur (une anomalie IA acquittée ici l’est aussi dans « Intelligence IA »). Tables propres : `alert_acks`, `alert_dispatches`, `app_settings`.
- **Notifications push** (Telegram ou webhook HTTPS signé HMAC-SHA256) : **désactivées par défaut, aucun trafic sortant** tant qu’un administrateur ne les active pas. Jeton, URL et secret sont en écriture seule (les GET ne renvoient qu’un aperçu masqué et `configured: true`) ; HTTPS seul, adresses locales/privées refusées (y compris après résolution DNS), redirections jamais suivies, délai 6 s, rappel d’une même alerte au plus toutes les 6 h. Variables d’arrêt : `ENERGY_WATER_COLLECTOR=0`, `ENERGY_ALERT_DISPATCHER=0`.

```powershell
scp ".\output\Forge_Energie_Wave3_Water_Alerts_Update.zip" <PI_SSH_HOST>:~/
ssh <PI_SSH_HOST>
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_Wave3_Water_Alerts_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-wave3-water-alerts.sh"
```

Le script suit les mêmes 7 étapes (sauvegarde dans `~/forge-energy/.wave3-backup.*`, empreintes de facturation et `mqtt_live`, mémoire, installation, redémarrage, contrôles, comparaison bit à bit, journal, activation de l’interface). Il attend le calcul IA d’après redémarrage puis rejoue les contrôles Wave 1/2 et vérifie en plus, sur `http://127.0.0.1:8088` : la réception du topic `<WATER_TOPIC>` (statut « live » sous 150 s) et au moins une minute eau écrite en moins de 250 ms, `/api/water/*` et `/api/alerts/*` < 0,20 s à chaud, push désactivé sans secret dans aucune réponse, refus sans clé administrateur des routes d’écriture, répartiteur d’alertes actif, mémoire ≤ +60 Mo, aucun « database is locked » ni erreur eau/alertes/IA au journal. Si le broker du campus est momentanément injoignable, l’installation échoue et restaure la Wave 2.1 ; relancer plus tard, ou accepter explicitement avec `FORGE_WATER_OFFLINE_OK=1 bash "$forge_update/deploy/pi/install-wave3-water-alerts.sh"` (le collecteur se reconnectera seul). Tout contrôle en échec restaure automatiquement `main.py`, l’interface de la Wave 2.1 et retire `water_mqtt.py` / `alerts.py`, puis redémarre le service (les tables eau/alertes créées restent en base, inutilisées). Le script ne touche ni au service de tunnel SSH distant, ni à SSH, ni à `/etc/dhcpcd.conf`, ni au pare-feu ou au réseau.

## Wave 3.1 : interface simplifiée (frontend seul, sans redémarrage)

Mise à jour **uniquement de l’interface** (`~/forge-energy/frontend/dist`) sur la Wave 3 en service : menu latéral groupé (Temps réel · Énergie & coûts · Décision & IA · Configuration), onglets dans « Supervision électrique », « Optimisation », « Intelligence IA » et « Paramètres & tarifs », liens directs depuis le centre d’alertes, notes « Méthode & limites » repliables et bandeau d’accès rapide (électricité, solaire, eau, alertes) en tête de la vue d’ensemble. Aucune fonction retirée ; les avertissements opérationnels (tarif de démonstration, fuites actives, `Q < 0` capacitif, porte `6/14 jours` PV, « Collecte démarrée le … ») restent toujours visibles. `backend/`, la base SQLite et `forge-energy.service` ne sont **pas touchés** : FastAPI lit `frontend/dist` sur disque à chaque requête, donc ni redémarrage, ni `sudo`, ni coupure de collecte PM5110/PV/eau.

```powershell
scp ".\output\Forge_Energie_Wave3_1_UX_Update.zip" <PI_SSH_HOST>:~/
ssh <PI_SSH_HOST>
```

```bash
forge_update=$(mktemp -d) &&
python3 -m zipfile -e "$HOME/Forge_Energie_Wave3_1_UX_Update.zip" "$forge_update" &&
bash "$forge_update/deploy/pi/install-wave3-1-ux.sh"
```

Le script vérifie d’abord que `dist/index.html` existe et que la Wave 3 répond (`/api/health`, `/api/water/live`, `/api/alerts`, `/api/ai/status` en 200 sur `http://127.0.0.1:8088`), sinon il s’arrête sans rien modifier. Il sauvegarde `dist` dans `~/forge-energy/.wave3-1-ux-backup.*`, copie les nouveaux fichiers hachés `assets/*`, puis remplace `index.html` par renommage atomique. Il contrôle ensuite que `/` sert le nouvel `index.html`, que chaque JS/CSS référencé répond 200 avec le contenu installé et que les quatre API répondent 200. Seulement après, il supprime les anciens fichiers hachés devenus inutiles (ils restent dans la sauvegarde). Tout échec restaure aussitôt l’interface précédente. Relancer le script une fois installé ne change rien. Retour manuel éventuel : `cp -a ~/forge-energy/.wave3-1-ux-backup.XXXXXX/dist/. ~/forge-energy/frontend/dist/` puis recharger la page. Rechargez le navigateur (Ctrl + F5) après l’installation. Le script ne touche ni au service de tunnel SSH distant, ni à SSH, ni à `/etc/dhcpcd.conf`, ni au pare-feu ou au réseau.
