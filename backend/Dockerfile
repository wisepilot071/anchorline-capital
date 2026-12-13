# Backend image: one image, three roles (api | worker | scheduler) selected by command.
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY anchorline ./anchorline
COPY migrations ./migrations
COPY alembic.ini .
# never run as root
RUN useradd --create-home --uid 10001 anchorline && chown -R anchorline /app
USER anchorline
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1
CMD ["uvicorn", "anchorline.api.app:get_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
