# Michito Staging Infrastructure & Deployment Runbook 🇨🇴

This document contains the complete step-by-step log of commands executed to provision the staging environment for Michito on Google Cloud Platform (GCP). All secrets, passwords, tokens, and sensitive identifiers have been sanitized and obfuscated.

---

## 1. Project Initialization & Billing Setup

### 1.1 Verify Active Authentication
Verify the active GCP identity executing the setup:
```bash
# List authenticated accounts and active credential
gcloud auth list
```

### 1.2 Locate Billing Account
Locate the valid billing account ID linked to your identity:
```bash
# Retrieve available billing accounts
gcloud billing accounts list
```

### 1.3 Create the Staging GCP Project
Create the isolated GCP project for staging workloads:
```bash
# Create project with a human-readable name
gcloud projects create michito-staging --name="Michito Staging"
```

### 1.4 Link Billing Account
Attach billing to enable resource creation (Cloud SQL, Cloud Run, Cloud Build):
```bash
# Link the project to your billing account ID (obfuscated)
gcloud billing projects link michito-staging --billing-account=[REDACTED_BILLING_ACCOUNT_ID]
```

### 1.5 Set Active Project Context
Set the default active project in gcloud CLI configuration:
```bash
# Set default project context
gcloud config set project michito-staging
```

---

## 2. Enable Required Google Cloud APIs

Enable all managed services required for serverless compute, relational storage, secret storage, remote image builds, object storage, and messaging:
```bash
# Enable foundational APIs in a single batch operation
gcloud services enable \
  run.googleapis.com \
  sqladmin.googleapis.com \
  secretmanager.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  storage.googleapis.com \
  pubsub.googleapis.com \
  compute.googleapis.com \
  --project=michito-staging
```

---

## 3. Artifact Registry (Container Storage)

Create an Artifact Registry repository in `us-central1` to store container images built remotely by Cloud Build:
```bash
# Create Docker repository for backend and web containers
gcloud artifacts repositories create michito-repo \
  --repository-format=docker \
  --location=us-central1 \
  --description="Michito Docker Repository" \
  --project=michito-staging
```

---

## 4. Google Cloud Storage Bucket

Create a dedicated bucket for order deliverable files (CSVs, XLSX files, executive teaser PDFs):
```bash
# Create bucket in us-central1 with uniform bucket-level access policy
gcloud storage buckets create gs://michito-staging-deliverables \
  --location=us-central1 \
  --uniform-bucket-level-access \
  --project=michito-staging
```

---

## 5. Google Cloud Pub/Sub Topic

Create the Pub/Sub topic used for asynchronous order fulfillment and queue processing:
```bash
# Create topic for incoming and processed orders
gcloud pubsub topics create michito-orders-staging --project=michito-staging
```

*(Note: The push subscription to the API endpoint is created after the backend Cloud Run service is deployed).*

---

## 6. Google Cloud SQL (PostgreSQL 16)

### 6.1 Provision Cloud SQL Instance
Provision a cost-optimized, persistent PostgreSQL 16 database (`db-f1-micro` Enterprise Edition) to eliminate cold-start latencies on payment webhooks:
```bash
# Provision PostgreSQL 16 micro instance in us-central1
gcloud sql instances create michito-pg-staging \
  --database-version=POSTGRES_16 \
  --tier=db-f1-micro \
  --edition=ENTERPRISE \
  --region=us-central1 \
  --storage-type=SSD \
  --storage-size=10GB \
  --storage-auto-increase \
  --project=michito-staging
```

### 6.2 Create Database
Create the application database inside the instance:
```bash
# Create logical database 'michito'
gcloud sql databases create michito \
  --instance=michito-pg-staging \
  --project=michito-staging
```

### 6.3 Create Application User (Secure Password Injection)
To avoid exposing plain-text passwords in command history or process inspection tables, inject the password via a temporary JSON flags file:
```bash
# Step 1: Write an ephemeral JSON payload containing the database password
cat <<EOF > /tmp/sql_user_flags.json
{
  "password": "[REDACTED_POSTGRES_APP_PASSWORD]"
}
EOF

# Step 2: Create the database user using the flags file
gcloud sql users create michito_app \
  --instance=michito-pg-staging \
  --flags-file=/tmp/sql_user_flags.json \
  --project=michito-staging

# Step 3: Immediately remove the ephemeral file
rm -f /tmp/sql_user_flags.json
```

