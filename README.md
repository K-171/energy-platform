# Forge Énergie

Plateforme locale de supervision et de simulation de facture énergétique pour le département Forge & Fonderie de l’ENSAM Meknès. Projet Professeur Hafiane. Première version, entièrement développée à partir des deux sources fournies.

## Ouvrir immédiatement

Ouvrir **Forge-Energie-Preview.html** dans un navigateur. Ce fichier autonome contient l’interface et quatre périodes capturées par le vrai moteur Python : aujourd’hui, 7 jours, mois en cours et 60 jours. Les prix et horaires sont fictifs. Les données restent figées; les dates libres, la sauvegarde SQLite et l’enregistrement des paramètres nécessitent le serveur. Les PDF inclus sont de vrais exports calculés par le moteur. Le petit simulateur du fichier autonome utilise seulement les prix de démonstration initiaux; les calculs financiers de l’application serveur utilisent Decimal. Les simulateurs de compensation réactive et de puissance souscrite reprennent hors ligne les mêmes formules que le serveur; le journal d’activité y reste en lecture seule. Régénérer l’aperçu : `npm run build` dans `frontend`, puis `python build_preview.py` (idéalement avec `ENERGY_DATA_DIR` pointant vers un dossier vide, pour un aperçu purement démonstratif).

## Lancer l’application complète sous Windows

1. Double-cliquer sur **Start-Platform.cmd**.
2. Le script prépare Python si nécessaire, lance le serveur en arrière-plan et ouvre **http://127.0.0.1:8088**.
3. La première préparation peut nécessiter Internet pour installer les dépendances Python. Le frontend compilé est inclus : Node n’est pas requis pour utiliser cette version compilée.
4. Pour arrêter : `powershell -File .\Stop-Platform.ps1`.

