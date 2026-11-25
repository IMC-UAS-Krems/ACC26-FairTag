# FairTag scaling hook image.
# Build context: services/scaler   ->   docker build -t fairtag-scaler:dev services/scaler
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src/ ./src/

ARG APP_VERSION=0.0.0-dev
ENV APP_VERSION=${APP_VERSION}

RUN useradd --create-home --uid 10001 fairtag
USER 10001

EXPOSE 8000

CMD ["uvicorn", "fairtag_scaler.app:app", "--host", "0.0.0.0", "--port", "8000"]
