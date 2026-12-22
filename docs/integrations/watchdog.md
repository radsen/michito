# Michito Watchdog Alert Dispatcher Runbook
*Document Version: 2.1 • Operations, HITL Escalations, Security & FX Profitability • December 2026*

This guide details how the Michito Watchdog system (`WebhookAlertAdapter`) monitors pipeline events, dispatches operational and security alerts, sends exception-only Human-In-The-Loop (HITL) and Phase C2 P1 escalation cards, and posts TRM-normalized commercial profitability milestones in real time.

---

## 1. Overview & Channels

`WebhookAlertAdapter` routes events across three Slack channels so operational emergencies, actionable HITL escalations, and commercial revenue never collide:

```text
                                     [ Michito Engine ]
                                              │
          ┌───────────────────────────────────┼───────────────────────────────────┐
          ▼                                   ▼                                   ▼
[ Operational & Security Alerts ]  [ HITL Quality & P1 Escalations ]    [ Commercial & Margin Feed ]
  • Missing Paid Deliverables       • Zero / Low Qualified Yield          • New Order Placed
  • Webhook Signature Tampering     • High Contamination (>=60% rej.)     • Leads Ready & Quoted
  • Admin 2FA Brute-Force Lockout   • Borderline Leads / AI Fallback      • Payment Confirmed + Net Margin
  • Database Pool Exhaustion        • Google Places Free-Tier Cap Hit     • Dual-Currency (Local + COP TRM)
                                    • All Gemini Models in Cooldown       • 2x1 Replacement Issued
          │                                   │                                   │
          ▼                                   ▼                                   ▼
[ ALERT_WEBHOOK_URL ]             [ HITL_REVIEW_WEBHOOK_URL ]           [ ORDERS_FEED_WEBHOOK_URL ]
Channel: #michito-alerts          Channel: #michito-hitl-reviews        Channel: #michito-orders-feed
Severity: CRITICAL / ERROR        Severity: P1 ACTIONABLE REVIEW        Severity: INFO / SUCCESS
```

Every Slack card is prefixed with the active environment (`[STAGING]` or `[PROD]`) so both environments can safely share Slack channels without ambiguity.

---

## 2. Event Types & Triggers

### Channel: `#michito-alerts` (Operational & Security Emergencies)

| Event Trigger | Severity | Trigger Condition | Operator Action |
| :--- | :--- | :--- | :--- |
| **Admin 2FA Brute-Force Lockout** | `CRITICAL` | 5 failed admin login or OTP attempts within 15 minutes (`AdminAuthRateLimitModel`). | Verify whether an authorized operator mistyped credentials or an external actor is probing `/admin`. Lockout clears automatically after 15 minutes. |
| **Missing Deliverable on Download** | `ERROR` | Buyer attempted to download a deliverable for a paid order, but the file was missing in GCS. | Inspect worker logs and GCS bucket; run `./scripts/rerun_order.sh <order_id>` if needed. |
| **Invalid Payment Webhook Signature** | `WARNING` | Incoming webhook failed SHA-256 HMAC verification. | Verify `WOMPI_EVENTS_SECRET` in Secret Manager matches the active merchant dashboard. |
| **Database Pool Exhaustion** | `CRITICAL` | SQLAlchemy / PostgreSQL connection pool error. | Check Cloud SQL active connections and Cloud Run concurrency caps. |

### Channel: `#michito-orders-feed` (Commercial Milestones & FX-Normalized Margins)