---

## 7. Google Secret Manager

Store all sensitive environment variables in Secret Manager. Passing secrets via standard input (`--data-file=-`) prevents secret values from appearing in shell command logs.

### 7.1 Database Connection String
```bash
# Unix socket connection string utilized by Cloud Run Cloud SQL Proxy
echo -n "postgresql+asyncpg://michito_app:[REDACTED_POSTGRES_APP_PASSWORD]@/michito?host=/cloudsql/michito-staging:us-central1:michito-pg-staging" | \
  gcloud secrets create DATABASE_URL --data-file=- --project=michito-staging
```

### 7.2 Payment Gateway Secrets (Wompi 🇨🇴)
```bash
# Wompi sandbox public key
echo -n "[REDACTED_WOMPI_PUBLIC_KEY]" | \
  gcloud secrets create WOMPI_PUBLIC_KEY --data-file=- --project=michito-staging

# Wompi integrity secret used to sign transaction integrity hashes
echo -n "[REDACTED_WOMPI_INTEGRITY_SECRET]" | \
  gcloud secrets create WOMPI_INTEGRITY_SECRET --data-file=- --project=michito-staging

# Wompi event secret used to validate incoming webhook HMAC signatures
echo -n "[REDACTED_WOMPI_EVENTS_SECRET]" | \
  gcloud secrets create WOMPI_EVENTS_SECRET --data-file=- --project=michito-staging
```

### 7.3 Operational Webhooks & AI Services
```bash
# Critical alert webhook (Slack / Discord / Telegram -> #michito-alerts)
echo -n "[REDACTED_ALERT_WEBHOOK_URL]" | \
  gcloud secrets create ALERT_WEBHOOK_URL --data-file=- --project=michito-staging

# Commercial orders feed webhook (-> #michito-orders-feed)
echo -n "[REDACTED_ORDERS_FEED_WEBHOOK_URL]" | \
  gcloud secrets create ORDERS_FEED_WEBHOOK_URL --data-file=- --project=michito-staging

# Human-In-The-Loop (HITL) lead quality review webhook (-> #michito-hitl-reviews)
# Optional: if omitted or no enabled version exists, WebhookAlertAdapter falls back to ALERT_WEBHOOK_URL.
echo -n "[REDACTED_HITL_REVIEW_WEBHOOK_URL]" | \
  gcloud secrets create HITL_REVIEW_WEBHOOK_URL --data-file=- --project=michito-staging

# Or, if the secret already exists and you want to upload the value directly from .env.stg without echoing it:
grep '^HITL_REVIEW_WEBHOOK_URL=' .env.stg | cut -d'=' -f2- | tr -d '\r\n"' | \
  gcloud secrets versions add HITL_REVIEW_WEBHOOK_URL --data-file=- --project=michito-staging

# Google Gemini API key for Search Specialist brief parsing & Relevance Reviewer
echo -n "[REDACTED_GEMINI_API_KEY]" | \
  gcloud secrets create GEMINI_API_KEY --data-file=- --project=michito-staging
```

### 7.4 Public Procurement Registry Tokens
```bash
# Socrata Application Token for Colombia 🇨🇴 SECOP II SODA API
echo -n "[REDACTED_SECOP_APP_TOKEN]" | \
  gcloud secrets create SECOP_APP_TOKEN --data-file=- --project=michito-staging

# General Directorate of Public Procurement (DGCP) Token for Dominican Republic 🇩🇴
echo -n "[REDACTED_DGCP_API_KEY]" | \
  gcloud secrets create DGCP_API_KEY --data-file=- --project=michito-staging
```

---

## 8. IAM Role Bindings & Permissions

### 8.1 Identify Project Number & Service Accounts
```bash
# Extract numeric project identifier
PROJECT_NUMBER=$(gcloud projects describe michito-staging --format='value(projectNumber)')
```

