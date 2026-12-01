# Michito Watchdog Alert Dispatcher Runbook
*Document Version: 2.0 • Operations, HITL Review & Observability Protocol • December 2026*

This guide details how the Michito Watchdog system monitors pipeline events, alerts operations teams on critical errors, dispatches exception-only Human-In-The-Loop (HITL) lead quality review cards, and announces business milestones in real time.

---

## 1. Overview & Channels

The Watchdog system (`WebhookAlertAdapter`) operates across three distinct Slack/Discord channels to separate operational emergencies, actionable HITL quality reviews, and commercial business activity:

```text
                                     [ Michito Engine ]
                                              │
          ┌───────────────────────────────────┼───────────────────────────────────┐
          ▼                                   ▼                                   ▼
[ Operational Emergencies ]       [ Exception-Only HITL Reviews ]       [ Commercial Milestones ]
  • Missing Paid Deliverables       • Zero / Low Qualified Yield          • New Order Placed
  • Dead-Lettered Retries (DLQ)     • High Contamination (>=60% rej.)     • Leads Ready & Quoted
  • Webhook Signature Tampering     • Borderline Leads (70-84 conf.)      • Wompi Payment Confirmed
  • Database Pool Exhaustion        • Relevance Reviewer Fallback         • 2x1 Replacement Issued
          │                                   │                                   │
          ▼                                   ▼                                   ▼
[ ALERT_WEBHOOK_URL ]             [ HITL_REVIEW_WEBHOOK_URL ]           [ ORDERS_FEED_WEBHOOK_URL ]
Channel: #michito-alerts          Channel: #michito-hitl-reviews        Channel: #michito-orders-feed
Severity: CRITICAL / ERROR        Severity: P1 ACTIONABLE REVIEW        Severity: INFO / SUCCESS
```

---

## 2. Event Types & Triggers

### Channel: `#michito-alerts` (Operational Emergencies)

| Event Trigger | Severity | Message Format | Operator Action |
| :--- | :--- | :--- | :--- |
| **Missing Deliverable on Download** | `ERROR` | `[ERROR] MISSING DELIVERABLE DOWNLOAD ATTEMPT: Buyer attempted to download {file_type} for paid order {order_id}, but file was not found in bucket.` | Immediate: Check worker logs, inspect Cloud Storage folder, run `./scripts/rerun_order.sh {order_id}` if needed. |
| **0 Qualified Leads Generated** | `WARNING` | `[WARNING] Order Failed - 0 Qualified Leads: Order {order_id} yielded 0 leads: No se encontraron prospectos que superaran los filtros.` | Investigate if SECOP II or SODA Socrata API was unreachable or if CIIU filter was overly restrictive. |
| **Invalid Payment Webhook Signature** | `WARNING` | `[WARNING] Invalid Wompi webhook signature received.` | Check if `WOMPI_EVENTS_SECRET` is out of sync or if unauthorized entity is probing the webhook. |
| **Database Pool Exhaustion** | `CRITICAL` | `[CRITICAL] OperationalError: too many connections.` | Increase PostgreSQL instance sizing or check for leaked SQLAlchemy sessions. |

### Channel: `#michito-orders-feed` (Business Milestones)

| Event Trigger | Format in Slack | Purpose |
| :--- | :--- | :--- |
| **New Order Placed** | `New Order Placed: Order {order_id} placed by {name} ({email}). Limit: {limit}, Tier: {tier}` | Real-time commercial pipeline visibility. |
| **Leads Ready & Awaiting Payment** | `Leads Ready & Awaiting Payment: Order {order_id} finished processing in {elapsed}s. {qualified} qualified leads generated. Total Quote: ${quote} COP` | Sales team alert to follow up with buyer if unpaid after 2 hours. |
| **Wompi Payment Confirmed** | `Wompi Payment Confirmed: Webhook verified! Order {order_id} paid. Deliverables unlocked for {name}.` | Instant payment notification; confirms revenue collection. |
| **2x1 Lead Replacement Claimed** | `Replacement Lead Issued: Buyer claimed 1 hard bounce on {order_id}. 2 replacement leads generated and added to manifest.` | Customer service assurance. |

### Channel: `#michito-hitl-reviews` (Exception-Only Human-In-The-Loop Quality Reviews)

Only one aggregated card is dispatched per order when at least one quality anomaly occurs (clean high-confidence orders stay silent):

| Trigger Code | Condition | Order State | Operator Action |
| :--- | :--- | :--- | :--- |
| `zero_yield` | 0 qualified leads after bounded closed-loop backfill | `pending_hitl_review` (when `hitl_hold_zero_yield_orders=true`) | Inspect `relevance_audit` rejected samples, refine brief/rubric or expand territory, then resolve via `POST /api/v1/admin/hitl/{review_id}/resolve` and re-run if appropriate. |
| `low_yield` | Delivered fewer than 50% of requested leads | Normal delivery (`review_ready`) | Verify whether niche supply is genuinely scarce or blocked by an overly strict rubric/exclusion rule. |
| `high_contamination` | >=60% of evaluated candidates rejected (`hitl_high_rejection_rate_pct`) | Normal delivery (`review_ready`) | Review `systemic_negative_terms` auto-learned by the reviewer to confirm registry noise is being pruned cleanly. |
| `borderline_leads` | Kept leads with confidence in `70-84` range | Normal delivery (`review_ready`) | Spot-check borderline accounts and tune `relevance_min_confidence` via `PATCH /api/v1/admin/settings` if needed. |
| `reviewer_fallback` | Gemini Flash exhausted retries and fell back to strict deterministic review | Normal or `pending_hitl_review` | Check Gemini API quota/latency in Cloud Logging and verify rejected/accepted sample quality. |

---

## 3. Configuration & Secrets

Watchdog webhooks are configured via environment variables or mounted from Google Secret Manager (`deploy.sh` mounts `HITL_REVIEW_WEBHOOK_URL:latest` automatically when an enabled version exists):

```bash
# Critical operational alerts
ALERT_WEBHOOK_URL="https://hooks.slack.com/services/T00/B00/XXXXX"

# Commercial order feed
ORDERS_FEED_WEBHOOK_URL="https://hooks.slack.com/services/T00/B00/YYYYY"

# Exception-only HITL quality reviews
HITL_REVIEW_WEBHOOK_URL="https://hooks.slack.com/services/T00/B00/ZZZZZ"
```

If `ORDERS_FEED_WEBHOOK_URL` or `HITL_REVIEW_WEBHOOK_URL` is omitted, events automatically fall back to `ALERT_WEBHOOK_URL` so no events are lost.

---

## 4. Fail-Safe Principle

The Watchdog adapter wraps all network operations in broad exception handlers. If Slack or Discord is experiencing downtime, **the core prospecting engine and payment processing will never fail or raise an unhandled exception**. All events are simultaneously written to container `stdout` for permanent capture in Google Cloud Logging.
