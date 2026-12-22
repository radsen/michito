#!/usr/bin/env bash
# ==============================================================================
# Michito Engine — Setup Nightly Lakehouse Enricher Scheduler on GCP (Phase C1)
# Deploys Cloud Run Job (michito-lakehouse-enricher) and Cloud Scheduler trigger
# Runs at 3:00 AM America/Bogota (after 2:00 AM pre-warmer) at $0.00 API cost
# ==============================================================================

set -euo pipefail

ENV="${1:-staging}"
ENV_UPPER="$(echo "${ENV}" | tr '[:lower:]' '[:upper:]')"

# 1. Locate gcloud CLI
if command -v gcloud >/dev/null 2>&1; then
    GCLOUD="gcloud"
elif [ -x "/Users/radsen/google-cloud-sdk/bin/gcloud" ]; then
    GCLOUD="/Users/radsen/google-cloud-sdk/bin/gcloud"
else
    echo "ERROR: gcloud CLI not found in PATH or standard installation directory."
    exit 1
fi

case "${ENV}" in
    staging)
        PROJECT_ID="michito-staging"
        REGION="us-central1"
        CLOUDSQL_INSTANCE="${PROJECT_ID}:${REGION}:michito-pg-staging"
        REPO_NAME="michito-repo"
        JOB_NAME="michito-lakehouse-enricher"
        SCHEDULER_JOB_NAME="michito-nightly-enricher-staging"
        IMAGE_TAG="staging"
        CRON_SCHEDULE="0 3 * * *"  # 3:00 AM daily
        TIME_ZONE="America/Bogota"
        ;;
    prod|production)
        PROJECT_ID="michito-prod"
        REGION="us-central1"
        CLOUDSQL_INSTANCE="${PROJECT_ID}:${REGION}:michito-pg-prod"
        REPO_NAME="michito-repo"
        JOB_NAME="michito-lakehouse-enricher"
        SCHEDULER_JOB_NAME="michito-nightly-enricher-prod"
        IMAGE_TAG="prod"
        CRON_SCHEDULE="0 3 * * *"  # 3:00 AM daily
        TIME_ZONE="America/Bogota"
        ;;
    *)
        echo "Usage: $0 [staging|prod]"
        exit 1
        ;;
esac

REGISTRY_BASE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO_NAME}"
API_IMAGE="${REGISTRY_BASE}/backend:${IMAGE_TAG}"

echo "=============================================================================="
echo " Setting Up Lakehouse Enricher Scheduler [${ENV_UPPER}] (Phase C1)"
echo " Project:       ${PROJECT_ID}"
echo " Region:        ${REGION}"
echo " Cloud Run Job: ${JOB_NAME}"
echo " Image:         ${API_IMAGE}"
echo " Cron Schedule: ${CRON_SCHEDULE} (${TIME_ZONE})"
echo "=============================================================================="

# 2. Set active GCP project context
$GCLOUD config set project "${PROJECT_ID}" --quiet

# 3. Enable Cloud Scheduler API if not already active
echo ""
echo "--> [1/4] Ensuring Cloud Scheduler API is enabled..."
$GCLOUD services enable cloudscheduler.googleapis.com --project="${PROJECT_ID}" --quiet

# 4. Deploy or Update Ephemeral Cloud Run Job (mount optional Phase C2 Places & Slack secrets when enabled)
echo ""
echo "--> [2/4] Deploying Cloud Run Enricher Job (${JOB_NAME})..."
ENRICHER_SECRETS="DATABASE_URL=DATABASE_URL:latest,GEMINI_API_KEY=GEMINI_API_KEY:latest"
for opt_secret in GOOGLE_PLACES_API_KEY HITL_REVIEW_WEBHOOK_URL ALERT_WEBHOOK_URL; do
    opt_ver="$($GCLOUD secrets versions list "${opt_secret}" --project="${PROJECT_ID}" --filter="state=ENABLED" --format="value(name)" --limit=1 2>/dev/null || true)"
    if [ -n "${opt_ver}" ]; then
        echo "    + Mounting Secret Manager key: ${opt_secret}:latest"
        ENRICHER_SECRETS="${ENRICHER_SECRETS},${opt_secret}=${opt_secret}:latest"
    fi
done

$GCLOUD run jobs deploy "${JOB_NAME}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --image="${API_IMAGE}" \
    --command="python" \
    --args="-m,src.entrypoints.workers.enricher_job_runner" \
    --set-cloudsql-instances="${CLOUDSQL_INSTANCE}" \
    --tasks=1 \
    --max-retries=1 \
    --task-timeout=1800s \
    --cpu=2 \
    --memory=1Gi \
    --set-env-vars="ENVIRONMENT=${ENV},GCP_PROJECT_ID=${PROJECT_ID},ENRICHER_COUNTRIES=DO:CO:EC,ENRICHER_LIMIT_PER_COUNTRY=100,ENRICHER_MAX_WORKERS=16" \
    --set-secrets="${ENRICHER_SECRETS}" \
    --quiet

# 5. Resolve Compute Service Account and Grant Invoker IAM Role
echo ""
echo "--> [3/4] Configuring Cloud Scheduler IAM Invoker permissions..."
PROJECT_NUMBER="$($GCLOUD projects describe "${PROJECT_ID}" --format="value(projectNumber)")"
SA_EMAIL="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
echo "Service Account: ${SA_EMAIL}"

$GCLOUD run jobs add-iam-policy-binding "${JOB_NAME}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/run.invoker" \
    --quiet

# 6. Create or Update Google Cloud Scheduler HTTP Job
echo ""
echo "--> [4/4] Creating/Updating Google Cloud Scheduler Job (${SCHEDULER_JOB_NAME})..."
JOB_URI="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/${JOB_NAME}:run"

if $GCLOUD scheduler jobs describe "${SCHEDULER_JOB_NAME}" --project="${PROJECT_ID}" --location="${REGION}" >/dev/null 2>&1; then
    echo "Updating existing Cloud Scheduler job..."
    $GCLOUD scheduler jobs update http "${SCHEDULER_JOB_NAME}" \
        --project="${PROJECT_ID}" \
        --location="${REGION}" \
        --schedule="${CRON_SCHEDULE}" \
        --time-zone="${TIME_ZONE}" \
        --uri="${JOB_URI}" \
        --http-method=POST \
        --oauth-service-account-email="${SA_EMAIL}" \
        --description="Daily 3:00 AM demand-driven Lakehouse enricher (3-Gate verified precision, zero hallucination)." \
        --quiet
else
    echo "Creating new Cloud Scheduler job..."
    $GCLOUD scheduler jobs create http "${SCHEDULER_JOB_NAME}" \
        --project="${PROJECT_ID}" \
        --location="${REGION}" \
        --schedule="${CRON_SCHEDULE}" \
        --time-zone="${TIME_ZONE}" \
        --uri="${JOB_URI}" \
        --http-method=POST \
        --oauth-service-account-email="${SA_EMAIL}" \
        --description="Daily 3:00 AM demand-driven Lakehouse enricher (3-Gate verified precision, zero hallucination)." \
        --quiet
fi

echo ""
echo "=============================================================================="
echo " Lakehouse Enricher Scheduler Successfully Configured! [${ENV_UPPER}]"
echo " Cloud Run Job: ${JOB_NAME}"
echo " Scheduler Job: ${SCHEDULER_JOB_NAME}"
echo " Schedule:      ${CRON_SCHEDULE} (${TIME_ZONE})"
echo " Target URI:    ${JOB_URI}"
echo "=============================================================================="
