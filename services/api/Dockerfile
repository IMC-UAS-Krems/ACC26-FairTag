# FairTag API image (also used by the report-worker CronJob with a different command).
# Build context: services/api   ->   docker build -t fairtag-api:dev services/api
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

WORKDIR /app

# Dependencies first: this layer is cached and only rebuilt when requirements change
# (faster, less energy per CI build).
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src/ ./src/

# CD passes the semantic version (e.g. --build-arg APP_VERSION=1.4.0); /health reports it.
ARG APP_VERSION=0.0.0-dev
ENV APP_VERSION=${APP_VERSION}

# Don't run as root inside the cluster.
RUN useradd --create-home --uid 10001 fairtag
USER 10001

EXPOSE 8000

# No access log: fairtag.api logs every audit request with its request id; probes stay quiet.
CMD ["uvicorn", "fairtag.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
