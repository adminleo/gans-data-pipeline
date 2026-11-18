#!/usr/bin/env bash
# Phase 2: put the pipeline in Google Cloud.
#
# Idempotent — every step checks before it creates, so a re-run after a failure
# continues instead of erroring. Run it with a project id:
#
#     ./scripts/deploy_gcp.sh my-gans-project
#
# COST, because the brief's "you will not spend a single euro" is true only
# while the trial credit lasts: Cloud SQL has no free tier. The smallest
# instance (db-f1-micro) is roughly EUR 8-10 a month in europe-west3. Cloud
# Functions and Scheduler stay inside their free quotas at one run a day.
# scripts/teardown_gcp.sh removes all of it; run it when the project is done.
set -euo pipefail

PROJECT="${1:-${GCP_PROJECT:-}}"
REGION="${GCP_REGION:-europe-west3}"          # Frankfurt: EU data, one region
INSTANCE="${SQL_INSTANCE:-gans-mysql}"
DB_NAME="${MYSQL_DATABASE:-gans}"
DB_USER="${MYSQL_USER:-gans}"
FUNCTION="${FUNCTION_NAME:-gans-pipeline}"
JOB="${SCHEDULER_JOB:-gans-daily}"
SA="${SERVICE_ACCOUNT:-gans-scheduler}"

[ -n "$PROJECT" ] || { echo "usage: $0 <gcp-project-id>" >&2; exit 2; }
command -v gcloud >/dev/null || { echo "gcloud not installed" >&2; exit 2; }

# Secrets come from .env and are never passed on a command line that would land
# in shell history or in the process list.
[ -f .env ] || { echo ".env missing — copy .env.example and fill it in" >&2; exit 2; }
set -a; . <(grep -E '^[A-Za-z_][A-Za-z0-9_]*=' .env); set +a
: "${OPENWEATHER_API_KEY:?set in .env}"
: "${MYSQL_PASSWORD:?set in .env}"

say() { printf '\n== %s\n' "$*"; }
exists() { "$@" >/dev/null 2>&1; }

gcloud config set project "$PROJECT" >/dev/null

say "enabling the APIs this needs"
gcloud services enable \
    sqladmin.googleapis.com cloudfunctions.googleapis.com run.googleapis.com \
    cloudbuild.googleapis.com cloudscheduler.googleapis.com \
    secretmanager.googleapis.com --quiet

BUCKET_NAME="${SNAPSHOT_BUCKET:-$PROJECT-snapshot}"
say "bucket gs://$BUCKET_NAME"
exists gcloud storage buckets describe "gs://$BUCKET_NAME" \
    || gcloud storage buckets create "gs://$BUCKET_NAME" --location="$REGION" \
         --uniform-bucket-level-access --quiet
# Deliberately NOT made public: a Domain Restricted Sharing org policy rejects
# allUsers with "HTTPError 412 ... do not belong to a permitted customer", and
# relaxing an org-wide security policy for a course project is the wrong trade.
# The published snapshot reaches the page another way; see README.

say "Cloud SQL instance $INSTANCE"
if exists gcloud sql instances describe "$INSTANCE"; then
    echo "   already there"
else
    # No public IP by default would be safer still, but the Cloud Function
    # connects over the Cloud SQL connector, and --no-assign-ip needs a VPC
    # connector the free trial does not always allow. Access is instead
    # restricted to the function's service account.
    gcloud sql instances create "$INSTANCE" \
        --database-version=MYSQL_8_0 --tier=db-f1-micro --region="$REGION" \
        --storage-size=10GB --storage-auto-increase --quiet
fi
exists gcloud sql databases describe "$DB_NAME" --instance="$INSTANCE" \
    || gcloud sql databases create "$DB_NAME" --instance="$INSTANCE" --quiet
exists gcloud sql users describe "$DB_USER" --instance="$INSTANCE" \
    || gcloud sql users create "$DB_USER" --instance="$INSTANCE" \
         --password="$MYSQL_PASSWORD" --quiet

say "schema"
# Imported through the bucket rather than over the Cloud SQL proxy. The proxy
# authenticates with Application Default Credentials, which `gcloud auth login`
# does NOT provide — it fails with "invalid_grant / reauth related error", a
# message that says nothing about ADC. `gcloud sql import` uses gcloud's own
# credentials and needs no local client at all.
CONN="$(gcloud sql instances describe "$INSTANCE" --format='value(connectionName)')"
SQL_SA="$(gcloud sql instances describe "$INSTANCE" --format='value(serviceAccountEmailAddress)')"
{ echo "USE $DB_NAME;"; cat sql/schema.sql; } > /tmp/gans_schema.$$.sql
gcloud storage cp "/tmp/gans_schema.$$.sql" "gs://$BUCKET_NAME/schema.sql" --quiet >/dev/null
rm -f "/tmp/gans_schema.$$.sql"
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET_NAME" \
    --member="serviceAccount:$SQL_SA" --role=roles/storage.objectViewer --quiet >/dev/null
gcloud sql import sql "$INSTANCE" "gs://$BUCKET_NAME/schema.sql" --quiet

