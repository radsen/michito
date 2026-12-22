# Michito (導人) — Admin Console & Operations Runbook
*Version 1.0 • Production (`https://michito.app/admin`) & Staging Operations Manual • December 2026*

This runbook is the day-to-day manual for operators managing the Michito B2B Lead Intelligence Engine from the web **Admin Console (`/admin`)**, Slack Watchdog channels, and Google Cloud Run scheduled jobs.

---

## 1. Accessing the Admin Console (Option A 2FA)

* **Production URL:** `https://michito.app/admin`
* **Staging URL:** `https://michito-web-limgi3puaq-uc.a.run.app/admin`
* **Local Development URL:** `http://localhost:3000/admin`

The Admin Console is a standalone dark operations shell completely decoupled from the public landing page, checkout modal, and marketing footer. It supports full English (`EN`) and Spanish (`ES`) switching in the top header and responsive mobile layouts (`390px`+).

### 1.1 Sign-In Flow (Two-Step Authentication)
1. **Step 1 — Operator Identity & Passphrase:** Enter an allowlisted operator email (configured in `ADMIN_ALLOWED_EMAILS`) and the environment's `ADMIN_API_KEY` passphrase.
2. **Step 2 — Single-Use 6-Digit Email OTP:** Michito sends a 6-digit verification code (valid for **5 minutes**) from `notificaciones@michito.app` via AWS Mail Manager / SES (`STARTTLS :587`).
   * *Local development note:* When `SMTP_HOST` is blank in `.env.local`, the 6-digit OTP is printed directly in the local FastAPI terminal logs so developers can test without sending live email.
3. **Signed Session Cookie:** Upon verifying the OTP, the backend issues an `HttpOnly; SameSite=Strict` HMAC-signed cookie (`michito_admin_session`, `Path=/api/v1/admin`, `Secure` in Staging/Production, **8-hour TTL**). No API key or secret is ever stored in `localStorage` or `sessionStorage`.

### 1.2 Security Guardrails & Lockout Recovery
* **Brute-Force Protection:** 5 failed password or OTP attempts within 15 minutes trigger an automatic **15-minute database-backed lockout** (`AdminAuthRateLimitModel`) and dispatch a `CRITICAL` security alert to `#michito-alerts`.
* **Audit Attribution:** Every administrative mutation (runtime setting update, HITL resolution, or Lakehouse QA action) is permanently logged with the authenticated operator's real email address.
* **Adding or Removing Operators:** Update `ADMIN_ALLOWED_EMAILS` in `.env.stg` or `.env.prod` (comma-separated in `.env.*`; `deploy.sh` automatically encodes `;` for Cloud Run) and redeploy `michito-api`.
* **Rotating Session Secret:** Rotate `ADMIN_SESSION_SECRET` in GCP Secret Manager (`gcloud secrets versions add ADMIN_SESSION_SECRET ...`) and redeploy `michito-api` to immediately invalidate all active admin cookies.

---

## 2. Tab 1 — Orders & Unit Economics

Use this tab to monitor commercial activity, payment settlement, and true per-order net margins across 🇨🇴 Colombia, 🇩🇴 Dominican Republic, and 🇪🇨 Ecuador.

### 2.1 What You See
* **Full-Dataset KPI Strip:** Total orders, gross revenue (normalized to COP), total variable costs (Wompi gateway fees + Gemini LLM review + any external API costs), net profit, and average margin percentage.
* **Visualizations:** Revenue vs. Variable Cost bar comparison, Order Status distribution, and Country breakdown (🇨🇴 / 🇩🇴 / 🇪🇨).
* **Filters & Server-Side Pagination:** Search by order ID, client name, email, or city; filter by country or status; paginate smoothly across large order histories.
* **Expandable Order Detail Rows:** Click the expand button on any row to inspect the original buyer prompt, target cities, tier, verified yield vs. requested volume, local-currency quote, TRM-converted COP equivalent, and itemized cost telemetry.

