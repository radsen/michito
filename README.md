# Michito (導人) — B2B Lead Intelligence Engine
### High-Precision Prospecting, Official Corporate Registries & Decision-Maker Discovery
*Live in Production at `https://michito.app` • A Chiketto Technologies S.A.S. Product (`chiketto.co`)*

---

## What is Michito?

**Michito (導人 / 道途)** — derived from the Japanese *Michibiku* ("to guide, to lead, to show the path") — is an enterprise B2B Lead Intelligence and Prospecting Engine built for high-precision sales and supplier sourcing across **Colombia 🇨🇴**, **Dominican Republic 🇩🇴**, and **Ecuador 🇪🇨**.

Global scraping databases (Apollo.io, ZoomInfo, Lusha) suffer from high error and bounce rates across Latin America due to stale profiles and poor coverage of middle-market contractors. Traditional chamber dumps sell static contact lists with generic legal mailboxes (`notificacionesjudiciales@...`) and zero verification.

**Michito bridges this gap through the Michito Intent Engine:**
1. **Official Government Registries Ground Truth:** Combines audited statutory datasets (`SECOP II`, `Supersociedades`, `RUES` in 🇨🇴; `DGCP` + `242,111`-company `DGII RNC` Lakehouse in 🇩🇴; `SERCOP`, `SuperCias`, `SRI` in 🇪🇨).
2. **Closed-Loop AI Relevance & Zero-Hallucination Enrichment:** `GLOBAL_AI_MODEL_ROUTER` (Gemini Flash with automatic failover) verifies every candidate against the buyer's brief; a nightly 3-Gate Lakehouse Enricher verifies domains and contacts with hard HTML proof and fail-closed AI verification — never inventing data.
3. **Multi-Step Deliverability Verification:** Analyzes corporate DNS MX configurations and runs direct socket-level SMTP handshakes (`RCPT TO`) alongside safe Google X-Ray decision-maker links (zero LinkedIn bots or scraping).
4. **Decoupled Serverless Fleet (`$0` Idle Compute):** Cloud Run API (`michito-api`), React 18 SPA (`michito-web`), on-demand `michito-batch-worker`, and 3 autonomous Cloud Scheduler jobs (Monthly Open-Registry Refresher, Nightly Cache Pre-Warmer, Nightly 3-Gate Enricher).
5. **Standalone Admin Console v2 (`/admin`):** Dark operations console protected by **Option A 2FA** (allowlisted email + passphrase + 6-digit SMTP OTP via `notificaciones@michito.app` + signed `HttpOnly; SameSite=Strict` cookie) with Orders & TRM-normalized COP margins, HITL Review Queue, Lakehouse Enrichment Auditor, and 28 hot-reloadable Live Engine Controls.

---

## Monorepo Architecture Overview

```
michito/
├── backend/                       # Python Engine, FastAPI API & Cloud Run Job Workers
│   ├── src/
│   │   ├── domain/                # Pure Business Entities, Pricing Catalog & Relational Taxonomy
│   │   ├── application/           # Ports, Use Cases, AI Router, Enricher, Admin Auth, Runtime Settings
│   │   ├── adapters/              # Registries (CO/DO/EC), PostgreSQL/SQLite, Payments, Watchdog, Verifiers
│   │   ├── entrypoints/           # FastAPI API & 4 Cloud Run Job entrypoints (workers/)
│   │   └── config.py              # Environment configuration loader
│   ├── scripts/                   # Open-registry ingestion, migrations & batch utilities
│   ├── tests/                     # 430 automated backend tests (422 deploy-gate + 8 admin suite)
│   ├── Dockerfile                 # Multi-stage production container image
│   └── generate_prospects.py      # CLI runner for local batch generation
├── clients/
│   ├── web/                       # React 18 + Redux Toolkit SPA (Public Portal + Standalone /admin)
│   │   ├── src/                   # Components, admin/, slices, RTK Query API, ES/EN locales
│   │   └── e2e/                   # Playwright E2E specs (including e2e/admin-console.spec.ts)
│   └── whatsapp/                  # WhatsApp Business Cloud API Bot Service (post-Meta verification)
├── scripts/                       # Cloud Scheduler setup scripts (refresher, prewarmer, enricher) & rerun_order.sh
├── docs/                          # Roadmap, Operations Runbook, Integrations & Financial Model
├── deploy.sh                      # Quality-gated Staging & Production deployment script
├── .env.example                   # Standardized 10-section environment template
└── README.md                      # Primary project documentation
```