Prérequis : Python 3.11 ou plus récent. Pour modifier/recompiler l’interface : Node.js 20.19+ et npm. Les environnements spécifiques à la session ne sont pas inclus dans l’archive.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8088 --loop asyncio --http h11
```

Le serveur écoute uniquement sur la machine locale. Aucun compte cloud n’est nécessaire. La simulation crée environ 60 jours de mesures à la minute dans `data/energy.sqlite3`, puis complète l’historique à chaque consultation. L’interface consulte les données toutes les 30 secondes; les mesures simulées changent à la minute. Les sources demo et live sont séparées.

## Ce qui fonctionne

- Sept écrans en français : vue d’ensemble, supervision électrique, consommation, coûts, facture, optimisation et paramètres.
- Interface adaptée aux petites et grandes largeurs; navigation au clavier et réduction des animations selon les préférences système. La vérification visuelle en navigateur reste à effectuer.
- Puissances P/Q/S, courants et tensions par phase, PF et fréquence simulés avec cohérence physique sous hypothèse sinusoïdale.
- Index importés comme source principale; consommation connue, énergie répartie et énergie non répartie affichées séparément.
- Plages HC/HPL/HP saisonnières, dates d’effet, versions immuables et distinction HT/TTC.
- Frais fixes et prime de puissance facultatifs avec politique d’imputation explicite et prorata civil mensuel.
- PDF téléchargeables contenant index, montants, graphique, sources tarifaires et limites. Les factures générées figent le calcul et les versions tarifaires.
- CSV, sauvegarde SQLite cohérente, comparaison avec condition d’équivalence de production et simulateur de déplacement de charge.
- Détection des index décroissants, doublons, valeurs non finies, blocs périmés, retards et écarts de consommation suspects.
- API d’ingestion compatible avec le JSON de la fonction Node-RED fournie; le flow original reste inchangé.

## Conventions d’ingénierie

- kW : puissance active; kWh : énergie; kvar : réactif; kVA : apparent; MAD : monnaie.
- Les heures et index du bloc énergie utilisent `block_status.energy.last_read_at`, pas seulement l’heure d’assemblage du snapshot.
- Les intervalles de plus de 120 s restent connus par différence d’index, mais sont exclus de l’allocation tarifaire. Aucun profil de charge n’est inventé pour les combler.
- Pour les petits intervalles traversant une limite tarifaire ou une limite de rapport sans index exact, l’énergie est proratisée dans le temps. Cette partie est explicitement estimée; son incertitude ne peut pas être quantifiée sans informations supplémentaires.
- Les index décroissants ne produisent pas de consommation négative. Le moteur expose une fonction de rollover vérifié, mais aucun module de compteur n’est présumé dans l’acquisition réelle.
- Les sauts d’index correspondant à une puissance moyenne supérieure à dix fois la plus grande des puissances aux deux extrémités, plus 10 kW, sont mis à l’écart et signalés. C’est un contrôle de cohérence à vérifier, pas une limite matérielle validée du départ.
- Les grands écarts de données rendent la puissance moyenne de période indisponible. Les trous de série restent `null` et ne deviennent pas des consommations nulles.
- L’intégration trapézoïdale est fournie comme fonction de repli testée, mais n’est jamais activée silencieusement dans les factures.
- Aucun coefficient TC supplémentaire n’est appliqué. Le réglage réel du PM5110 doit être vérifié sur site.
- Le PF instantané, sa moyenne et la demande historique active ne sont pas utilisés comme données contractuelles de facturation.
- Les montants sont calculés en Decimal et arrondis HALF_UP à 0,01 MAD par ligne HT et TVA. Les graphiques de dépenses peuvent présenter un écart d’arrondi au centime par rapport au total des lignes de facture.
- Une facture sans couverture complète ou avec énergie non répartie affiche un total **partiel**.
- Les charges mensuelles sont proratisées par fraction de mois civil, en tenant compte de la durée réelle du mois et des changements d’heure. Ce modèle doit être confirmé dans le contrat; il ne prétend pas représenter tous les contrats marocains.

## Heure légale et traçabilité

L’horodatage stocké est UTC. Le moteur charge explicitement les règles **Africa/Casablanca** du paquet Python tzdata, au lieu de dépendre des règles éventuellement anciennes du système. L’API `/api/calendar` transmet ces règles au navigateur : les calculs et les dates affichées restent alignés même si le navigateur possède un ancien calendrier. Les factures figent la version tzdata et leurs dates civiles.

La version utilisée pendant la vérification est tzdata 2026.6. Elle inclut les évolutions de l’heure légale annoncées par IANA, dont le changement de septembre 2026. Sources techniques : https://www.iana.org/time-zones/releases et https://lists.iana.org/hyperkitty/list/tz%40iana.org/thread/NVHSX2PAQIT44U5FCCEVNJJYXQMMTJSA/. La plage de règles transmise à l’interface couvre 2020–2035; la version actuelle de l’application est destinée à des mesures contemporaines.

## API

| Méthode | Route | Usage |
|---|---|---|
| GET | `/api/health` | État du service |
| GET | `/api/calendar` | Règles civiles et version tzdata |
| POST | `/api/session` | Session administrateur locale, cookie HttpOnly/SameSite Strict |
| GET | `/api/dashboard` | Instantané et indicateurs jour/mois/période |
| GET | `/api/report` | Rapport calculé |
| GET / POST | `/api/tariffs` | Historique / nouvelle version tarifaire |
| POST | `/api/ingest` | Snapshot Node-RED authentifié |
| POST | `/api/invoices` | Figer une facture |
| GET | `/api/invoices/{id}.pdf` | Télécharger le document figé |
| GET | `/api/export.csv` | Historique agrégé |
| GET | `/api/backup` | Copie cohérente de SQLite |
| POST | `/api/optimize/shift` | Économies sur charges d’énergie |
| POST | `/api/compare` | Comparaison sous conditions équivalentes ou normalisation de production |

Filtres : `mode=demo|live`, `start_date=AAAA-MM-JJ`, `end_date=AAAA-MM-JJ`. Dates civiles inclusives; le rapport retourne un début UTC inclusif et une fin UTC exclusive, plafonnée au moment présent. Maximum 93 jours.

## Production photovoltaïque (toit Forge)

L’onduleur Huawei SUN2000 de la Forge injecte **en amont du PM5110** : le compteur mesure déjà la consommation brute de l’atelier (P min = 0 kW, export = 0 kWh). La production PV n’est donc **jamais ajoutée ni soustraite** de la consommation PM5110 ou des totaux ONEE. Elle est présentée à côté : production, couverture solaire du bâtiment (PV ÷ PM5110), coût évité estimé, CO₂ évité et santé de l’onduleur face aux 9 autres onduleurs du campus.

- **Acquisition** : client MQTT 3.1.1 en Python standard (`backend/app/pv_mqtt.py`), abonnement seul au broker du campus `<MQTT_BROKER_HOST>:1883`, topic `<PV_TOPIC>`, indice `9` (`[aeee, civil, mathinfo, mecanique, materiaux, energetique, bibliotheque, scolarite, administration, forge]`). Aucun message n’est publié. Reconnexion avec attente exponentielle; sans Internet, l’état passe à « Hors ligne » sans affecter le PM5110 ni le tableau de bord.
- **Stockage** (`backend/app/pv.py`) : tables additives `pv_readings` (minute mesurée, intégration trapézoïdale du flux 1 Hz), `pv_daily_checkpoints`, `pv_anomalies`, `app_settings`, `pv_meta`. Chaque ligne porte sa provenance `source` : `mqtt_live`, `imported_real` ou `estimated_openmeteo`. Une mesure remplace toujours une estimation; une estimation ne remplace jamais une mesure.
- **Historique** (`backend/app/pv_backfill.py`) : aucune source historique réelle n’est accessible en lecture seule (le broker ne retient pas d’historique PV); un import CSV (`imported_real`) est prévu. Du `pv_backfill_start` (12/11/2026) au premier relevé MQTT, et pour toute coupure de plus de 30 min, la production est **reconstituée** à partir de l’irradiance Open-Meteo (plan 30° plein sud, Meknès) : `P = k_eff·G/1000·(1 − 0,004·max(0, T_cell − 25))`, `T_cell = T_amb + 0,025·G`. `k_eff` est la médiane des rapports mesure/modèle par quart d’heure de jour; au démarrage, il est provisoire (relevé courant, borné à 2–6 kWp, 4 kWp la nuit) puis recalibré automatiquement après 60 minutes de jour mesurées.
- **Interface** : carte « Production solaire (toit Forge) » dans la vue d’ensemble, superposition ambre sur le profil énergétique (trait plein = mesuré, pointillé = reconstitué), page « Production solaire », section « Source photovoltaïque » dans Paramètres et annexe PDF facultative (`/api/invoices/{id}.pdf?pv=true`). Le PDF et le CSV de facturation par défaut restent inchangés.
- **API** : `GET /api/pv/live`, `GET /api/pv/summary`, `GET /api/pv/export.csv`, `POST /api/pv/backfill`, `POST /api/pv/recalibrate`, `POST /api/pv/import-csv`, `GET/PUT /api/settings`, `GET /api/live?pv=true`.
- **Ligne de commande** (dossier `backend`) : `python -m app.pv_backfill status|backfill|recalibrate|rebuild|import-csv FICHIER`.
- Les tests désactivent le collecteur (`ENERGY_PV_COLLECTOR=0`); aucune connexion réseau n’est faite pendant `pytest`.

## Configuration du site (broker MQTT et topics)

Aucune adresse de broker ni aucun topic réel ne figure dans le dépôt. Les collecteurs PV et eau lisent, par ordre de priorité : les valeurs enregistrées par un administrateur dans **Paramètres & tarifs → Sources (PV & Eau)** (table SQLite `app_settings`), puis les variables d’environnement documentées dans [`.env.example`](.env.example) (`ENERGY_MQTT_HOST`, `ENERGY_MQTT_PORT`, `ENERGY_PV_TOPIC`, `ENERGY_PV_ARRAY_INDEX`, `ENERGY_WATER_TOPIC`, `ENERGY_WATER_ARRAY_INDEX`, `ENERGY_WATER_JSON_KEYS`), puis des valeurs neutres (`campus/pv`, `campus/water`, hôte vide). **Hôte vide = collecteurs inactifs** (« Non configuré ») : aucune connexion, aucune boucle de reconnexion, aucune alerte « hors ligne ». Sur la Pi, `deploy/pi/run-forge.sh` lit ces variables depuis `~/.forge-energy/forge.env` (lignes `ENERGY_*=valeur`, jamais exécutées comme du shell).

## Préparer la future acquisition

La clé d’acquisition peut être fixée avec `ENERGY_INGEST_KEY`; sinon, le serveur utilise le secret généré dans `data/local-secret.txt`. Garder ce fichier privé. Une requête vers `/api/ingest` doit fournir l’en-tête `X-Ingest-Key` et le snapshot JSON de schéma 1. Les paramètres acceptent la session locale ou `X-Admin-Key`.

Le flow Node-RED fourni n’est pas modifié et ne pousse pas encore vers cette API. L’ajout d’une passerelle de transmission sera une étape séparée lorsque l’accès au Raspberry sera disponible. Aucun SSH ni accès matériel n’a été effectué.

Le mode acquisition affiche un état vide jusqu’à la réception de mesures réelles. Ne pas importer des mesures de démonstration comme des mesures réelles.

## Validation

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
cd frontend
npm ci
npm run build
```