### 2.2 Multi-Currency Margin Normalization
Orders billed in `DOP` (🇩🇴) or `USD` (🇪🇨 / Multi) are automatically converted to `COP` using `TrmExchangeRateService` and stored inside `financial_telemetry` alongside `gemini_relevance_reviewer_cop`. Both the Admin Console and Slack `#michito-orders-feed` display local currency and COP equivalent side-by-side so margins are never distorted by FX differences.

### 2.3 Key Order Statuses
| Status | Meaning | Operator Action Needed? |
| :--- | :--- | :--- |
| `processing` | Background Cloud Run job (`michito-batch-worker`) is harvesting and verifying leads. | No — completes asynchronously. |
| `review_ready` | Leads verified and quote email (0 attachments) sent to buyer awaiting payment. | Optional sales follow-up if unpaid after 24h. |
| `paid` / `completed` | Payment confirmed via webhook; Excel/CSV/PDF deliverables unlocked and emailed. | No — monitor payout dispersion in payment gateway. |
| `courtesy_delivered` | Micro-batch (1–2 verified leads) delivered free of charge (`$0`). Capped at 1 per client email per rolling 30 days (`courtesy_max_per_client_30d`). | No — automatic goodwill & anti-farming guard. |
| `pending_hitl_review` | Order paused with `\$0` charged because yield was 0 or all AI reviewers fell back to deterministic heuristics. | **Yes** — inspect in **Tab 2 (HITL Review Queue)**. |

---

## 3. Tab 2 — HITL Review Queue (Human-In-The-Loop)

Michito operates on an **exception-only HITL model**. Clean, high-confidence orders never enter this queue. An order creates a review card here (and in `#michito-hitl-reviews`) only when a quality guardrail fires.

### 3.1 Review Trigger Codes & Decision Playbook

| Trigger | Why It Fired | Recommended Operator Action |
| :--- | :--- | :--- |
| `zero_yield` | 0 leads passed the strict relevance threshold (`relevance_min_confidence`, default `80`) after bounded backfill rounds. Order is held in `pending_hitl_review` (`$0` charged). | Open the expanded card and read the **Rejected Sample Reasons**. If the buyer's prompt was overly narrow or niche supply does not exist in that city, click **Dismiss** and message the buyer suggesting `Nacional` scope or broader criteria. If the AI rejected valid companies due to a missing keyword/CIIU, adjust the prompt or runtime threshold and re-run (`./scripts/rerun_order.sh <order_id>`). |
| `low_yield` | Delivered fewer than `hitl_low_yield_ratio_pct` (default `50%`) of requested leads. Order still delivered normally (`review_ready`) with fair downward-adjusted quote. | Spot-check whether supply is genuinely scarce in that city or if an overly broad negative rule filtered valid companies. |
| `high_contamination` | `>= 60%` (`hitl_high_rejection_rate_pct`) of raw registry candidates were rejected as off-sector noise. | Review the **Systemic Negative Terms** suggested by the AI reviewer. If the terms cleanly describe irrelevant noise (e.g. unrelated CIIU sub-sectors), click **Approve Exclusions** so the system persists them and avoids wasting tokens on the same noise in future orders. |
| `borderline_leads` | Kept leads scored in the borderline confidence band (`65–84`). | Spot-check the delivered sample companies. If borderline leads look weak, raise `relevance_min_confidence` slightly in **Tab 4 (Live Controls)**; if they look accurate, click **Dismiss**. |
| `reviewer_fallback` | Every Gemini model in `ai_model_ladder` timed out or returned 429/503, forcing deterministic fallback. When `hitl_hold_fallback_orders=true`, the order is held (`$0` charged) to protect 98%–100% accuracy. | Check **Tab 4 (Live Controls)** → `ai_model_ladder` and Cloud Logging for Gemini API health. Once healthy, re-run the order and resolve the queue item. |

### 3.2 Action Buttons
* **Approve Exclusions:** Marks the review resolved and persists any reviewer-proposed systemic negative terms into the relational taxonomy (`taxonomy_exclusion_rules`) so future searches stay cleaner.
* **Dismiss:** Marks the review resolved as acknowledged without modifying global exclusion rules.

