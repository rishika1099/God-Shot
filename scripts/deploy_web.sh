#!/usr/bin/env bash
# Deploy the editor (godshot web) to Cloud Run behind a shared password.
# One-time setup (already done for self-improving-ai-513000):
#   bucket gs://$PROJECT-godshot-web (runs in out/, uploads, model cache), service account godshot-web
#   (roles/aiplatform.user + objectAdmin on the bucket), secret godshot-web-password.
# Read the password: gcloud secrets versions access latest --secret godshot-web-password --project $PROJECT
set -euo pipefail
PROJECT=${PROJECT:-self-improving-ai-513000}
REGION=${REGION:-us-central1}
SA=godshot-web@$PROJECT.iam.gserviceaccount.com
cd "$(dirname "$0")/.."
gcloud run deploy godshot-web --source . --project "$PROJECT" --region "$REGION" \
  --service-account "$SA" --allow-unauthenticated \
  --cpu 4 --memory 16Gi --timeout 3600 --no-cpu-throttling --execution-environment gen2 \
  --min-instances 0 --max-instances 1 --concurrency 20 \
  --add-volume name=data,type=cloud-storage,bucket="$PROJECT-godshot-web" \
  --add-volume-mount volume=data,mount-path=/data \
  --set-env-vars "GODSHOT_VERTEX_PROJECT=$PROJECT,GODSHOT_VERTEX_LOCATION=global,GODSHOT_RESHOOT_BACKEND=omni,GOOGLE_CLOUD_PROJECT=$PROJECT" \
  --set-secrets GODSHOT_PASSWORD=godshot-web-password:latest --quiet
