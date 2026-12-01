#!/usr/bin/env bash
# ==============================================================================
# 東京 vs 大阪リージョン レイテンシ検証用 Cloud Run サービス & イメージ削除スクリプト
# 実行方法: bash docs/bench_results/cleanup_cloud_run.sh
# ==============================================================================
set -euo pipefail

PROJECT_ID="marine-access-331406"

echo "Deleting Tokyo (asia-northeast1) Cloud Run benchmark services..."
gcloud run services delete adk-bench-tk-tk --project="${PROJECT_ID}" --region=asia-northeast1 --quiet
gcloud run services delete adk-bench-tk-gl --project="${PROJECT_ID}" --region=asia-northeast1 --quiet

echo "Deleting Osaka (asia-northeast2) Cloud Run benchmark services..."
gcloud run services delete adk-bench-os-tk --project="${PROJECT_ID}" --region=asia-northeast2 --quiet
gcloud run services delete adk-bench-os-gl --project="${PROJECT_ID}" --region=asia-northeast2 --quiet
gcloud run services delete adk-bench-os-os --project="${PROJECT_ID}" --region=asia-northeast2 --quiet

echo "Deleting benchmark container image from Artifact Registry..."
gcloud artifacts docker images delete \
  "asia-northeast1-docker.pkg.dev/${PROJECT_ID}/cloud-run-source-deploy/adk-region-bench:v1" \
  --delete-tags --quiet

echo "✅ All benchmark Cloud Run services and container images have been cleaned up."