| Event Trigger | Included Telemetry | Purpose |
| :--- | :--- | :--- |
| **New Order Placed** | Order ID, buyer name/email, country (🇨🇴/🇩🇴/🇪🇨), tier, requested lead volume (`>= 25`). | Real-time pipeline visibility. |
| **Leads Ready & Awaiting Payment** | Processing latency, verified yield, local currency quote + TRM-converted COP equivalent. | Follow-up visibility if unpaid after 24h. |
| **Payment Confirmed & Profitability Breakdown** | Local gross total + COP equivalent (via `TrmExchangeRateService`), Wompi gateway fee, `gemini_relevance_reviewer_cop`, external API cost, and true net margin in COP (%). | Accurate multi-currency unit economics across 🇨🇴 COP, 🇩🇴 DOP, and 🇪🇨 USD. |
| **Courtesy Micro-Batch Delivered** | Delivered 1–2 leads at `$0` (capped at 1 per client email per rolling 30 days). | Tracks goodwill deliveries and anti-farming enforcement. |
| **2x1 Lead Replacement Claimed** | Hard-bounce claim ID + 2 replacement leads issued. | Customer quality guarantee tracking. |

### Channel: `#michito-hitl-reviews` (Exception-Only Quality Reviews & Phase C2 P1 Escalations)

Clean, high-confidence orders remain silent. A card is dispatched only when an exception or hard budget/AI ceiling fires:

| Trigger / Alert | Condition | Order / Job Behavior | Operator Action (via `/admin`) |
| :--- | :--- | :--- | :--- |
| `zero_yield` | 0 qualified leads after bounded backfill rounds. | Held in `pending_hitl_review` (`$0` charged) when `hitl_hold_zero_yield_orders=true`. | Open `/admin` → **HITL Review Queue**, inspect rejected samples, resolve or re-run. |
| `low_yield` | Delivered `< 50%` of requested leads. | Normal delivery (`review_ready`) with downward-adjusted fair quote. | Verify whether local niche supply is genuinely scarce. |
| `high_contamination` | `>= 60%` of evaluated candidates rejected. | Normal delivery (`review_ready`). | Review AI-proposed negative terms and click **Approve Exclusions** if clean. |
| `borderline_leads` | Kept leads with confidence in `65–84` range. | Normal delivery (`review_ready`). | Spot-check sample leads; tune `relevance_min_confidence` if needed. |
| `reviewer_fallback` | All Gemini models failed; heuristic fallback ran. | Held in `pending_hitl_review` (`$0` charged) when `hitl_hold_fallback_orders=true`. | Check Gemini quota/model ladder before releasing order. |
| **`send_budget_cap_hitl_alert` (P1)** | Production hit `places_daily_call_budget` (30) or `places_monthly_call_budget` (900). | Hard-stopped at `$0.00` paid overage. | Follow direct card link to `{FRONTEND_URL}/admin` → **Live Controls** and flip `places_allow_paid_overage = true` only if paid overage is approved. |
| **`send_ai_outage_hitl_alert` (P1)** | Every model in `ai_model_ladder` entered 5-minute cooldown (deduplicated every 15 minutes). | Live orders held safely (`$0` charged). | Follow direct card link to `{FRONTEND_URL}/admin` → **Live Controls** to update `ai_model_ladder` JSON or inspect Gemini API status. |

---

## 3. Configuration & Secrets

Watchdog webhooks are mounted from Google Secret Manager into `michito-api`, `michito-batch-worker`, and `michito-lakehouse-enricher`:

```bash
ALERT_WEBHOOK_URL="https://hooks.slack.com/services/T00/B00/XXXXX"
ORDERS_FEED_WEBHOOK_URL="https://hooks.slack.com/services/T00/B00/YYYYY"
HITL_REVIEW_WEBHOOK_URL="https://hooks.slack.com/services/T00/B00/ZZZZZ"
```

If `ORDERS_FEED_WEBHOOK_URL` or `HITL_REVIEW_WEBHOOK_URL` is omitted, events automatically fall back to `ALERT_WEBHOOK_URL` so no critical alert is ever dropped.

---

## 4. Fail-Safe Principle

All outbound webhook calls are wrapped in non-blocking exception handlers. If Slack experiences downtime, **prospecting, Lakehouse enrichment, and payment webhooks never fail**. Every alert is also emitted to container `stdout` for Google Cloud Logging retention.