### 8.2 Grant Permissions to Cloud Run Compute Service Account
Cloud Run executes under the Compute default service account (`${PROJECT_NUMBER}-compute@developer.gserviceaccount.com`). Grant it access to Secret Manager, Cloud SQL, Cloud Storage, and Pub/Sub:
```bash
# Secret Manager Secret Accessor (to read secrets on container startup)
gcloud projects add-iam-policy-binding michito-staging \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"

# Cloud SQL Client (to connect via Cloud SQL Proxy unix socket)
gcloud projects add-iam-policy-binding michito-staging \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/cloudsql.client"

# Storage Object Admin (to write and read deliverables in GCS)
gcloud projects add-iam-policy-binding michito-staging \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/storage.objectAdmin"

# Pub/Sub Publisher & Subscriber (to publish and consume order messages)
gcloud projects add-iam-policy-binding michito-staging \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/pubsub.publisher"

gcloud projects add-iam-policy-binding michito-staging \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/pubsub.subscriber"
```

### 8.3 Grant Permissions to Cloud Build Service Account
Cloud Build requires permission to push built container images to Artifact Registry:
```bash
# Artifact Registry Writer role for Cloud Build
gcloud projects add-iam-policy-binding michito-staging \
  --member="serviceAccount:${PROJECT_NUMBER}@cloudbuild.gserviceaccount.com" \
  --role="roles/artifactregistry.writer"
```

---

## 9. Remote Container Builds via Cloud Build

Because local Docker was not installed on the development workstation, all container images were built remotely on Google Cloud Build using `gcloud builds submit`.

### 9.1 Build Backend API Container
```bash
# Submit backend context to Cloud Build and tag image in Artifact Registry
gcloud builds submit \
  --tag us-central1-docker.pkg.dev/michito-staging/michito-repo/michito-api:latest \
  -f backend/Dockerfile . \
  --project=michito-staging
```

### 9.2 Build Web Client Container
```bash
# Submit web client context to Cloud Build and tag image in Artifact Registry
gcloud builds submit \
  --tag us-central1-docker.pkg.dev/michito-staging/michito-repo/michito-web:latest \
  -f clients/web/Dockerfile . \
  --project=michito-staging
```

---

## 10. Cloud Run Service Deployment

### 10.1 Deploy Backend API Service
Deploy `michito-api` with Cloud SQL connection socket and secrets mapped to container environment variables:
```bash
gcloud run deploy michito-api \
  --image=us-central1-docker.pkg.dev/michito-staging/michito-repo/michito-api:latest \
  --region=us-central1 \
  --platform=managed \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=5 \
  --memory=1Gi \
  --cpu=1 \
  --add-cloudsql-instances=michito-staging:us-central1:michito-pg-staging \
  --set-env-vars=ENVIRONMENT=staging,DEFAULT_COUNTRY=CO,DELIVERABLES_BUCKET=michito-staging-deliverables,PUBSUB_ORDER_TOPIC=michito-orders-staging \
  --set-secrets=DATABASE_URL=DATABASE_URL:latest,WOMPI_PUBLIC_KEY=WOMPI_PUBLIC_KEY:latest,WOMPI_INTEGRITY_SECRET=WOMPI_INTEGRITY_SECRET:latest,WOMPI_EVENTS_SECRET=WOMPI_EVENTS_SECRET:latest,ALERT_WEBHOOK_URL=ALERT_WEBHOOK_URL:latest,ORDERS_FEED_WEBHOOK_URL=ORDERS_FEED_WEBHOOK_URL:latest,HITL_REVIEW_WEBHOOK_URL=HITL_REVIEW_WEBHOOK_URL:latest,GEMINI_API_KEY=GEMINI_API_KEY:latest,SECOP_APP_TOKEN=SECOP_APP_TOKEN:latest,DGCP_API_KEY=DGCP_API_KEY:latest \
  --project=michito-staging
```
*Resulting Endpoint*: `https://michito-api-limgi3puaq-uc.a.run.app`

