#!/usr/bin/env bash
# Remove everything scripts/deploy_gcp.sh created.
#
# The course has a lesson called "Clean up your GCP account" for a reason:
# Cloud SQL has no free tier and bills for an idle instance exactly as it bills
# for a busy one. This script is the lesson, executable.
#
#     ./scripts/teardown_gcp.sh my-gans-project
#
# It asks before each destructive step and skips what is already gone.
set -uo pipefail

PROJECT="${1:-${GCP_PROJECT:-}}"
REGION="${GCP_REGION:-europe-west3}"
INSTANCE="${SQL_INSTANCE:-gans-mysql}"
FUNCTION="${FUNCTION_NAME:-gans-pipeline}"
JOB="${SCHEDULER_JOB:-gans-daily}"
SA="${SERVICE_ACCOUNT:-gans-scheduler}"

[ -n "$PROJECT" ] || { echo "usage: $0 <gcp-project-id>" >&2; exit 2; }
gcloud config set project "$PROJECT" >/dev/null

confirm() {
    read -r -p "   delete $1? [y/N] " a
    [ "$a" = "y" ] || [ "$a" = "Y" ]
}
exists() { "$@" >/dev/null 2>&1; }

echo "== what is still there"
exists gcloud scheduler jobs describe "$JOB" --location="$REGION" && echo "   scheduler job $JOB"
exists gcloud functions describe "$FUNCTION" --region="$REGION" && echo "   function $FUNCTION"
exists gcloud sql instances describe "$INSTANCE" && echo "   Cloud SQL $INSTANCE  <- this is the one that costs money"

echo
echo "== removing, in dependency order"
# Scheduler first: a job firing at a function that is being deleted logs errors
# every night until someone notices.
if exists gcloud scheduler jobs describe "$JOB" --location="$REGION"; then
    confirm "scheduler job $JOB" && gcloud scheduler jobs delete "$JOB" --location="$REGION" --quiet
fi
if exists gcloud functions describe "$FUNCTION" --region="$REGION"; then
    confirm "function $FUNCTION" && gcloud functions delete "$FUNCTION" --region="$REGION" --quiet
fi
if exists gcloud sql instances describe "$INSTANCE"; then
    echo "   NOTE: this deletes the database and every row in it, permanently."
    confirm "Cloud SQL instance $INSTANCE AND ALL ITS DATA" \
        && gcloud sql instances delete "$INSTANCE" --quiet
fi
BUCKET_NAME="${SNAPSHOT_BUCKET:-$PROJECT-snapshot}"
if exists gcloud storage buckets describe "gs://$BUCKET_NAME"; then
    confirm "bucket gs://$BUCKET_NAME and its contents" \
        && gcloud storage rm -r "gs://$BUCKET_NAME" --quiet
fi
for s in gans-mysql-password gans-openweather-key gans-rapidapi-key; do
    exists gcloud secrets describe "$s" && { confirm "secret $s" && gcloud secrets delete "$s" --quiet; }
done
if exists gcloud iam service-accounts describe "$SA@$PROJECT.iam.gserviceaccount.com"; then
    confirm "service account $SA" \
        && gcloud iam service-accounts delete "$SA@$PROJECT.iam.gserviceaccount.com" --quiet
fi

echo
echo "== left over on purpose"
echo "   Cloud Build images in Artifact Registry, which the function build created."
echo "   They are small but not free. List them with:"
echo "     gcloud artifacts repositories list --location=$REGION"
echo "   Billing is only truly zero once the project itself is deleted:"
echo "     gcloud projects delete $PROJECT"
