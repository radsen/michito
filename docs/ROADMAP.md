# Michito (導人) — Active Engineering Roadmap & Sprint Plan

*Last Updated: December 22, 2026 • Owner: Chiketto Technologies S.A.S.*

---

## 1. Live Production Status (`https://michito.app`)

Michito v2.0 is **deployed, verified end-to-end, and serving real traffic in Production (`michito-prod`)**:

| Subsystem | Production Status | Key Details |
| :--- | :--- | :--- |
| **Web Portal & Brand** | **LIVE** | `https://michito.app` (Cloud Run `michito-web`, SSL active, tuxedo cat logo & favicons, provider-agnostic checkout UI) |
| **Backend API & Worker** | **LIVE** | `michito-api` + decoupled `michito-batch-worker` via Pub/Sub, `414/414` automated tests passing |
| **Payments** | **LIVE** | Live Wompi gateway + cryptographic SHA-256 webhook (`POST /api/v1/webhooks/wompi` verified `200 OK`), `min_order_leads = 25`, 30-day courtesy anti-farming cap |
| **Transactional Email** | **LIVE** | AWS Mail Manager / SES (`notificaciones@michito.app`, `STARTTLS :587`, `SMTP_PASSWORD` in GCP Secret Manager) |
| **Multi-Country Engine** | **LIVE** | 🇨🇴 Colombia (`SECOP II` + `Supersociedades` + `RUES`), 🇩🇴 Dominican Republic (`DGCP` + `242,111` `DGII RNC` Lakehouse), 🇪🇨 Ecuador (`SERCOP` + `SuperCias`), plus `no_website_only` mode & balanced `Nacional` city splits |
| **AI Verification & HITL** | **LIVE** | Gemini Flash (`GLOBAL_AI_MODEL_ROUTER` with automatic 429/timeout failover), closed-loop relevance reviewer, exception-only HITL Slack alerts + currency-converted profitability feed |
| **Nightly Flywheel** | **LIVE** | 2:00 AM `America/Bogota` registry cache pre-warmer + 3:00 AM 3-Gate verified Lakehouse enricher (`michito-nightly-enricher-prod`, 100% verified precision) |

---

## 2. Schedule Overview