### 10.2 Deploy Web Client Service
Deploy `michito-web` pointing its Nginx reverse proxy to the backend API URL:
```bash
gcloud run deploy michito-web \
  --image=us-central1-docker.pkg.dev/michito-staging/michito-repo/michito-web:latest \
  --region=us-central1 \
  --platform=managed \
  --allow-unauthenticated \
  --port=8080 \
  --min-instances=0 \
  --max-instances=5 \
  --memory=256Mi \
  --cpu=1 \
  --set-env-vars=BACKEND_URL=https://michito-api-limgi3puaq-uc.a.run.app \
  --project=michito-staging
```
*Resulting Endpoint*: `https://michito-web-limgi3puaq-uc.a.run.app`

---

## 11. Wire Pub/Sub Push Subscription

Configure Pub/Sub to push queued order events directly into the backend API webhook:
```bash
# Create push subscription delivering to Cloud Run API endpoint
gcloud pubsub subscriptions create michito-worker-sub-staging \
  --topic=michito-orders-staging \
  --push-endpoint=https://michito-api-limgi3puaq-uc.a.run.app/api/v1/pubsub/orders \
  --ack-deadline=60 \
  --project=michito-staging
```

---

## 12. Automated Deployment Script (`deploy.sh`)

All the build and deployment steps above have been unified into `deploy.sh`. For subsequent staging updates, simply run:

```bash
# Deploy both backend and web to staging
./deploy.sh staging

# Deploy only the backend API
./deploy.sh staging --only-api

# Deploy only the web frontend
./deploy.sh staging --only-web
```

---

## 13. Health & Connectivity Verification

### 13.1 Backend Health & Docs
```bash
# Verify API OpenAPI documentation availability
curl -s -o /dev/null -w "%{http_code}\n" https://michito-api-limgi3puaq-uc.a.run.app/docs
# Expected: 200
```

### 13.2 Web Frontpage & Reverse Proxy Check
```bash
# Verify SPA index delivery
curl -s -o /dev/null -w "%{http_code}\n" https://michito-web-limgi3puaq-uc.a.run.app/
# Expected: 200

# Verify Nginx reverse proxy to database query through Cloud SQL
curl -s https://michito-web-limgi3puaq-uc.a.run.app/api/v1/taxonomy/roles?limit=2
# Expected: JSON response containing role definitions
```

### 13.3 Test Order Creation & Processing
```bash
# Submit sample order to test full quotation, database persistence, and deliverable creation
curl -s -X POST https://michito-api-limgi3puaq-uc.a.run.app/api/v1/orders \
  -H "Content-Type: application/json" \
  -d '{
    "client": {
      "name": "Staging Verification Test",
      "email": "test@michito.co",
      "phone": "+573001234567"
    },
    "request": {
      "city": "Medellín",
      "tier": 2,
      "limit": 10
    }
  }'
```
Expected output: JSON containing order ID (e.g. `ord_...`), calculated price, teaser summary, and deliverable file paths.

---

## 14. Decoupled Cloud Run Jobs Operational Commands

### 14.1 Create or Update the Batch Harvesting Job
```bash
# Deploy batch worker container as Cloud Run Job
gcloud run jobs deploy michito-batch-worker \
  --image=us-central1-docker.pkg.dev/michito-staging/michito-repo/backend:staging \
  --region=us-central1 \
  --set-cloudsql-instances=michito-staging:us-central1:michito-pg-staging \
  --set-env-vars=DATABASE_URL="postgresql://michito_user:[DB_PASS]@/michito_db?host=/cloudsql/michito-staging:us-central1:michito-pg-staging",GCS_DELIVERABLES_BUCKET="michito-staging-deliverables",MICHITO_ENV="staging",GOOGLE_CLOUD_PROJECT="michito-staging",GCP_REGION="us-central1" \
  --max-retries=2 \
  --task-timeout=1800s \
  --project=michito-staging
```

### 14.2 Manually Execute Job for an Order
```bash
# Execute harvesting for a specific order ID
gcloud run jobs execute michito-batch-worker \
  --region=us-central1 \
  --project=michito-staging \
  --args="--order-id=ord_staging_test_101"
```

### 14.3 Inspect Job Logs in Real Time
```bash
# Stream execution logs
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="michito-batch-worker"' \
  --project=michito-staging \
  --limit=50 \
  --format="value(textPayload)"
```

---

## 15. Quality Gate & Automated Test Battery Commands

