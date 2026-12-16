# Forge Énergie

**A local-first industrial Energy Management System that runs on a single Raspberry Pi 4.** It turns a Schneider PowerLogic PM5110 meter into exact ONEE time-of-use billing, engineering analytics, photovoltaic and water telemetry, physics-backed AI forecasts and automated alerts, with no cloud account and no heavy ML stack.

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](backend/requirements.txt)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](backend/app/main.py)
[![React 18 · TypeScript](https://img.shields.io/badge/React%2018-TypeScript-3178C6?logo=react&logoColor=white)](frontend/package.json)
[![SQLite (WAL)](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)](backend/app/store.py)
[![Raspberry Pi 4](https://img.shields.io/badge/Raspberry%20Pi-4-A22846?logo=raspberrypi&logoColor=white)](deploy/pi/README.md)
[![Tests: 331 passing](https://img.shields.io/badge/tests-331%20passing-2E7D32)](#deep-dive-reference)

**[Features](#features)** · **[Architecture](#architecture)** · **[Screenshots](#screenshots)** · **[Quick Start](#quick-start)** · **[Configuration](#site-configuration)** · **[API](#deep-dive-reference)**

> [!NOTE]
> The web interface is in **French**: it was built for the Forge & Foundry workshop of ENSAM Meknès, Morocco. This documentation, the code, its comments and the API are written so that international readers can follow them.

![Forge Énergie overview: grouped sidebar, KPI cards, live electricity, solar, water and alert tiles, and the rooftop PV card](docs/screenshots/overview.png)

<sub>All screenshots show **synthetic demonstration data** (electrical, PV and water) with fictitious tariffs and placeholder MQTT names (`mqtt.example.local`, `campus/pv`, `campus/water`). No real site data or infrastructure appears. A fresh clone starts with both MQTT collectors idle (« Non configuré ») until a broker is configured.</sub>

---

## Features

| Layer | What it does |
|---|---|
| **Metering & billing** | Ingests Schneider PowerLogic **PM5110** snapshots pushed by a Node-RED bridge (Modbus RTU). Bills from the meter's **energy index** using exact `Decimal` arithmetic (`ROUND_HALF_UP`, 0.01 MAD per line) across ONEE time-of-use periods **HC / HPL / HP**, with seasonal schedules and **versioned, immutable tariffs**. Invoices are **frozen** with their tariff versions and exported as PDF or CSV. Civil time follows `Africa/Casablanca` from the pinned `tzdata` package (DST included), and each invoice records its `tzdata` version. |
| **Engineering analytics** *(Wave 1)* | Three-phase **unbalance** (NEMA), reactive energy and ONEE **cos φ** audit with capacitor-bank sizing, including a **capacitive `Q < 0` safety rule**: no capacitors are recommended when the load is already capacitive. Also: 10-minute **load-duration curve** with the cost-optimal **subscribed power `P_s`**, a **BESS replay and load-shifting simulator**, **ISO 50001** CUSUM with an EnPI activity journal, and Raspberry Pi hardware health. |
| **Physics-backed AI & solar** *(Wave 2 / 2.1)* | **48-hour load and PV forecasts** driven by Open-Meteo irradiance and calibrated against the measured inverter (a ridge model is kept only if it beats the physical model out-of-sample). **Anomaly detection** for a sparse workshop: phantom loads, surges and reactive drift, judged against active-hour baselines. **PV inverter fleet health** with soiling tracking. Deterministic **k-means++ NILM-lite** machine-regime disaggregation. All of it is pure Python, with no NumPy, scikit-learn or GPU. |
| **Water, alerts & UX** *(Wave 3 / 3.1)* | **Subscribe-only MQTT 3.1.1 collectors** in the standard library for PV and water flowmeters: they never publish to the campus broker. **Night-time leak and burst watchdog** with Minimum Night Flow (**MNF**) tracking. Unified **Alert Center** with optional **Telegram / HMAC-signed webhook** push, which is **off by default** and SSRF-protected (HTTPS only; private, loopback and link-local targets refused). A **10-view grouped, tabbed React UI** with deep links. |

Built to be honest about its data: missing intervals stay `null` and are never filled in, estimates are labelled with their provenance, and totals are flagged **partial** whenever coverage is incomplete.

---

## Architecture

```mermaid
flowchart LR
    subgraph FIELD["Field layer"]
        PM["Schneider PM5110<br/>(Modbus RTU)"]
        NR["Node-RED bridge"]
        BROKER["Campus MQTT broker<br/>(read-only subscribe)"]
    end

    subgraph EDGE["Edge server · Raspberry Pi 4 (~77 MB RAM)"]
        API["FastAPI<br/>POST /api/ingest"]
        COL["PV & water collectors<br/>(MQTT 3.1.1, stdlib)"]
        DB[("SQLite (WAL)")]
        BILL["Billing & PDF"]
        ENG["Engineering & BESS"]
        AI["AI / ML worker"]
        WATCH["Water watchdog &<br/>alert dispatcher"]
    end

    subgraph CLIENT["Client layer"]
        SPA["React + TypeScript SPA<br/>10 grouped views · live polling"]
        PREVIEW["Offline portable preview<br/>(single HTML file)"]
        PUSH["Telegram / webhook push<br/>(optional, off by default)"]
    end

    PM --> NR
    NR -- "JSON snapshot" --> API
    BROKER -. "subscribe only" .-> COL
    API --> DB
    COL --> DB
    DB --> BILL
    DB --> ENG
    DB --> AI
    DB --> WATCH
    BILL --> SPA
    ENG --> SPA
    AI --> SPA
    WATCH --> SPA
    WATCH -. "HTTPS" .-> PUSH
    BILL -. "captured reports" .-> PREVIEW
```

- **One process, one file.** FastAPI serves the compiled SPA and the REST API. Every module reads and writes the same SQLite database in WAL mode, so readers never block the one-minute ingestion writes.
- **Background workers are optional.** The AI worker, both MQTT collectors and the alert dispatcher can each be disabled with an `ENERGY_*` flag. The test suite runs with all of them off and opens no network connection.
- **PV never touches billing.** The rooftop inverter injects *upstream* of the PM5110, so PV production is shown next to the bill (coverage, avoided cost, CO₂) and is never added to or subtracted from metered consumption.

---

## Screenshots

<table>
  <tr>
    <td width="50%"><a href="docs/screenshots/solar.png"><img src="docs/screenshots/solar.png" alt="Solar production: measured PV profile and inverter health against the campus fleet"></a></td>
    <td width="50%"><a href="docs/screenshots/water.png"><img src="docs/screenshots/water.png" alt="Water and leaks: live flowmeter, night-leak watchdog and volume history"></a></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Solar production</b>: measured PV profile, live inverter output benchmarked against the campus fleet, and the calibrated <code>k_eff</code>.</sub></td>
    <td align="center"><sub><b>Water & leaks</b>: live flowmeter on a read-only MQTT subscription, night-leak watchdog, and hourly volumes with a past leak episode flagged in red.</sub></td>
  </tr>
  <tr>
    <td width="50%"><a href="docs/screenshots/electrical.png"><img src="docs/screenshots/electrical.png" alt="Electrical supervision: power quality and cos φ compensation"></a></td>
    <td width="50%"><a href="docs/screenshots/optimization.png"><img src="docs/screenshots/optimization.png" alt="Optimisation: load-duration curve and optimal subscribed power"></a></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Electrical supervision</b>: ONEE-weighted cos φ, reactive energy, capacitor-bank sizing and explicit « non mesuré » flags for registers the acquisition does not poll.</sub></td>
    <td align="center"><sub><b>Optimisation</b>: 10-minute load-duration curve, top-10 demand peaks colour-coded by tariff period, and the cost-optimal subscribed power.</sub></td>
  </tr>
  <tr>
    <td width="50%"><a href="docs/screenshots/intelligence.png"><img src="docs/screenshots/intelligence.png" alt="Intelligence IA: 48-hour load and PV forecast"></a></td>
    <td width="50%"><a href="docs/screenshots/invoice.png"><img src="docs/screenshots/invoice.png" alt="Energy invoice: index reconciliation and ONEE time-of-use breakdown"></a></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Intelligence IA</b>: 48-hour workshop load and PV forecast over ONEE peak hours, with a ridge model kept only because it beat the physical model out-of-sample, and recommended solar slots.</sub></td>
    <td align="center"><sub><b>Energy invoice</b>: index reconciliation, HC / HP / HPL breakdown with tariff versions, and a frozen, downloadable PDF.</sub></td>
  </tr>
</table>

---

## Quick Start

### 1. Instant offline preview (zero install)

Open **[`Forge-Energie-Preview.html`](Forge-Energie-Preview.html)** in any browser. This single self-contained file embeds the UI with four periods (today, 7 days, this month, 60 days) captured from the real Python engine on synthetic data, plus genuine PDF exports. Its data is frozen: custom dates, settings, the AI, PV and water pages, and alerts need the server.

### 2. Run locally (Windows / Linux / macOS)

**Windows:** double-click **`Start-Platform.cmd`**. On first run it creates a Python environment, installs dependencies, builds the frontend if Node.js is present, starts the server in the background and opens <http://127.0.0.1:8088>. To stop it, run `powershell -File .\Stop-Platform.ps1`.

**Any platform:** requires Python 3.11+, plus Node.js 20.19+ once to build the UI (`frontend/dist/` is not committed).

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r backend/requirements.txt
(cd frontend && npm ci && npm run build)
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8088 --loop asyncio --http h11
```

The server listens on loopback only. The **acquisition** (`live`) source stays empty until real snapshots arrive. The deterministic 60-day **demo** source (`mode=demo` on the API) is kept strictly separate, and demo data must never be imported as real measurements.

### Site configuration

No broker address or real topic is committed. The PV and water collectors resolve their settings in this order:

1. **`Paramètres & tarifs → Sources (PV & Eau)`**: values saved by an administrator in the SQLite `app_settings` table always win.
2. **Environment variables**, documented in [`.env.example`](.env.example): `ENERGY_MQTT_HOST`, `ENERGY_MQTT_PORT`, `ENERGY_PV_TOPIC`, `ENERGY_PV_ARRAY_INDEX`, `ENERGY_WATER_TOPIC`, `ENERGY_WATER_ARRAY_INDEX`, `ENERGY_WATER_JSON_KEYS`. On the Pi, `deploy/pi/run-forge.sh` reads them from `~/.forge-energy/forge.env`, accepting only `ENERGY_*=value` lines and never executing the file as shell.
3. **Neutral defaults** (`campus/pv`, `campus/water`, empty host). An **empty host keeps both collectors idle** (« Non configuré »): no socket, no reconnect loop, no « offline » alert.

Background workers can be switched off individually with `ENERGY_PV_COLLECTOR=0`, `ENERGY_WATER_COLLECTOR=0`, `ENERGY_ALERT_DISPATCHER=0` and `ENERGY_AI_WORKER=0`. `ENERGY_DATA_DIR` relocates the database and the local secret.

### Raspberry Pi production deployment

On the Pi, Forge Énergie runs as the `forge-energy.service` systemd unit behind the `run-forge.sh` launcher. Node-RED posts PM5110 snapshots to `http://127.0.0.1:8088/api/ingest` over loopback with an `X-Ingest-Key`, and a laptop views the dashboard through an SSH port forward. Each release wave ships as a ZIP plus an idempotent installer. The installer:

- backs up first and fingerprints billing results;
- checks latency, memory and bit-for-bit parity;
- rolls back automatically on any failed check.

Full procedure: **[`deploy/pi/README.md`](deploy/pi/README.md)**.

---

## Deep-dive reference

<details>
<summary><b>Engineering & billing conventions</b></summary>

<br>

- **Units.** kW = active power, kWh = energy, kvar / kvarh = reactive, kVA = apparent, MAD = currency.
- **Index reconciliation.** Energy comes from differences in the meter's energy index, timestamped by `block_status.energy.last_read_at` rather than by snapshot assembly time. The UI shows **known energy**, **allocated energy** and **unallocated energy** separately.
- **Gaps are never invented.** Intervals longer than 120 s remain known by index difference but are excluded from tariff allocation. No load profile is invented to fill them, and missing series points stay `null` instead of becoming zero.
- **Boundary proration.** A short interval that crosses a tariff or report boundary without an exact index is prorated over time and explicitly flagged as estimated.
- **Decreasing indexes** never produce negative consumption. A tested rollover function exists, but no rollover is assumed in real acquisition.
- **Implausible jumps are quarantined.** A jump whose average power exceeds ten times the larger endpoint power plus 10 kW is set aside and reported.
- **Money.** `Decimal` throughout, rounded `ROUND_HALF_UP` to 0.01 MAD per line, both before tax (HT) and for VAT (TVA). An invoice without full coverage, or with unallocated energy, shows a **partial** total. Monthly fixed charges are prorated by civil-month fraction, accounting for month length and DST.
- **Not used for billing:** instantaneous power factor and historical demand. No extra CT ratio is applied; the PM5110 configuration must be verified on site.
- **cos φ and the capacitive rule.** cos φ is weighted the ONEE way, from active and reactive energy over active hours. When capacitive energy dominates (`Q < 0`), the audit **refuses** to size a capacitor bank, because added capacitance would worsen the phase shift.
- **PV non-interference.** The inverter injects upstream of the PM5110, so PV is reported beside the bill and never netted against it. Each PV row carries its provenance (`mqtt_live`, `imported_real` or `estimated_openmeteo`). A measurement always replaces an estimate, and an estimate never replaces a measurement.
- **Legal time.** Timestamps are stored in UTC. Rules for `Africa/Casablanca` come from the pinned `tzdata` Python package, not the host OS. `/api/calendar` ships the same rules to the browser so both sides agree, and frozen invoices record their `tzdata` version.

</details>

<details>
<summary><b>REST API reference</b></summary>

<br>

Common filters: `mode=demo|live`, `start_date=YYYY-MM-DD` and `end_date=YYYY-MM-DD`. Dates are inclusive civil dates, reports return a UTC `[start, end)` window capped at *now*, and a period is at most 93 days. Write routes require the local admin session cookie or `X-Admin-Key`.

| Domain | Method | Route | Purpose |
|---|---|---|---|
| **Core** | GET | `/api/health` · `/api/calendar` | Service status · civil-time rules and `tzdata` version |
| | POST | `/api/session` | Local admin session (HttpOnly, SameSite=Strict cookie) |
| | GET | `/api/dashboard` · `/api/live` · `/api/report` | Snapshot + KPIs · live state · computed report |
| | POST | `/api/ingest` | Authenticated Node-RED snapshot (`X-Ingest-Key`, schema 1) |
| **Billing** | GET / POST | `/api/tariffs` | Tariff history / new immutable tariff version |
| | POST | `/api/invoices` | Freeze an invoice |
| | GET | `/api/invoices/{id}.pdf` | Download the frozen PDF (`?pv=true` adds the PV annex) |
| | GET | `/api/export.csv` · `/api/backup` | Aggregated CSV · consistent SQLite copy |
| | POST | `/api/optimize/shift` · `/api/optimize/compensation` · `/api/optimize/subscribed-power` · `/api/compare` | Load shifting · reactive compensation · subscribed power · like-for-like comparison |
| | GET / POST / DELETE | `/api/activities` | Activity journal (EnPI normalisation) |
| **PV** | GET | `/api/pv/live` · `/api/pv/summary` · `/api/pv/export.csv` | Live inverter · period summary · CSV |
| | POST | `/api/pv/backfill` · `/api/pv/recalibrate` · `/api/pv/import-csv` | Open-Meteo reconstruction · recalibrate `k_eff` · import real history |
| **Engineering** *(Wave 1)* | GET | `/api/engineering/power-quality` · `/api/engineering/demand-contract` · `/api/engineering/cusum` | Unbalance and cos φ · load-duration curve and optimal `P_s` · ISO 50001 CUSUM |
| | POST | `/api/engineering/simulate-bess` | BESS replay on measured load |
| | GET / PUT | `/api/engineering/settings` | Engineering assumptions |
| | GET | `/api/system/health` | Raspberry Pi hardware health |
| **AI** *(Wave 2)* | GET | `/api/ai/status` · `/api/ai/forecast` · `/api/ai/anomalies` · `/api/ai/pv-health` · `/api/ai/regimes` · `/api/ai/brief` | Worker status · 48 h forecast · anomalies · fleet health and soiling · NILM-lite regimes · audit brief |
| | POST / PUT | `/api/ai/recompute` · `/api/ai/anomalies/{id}/ack` · `/api/ai/regimes/labels` | Recompute now · acknowledge · rename regimes |
| | GET / PUT | `/api/ai/settings` | AI settings |
| **Water & alerts** *(Wave 3)* | GET | `/api/water/live` · `/api/water/history` | Flowmeter state and leak / burst watchdog · volumes, peaks, nightly MNF and leak episodes (1–60 days) |
| | GET / PUT | `/api/water/settings` | Water source and thresholds |
| | GET | `/api/alerts` · `/api/alerts/dispatches` | Unified alert feed · push delivery log |
| | POST | `/api/alerts/{fingerprint}/ack` · `/api/alerts/test` | Acknowledge · send a test push |
| | GET / PUT | `/api/alerts/settings` · `/api/settings` | Push settings (secrets never returned) · PV and site settings |

</details>

<details>
<summary><b>Repository structure</b></summary>

<br>

```text
energy-platform/
├── backend/
│   ├── app/
│   │   ├── main.py            # FastAPI routes, static SPA, worker lifecycle
│   │   ├── store.py           # SQLite (WAL) schema, ingestion, demo seed
│   │   ├── engine.py          # Index-based Decimal billing engine
│   │   ├── analytics.py       # Reports, coverage, heatmaps, tariff simulation
│   │   ├── pdf.py             # Frozen invoice PDFs (ReportLab)
│   │   ├── engineering.py     # Wave 1: power quality, demand contract, BESS, CUSUM, Pi health
│   │   ├── ml_engine.py       # Wave 2: forecasts, anomalies, PV health, NILM-lite, brief
│   │   ├── pv.py · pv_mqtt.py · pv_backfill.py   # PV storage, subscribe-only collector, Open-Meteo backfill
│   │   ├── water_mqtt.py      # Wave 3: water collector, leak/burst watchdog, MNF
│   │   ├── alerts.py          # Wave 3: unified alerts, Telegram/webhook dispatcher
│   │   └── site_defaults.py   # ENERGY_* environment fallbacks for site settings
│   └── tests/                 # pytest suite (no sockets, no network)
├── frontend/
│   ├── src/                   # React 18 + TypeScript views, models and styles
│   └── tests/                 # node --test suites for the pure UI models
├── deploy/pi/                 # Pi launcher, systemd service, per-wave installers with rollback
├── lab/                       # Node-RED lab bridge flow and helper script
├── sources/                   # Original Node-RED PM5110 monitoring flow and its requirements
├── Forge-Energie-Preview.html # Self-contained offline preview
├── build_preview.py           # Regenerates the preview from the compiled UI
├── Start-Platform.cmd / .ps1  # Windows one-click launcher (+ Stop-Platform.ps1)
└── .env.example               # Documented site configuration
```

</details>

<details>
<summary><b>Testing & verification</b></summary>

<br>

```bash
# Backend: 279 tests (billing, DST, tariffs, ingestion, PDF, engineering, AI, PV, water, alerts, security)
python -m pytest backend/tests -q

# Frontend: type-check and production build, then 52 tests on the pure UI models
cd frontend
npm ci
npm run build
npm test
```

**331 tests in total** (279 backend + 52 frontend). The backend suite disables every background worker and opens no socket or network connection, and the `site_defaults` tests check that an unconfigured collector never connects. To regenerate the offline preview from a clean demo database, run `npm run build` in `frontend`, then `python build_preview.py` with `ENERGY_DATA_DIR` pointing at an empty folder.

</details>

---

<sub>Forge Énergie, the Prof. Hafiane project, built for the Forge & Foundry department of ENSAM Meknès. See [`ROADMAP.md`](ROADMAP.md) for next steps. Contract prices, schedules and taxes must be confirmed against the real ONEE contract before any contractual use.</sub>