---

## 4. Tab 3 — Lakehouse & Lead Enrichment Auditor

This tab lets you inspect the health of Michito's PostgreSQL B2B Lakehouse (242k+ 🇩🇴 DGII RNC, 🇨🇴 SECOP/Supersociedades/RUES, and 🇪🇨 SERCOP/SuperCias records) and audit the nightly **3-Gate Zero-Hallucination Enricher** (`michito-lakehouse-enricher`).

### 4.1 How the 3-Gate Enricher Works (Zero Hallucinations)
The enricher **never invents or guesses unverified contact data**. Every night at **3:00 AM `America/Bogota`**, it selects up to `enricher_max_companies_per_run` (default `250`) high-priority corporate shells (`enrichment_priority` descending, skipping natural persons) and runs three gated stages:

1. **Stage 1 — Free Cross-Registry Join:** Matches active corporate shells against internal verified procurement/financial records (`SECOP II`, `DGCP`, `Supersociedades`) by Tax ID or exact legal name.
2. **Stage 2 — Free DNS Probe + 3-Gate Proof + Fail-Closed AI Identity Verifier:**
   * **Gate 1 (Deterministic On-Page Proof):** Probes candidate corporate domains and requires hard on-page HTML evidence: exact `tax_id` (NIT/RNC/RUC) on the page, OR matching country ccTLD (`.com.co`/`.co`, `.com.do`/`.do`, `.com.ec`/`.ec`) with city/country or local phone/email proof, OR strict `.com` proof (explicit country/city mention + local phone or `>= 2` distinctive name tokens in `<title>`/`<h1>`/footer).
   * **Gate 2 (Fail-Closed Binary Verifier):** Ambiguous `.com` candidates that pass Gate 1 are checked by Gemini Flash (`{"belongs_to_company": true|false, "verbatim_evidence_quote": "..."}`). Verification only — zero generation. If `false` or Gemini errors, the domain is **rejected**.
   * **Gate 3 (Placeholder Purge & Honest Statuses):** `WebsiteAuditor` strips dummy/template numbers (`+1555...`, `1234567`, `0000000`, `1111111`, `9999999`) and mismatched foreign `tel:` prefixes.
3. **Stage 3 — Selective P0 Commercial Lookup (Phase C2, OFF by default):** Strictly for buyer-demanded P0 corporate shells (`enrichment_priority >= 100`) that missed Stages 1 & 2, gated by `enricher_enable_p0_places=true` and `enricher_p0_places_daily_cap` (default `15/day`) + strict token overlap + `WebsiteAuditor` verification.

### 4.2 Enrichment Status Definitions
| Status | Meaning |
| :--- | :--- |
| `enriched_verified` | Company has verified website and/or live contact channels (corporate email, local phone, WhatsApp) passing all 3 gates. |
| `pending` | Active corporate record queued for nightly enrichment. |
| `no_indexed_presence` | Free DNS/HTTP probe found no verified corporate website (honest DNS-only miss; eligible for re-check after `enricher_cooldown_days` = 90 days or P0 Stage 3). |
| `no_website_confirmed` | Corroborated via registry/Places as an active company with no website (valuable for `no_website_only` web-development lead batches; protected against stale URL resurrection during monthly registry refreshes). |
| `suppressed_opt_out` | Permanently excluded from all prospecting and enrichment under Habeas Data (Ley 1581). |

### 4.3 Operator QA Actions (Per Company Row)
* **Reject Bad Domain:** Clears an incorrect guessed website and its unverified channels, flags the domain as rejected, and marks the company so it is not falsely delivered to clients.
* **Reset to Pending:** Clears the 90-day cooldown timestamp and returns the company to the next nightly enrichment run.
* **Boost to P0:** Sets `enrichment_priority = 100` so the company jumps to the front of the very next nightly enrichment batch (and becomes eligible for Stage 3 if `enricher_enable_p0_places` is enabled).
* **Habeas Data Opt-Out (`suppress_channel`):** Permanently suppresses a company or specific contact channel under Ley 1581. Preserved across all future monthly registry refreshes.