---

## Commercial Pricing Model (Live Production)

Minimum order floor: **25 leads** (`min_order_leads = 25`), preventing micro-order gateway fee drag and courtesy farming. Pay-as-you-go with **zero recurring subscriptions** and fair downward adjustment when verified yield is below requested volume.

| Lead Tier | 🇨🇴 Colombia (`COP` + 19% IVA) | 🇩🇴 Dominican Rep. (`DOP` + 18% ITBIS) | 🇪🇨 Ecuador / Multi (`USD`) | Included Intelligence |
| :--- | :---: | :---: | :---: | :--- |
| **Tier 1: Qualified Account** | **$1,500 COP** | **25 DOP** | **$0.38 USD** | Verified Tax ID (NIT/RNC/RUC), active legal name, city, CIIU sector, audited revenue bracket, website status, and 1-click Google X-Ray query. |
| **Tier 2: Decision-Maker Contact** | **$6,200 COP** | **100 DOP** | **$1.55 USD** | Everything in Tier 1 + verified C-Level/VP contact, direct phone/WhatsApp, 0-bounce MX-verified corporate email, and 5-touch outreach cadence. |
| **Tier 3: Underwritten Dossier** | **$15,000 COP** | **250 DOP** | **$3.75 USD** | Everything in Tier 2 + audited NIIF/IFRS EBITDA & margin analysis, procurement history, litigation screening (Rama Judicial / BDME), and Executive PDF Dossier. |

*Progressive volume discounts apply automatically on subtotals: **50+ leads (5% off)**, **100+ (10% off)**, **250+ (18% off)**, **500+ (25% off)**, and **1,000+ (32% off)**.*

---

## Documentation Index