- **Dec 14 – Dec 18, 2026 (Next Week):** Engineering focus shifts to **Hat-Trick** fixes. Michito runs autonomously in Production (monitor Wompi payout dispersion into Chiketto SAS's Bancolombia account, nightly 2:00 AM / 3:00 AM Cloud Run jobs, and sales outreach on the first 100 `no_website_only` leads).
- **Dec 21 – Dec 25, 2026 (Next Michito Sprint):** Post-launch operations, admin visibility, automated Lakehouse freshness, and international payment readiness.

---

## 3. Next Sprint Plan: Dec 21 – Dec 25, 2026

### Priority 1 (Dec 21 – Dec 22): Lean Admin Console v2 (`/admin`) — **COMPLETED & LIVE (Staging + Prod)**
*Goal: Manage live Production & Staging orders, margins, HITL reviews, enrichment QA, and engine switches from the browser instead of `curl`.*
- [x] Standalone dark Ops Console `/admin` route in `clients/web/` with **Option A 2FA** (allowlisted email + passphrase + 6-digit SMTP OTP via `notificaciones@michito.app`, signed `HttpOnly; SameSite=Strict` cookie, brute-force lockout, Slack login alerts, real operator email audit trail) and full ES/EN localization + mobile responsiveness.
- [x] **Orders & Unit Economics Tab**: Server-side pagination, TRM-normalized COP margins, Revenue vs. Cost SVG chart, Status & Country (🇨🇴 / 🇩🇴 / 🇪🇨) visualizations, search/country filters, and expandable order detail rows.
- [x] **HITL Review Queue Tab**: Paginated exception queue with Queue Health & Top Triggers charts and one-click **Approve Exclusions / Dismiss**.
- [x] **Lakehouse & Lead Enrichment Auditor Tab**: SQL-aggregated 24h/7d nightly heartbeat, 🇨🇴 / 🇩🇴 / 🇪🇨 coverage & discovery source charts, paginated company/contact QA inspector, and one-click *Reject Bad Domain*, *Reset to Pending*, *Boost to P0*, and *Habeas Data Opt-Out*.
- [x] **Live Engine Controls Tab**: All 26 hot-reloadable runtime guardrails with ES/EN descriptions, dirty-state save bar, and safe JSON editor.

### Priority 2 (Dec 22 – Dec 23): Automated Layer 1 Open-Registry Refresh Scheduler — **IMPLEMENTED (Ready for GCP Scheduler Deploy)**
*Goal: Keep bulk government registries fresh automatically without manual ingestion commands.*
- [x] Scheduled Cloud Run Job (`michito-open-registry-refresher`, monthly `0 1 1 * *` America/Bogota via `scripts/setup_registry_refresher_scheduler.sh`) refreshing:
  - 🇩🇴 `DGII_RNC.zip` active corporate registry
  - 🇨🇴 Confecámaras `RUES` (`c82u-588k`) active companies across top 10 cities (paginated)
  - 🇪🇨 `SRI RUC` CSV/ZIP (`EC_SRI_RUC_URL` / GCS) or live `SERCOP` + `SuperCias` fallback
- [x] Non-destructive upsert preserving existing 3NF `contact_channels`, `enrichment_priority`, `business_summary`, operator-confirmed `no_website_confirmed` decisions, and `suppressed_opt_out` Habeas Data flags.

### Priority 3 (Dec 22 – Dec 24): Phase C Milestone C2 — Selective Commercial Enrichment & Hard-Cap Human Escalation — **IMPLEMENTED**
*Goal: Increase enrichment coverage on high-demand P0 companies while guaranteeing strict cost ceilings.*
- [x] **Prod Quota & AI Outage Escalation**: Deduplicated P1 Slack HITL escalation cards when Production hits daily/monthly free-tier caps on Google Places (`send_budget_cap_hitl_alert`) or when all Gemini models in `ai_model_ladder` enter cooldown (`send_ai_outage_hitl_alert`), linking directly to `https://michito.app/admin` → *Live Controls*.
- [x] **Selective P0 Commercial Discovery**: Stage 3 Google Places lookup strictly for P0 (`enrichment_priority >= 100`) corporate shells missing Stages 1 & 2, gated by `enricher_enable_p0_places` (OFF by default = \$0) and `enricher_p0_places_daily_cap` (default 15/day) + strict token overlap + `WebsiteAuditor` extraction.

### Priority 4 (Dec 24 – Dec 25): Multi-Gateway International Payments Readiness (Stripe + Wompi)
*Goal: Support seamless USD / international cards for 🇩🇴, 🇪🇨, and future markets while keeping checkout UI 100% provider-agnostic.*
- [ ] Implement `StripePaymentGatewayAdapter` behind `PaymentGatewayPort` (alongside `WompiPaymentGatewayAdapter`).
- [ ] Route `COP` checkouts via Wompi (PSE / Nequi / local cards) and `USD`/`DOP` international checkouts via Stripe based on order currency/country.

---

## 4. Backlog (January 2027+)

- **WhatsApp Cloud API Intake Bot**: Activate once Chiketto SAS completes Meta Business API verification.
- **Regional Expansion**: Pluggable statutory adapters for 🇲🇽 Mexico (`DENUE` / `SAT`), 🇵🇪 Peru (`SUNAT`), and 🇨🇱 Chile (`SII`).
- **Automated Electronic Invoicing**: Hook paid Production orders into DIAN electronic invoicing workflow for Chiketto SAS.
- **Custom API Subdomain (`api.michito.app`) & `www.michito.app` Redirect**: Optional clean URL mapping on Cloudflare + Cloud Run.
