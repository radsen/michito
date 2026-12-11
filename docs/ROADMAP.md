# Michito (導人) — Active Engineering Roadmap & Sprint Plan

*Last Updated: December 11, 2026 • Owner: Chiketto Technologies S.A.S.*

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

### Priority 1 (Dec 21 – Dec 22): Lean Admin Console v1 (`/admin`)
*Goal: Manage live Production & Staging orders, margins, HITL reviews, and engine switches from the browser instead of `curl`.*
- [ ] Protected `/admin` route in `clients/web/` authenticated via `ADMIN_API_KEY` (calling existing `/api/v1/admin/*` endpoints).
- [ ] **Orders & Unit Economics Tab**: Recent orders, status, yield, gross revenue vs AI/API cost & margin (COP + local currency).
- [ ] **HITL Review Queue Tab**: View open exception tickets (`zero_yield`, `low_yield`, `borderline_leads`), rejection reasons, and one-click **Approve / Dismiss**.
- [ ] **Live Engine Controls Tab**: Instant UI controls for `enricher_enabled`, `enable_places_fallback`, `places_allow_paid_overage`, `min_order_leads`, `relevance_min_confidence`, and `hitl_hold_zero_yield_orders`.

### Priority 2 (Dec 23): Automated Layer 1 Open-Registry Refresh Scheduler
*Goal: Keep bulk government registries fresh automatically without manual ingestion commands.*
- [ ] Scheduled Cloud Run Job (`michito-open-registry-refresher`, monthly/quarterly cron) refreshing:
  - 🇩🇴 `DGII_RNC.zip` active corporate registry
  - 🇨🇴 Confecámaras `RUES` (`c82u-588k`) active companies
  - 🇪🇨 `SRI RUC` active registry
- [ ] Non-destructive upsert preserving existing 3NF `contact_channels`, `enrichment_priority`, and `suppressed_opt_out` Habeas Data flags.

### Priority 3 (Dec 23 – Dec 24): Phase C Milestone C2 — Selective Commercial Enrichment & Hard-Cap Human Escalation
*Goal: Increase enrichment coverage on high-demand P0 companies while guaranteeing strict cost ceilings.*
- [ ] **Prod Quota Escalation**: When Production hits daily/monthly free-tier caps on Google Places (or repeated Gemini provider outages), send an interactive Slack HITL escalation card asking a human operator to approve paid overage or model override rather than failing silently or overspending automatically.
- [ ] **Selective P0 Commercial Discovery**: Optionally enrich top buyer-requested (`P0`) Lakehouse shells that passed Stage 1 & Stage 2 without a website, strictly capped by `RuntimeSettingsService` daily budget.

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