Run the full testing battery before any promotion to staging or production:

```bash
# 1. Deploy-Gate Backend Test Battery (422 tests across unit, integration, and e2e; 430 including top-level admin tests)
PYTHONPATH=backend ALLOW_STATUTORY_FALLBACK=true TESTING=1 venv/bin/pytest backend/tests/unit backend/tests/integration backend/tests/e2e -q

# 2. Full Backend Suite (430 tests including Admin Console 2FA, Orders, Enrichment APIs)
PYTHONPATH=backend ALLOW_STATUTORY_FALLBACK=true TESTING=1 venv/bin/pytest backend/tests -q

# 3. Web Frontend Production Build Check & Admin E2E
cd clients/web && npm run build
npx playwright test e2e/admin-console.spec.ts
```

All 422 deploy-gate backend tests must pass (100% green) before `./deploy.sh staging all` or `./deploy.sh prod all` proceeds.

---

## 16. Dynamic Relational Taxonomy Migration & Multi-Country Architecture

Michito deploys a normalized 9-table relational taxonomy engine directly in PostgreSQL. It eliminates hardcoded taxonomy catalogs from source code, enabling autonomous agents to learn new economic patterns and buying persona associations at runtime without requiring application re-deployment.

### 16.1 Automated Idempotent Migration
The migration runs automatically inside the FastAPI lifespan handler and the `OrderWorkerDaemon` on startup. To execute it manually against any database:
```bash
# Migrate and seed all 9 taxonomy tables
python backend/scripts/migrate_relational_taxonomy.py --db-url="postgresql+psycopg://user:pass@host:5432/dbname"
```

### 16.2 The 9 Relational Taxonomy Tables
| Table | Rows | Purpose |
| :--- | :---: | :--- |
| `taxonomy_locations` | 23 | Administrative territories, metro clusters & concentric expansion rings |
| `taxonomy_roles` | 34 | Normalized B2B corporate personas and seniority levels |
| `taxonomy_sectors` | 12 | Latin American macro economic sectors (ISIC Section Mappings) |
| `taxonomy_isic_codes` | 247 | Universal UN ISIC Rev. 4 / DANE CIIU economic activities |
| `taxonomy_isic_country_registries` | 739 | Cross-country adaptations (DANE Colombia, DGII DR, SuperCias Ecuador) |
| `taxonomy_isic_role_links` | 3,943 | Country-calibrated buying persona links (typical buyers per activity) |
| `taxonomy_sector_isic_links` | 717 | Sector-to-activity assignments and division memberships |
| `taxonomy_semantic_patterns` | 28+ | Seed & agent-learned regex patterns for sub-millisecond classification |
| `taxonomy_exclusion_rules` | 18 | Bankrupt/liquidator placeholders and cross-sector contamination rules |

### 16.3 Production Live SODA API Configuration
Staging and production containers run with `SODA_USE_LIVE_API=true` injected via `deploy.sh`. This enables live querying against official government SODA endpoints (SECOP II, Supersociedades) with SODA `$offset` pagination ladders and concentric metropolitan valley expansions.

---

## 17. Registry Cache Pre-Warming & Nightly Cloud Scheduler

Michito includes an autonomous, off-peak registry cache pre-warming engine to ensure daytime customer orders resolve in under 5 seconds directly from the Cloud SQL Lakehouse mirror, completely bypassing government API rate limits (e.g. DGCP 🇩🇴 60 req/min limit).

### 17.1 Automated Setup Script
Run the automated deployment script to deploy both the Cloud Run Job and Cloud Scheduler cron trigger in a single command:
```bash
# Deploy pre-warmer and scheduler to staging
./scripts/setup_prewarm_scheduler.sh staging

# Or for production
./scripts/setup_prewarm_scheduler.sh prod
```

### 17.2 Cloud Run Job Specification (`michito-cache-prewarmer`)
* **Entrypoint**: `python -m src.entrypoints.workers.prewarm_job_runner`
* **Target Commercial Hubs**:
  * 🇨🇴 Colombia: Medellín, Bogotá, Cali, Barranquilla, Bucaramanga
  * 🇩🇴 Dominican Republic: Santo Domingo, Santiago de los Caballeros
  * 🇪🇨 Ecuador: Quito, Guayaquil, Cuenca