41 tests passent lors de la livraison initiale : calculs physiques, intégration de repli, reset/rollover, données absentes, transitions de tarifs et de saisons, changements d’heure réels, révisions en cours de période, HT/TTC, agrégation, normalisation de production, snapshots de factures, sauvegarde et contrôles d’accès. Les tests des endpoints sont des intégrations de fonctions sans socket.

Le frontend passe la compilation TypeScript et la construction de production. Le PDF a été rendu et contrôlé sur ses deux pages.

**Limite de vérification :** l’environnement de construction interdit les connexions localhost et l’ouverture du fichier HTML dans le navigateur automatisé. Le lancement HTTP réel, les téléchargements via navigateur et le contrôle visuel desktop/mobile ne sont donc pas déclarés vérifiés. Après démarrage local, exécuter `powershell -File .\Verify-HTTP.ps1`, puis vérifier les sept écrans à 1440 px et 390 px de largeur.

## Prochaine étape

Voir **ROADMAP.md**. Avant toute exploitation contractuelle, obtenir la facture/contrat ENSAM, confirmer le fournisseur, la catégorie, les prix, les heures, les taxes et la politique d’imputation. Les pénalités restent indisponibles faute d’énergie réactive et de demande contractuelle vérifiées. Compensation réactive, consommation spécifique et retour sur investissement sont des extensions, pas des équipements dimensionnés.

Pour le Raspberry Pi, utiliser le frontend déjà compilé et FastAPI/SQLite. Une mise à disposition sur le réseau du laboratoire nécessitera une configuration d’accès adaptée, un reverse proxy et une stratégie de sauvegarde/rotation; la présente version demeure locale.
