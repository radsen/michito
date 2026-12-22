# Michito (導人) — Active Engineering Roadmap & Next Moves

*Last Updated: December 22, 2026 • Owner: Chiketto Technologies S.A.S.*

---

## 1. Live Production Status (`https://michito.app`)

Michito v2.1 is **deployed, verified end-to-end, and running autonomously in Production (`michito-prod`)**:

| Subsystem | Production Status | Key Details |
| :--- | :--- | :--- |
| **Web Portal & Brand** | **LIVE** | `https://michito.app` (`michito-web-00005-pmt`, SSL active, tuxedo cat logo & favicons, provider-agnostic checkout UI) |
| **Admin Console v2 (`/admin`)** | **LIVE** | Standalone dark Ops shell with **Option A 2FA** (allowlisted email + passphrase + 6-digit SMTP OTP, `HttpOnly; SameSite=Strict` cookie, brute-force lockout), ES/EN UI, 4 tabs (Orders & Margins, HITL Queue, Lakehouse Enrichment Auditor, 28 Live Controls). See [ADMIN_OPERATOR_RUNBOOK.md](file:///Users/radsen/dev/chiketto/michito/docs/operations/ADMIN_OPERATOR_RUNBOOK.md) |
| **Backend API & Batch Worker** | **LIVE** | `michito-api-00008-d98` + decoupled `michito-batch-worker` via Pub/Sub; `422` deploy-gate tests (`430` full backend suite) + Playwright Admin E2E passing |
| **Payments & Pricing Guards** | **LIVE** | Live Wompi gateway + SHA-256 webhook (`POST /api/v1/webhooks/wompi`), `min_order_leads = 25`, rolling 30-day courtesy anti-farming cap, TRM-normalized COP margins |
| **Transactional Email** | **LIVE** | AWS Mail Manager / SES (`notificaciones@michito.app`, `STARTTLS :587`, `SMTP_PASSWORD` in GCP Secret Manager) |
| **Multi-Country Engine** | **LIVE** | 🇨🇴 Colombia (`SECOP II` + `Supersociedades` + `RUES`), 🇩🇴 Dominican Republic (`DGCP` + `242,111` `DGII RNC` Lakehouse), 🇪🇨 Ecuador (`SERCOP` + `SuperCias`), `no_website_only` mode, balanced `Nacional` splits |
| **AI Verification & HITL** | **LIVE** | `GLOBAL_AI_MODEL_ROUTER` with hot-reloadable `ai_model_ladder`, closed-loop relevance reviewer, exception-only HITL Slack alerts, and Phase C2 P1 escalation cards (Places cap & AI outage) linking straight to `/admin` |
| **Autonomous Lakehouse Jobs** | **LIVE** | Monthly Layer 1 Refresher (`0 1 1 * *`), Nightly Cache Pre-Warmer (`0 2 * * *`), and Nightly 3-Gate Zero-Hallucination Enricher (`0 3 * * *`, Phase C2 selective P0 Places OFF by default = `$0`) in `America/Bogota` |

---

## 2. Portfolio Focus Notice (Current Week)

* **Immediate Engineering Priority (Dec 22+):** Engineering focus shifts temporarily to **Hat-Trick** (`chiketto-games-backend` Firebase Free-Tier Spike Audit: 29K Firestore reads at 2 DAU, 3.29 GB Storage, and Hosting download spike).
* **Michito Operations While Paused:** Michito operates autonomously in Production at `~$12–$22 USD/mo` (`~$50k–$95k COP/mo`) fixed opex. Monitor Slack (`#michito-orders-feed`, `#michito-hitl-reviews`, `#michito-alerts`) and check `/admin` weekly.

---

## 3. Next Moves Queue (When Resuming Michito)

### Next Move 1 — Commercial Activation & First Recurring Revenue (No Code Required First)
*Goal: Convert Michito's live Production engine into paying clients and validate real-world unit economics.*
- [ ] Verify Wompi payout settlement from the initial Production test order into Chiketto S.A.S.'s Bancolombia corporate account.
- [ ] Run outbound outreach on the first **100 `no_website_only` leads** (Chiketto web-development retainer offer) and track response/conversion rate.
- [ ] Activate the **Tinkko partner referral link** (`https://michito.app/?partner=tinkko`) across Tinkko community channels and verify attribution in `/admin` → **Orders & Unit Economics**.
- [ ] Publish a concise 1-page commercial demo / walkthrough showing real sample deliverables (Excel + Executive Dossier PDF + 5-touch cadences) to convert agency and SMB buyers.

### Next Move 2 — Multi-Gateway International Payments (`StripePaymentGatewayAdapter`)
*Goal: Enable seamless USD and international card checkouts for 🇩🇴 Dominican Republic, 🇪🇨 Ecuador, and cross-border buyers while keeping checkout UI 100% provider-agnostic.*
- [ ] Implement `StripePaymentGatewayAdapter` behind `PaymentGatewayPort` alongside `WompiPaymentGatewayAdapter` (see [international_payments.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/international_payments.md)).
- [ ] Route `COP` orders to Wompi (PSE / Nequi / Bancolombia / local cards) and `USD` / `DOP` international orders to Stripe based on currency/country.
- [ ] Add cryptographic Stripe webhook verification (`POST /api/v1/webhooks/stripe`) + end-to-end unit & Staging tests.

### Next Move 3 — Admin Console v2.1 Operator UX Polish
*Goal: Make `/admin` self-explanatory for non-technical operators and expose the AI's learned exclusion memory.*
- [ ] Add inline `?` contextual help popovers on each Admin tab (Orders, HITL Queue, Enrichment Auditor, Live Controls) summarizing trigger codes, statuses, and QA actions.
- [ ] Add an **AI Learned Exclusions** (`TaxonomyExclusionRuleModel`) sub-panel inside **Tab 2 (HITL Review Queue)** so operators can inspect, search, and soft-toggle (`active` / `inactive`) learned negative terms without touching SQL.

---

## 4. Backlog (Q1 2027+)

- **WhatsApp Cloud API Intake Bot:** Activate once Chiketto S.A.S. completes Meta Business API verification (see [whatsapp.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/whatsapp.md)).
- **Regional Expansion:** Pluggable statutory registry adapters for 🇲🇽 Mexico (`DENUE` / `SAT`), 🇵🇪 Peru (`SUNAT`), and 🇨🇱 Chile (`SII`).
- **Automated Electronic Invoicing (DIAN):** Hook paid Production orders into Chiketto S.A.S.'s electronic invoicing pipeline.
- **Custom API Subdomain (`api.michito.app`) & `www.michito.app` Redirect:** Optional clean URL mapping on Cloudflare + Cloud Run.

---

## 5. Shipped Milestones Archive (Completed Through Dec 22, 2026)

| Milestone | Completed | Summary |
| :--- | :---: | :--- |
| **Core v2.0 Production Launch (`https://michito.app`)** | Dec 2026 | Cloud Run API + Web SPA, PostgreSQL 16 Lakehouse, 🇨🇴/🇩🇴/🇪🇨 multi-country harvesters, live Wompi checkout + webhook, AWS Mail Manager SMTP, `no_website_only` filter, `min_order_leads = 25`, 30-day courtesy anti-farming cap, tuxedo cat brand identity. |
| **Phase C Milestone C1 (3-Gate Zero-Hallucination Enricher)** | Dec 2026 | Nightly 3:00 AM `michito-lakehouse-enricher` with deterministic on-page proof (Gate 1), fail-closed Gemini binary verifier (Gate 2), placeholder phone purge & `no_indexed_presence` status hygiene (Gate 3). |
| **Admin Console v2 + Option A 2FA + Enrichment Auditor** | Dec 22, 2026 | Standalone `/admin` dark shell, allowlisted email + passphrase + 6-digit SMTP OTP + signed `HttpOnly` cookie, server-side pagination, SVG/CSS charts, TRM COP normalization, Lakehouse QA actions, 100% ES/EN localization, standardized `.env.*` layout. |
| **Automated Layer 1 Open-Registry Refresher** | Dec 22, 2026 | Monthly `0 1 1 * *` `michito-open-registry-refresher` across 🇩🇴 DGII (`Range`-resumed 22.1 MB ZIP), 🇨🇴 RUES (`camara_comercio` top-10 cities), and 🇪🇨 SRI/SERCOP with non-destructive upserts preserving contacts, priorities, `no_website_confirmed`, and Habeas Data opt-outs. |
| **Phase C Milestone C2 (Selective P0 Places & P1 Escalations)** | Dec 22, 2026 | Deduplicated P1 Slack HITL escalation cards for Google Places caps and AI ladder outages (direct `/admin` deep links) + gated Stage 3 P0 Places enrichment (`enricher_enable_p0_places=false`, `enricher_p0_places_daily_cap=15`). |