* **Tasks**: 1 task, 2 vCPU, 2 GiB memory, 3600s timeout.
* **Secrets Mounted**: `DATABASE_URL`, `SECOP_APP_TOKEN`, `DGCP_API_KEY`.

### 17.3 Cloud Scheduler Trigger Specification (`michito-nightly-prewarm-staging`)
* **Schedule**: `0 2 * * *` (2:00 AM daily, `America/Bogota` COT).
* **Target URI**: `https://us-central1-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/michito-staging/jobs/michito-cache-prewarmer:run`
* **HTTP Method**: `POST`
* **Auth**: OAuth token using Compute Engine default service account with `roles/run.invoker`.

### 17.4 Manual On-Demand Execution
To trigger a pre-warming run manually in staging without waiting for the 2:00 AM schedule:
```bash
# Execute job on-demand
gcloud run jobs execute michito-cache-prewarmer \
  --project=michito-staging \
  --region=us-central1

# Stream real-time pre-warming logs
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="michito-cache-prewarmer"' \
  --project=michito-staging \
  --limit=40 \
  --format="value(textPayload)"
```

---

## 18. Admin Console v2, Runtime Tuning & HITL Operations (Zero-Redeploy)

All **28 hot-reloadable runtime guardrails** (`system_settings` PostgreSQL table, 60-second TTL cache), HITL queue items, TRM-normalized order margins, and Lakehouse enrichment QA actions are now managed directly through the **Standalone Admin Console v2 (`/admin`)** protected by **Option A 2FA** (allowlisted email + passphrase + 6-digit SMTP OTP via `notificaciones@michito.app` + signed `HttpOnly; SameSite=Strict` cookie).