say "secrets"
put_secret() {  # name, value
    if exists gcloud secrets describe "$1"; then
        printf '%s' "$2" | gcloud secrets versions add "$1" --data-file=- --quiet
    else
        printf '%s' "$2" | gcloud secrets create "$1" --data-file=- --quiet
    fi
}
put_secret gans-mysql-password "$MYSQL_PASSWORD"
put_secret gans-openweather-key "$OPENWEATHER_API_KEY"
[ -n "${RAPIDAPI_KEY:-}" ] && put_secret gans-rapidapi-key "$RAPIDAPI_KEY" \
    || echo "   RAPIDAPI_KEY empty — flights stay off until the instructor's key arrives"

say "service account for the scheduler"
exists gcloud iam service-accounts describe \
    "$SA@$PROJECT.iam.gserviceaccount.com" \
    || gcloud iam service-accounts create "$SA" \
         --display-name="Gans pipeline scheduler" --quiet

say "roles the build and runtime service accounts need"
# Until 2024 the default compute service account was granted Editor at project
# creation. It no longer is, so in a fresh project the very first function build
# fails with "a missing permission on the build service account ... could be
# caused by a change in the organization policies" — which reads like something
# only an org admin can fix, and is in fact four role bindings in your own
# project. cloudsql.client is separate and fails differently: the function
# deploys, returns 500, and logs nothing of its own; the reason
# ("missing permission cloudsql.instances.get") is one level down in the Cloud
# Run logs.
NUM="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
RUNTIME_SA="$NUM-compute@developer.gserviceaccount.com"
for role in roles/cloudbuild.builds.builder roles/logging.logWriter \
            roles/artifactregistry.writer roles/storage.objectViewer \
            roles/cloudsql.client; do
    gcloud projects add-iam-policy-binding "$PROJECT" \
        --member="serviceAccount:$RUNTIME_SA" --role="$role" --quiet >/dev/null
done
for s in gans-mysql-password gans-openweather-key gans-rapidapi-key; do
    exists gcloud secrets describe "$s" && gcloud secrets add-iam-policy-binding "$s" \
        --member="serviceAccount:$RUNTIME_SA" \
        --role=roles/secretmanager.secretAccessor --quiet >/dev/null 2>&1
done

say "deploying the function"
SECRETS="MYSQL_PASSWORD=gans-mysql-password:latest,OPENWEATHER_API_KEY=gans-openweather-key:latest"
[ -n "${RAPIDAPI_KEY:-}" ] && SECRETS="$SECRETS,RAPIDAPI_KEY=gans-rapidapi-key:latest"
gcloud functions deploy "$FUNCTION" \
    --gen2 --runtime=python312 --region="$REGION" --source=. \
    --entry-point=gans_pipeline --trigger-http \
    --no-allow-unauthenticated \
    --set-env-vars "MYSQL_HOST=/cloudsql/$CONN,MYSQL_USER=$DB_USER,MYSQL_DATABASE=$DB_NAME" \
    --set-secrets "$SECRETS" \
    --timeout=300s --memory=512Mi --max-instances=2 --quiet

# `gcloud functions deploy` has no --add-cloudsql-instances; that flag belongs
# to Cloud Run. A gen2 function *is* a Cloud Run service, so the SQL mount is
# attached afterwards, to the service the deploy created.
gcloud run services update "$FUNCTION" --region="$REGION" \
    --add-cloudsql-instances="$CONN" --quiet >/dev/null

URL="$(gcloud functions describe "$FUNCTION" --region="$REGION" --format='value(serviceConfig.uri)')"
gcloud run services add-iam-policy-binding "$FUNCTION" --region="$REGION" \
    --member="serviceAccount:$SA@$PROJECT.iam.gserviceaccount.com" \
    --role=roles/run.invoker --quiet >/dev/null

say "daily schedule"
if exists gcloud scheduler jobs describe "$JOB" --location="$REGION"; then
    gcloud scheduler jobs update http "$JOB" --location="$REGION" --uri="$URL" \
        --schedule="15 4 * * *" --time-zone="Europe/Berlin" \
        --oidc-service-account-email="$SA@$PROJECT.iam.gserviceaccount.com" \
        --oidc-token-audience="$URL" --attempt-deadline=320s --quiet
else
    gcloud scheduler jobs create http "$JOB" --location="$REGION" --uri="$URL" \
        --schedule="15 4 * * *" --time-zone="Europe/Berlin" \
        --oidc-service-account-email="$SA@$PROJECT.iam.gserviceaccount.com" \
        --oidc-token-audience="$URL" --http-method=POST --attempt-deadline=320s --quiet
fi
# 04:15 and not 00:00: the flights endpoint is asked for "tomorrow", and a run
# at midnight local time sits exactly on the boundary where the airport's day
# rolls over — one minute of clock skew changes which day you get back.

say "done"
echo "   function : $URL"
echo "   schedule : 04:15 Europe/Berlin, daily"
echo "   test it  : gcloud scheduler jobs run $JOB --location=$REGION"
echo "   logs     : gcloud functions logs read $FUNCTION --region=$REGION --limit=50"
echo
echo "   REMEMBER: ./scripts/teardown_gcp.sh $PROJECT when the project is finished."
echo "   Cloud SQL bills whether or not anything queries it."
