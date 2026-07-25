# Smart-Truck ML Service (optional, HEAVY — torch/xgboost/lightgbm/scikit-learn).
# Only built when you pass --with-ml to build.sh and run the `ml` compose profile.
# Build context = repo root:  docker build -f docker/Dockerfile.ml .
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY ml_service/requirements.txt ./ml_service/requirements.txt
RUN pip install --upgrade pip && pip install -r ml_service/requirements.txt

COPY ml_service/ ./ml_service/
COPY config/ ./config/

RUN mkdir -p /app/ml_models /app/logs

EXPOSE 8001

CMD ["uvicorn", "ml_service.app.main:app", "--host", "0.0.0.0", "--port", "8001"]