* Full operator walkthrough, all 28 runtime setting keys, and P1 Slack escalation playbooks: see [ADMIN_OPERATOR_RUNBOOK.md](file:///Users/radsen/dev/chiketto/michito/docs/operations/ADMIN_OPERATOR_RUNBOOK.md).
* Full 4-job Cloud Run Jobs & Cloud Scheduler reference (`michito-batch-worker`, `michito-open-registry-refresher`, `michito-cache-prewarmer`, `michito-lakehouse-enricher`): see [cloud_run_jobs.md](file:///Users/radsen/dev/chiketto/michito/docs/integrations/cloud_run_jobs.md).

For break-glass CLI operations, authenticated `X-Admin-Api-Key` API endpoints remain available:

```bash
# Inspect active runtime settings (DB -> .env -> code default)
curl -s "${API_URL}/api/v1/admin/settings" \
  -H "X-Admin-Api-Key: ${ADMIN_API_KEY}"

# Tune a threshold live without redeploying
curl -s -X PATCH "${API_URL}/api/v1/admin/settings" \
  -H "Content-Type: application/json" \
  -H "X-Admin-Api-Key: ${ADMIN_API_KEY}" \
  -d '{"key": "relevance_min_confidence", "value": "80"}'
```

---

## 19. Production Environment Reference (`michito-prod` — LIVE at `https://michito.app`)

Production cutover was completed and verified in December 2026 (`michito-api-00008-d98`, `michito-web-00005-pmt`, AWS Mail Manager `notificaciones@michito.app`, live Wompi webhook, and all 3 autonomous Cloud Scheduler jobs). Use this section as the disaster-recovery and secret-rotation playbook.

### 19.1 Canonical `.env.prod` Identifiers
All `.env.*` files follow the standardized 10-section layout in `.env.example`. Key non-secret values in `.env.prod`:
* `ENVIRONMENT=production`
* `GCP_PROJECT_ID=michito-prod` / `GOOGLE_CLOUD_PROJECT=michito-prod`
* `GCS_BUCKET_NAME=michito-prod-deliverables`
* `PUBSUB_TOPIC_ORDERS=michito-orders-prod` / `PUBSUB_SUBSCRIPTION_WORKER=michito-worker-sub-prod`
* `FRONTEND_URL=https://michito.app`
* `ADMIN_ALLOWED_EMAILS=<comma-separated operator emails>` (auto-converted to `;` by `deploy.sh` for Cloud Run)
* `SMTP_HOST=ffjs4uukjcc8.fips.wmjb.mail-manager-smtp.amazonaws.com` (`SMTP_PORT=587`, `SMTP_FROM="Michito Engine <notificaciones@michito.app>"`)

### 19.2 Provision Production GCP Project & Core Infrastructure
```bash
# 1. Create & link project
gcloud projects create michito-prod --name="Michito Production"
gcloud billing projects link michito-prod --billing-account=[REDACTED_BILLING_ACCOUNT_ID]
gcloud config set project michito-prod

# 2. Enable required APIs (including Cloud Scheduler for nightly pre-warming)
gcloud services enable \
  run.googleapis.com \
  sqladmin.googleapis.com \
  secretmanager.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  storage.googleapis.com \
  pubsub.googleapis.com \
  compute.googleapis.com \
  cloudscheduler.googleapis.com \
  --project=michito-prod

# 3. Artifact Registry, GCS bucket, Pub/Sub topic
gcloud artifacts repositories create michito-repo \
  --repository-format=docker \
  --location=us-central1 \
  --description="Michito Production Docker Repository" \
  --project=michito-prod

gcloud storage buckets create gs://michito-prod-deliverables \
  --location=us-central1 \
  --uniform-bucket-level-access \
  --project=michito-prod

gcloud pubsub topics create michito-orders-prod --project=michito-prod

# 4. Provision Cloud SQL PostgreSQL 16 (production tier with automated backups)
gcloud sql instances create michito-pg-prod \
  --database-version=POSTGRES_16 \
  --tier=db-g1-small \
  --edition=ENTERPRISE \
  --region=us-central1 \
  --storage-type=SSD \
  --storage-size=20GB \
  --storage-auto-increase \
  --backup-start-time=07:00 \
  --project=michito-prod

gcloud sql databases create michito --instance=michito-pg-prod --project=michito-prod

# Create DB user securely via ephemeral JSON flags file (then delete the file)
cat <<EOF > /tmp/sql_prod_user_flags.json
{
  "--password": "[REDACTED_PROD_POSTGRES_PASSWORD]"
}
EOF
gcloud sql users create michito_app \
  --instance=michito-pg-prod \
  --flags-file=/tmp/sql_prod_user_flags.json \
  --project=michito-prod
rm -f /tmp/sql_prod_user_flags.json
```

### 19.3 Provision Production Secret Manager Keys (10 Secrets)
Use **LIVE** Wompi production keys (`pub_prod_*`, `prod_integrity_*`, `prod_events_*`), **never** sandbox keys:
```bash
# 1. Database URL (psycopg/Cloud SQL unix socket)
printf '%s' "postgresql+psycopg://michito_app:[REDACTED_PROD_POSTGRES_PASSWORD]@/michito?host=/cloudsql/michito-prod:us-central1:michito-pg-prod" | \
  gcloud secrets create DATABASE_URL --data-file=- --project=michito-prod

# 2-4. Live Wompi Colombia 🇨🇴 Payment Keys
printf '%s' "[REDACTED_WOMPI_PROD_PUBLIC_KEY]" | gcloud secrets create WOMPI_PUBLIC_KEY --data-file=- --project=michito-prod
printf '%s' "[REDACTED_WOMPI_PROD_INTEGRITY_SECRET]" | gcloud secrets create WOMPI_INTEGRITY_SECRET --data-file=- --project=michito-prod
printf '%s' "[REDACTED_WOMPI_PROD_EVENTS_SECRET]" | gcloud secrets create WOMPI_EVENTS_SECRET --data-file=- --project=michito-prod

# 5-7. Slack Operational, Commercial & HITL Review Webhooks
printf '%s' "[REDACTED_PROD_ALERT_WEBHOOK_URL]" | gcloud secrets create ALERT_WEBHOOK_URL --data-file=- --project=michito-prod
printf '%s' "[REDACTED_PROD_ORDERS_FEED_WEBHOOK_URL]" | gcloud secrets create ORDERS_FEED_WEBHOOK_URL --data-file=- --project=michito-prod
printf '%s' "[REDACTED_PROD_HITL_REVIEW_WEBHOOK_URL]" | gcloud secrets create HITL_REVIEW_WEBHOOK_URL --data-file=- --project=michito-prod

# 8-10. Gemini Flash AI & Government Registry API Tokens (🇨🇴 SECOP + 🇩🇴 DGCP)
printf '%s' "[REDACTED_GEMINI_API_KEY]" | gcloud secrets create GEMINI_API_KEY --data-file=- --project=michito-prod
printf '%s' "[REDACTED_SECOP_APP_TOKEN]" | gcloud secrets create SECOP_APP_TOKEN --data-file=- --project=michito-prod
printf '%s' "[REDACTED_DGCP_API_KEY]" | gcloud secrets create DGCP_API_KEY --data-file=- --project=michito-prod

# 11-15. Hardened Runtime Auth, 2FA Session, SMTP & Optional Places Secrets (auto-mounted by deploy.sh)
printf '%s' "[REDACTED_ADMIN_API_KEY]" | gcloud secrets create ADMIN_API_KEY --data-file=- --project=michito-prod
printf '%s' "[REDACTED_ADMIN_SESSION_SECRET]" | gcloud secrets create ADMIN_SESSION_SECRET --data-file=- --project=michito-prod
printf '%s' "[REDACTED_STREAM_SECRET_KEY]" | gcloud secrets create STREAM_SECRET_KEY --data-file=- --project=michito-prod
printf '%s' "[REDACTED_SMTP_PASSWORD]" | gcloud secrets create SMTP_PASSWORD --data-file=- --project=michito-prod
printf '%s' "[REDACTED_GOOGLE_PLACES_API_KEY]" | gcloud secrets create GOOGLE_PLACES_API_KEY --data-file=- --project=michito-prod
```

### 19.4 Production IAM Bindings
```bash
PROJECT_NUMBER=$(gcloud projects describe michito-prod --format='value(projectNumber)')

for ROLE in \
  roles/secretmanager.secretAccessor \
  roles/cloudsql.client \
  roles/storage.objectAdmin \
  roles/pubsub.publisher \
  roles/pubsub.subscriber; do
  gcloud projects add-iam-policy-binding michito-prod \
    --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
    --role="${ROLE}"
done

gcloud projects add-iam-policy-binding michito-prod \
  --member="serviceAccount:${PROJECT_NUMBER}@cloudbuild.gserviceaccount.com" \
  --role="roles/artifactregistry.writer"
```

### 19.5 Deploy Production Services & All 3 Autonomous Schedulers
```bash
# 1. Deploy API, Batch Worker Job, Pub/Sub Push Subscription, and Web SPA
./deploy.sh prod all

# 2. Deploy Monthly 1st 01:00 COT Layer 1 Open-Registry Refresher (🇩🇴, 🇨🇴, 🇪🇨)
./scripts/setup_registry_refresher_scheduler.sh prod

# 3. Deploy Nightly 02:00 COT Lakehouse Cache Pre-Warmer (🇨🇴, 🇩🇴, 🇪🇨)
./scripts/setup_prewarm_scheduler.sh prod

# 4. Deploy Nightly 03:00 COT 3-Gate Zero-Hallucination Lakehouse Enricher (Phase C2)
./scripts/setup_enricher_scheduler.sh prod
```

### 19.6 Post-Deploy Production Cutover Verification
1. **Wompi Live Webhook**: Register `https://<PROD_API_URL>/api/v1/webhooks/wompi` in the **Production** Wompi Merchant Dashboard and confirm the `WOMPI_EVENTS_SECRET` matches.
2. **Health & DB Schema Check**: Confirm `GET /docs` returns `200`, `GET /api/v1/taxonomy/roles?limit=2` returns roles, and `GET /api/v1/admin/settings` returns runtime defaults.
3. **End-to-End Smoke Order**: Place 1 real small order in Colombia 🇨🇴 and 1 in Dominican Republic 🇩🇴, confirm dual-currency COP quote + Wompi checkout signature loads cleanly, and confirm Slack notifications reach `#michito-orders-feed` and `#michito-hitl-reviews`.




