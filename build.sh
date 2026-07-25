#!/usr/bin/env bash
# ============================================================================
# Build the Smart-Truck Docker images and pack them into ONE tar you can copy
# to the VM.  Run from the repo root on your dev machine (Git Bash / WSL / Linux):
#
#     ./build.sh                 # backend + frontend  (recommended)
#     ./build.sh --backend-only  # backend image only (skip frontend)
#     ./build.sh --with-ml       # also the heavy ML image (torch/xgboost/...)
#     ./build.sh --tag v1.2.0    # tag the images (default: latest)
#
# Output:  dist/smart-truck-<tag>.tar.gz   (transfer this + deploy.sh + compose to the VM)
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")"

TAG="latest"
WITH_ML=0
BACKEND_ONLY=0
OUT_DIR="dist"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-ml)      WITH_ML=1; shift ;;
    --backend-only) BACKEND_ONLY=1; shift ;;
    --tag)          TAG="${2:?--tag needs a value}"; shift 2 ;;
    --output-dir)   OUT_DIR="${2:?--output-dir needs a value}"; shift 2 ;;
    -h|--help)      grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

command -v docker >/dev/null || { echo "ERROR: docker not found on PATH." >&2; exit 1; }

BACKEND_IMG="smart-truck-backend:${TAG}"
FRONTEND_IMG="smart-truck-frontend:${TAG}"
ML_IMG="smart-truck-ml:${TAG}"

echo "==> Building backend image  ($BACKEND_IMG)"
docker build -f docker/Dockerfile.backend  -t "$BACKEND_IMG"  .

IMAGES=("$BACKEND_IMG")
if [[ "$BACKEND_ONLY" == "1" ]]; then
  echo "==> Skipping frontend image (--backend-only)"
else
  echo "==> Building frontend image ($FRONTEND_IMG)"
  docker build -f docker/Dockerfile.frontend -t "$FRONTEND_IMG" .
  IMAGES+=("$FRONTEND_IMG")
fi
if [[ "$WITH_ML" == "1" ]]; then
  echo "==> Building ML image       ($ML_IMG)  [heavy]"
  docker build -f docker/Dockerfile.ml -t "$ML_IMG" .
  IMAGES+=("$ML_IMG")
fi

mkdir -p "$OUT_DIR"
TAR="${OUT_DIR}/smart-truck-${TAG}.tar"
echo "==> Saving images -> ${TAR}.gz"
docker save "${IMAGES[@]}" -o "$TAR"
gzip -f "$TAR"

echo ""
echo "Built: ${IMAGES[*]}"
echo "Bundle: ${TAR}.gz  ($(du -h "${TAR}.gz" | cut -f1))"
echo ""
echo "Next — copy these THREE to the VM (same folder), then run deploy.sh there:"
echo "   ${TAR}.gz"
echo "   docker-compose.yml   deploy.sh   .env.deploy.example"
echo "e.g.  scp ${TAR}.gz docker-compose.yml deploy.sh .env.deploy.example user@VM:/opt/smart-truck/"
