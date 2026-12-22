# Cloud Run Jobs: Decoupled Batch Worker & Autonomous Lakehouse Fleet
*Document Version: 2.0 • Decoupled Workers & Scheduled Lakehouse Jobs • December 2026*

This runbook documents the architecture, schedule topology, secret bindings, and CLI operations for **Michito's 4 Cloud Run Jobs**, all sharing the single multi-stage backend Docker container image (`us-central1-docker.pkg.dev/michito-<env>/michito-repo/backend:<env>`).

---

## 1. Fleet Overview (4 Isolated Jobs, $0 Idle Cost)

Keeping on-demand order fulfillment and the 3 autonomous Lakehouse schedules as separate Cloud Run Jobs gives us:
* **$0 Extra Fixed Cost:** Google Cloud Scheduler includes 3 free jobs/month per billing account, and Cloud Run Jobs bill strictly per execution second.
* **Fault & Timeout Isolation:** A slow government registry download (e.g. 22.1 MB 🇩🇴 DGII ZIP) never blocks nightly enrichment or live customer orders.
* **Least-Privilege Secret Mounting:** Only jobs that actually call paid/external APIs mount those secrets (e.g. `GOOGLE_PLACES_API_KEY` is mounted only where needed; `michito-open-registry-refresher` never touches AI or payment secrets).

| Cloud Run Job | Trigger / Cloud Scheduler Name | Schedule (`America/Bogota`) | Entrypoint Module | Purpose |
| :--- | :--- | :---: | :--- | :--- |
| **`michito-batch-worker`** | On-demand (triggered by `michito-api` on order intake) | Event-driven | `src.entrypoints.workers.job_runner` | Deep multi-country harvesting, AI relevance review, MX verification, XLSX/CSV/PDF deliverable generation, GCS upload & email/WhatsApp delivery. |
| **`michito-open-registry-refresher`** | `michito-monthly-registry-refresh-<env>` | `0 1 1 * *` (1st of month, 01:00) | `src.entrypoints.workers.open_registry_refresher_job_runner` | Non-destructive bulk refresh of 🇩🇴 `DGII_RNC.zip` (4 MB HTTP `Range` resume), 🇨🇴 `RUES` (`camara_comercio` top-10 cities), and 🇪🇨 `SRI`/`SERCOP`. |
| **`michito-cache-prewarmer`** | `michito-nightly-prewarm-<env>` | `0 2 * * *` (Daily, 02:00) | `src.entrypoints.workers.prewarm_job_runner` | Pre-warms top commercial hubs across 🇨🇴 / 🇩🇴 / 🇪🇨 into the Cloud SQL Lakehouse for sub-5s daytime order resolution. |
| **`michito-lakehouse-enricher`** | `michito-nightly-enricher-<env>` | `0 3 * * *` (Daily, 03:00) | `src.entrypoints.workers.enricher_job_runner` | 3-Gate zero-hallucination contact & website enrichment (Stage 1 Cross-Registry Join, Stage 2 Free DNS Probe + AI Binary Verifier, Stage 3 optional P0 Places). |

---

## 2. On-Demand Order Execution Flow (`michito-batch-worker`)

```text
[ Buyer Submits Order (min 25 leads) ]
         │  1. POST /api/v1/orders
         ▼
[ Michito Cloud Run API ]
         │  2. Creates order in PostgreSQL ('processing')
         │  3. Publishes job to Pub/Sub / Cloud Run Job
         ▼
[ Cloud Run Job: michito-batch-worker ]
         │  4. Multi-country harvest (Lakehouse + live SECOP/RUES/DGCP/SERCOP)
         │  5. Closed-loop AI Relevance Reviewer (GLOBAL_AI_MODEL_ROUTER)
         │  6. Website audit + direct socket MX verification + scoring
         │  7. Compiles XLSX, CSV, PDF Dossier -> GCS (gs://michito-<env>-deliverables/)
         │  8. Sends 0-attachment quote email ('review_ready') OR holds ('pending_hitl_review')
         ▼
[ Buyer Pays via Payment Gateway Webhook ]
         │  9. Webhook validates SHA-256 signature -> status = 'paid' / 'completed'
         │ 10. Unlocks signed download links & emails deliverables
         ▼
[ Order Delivered + TRM-Normalized Margin Logged to #michito-orders-feed ]
```