---

## 5. Tab 4 — Live Engine Controls (28 Hot-Reloadable Guardrails)

Changes saved here write directly to PostgreSQL `system_settings` and take effect across `michito-api` and Cloud Run workers within **60 seconds — zero redeploy required**.

### 5.1 Complete Settings Reference

| Category | Setting Key | Default | Range / Type | Operational Purpose |
| :--- | :--- | :---: | :---: | :--- |
| **Relevance** | `relevance_max_rounds` | `3` | `1–6` | Max harvest-review-backfill rounds per order. |
| **Relevance** | `relevance_min_confidence` | `80` | `50–99` | Minimum AI relevance score (0–100) to keep a lead. |
| **Relevance** | `relevance_oversample_factor` | `2.5` | `1.0–5.0` | Raw oversampling multiplier per shortfall round. |
| **Relevance** | `relevance_max_evaluated_multiplier` | `6` | `2–15` | Screening budget multiplier vs. order limit. |
| **Relevance** | `relevance_max_evaluated_absolute_cap` | `1500` | `50–3000` | Hard cap on total raw candidates evaluated per order. |
| **Relevance** | `relevance_max_consecutive_empty_rounds` | `2` | `1–4` | Early exit after N consecutive 0-yield rounds. |
| **Relevance** | `relevance_max_llm_calls_per_order` | `40` | `2–100` | Hard cap on batched LLM calls per order. |
| **Relevance** | `relevance_require_evidence` | `true` | `bool` | Reject generic CIIU (`4690`/`7020`) companies lacking web/contract evidence. |
| **HITL** | `hitl_enabled` | `true` | `bool` | Master switch for exception-only HITL records & Slack cards. |
| **HITL** | `hitl_hold_zero_yield_orders` | `true` | `bool` | Hold 0-lead orders in `pending_hitl_review` (`$0` charged). |
| **HITL** | `hitl_borderline_low` | `65` | `40–90` | Lower bound of borderline confidence alerts. |
| **HITL** | `hitl_high_rejection_rate_pct` | `60` | `20–95` | Rejection % threshold triggering contamination review. |
| **HITL** | `hitl_low_yield_ratio_pct` | `50` | `10–95` | Yield % below which shortfall review is logged. |
| **HITL** | `hitl_hold_fallback_orders` | `true` | `bool` | Hold live orders (`$0` charged) if all AI models fail and heuristic fallback ran. |
| **AI** | `ai_model_ladder` | `["gemini-3-flash-preview", "gemini-3.1-flash-lite", "gemini-3.5-flash"]` | `json` | Ordered Gemini failover ladder (5-min automatic cooldown per failing model). |
| **Sourcing** | `enable_places_fallback` | `false` | `bool` | Last-resort Google Places discovery during live orders (`false` = `$0`). |
| **Sourcing** | `places_max_calls_per_order` | `3` | `1–10` | Max Places Text Search calls per order (20 businesses/call). |
| **Sourcing** | `places_daily_call_budget` | `30` | `1–2000` | Daily free-tier Places cap (`~30/day` stays under 1,000/mo free tier). |
| **Sourcing** | `places_monthly_call_budget` | `900` | `10–50000` | Monthly Places cap (`900` stays safely inside 1,000/mo free tier). |
| **Sourcing** | `places_allow_paid_overage` | `false` | `bool` | Human kill switch permitting paid Google Places calls beyond the free cap. |
| **Pricing** | `min_order_leads` | `25` | `1–100` | Minimum requested leads per order (blocks micro-order gateway drag & farming). |
| **Pricing** | `courtesy_max_per_client_30d` | `1` | `0–10` | Max free courtesy micro-batches per client email in a rolling 30-day window. |
| **Enrichment** | `enricher_enabled` | `true` | `bool` | Master switch for nightly 3-Gate Lakehouse enrichment. |
| **Enrichment** | `enricher_max_companies_per_run` | `250` | `10–2000` | Max companies enriched per nightly execution. |
| **Enrichment** | `enricher_cooldown_days` | `90` | `7–365` | Days before re-probing an already-processed company. |
| **Enrichment** | `enricher_dns_workers` | `16` | `2–32` | Concurrent DNS/WebsiteAuditor worker threads. |
| **Enrichment** | `enricher_enable_p0_places` | `false` | `bool` | Phase C2: Enable Stage 3 Places lookup strictly for P0 companies (`false` = `$0`). |
| **Enrichment** | `enricher_p0_places_daily_cap` | `15` | `0–200` | Max daily Places lookups dedicated to P0 Lakehouse enrichment. |