| Document | Audience & Purpose |
| :--- | :--- |
| [docs/ROADMAP.md](file:///Users/radsen/dev/chiketto/michito/docs/ROADMAP.md) | Live Production status, active Next Moves queue, and shipped milestones archive. |
| [docs/operations/ADMIN_OPERATOR_RUNBOOK.md](file:///Users/radsen/dev/chiketto/michito/docs/operations/ADMIN_OPERATOR_RUNBOOK.md) | Operator manual for `https://michito.app/admin` (Option A 2FA, Orders/Margins, HITL Queue, Lakehouse QA, all 28 Live Controls, P1 Slack playbooks). |
| [docs/integrations/README.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/README.md) | Master catalog of all external integrations (Wompi, AWS SES, Gemini Flash, Google Places, Pub/Sub, GCS, Registries). |
| [docs/integrations/cloud_run_jobs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/cloud_run_jobs.md) | Architecture and CLI runbook for all 4 Cloud Run Jobs and 3 Cloud Scheduler cron triggers. |
| [docs/integrations/watchdog.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/watchdog.md) | Slack Watchdog channels, exception-only HITL alerts, Phase C2 P1 escalations, and TRM-normalized FX margins. |
| [docs/staging_infrastructure_runbook.md](file:///Users/radsen/dev/chiketto/michito/docs/staging_infrastructure_runbook.md) | Full GCP provisioning, Secret Manager, IAM, Cloud SQL, and Production cutover playbook. |
| [docs/strategy/financial_model_unit_economics.md](file:///Users/radsen/dev/chiketto/michito/docs/strategy/financial_model_unit_economics.md) | Unit economics, live Dec 2026 Production opex calibration, breakeven sensitivity, and Tinkko partnership models. |
| [docs/staging_human_test_scenarios.md](file:///Users/radsen/dev/chiketto/michito/docs/staging_human_test_scenarios.md) | End-to-end human QA checklists for Staging validation. |

---

## Environment Configuration

All `.env.*` files (`.env.example`, `.env.local`, `.env.stg`, `.env.prod`) share an identical 10-section canonical layout loaded by `backend/src/config.py`:

```bash
cp .env.example .env.local
```

> **Security:** `.env`, `.env.local`, `.env.stg`, `.env.prod`, and local `*.db` files are strictly `.gitignore`d. In Staging and Production, all sensitive credentials (`DATABASE_URL`, `ADMIN_API_KEY`, `ADMIN_SESSION_SECRET`, `SMTP_PASSWORD`, `WOMPI_*`, `GEMINI_API_KEY`, `GOOGLE_PLACES_API_KEY`, `*_WEBHOOK_URL`, `SECOP_APP_TOKEN`, `DGCP_API_KEY`) are mounted exclusively from **Google Secret Manager**.

---

## Quick Start: Local Development

```bash
# One-command full local stack (API :8000, Web :3000, Emulators, Worker)
make dev
# or: ./start_dev_env.sh
# Stop anytime: ./start_dev_env.sh --stop
```

Or run services individually:
```bash
make install      # Install Python venv + Node dependencies
make dev-api      # FastAPI Backend at http://localhost:8000 (/docs)
make dev-web      # Vite React SPA at http://localhost:3000 (/admin for Ops Console)
make dev-worker   # Local asynchronous order worker daemon
```

*Local Admin Console 2FA Note:* When `SMTP_HOST` is blank in `.env.local`, requesting a login OTP at `http://localhost:3000/admin` prints the 6-digit code directly to the local FastAPI terminal logs.

---

## Automated Quality Gate & Testing Suite

`deploy.sh` enforces a strict pre-deploy automated quality gate before pushing to Staging or Production:

```bash
# Deploy-gate backend suite (422 tests: unit, integration, e2e)
PYTHONPATH=backend ALLOW_STATUTORY_FALLBACK=true TESTING=1 venv/bin/pytest backend/tests/unit backend/tests/integration backend/tests/e2e -q

# Full backend suite including top-level Admin Console API & 2FA tests (430 tests)
PYTHONPATH=backend ALLOW_STATUTORY_FALLBACK=true TESTING=1 venv/bin/pytest backend/tests -q

# Frontend TypeScript + Vite production build check
cd clients/web && npm run build

# Playwright Admin Console E2E suite (6 browser tests)
cd clients/web && npx playwright test e2e/admin-console.spec.ts
```

---

## Staging & Production Deployment

```bash
# Deploy Backend API, Batch Worker Job & Web SPA (runs 422-test quality gate first)
./deploy.sh staging all   # Staging (michito-staging)
./deploy.sh prod all      # Production (michito-prod / https://michito.app)

# Configure / update autonomous Cloud Run Job schedulers
./scripts/setup_registry_refresher_scheduler.sh prod   # Monthly 1st 01:00 COT
./scripts/setup_prewarm_scheduler.sh prod              # Daily 02:00 COT
./scripts/setup_enricher_scheduler.sh prod             # Daily 03:00 COT
```

---

## Legal, Compliance & Privacy

- **Habeas Data Compliance (Ley 1581 de 2012):** All corporate entities originate from statutory transparency registries (**Ley 1712 de 2014**) and public administrative portals. Operators can permanently enforce channel or company opt-outs (`suppressed_opt_out`) from `/admin`, preserved across all future registry refreshes.
- **Zero-Scraping Policy:** Michito never runs headless bots against LinkedIn or social platforms. Decision-maker discovery uses compliant Google X-Ray search links opened by authenticated human buyers.

---
*Copyright 2026 Chiketto Technologies S.A.S. • Medellín & Bogotá, Colombia • All Rights Reserved.*