---

## 3. Setup & Deployment Scripts

Every scheduled job has an idempotent setup script in `scripts/` that deploys the Cloud Run Job, configures `roles/run.invoker` IAM permissions, and creates/updates the Cloud Scheduler cron trigger:

```bash
# 1. Deploy API, Web SPA, and michito-batch-worker (with full 422-test quality gate)
./deploy.sh staging all   # or: ./deploy.sh prod all

# 2. Deploy / update Monthly Layer 1 Open-Registry Refresher (0 1 1 * *)
./scripts/setup_registry_refresher_scheduler.sh staging   # or: prod

# 3. Deploy / update Nightly Cache Pre-Warmer (0 2 * * *)
./scripts/setup_prewarm_scheduler.sh staging              # or: prod

# 4. Deploy / update Nightly 3-Gate Lakehouse Enricher (0 3 * * *)
./scripts/setup_enricher_scheduler.sh staging             # or: prod
```

---

## 4. Non-Destructive Layer 1 Upsert Guarantees (`michito-open-registry-refresher`)

`upsert_registry_companies` enforces strict data-preservation rules whenever monthly government dumps refresh the Lakehouse:
* **Never overwrites `no_website_confirmed`:** Companies already verified as active with no website never have stale registry URLs resurrected.
* **Preserves 3NF `contact_channels`:** Verified emails, direct phones, WhatsApp links, and `enrichment_priority` remain intact.
* **Preserves Habeas Data (`suppressed_opt_out`):** Opted-out companies remain permanently suppressed across refreshes.
* **Resilient Portal Ingestion:**
  * 🇩🇴 `dgii.gov.do` (`DGII_RNC.zip`, ~22.1 MB) uses 4 MB HTTP `Range` (`206 Partial Content`) chunked resume + ZIP integrity checks to recover from upstream 8 MB TCP stream resets.
  * 🇨🇴 `datos.gov.co` `RUES` (`c82u-588k`) queries accent-free uppercase `camara_comercio` across the top 10 cities while excluding `PERSONA NATURAL` and `EN LIQUIDACION`.
  * 🇪🇨 `SRI RUC` supports bulk `.csv`/`.zip`/URL/`gs://` via `EC_SRI_RUC_URL`, gracefully degrading to `SERCOP`/`SuperCias` with timeout protection.

---

## 5. Operational CLI Commands

### Re-run a Single Customer Order
```bash
./scripts/rerun_order.sh <ORDER_ID>
# Or directly:
gcloud run jobs execute michito-batch-worker \
  --project=michito-prod \
  --region=us-central1 \
  --args="--order-id=<ORDER_ID>"
```

### Bounded On-Demand Smoke Test (Open-Registry Refresher)
```bash
gcloud run jobs execute michito-open-registry-refresher \
  --project=michito-staging \
  --region=us-central1 \
  --args='-m,src.entrypoints.workers.open_registry_refresher_job_runner,--countries,DO:CO:EC,--do-limit,500,--co-limit-per-city,25,--ec-limit-per-city,15' \
  --wait
```

### Trigger Nightly Enricher Manually
```bash
gcloud run jobs execute michito-lakehouse-enricher \
  --project=michito-staging \
  --region=us-central1 \
  --wait
```

### Inspect Recent Logs for Any Job
```bash
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="michito-lakehouse-enricher"' \
  --project=michito-prod \
  --limit=50 \
  --format="value(textPayload)"
```

### Pause / Resume Idle Staging Schedulers
```bash
gcloud scheduler jobs pause michito-nightly-prewarm-staging --project=michito-staging --location=us-central1
gcloud scheduler jobs pause michito-nightly-enricher-staging --project=michito-staging --location=us-central1
```

---

## 6. Local Development Execution

Run any job entrypoint directly against local SQLite or PostgreSQL without deploying to GCP:

```bash
PYTHONPATH=backend venv/bin/python -m src.entrypoints.workers.job_runner --order-id=ord_local_test_1
PYTHONPATH=backend venv/bin/python -m src.entrypoints.workers.enricher_job_runner --limit=25
PYTHONPATH=backend venv/bin/python -m src.entrypoints.workers.open_registry_refresher_job_runner --countries DO:CO --do-limit 100 --co-limit-per-city 10
```
