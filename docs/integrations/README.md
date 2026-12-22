# Michito Integrations Catalog & External Services Runbook
*Document Version: 2.0 • Universal Architecture & Live Production Integrations • December 2026*

This directory houses official integration specifications, credential configurations, failure modes, and operational runbooks for all external services powering the Michito B2B Lead Intelligence Engine.

---

## 1. External Integrations Matrix

| Service | Category | Territory / Scope | Dev / Local | Staging (`michito-staging`) | Production (`michito-prod`) | Status | Documentation |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| **Admin Console v2 (`/admin`)** | Operations & 2FA | Global / Ops | `localhost:3000/admin` (Terminal OTP) | `.../admin` (SMTP 2FA) | `https://michito.app/admin` (SMTP 2FA) | **Live** | [ADMIN_OPERATOR_RUNBOOK.md](file:///Users/radsen/dev/chiketto/michito/docs/operations/ADMIN_OPERATOR_RUNBOOK.md) |
| **Cloud Run Jobs (4-Job Fleet)** | Batch & Scheduled Jobs | Global / Engine | Local CLI Entrypoints | 4 Cloud Run Jobs + 3 Schedulers | 4 Cloud Run Jobs + 3 Schedulers | **Live** | [cloud_run_jobs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/cloud_run_jobs.md) |
| **Wompi Gateway** | Payments & Checkout | Colombia 🇨🇴 (COP) | Sandbox / Direct Dev | Sandbox (Test Mode) | Live Commercial Gateway | **Live** | [wompi.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/wompi.md) |
| **AWS Mail Manager / SES** | Transactional SMTP & 2FA OTP | Global (`notificaciones@michito.app`) | Terminal log fallback | AWS SMTP (`STARTTLS :587`) | AWS SMTP (`STARTTLS :587`) | **Live** | [ADMIN_OPERATOR_RUNBOOK.md](file:///Users/radsen/dev/chiketto/michito/docs/operations/ADMIN_OPERATOR_RUNBOOK.md) |
| **Google Gemini Flash (`GLOBAL_AI_MODEL_ROUTER`)** | Brief Parsing, Relevance & Gate 2 Verifier | Global / Engine | `GEMINI_API_KEY` + BM25 fallback | Secret Manager + Failover Ladder | Secret Manager + Failover Ladder | **Live** | [watchdog.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/watchdog.md) |
| **Google Places API (New)** | Layer 3 Fallback & Phase C2 P0 Enricher | 🇨🇴 / 🇩🇴 / 🇪🇨 | Optional (OFF by default) | Free-tier capped (`30/day`, `900/mo`) | Free-tier capped (`$0` hard stop) | **Live (Gated)** | [ADMIN_OPERATOR_RUNBOOK.md](file:///Users/radsen/dev/chiketto/michito/docs/operations/ADMIN_OPERATOR_RUNBOOK.md) |
| **Google Cloud Pub/Sub** | Asynchronous Broker | Global / Engine | In-Memory / Emulator | `michito-orders-staging` | `michito-orders-prod` | **Live** | [pubsub.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/pubsub.md) |
| **Google Cloud Storage** | Deliverable Artifacts | Global / Multi-Region | Local Disk | `gs://michito-staging-deliverables` | `gs://michito-prod-deliverables` | **Live** | [gcs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/gcs.md) |
| **Michito Watchdog (Slack)** | Alerts, HITL & FX Margin Feed | Global / Ops | Console / Stdout | Live Webhooks (`[STAGING]`) | Live Webhooks (`[PROD]`) | **Live** | [watchdog.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/watchdog.md) |
| **SECOP II, Supersociedades & RUES** | Statutory Registries | Colombia 🇨🇴 | SODA API + Lakehouse | Live SODA + Monthly Refresher | Live SODA + Monthly Refresher | **Live** | [secop_colombia.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/secop_colombia.md) |
| **DGCP & DGII RNC Lakehouse** | Statutory Registries | Dominican Republic 🇩🇴 | 242k+ Lakehouse + API | Live DGCP + Monthly DGII ZIP | Live DGCP + Monthly DGII ZIP | **Live** | [cloud_run_jobs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/cloud_run_jobs.md) |
| **SERCOP, SuperCias & SRI RUC** | Statutory Registries | Ecuador 🇪🇨 | Portal API + Bulk SRI | Live API + Monthly Refresher | Live API + Monthly Refresher | **Live** | [cloud_run_jobs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/cloud_run_jobs.md) |
| **Stripe International Gateway** | Multi-Currency Payments | Global (`USD` / `DOP`) | Planned (Next Move 2) | Planned | Planned | **Next Sprint** | [international_payments.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/international_payments.md) |
| **Meta WhatsApp Cloud API** | Conversational Intake | Latin America | Local JSON simulation | Webhook (`/webhooks/whatsapp`) | Pending Meta Business Verification | **Backlog** | [whatsapp.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/whatsapp.md) |

---

## 2. Standard Integration Architecture Principles

1. **Clean Architecture Ports & Adapters:** Every external SDK or network client sits behind an application port in `backend/src/application/ports/` (`PaymentGatewayPort`, `OrderQueuePort`, `StoragePort`, `AlertDispatcherPort`).
2. **Fail-Closed Accuracy & Zero Hallucinations:** AI verification and enrichment stages are strictly fail-closed; if models or registries degrade, Michito holds orders at `$0` (`pending_hitl_review`) rather than shipping unverified leads.
3. **Observability via Watchdog:** Operational failures, Admin 2FA lockouts, HITL quality anomalies, and free-tier quota ceilings immediately notify Slack with direct deep links to `/admin`.
4. **Zero Hardcoded Secrets:** All Staging and Production credentials live in GCP Secret Manager (`SECRET_NAME:latest`), while non-secret runtime configs follow the standardized 10-section `.env.example` / `.env.local` / `.env.stg` / `.env.prod` layout.

---

## 3. Directory Index

- [ADMIN_OPERATOR_RUNBOOK.md](file:///Users/radsen/dev/chiketto/michito/docs/operations/ADMIN_OPERATOR_RUNBOOK.md) — Admin Console v2 (`/admin`) 2FA login, Orders/Margins, HITL Queue, Lakehouse Enricher QA, and all 28 Live Controls.
- [cloud_run_jobs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/cloud_run_jobs.md) — All 4 decoupled Cloud Run Jobs (`batch-worker`, `open-registry-refresher`, `cache-prewarmer`, `lakehouse-enricher`) and scheduler setup scripts.
- [watchdog.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/watchdog.md) — Watchdog Slack channels, Phase C2 P1 escalation cards, Admin 2FA alerts, and TRM-normalized FX margins.
- [wompi.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/wompi.md) — Wompi Sandbox & Live testing, PSE/Cards/Bancolombia flows, and SHA-256 webhook verification.
- [pubsub.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/pubsub.md) — Pub/Sub push subscription topology, ack deadlines, and retry policies.
- [gcs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/gcs.md) — Google Cloud Storage hierarchy, signed downloads, and deliverable naming conventions.
- [secop_colombia.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/secop_colombia.md) — Colombia 🇨🇴 SECOP II / SODA API configuration, caching, and rate limiting.
- [international_payments.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/international_payments.md) — Planned technical architecture for `StripePaymentGatewayAdapter` alongside Wompi.
- [whatsapp.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/whatsapp.md) — Meta WhatsApp Cloud API webhook verification and conversational RFQ intake.