### 5.2 Emergency Slack P1 Escalation Playbooks
1. **Slack P1 Card: Google Places Free-Tier Cap Reached (`send_budget_cap_hitl_alert`):**
   * *What happened:* Production reached `places_daily_call_budget` (30) or `places_monthly_call_budget` (900). Calls stopped automatically at `$0.00` overage.
   * *How to respond:* Click the card's direct link to `https://michito.app/admin` → **Live Controls**. If you approve paid Google Places usage for an urgent order, flip `places_allow_paid_overage = true` (and remember to set it back to `false` afterward). Otherwise, take no action — the cap resets automatically at midnight UTC / month start.
2. **Slack P1 Card: All AI Models Exhausted (`send_ai_outage_hitl_alert`):**
   * *What happened:* Every Gemini model in `ai_model_ladder` hit 429/503/timeout and entered cooldown (card deduplicated every 15 minutes). Live orders are safely held in `pending_hitl_review` (`$0` charged).
   * *How to respond:* Open `https://michito.app/admin` → **Live Controls** → edit `ai_model_ladder` JSON to prioritize an available Gemini model ID (no redeploy needed), or verify `GEMINI_API_KEY` billing/quota in Google AI Studio.

---

## 6. Scheduled Cloud Run Jobs Quick Reference

All 3 autonomous background schedules share the same `backend` container image and run in `us-central1` (`America/Bogota` timezone):

| Job Name | Cloud Scheduler Name | Schedule (COT) | Purpose | Setup Script |
| :--- | :--- | :---: | :--- | :--- |
| `michito-open-registry-refresher` | `michito-monthly-registry-refresh-<env>` | `0 1 1 * *` (1st of month, 01:00) | Non-destructive bulk refresh of 🇩🇴 DGII RNC, 🇨🇴 RUES top-10 cities, 🇪🇨 SRI/SERCOP | [setup_registry_refresher_scheduler.sh](file:///Users/radsen/dev/chiketto/michito/scripts/setup_registry_refresher_scheduler.sh) |
| `michito-cache-prewarmer` | `michito-nightly-prewarm-<env>` | `0 2 * * *` (Daily, 02:00) | Pre-warms commercial hubs across 🇨🇴 / 🇩🇴 / 🇪🇨 for sub-5s order resolution | [setup_prewarm_scheduler.sh](file:///Users/radsen/dev/chiketto/michito/scripts/setup_prewarm_scheduler.sh) |
| `michito-lakehouse-enricher` | `michito-nightly-enricher-<env>` | `0 3 * * *` (Daily, 03:00) | 3-Gate zero-hallucination contact & domain enrichment + optional P0 Stage 3 | [setup_enricher_scheduler.sh](file:///Users/radsen/dev/chiketto/michito/scripts/setup_enricher_scheduler.sh) |

### Pausing / Resuming Idle Staging Schedulers
To avoid unnecessary Staging compute between sprints (never pause Production):
```bash
# Pause Staging daily schedulers
gcloud scheduler jobs pause michito-nightly-prewarm-staging --project=michito-staging --location=us-central1
gcloud scheduler jobs pause michito-nightly-enricher-staging --project=michito-staging --location=us-central1

# Resume when actively testing Staging
gcloud scheduler jobs resume michito-nightly-prewarm-staging --project=michito-staging --location=us-central1
gcloud scheduler jobs resume michito-nightly-enricher-staging --project=michito-staging --location=us-central1
```
