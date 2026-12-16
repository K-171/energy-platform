# Feuille de route et architecture

## Fondations livrées

| Couche | Fichiers | Rôle |
|---|---|---|
| Mesures | `backend/app/models.py`, `store.py` | Schéma Node-RED, contrôles, SQLite, séparation demo/live |
| Calculs | `backend/app/engine.py` | Fonctions physiques et financières indépendantes |
| Analyse | `backend/app/analytics.py` | Index, agrégation, répartition, qualité et facturation versionnée |
| API locale | `backend/app/main.py` | Lecture, ingestion, paramètres, export et sécurité locale |
| PDF | `backend/app/pdf.py` | Facture figée avec sources et limites |
| Interface | `frontend/src/App.tsx`, `Settings.tsx`, `Chart.tsx` | Sept modules, graphiques SVG et états utilisateur |
| Tests | `backend/tests/` | Cas physiques, financiers, données et intégration des fonctions API |

## Base de données

- `readings` : mode, timestamp UTC, horodatage propre au bloc énergie, index import/export, P/Q/S, PF nullable, qualité, snapshot brut pour l’acquisition réelle. Clé unique source/timestamp; contrôle supplémentaire de doublon sur l’horodatage énergie.
- `tariff_versions` : version, date d’effet UTC unique, date de saisie et configuration JSON contenant prix, saisons, contrat, source, taxes et méthodes de charges. Append-only dans l’API.
- `invoices` : référence dérivée du contenu et rapport figé complet, avec versions et règles de temps employées.
- `events` : doublons et resets détectés à l’ingestion.

## Correspondance avec le flow fourni

Les champs `current_l1_a` à `current_l3_a`, `voltage_l1_l2_v` et autres tensions, `active_power_total_kw`, `reactive_power_total_kvar`, `apparent_power_total_kva`, `power_factor_total`, `frequency_hz`, `imported_energy_kwh` et `exported_energy_kwh` sont repris sans mise à l’échelle TC supplémentaire.

L’horodatage de référence de l’énergie est `block_status.energy.last_read_at`. Un bloc manquant ou périmé ne fournit aucune valeur exploitable pour le calcul. La demande `maximum_demand_kw` et son horodatage local non vérifié sont conservés dans le snapshot brut réel; ils ne servent pas de demande mensuelle contractuelle.

## Étape 1 : recette sur le laptop

1. Démarrer `Start-Platform.cmd` hors de l’environnement restreint de construction.
2. Exécuter `Verify-HTTP.ps1`.
3. Contrôler les sept modules sur desktop et mobile, les valeurs absentes, le mode réel vide, les quatre périodes, les dates libres, le téléchargement PDF/CSV et la sauvegarde.
4. Tester une nouvelle version tarifaire sur une base de démonstration et vérifier qu’une facture déjà figée conserve son ancien montant.

## Étape 2 : contrat et périmètre

Obtenir une facture récente ENSAM et le contrat : fournisseur, catégorie, dates d’effet, grilles HC/HPL/HP, saisons, taxes, prime souscrite, mesure de demande et règles de dépassement/PF. Ne pas activer les règles de cours sans correspondance contractuelle. Définir l’imputation des charges communes et identifier le départ réellement mesuré.

Si le contrat emploie une autre structure, ajouter une stratégie dans `engine.py`, ses champs validés dans `models.py`, son formulaire dans `Settings.tsx` et des tests fondés sur un exemple contractuel connu. La version actuelle implémente les charges d’énergie, les autres frais mensuels et le modèle facultatif de prime annuelle répartie sur 12 mois; elle n’est pas un catalogue exhaustif des contrats marocains.

## Étape 3 : acquisition réelle

Sur site : vérifier le modèle/firmware PM5110, les registres réellement supportés, les unités, les TC, le sens import/export et l’heure de l’instrument. Comparer les snapshots à l’afficheur avant de brancher la transmission HTTP authentifiée. Ne pas modifier le flow d’acquisition pendant la recette locale. Garder un enregistrement brut permettant un diagnostic.

## Étape 4 : hébergement Raspberry Pi

Installer les dépendances Python, copier l’interface compilée, créer un service systemd et une sauvegarde périodique SQLite. Mesurer les ressources sur le modèle réel du Pi. Définir la durée de conservation et la taille maximale du cache/historique. Revoir authentification, accès LAN et reverse proxy avant ouverture au laboratoire; le cookie local automatique de cette version n’est pas un système de comptes multi-utilisateurs.

## Extensions facultatives

- Énergie réactive et demande apparente contractuelle, seulement après validation matérielle; compléter le modèle des mesures et les entrées de facturation correspondantes.
- Quantités de production et normalisation de référence : SEC kWh/tonne ou kWh/pièce.
- Simulateur de compensation à partir du facteur de déplacement vérifié, étude harmonique/résonance séparée.
- Retour sur investissement à partir d’économies annuelles nettes et d’un coût d’investissement fourni.
- Audit transformateurs, câbles, pompes et éclairage avec données physiques réelles.

Production PV Huawei SUN2000 : suivie séparément via MQTT (voir README, section « Production photovoltaïque »), sans effet sur la facturation PM5110.
