#!/usr/bin/env bash
# ==============================================================================
# Michito Engine — Setup Nightly Registry Cache Pre-Warming Scheduler on GCP
# Deploys Cloud Run Job (michito-cache-prewarmer) and Cloud Scheduler cron trigger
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
        JOB_NAME="michito-cache-prewarmer"
        SCHEDULER_JOB_NAME="michito-nightly-prewarm-staging"
        IMAGE_TAG="staging"
        CRON_SCHEDULE="0 2 * * *"  # 2:00 AM daily
        TIME_ZONE="America/Bogota"
        ;;
    prod|production)
        PROJECT_ID="michito-prod"
        REGION="us-central1"
        CLOUDSQL_INSTANCE="${PROJECT_ID}:${REGION}:michito-pg-prod"
        REPO_NAME="michito-repo"
        JOB_NAME="michito-cache-prewarmer"
        SCHEDULER_JOB_NAME="michito-nightly-prewarm-prod"
        IMAGE_TAG="prod"
        CRON_SCHEDULE="0 2 * * *"  # 2:00 AM daily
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
echo " Setting Up Registry Cache Pre-Warming Scheduler [${ENV_UPPER}]"
echo " Project:       ${PROJECT_ID}"
echo " Region:        ${REGION}"
echo " Cloud Run Job: ${JOB_NAME}"
echo " Image:         ${API_IMAGE}"
echo " Cron Schedule: ${CRON_SCHEDULE} (${TIME_ZONE})"
echo "=============================================================================="

# 2. Set active GCP project context
$GCLOUD config set project "${PROJECT_ID}" --quiet

# 2.1 Load Optional API Tokens from .env.${ENV} / .env.stg
ENV_OVERRIDE_FILE=".env.${ENV}"
if [ ! -f "${ENV_OVERRIDE_FILE}" ] && [ "${ENV}" = "staging" ] && [ -f ".env.stg" ]; then
    ENV_OVERRIDE_FILE=".env.stg"
fi

EXTRA_ENV_VARS=""
if [ -f "${ENV_OVERRIDE_FILE}" ]; then
    echo "--> Reading environment configurations from ${ENV_OVERRIDE_FILE}..."
    while IFS='=' read -r key val || [ -n "$key" ]; do
        clean_key=$(echo "$key" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
        clean_val=$(echo "$val" | sed -e 's/[[:space:]]*#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")
        case "$clean_key" in
            SECOP_APP_TOKEN|DGCP_API_KEY)
                if [ -n "$clean_val" ]; then
                    EXTRA_ENV_VARS="${EXTRA_ENV_VARS},${clean_key}=${clean_val}"
                fi
                ;;
        esac
    done < "${ENV_OVERRIDE_FILE}"
fi

# 3. Enable Cloud Scheduler API if not already active
echo ""
echo "--> [1/4] Ensuring Cloud Scheduler API is enabled..."
$GCLOUD services enable cloudscheduler.googleapis.com --project="${PROJECT_ID}" --quiet

# 4. Deploy or Update Ephemeral Cloud Run Job
echo ""
echo "--> [2/4] Deploying Cloud Run Pre-Warmer Job (${JOB_NAME})..."
$GCLOUD run jobs deploy "${JOB_NAME}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --image="${API_IMAGE}" \
    --command="python" \
    --args="-m,src.entrypoints.workers.prewarm_job_runner" \
    --set-cloudsql-instances="${CLOUDSQL_INSTANCE}" \
    --tasks=1 \
    --max-retries=1 \
    --task-timeout=3600s \
    --cpu=2 \
    --memory=2Gi \
    --set-env-vars="ENVIRONMENT=${ENV},GCP_PROJECT_ID=${PROJECT_ID},SODA_USE_LIVE_API=true,PREWARM_COUNTRIES=CO:DO:EC,PREWARM_LIMIT_PER_CITY=50,PREWARM_MAX_WORKERS=8${EXTRA_ENV_VARS}" \
    --set-secrets="DATABASE_URL=DATABASE_URL:latest" \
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
        --description="Daily 2:00 AM off-peak registry cache pre-warming across CO, DO, and EC." \
        --quiet
fi

echo ""
echo "=============================================================================="
echo " Pre-Warming Scheduler Successfully Configured! [${ENV_UPPER}]"
echo " Cloud Run Job: ${JOB_NAME}"
echo " Scheduler Job: ${SCHEDULER_JOB_NAME}"
echo " Schedule:      ${CRON_SCHEDULE} (${TIME_ZONE})"
echo " Target URI:    ${JOB_URI}"
echo "=============================================================================="
