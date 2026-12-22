#!/usr/bin/env bash
# ==============================================================================
# Michito Engine — Setup Automated Layer 1 Open-Registry Refresher on GCP
# Deploys Cloud Run Job (michito-open-registry-refresher) & Cloud Scheduler cron
# Runs monthly (1st of every month, 1:00 AM America/Bogota) at $0.00 API cost
# Refreshes 🇩🇴 DGII RNC, 🇨🇴 Confecámaras RUES, and 🇪🇨 SRI RUC / SERCOP non-destructively
# ==============================================================================

set -euo pipefail

ENV="${1:-staging}"
CRON_OVERRIDE="${2:-}"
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
        JOB_NAME="michito-open-registry-refresher"
        SCHEDULER_JOB_NAME="michito-monthly-registry-refresh-staging"
        IMAGE_TAG="staging"
        CRON_SCHEDULE="${CRON_OVERRIDE:-0 1 1 * *}"  # 1:00 AM on the 1st of every month
        TIME_ZONE="America/Bogota"
        DO_LIMIT="350000"
        CO_LIMIT_PER_CITY="1000"
        EC_LIMIT="50000"
        ;;
    prod|production)
        PROJECT_ID="michito-prod"
        REGION="us-central1"
        CLOUDSQL_INSTANCE="${PROJECT_ID}:${REGION}:michito-pg-prod"
        REPO_NAME="michito-repo"
        JOB_NAME="michito-open-registry-refresher"
        SCHEDULER_JOB_NAME="michito-monthly-registry-refresh-prod"
        IMAGE_TAG="prod"
        CRON_SCHEDULE="${CRON_OVERRIDE:-0 1 1 * *}"  # 1:00 AM on the 1st of every month
        TIME_ZONE="America/Bogota"
        DO_LIMIT="350000"
        CO_LIMIT_PER_CITY="1500"
        EC_LIMIT="100000"
        ;;
    *)
        echo "Usage: $0 [staging|prod] [optional-cron-expression]"
        echo "Example (quarterly): $0 prod '0 1 1 */3 *'"
        exit 1
        ;;
esac

REGISTRY_BASE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO_NAME}"
API_IMAGE="${REGISTRY_BASE}/backend:${IMAGE_TAG}"

echo "=============================================================================="
echo " Setting Up Layer 1 Open-Registry Refresher [${ENV_UPPER}]"
echo " Project:       ${PROJECT_ID}"
echo " Region:        ${REGION}"
echo " Cloud Run Job: ${JOB_NAME}"
echo " Image:         ${API_IMAGE}"
echo " Cron Schedule: ${CRON_SCHEDULE} (${TIME_ZONE})"
echo " Limits:        DO=${DO_LIMIT} | CO=${CO_LIMIT_PER_CITY}/city | EC=${EC_LIMIT}"
echo "=============================================================================="

# 2. Set active GCP project context
$GCLOUD config set project "${PROJECT_ID}" --quiet

# 3. Enable Cloud Scheduler API if not already active
echo ""
echo "--> [1/4] Ensuring Cloud Scheduler API is enabled..."
$GCLOUD services enable cloudscheduler.googleapis.com --project="${PROJECT_ID}" --quiet

# 4. Deploy or Update Ephemeral Cloud Run Job (2 vCPU / 2Gi RAM for 350k-row bulk ZIP streaming)
echo ""
echo "--> [2/4] Deploying Cloud Run Open-Registry Refresher Job (${JOB_NAME})..."
$GCLOUD run jobs deploy "${JOB_NAME}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --image="${API_IMAGE}" \
    --command="python" \
    --args="-m,src.entrypoints.workers.open_registry_refresher_job_runner" \
    --set-cloudsql-instances="${CLOUDSQL_INSTANCE}" \
    --tasks=1 \
    --max-retries=1 \
    --task-timeout=3600s \
    --cpu=2 \
    --memory=2Gi \
    --set-env-vars="ENVIRONMENT=${ENV},GCP_PROJECT_ID=${PROJECT_ID},REFRESHER_COUNTRIES=DO:CO:EC,REFRESHER_DO_LIMIT=${DO_LIMIT},REFRESHER_CO_LIMIT_PER_CITY=${CO_LIMIT_PER_CITY},REFRESHER_EC_LIMIT=${EC_LIMIT},SODA_USE_LIVE_API=true" \
    --set-secrets="DATABASE_URL=DATABASE_URL:latest,SECOP_APP_TOKEN=SECOP_APP_TOKEN:latest,ALERT_WEBHOOK_URL=ALERT_WEBHOOK_URL:latest" \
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
        --description="Monthly Layer 1 Open-Registry Lakehouse refresh (DO DGII RNC, CO RUES, EC SRI/SERCOP) preserving enrichment & Habeas Data." \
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
        --description="Monthly Layer 1 Open-Registry Lakehouse refresh (DO DGII RNC, CO RUES, EC SRI/SERCOP) preserving enrichment & Habeas Data." \
        --quiet
fi

echo ""
echo "=============================================================================="
echo " Open-Registry Refresher Scheduler Successfully Configured! [${ENV_UPPER}]"
echo " Cloud Run Job: ${JOB_NAME}"
echo " Scheduler Job: ${SCHEDULER_JOB_NAME}"
echo " Schedule:      ${CRON_SCHEDULE} (${TIME_ZONE})"
echo " Target URI:    ${JOB_URI}"
echo ""
echo " On-demand smoke test command (bounded):"
echo "   gcloud run jobs execute ${JOB_NAME} --project=${PROJECT_ID} --region=${REGION} --args='-m,src.entrypoints.workers.open_registry_refresher_job_runner,--countries,DO:CO:EC,--do-limit,500,--co-limit-per-city,25,--ec-limit-per-city,15' --wait"
echo "=============================================================================="
