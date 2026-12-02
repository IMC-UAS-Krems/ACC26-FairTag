# FairTag frontend image (Streamlit, ADR-020).
# Build context: services/frontend   ->   docker build -t fairtag-frontend:dev services/frontend
# Demo without the API: docker run -p 8501:8501 -e FRONTEND_DEMO=1 fairtag-frontend:dev
# Toolbar mode "viewer": no "Deploy" button and no developer menu, the page looks like the product.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_CLIENT_TOOLBAR_MODE=viewer

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY src/ ./src/

ARG APP_VERSION=0.0.0-dev
ENV APP_VERSION=${APP_VERSION}

RUN useradd --create-home --uid 10001 fairtag
USER 10001

EXPOSE 8501

CMD ["streamlit", "run", "src/fairtag_frontend/app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]
