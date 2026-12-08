# Build with the pm/ directory as the context:
#   docker build --build-arg PM_GIT_SHA=<sha> -t pm-api:<sha> -f pm/Dockerfile pm
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata postgresql-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Asia/Karachi \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Dependencies first so this layer is cached until requirements.txt changes.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt

COPY . /app/pm

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin pm \
    && mkdir -p /backups \
    && chown pm:pm /backups

ARG PM_GIT_SHA=dev
ENV PM_GIT_SHA=${PM_GIT_SHA}

USER pm
EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8001/api/health',timeout=5).status==200 else 1)"]

# Forwarded headers are trusted ONLY from Caddy (fixed address on the pm network).
CMD ["uvicorn", "pm.api.app:app", "--host", "0.0.0.0", "--port", "8001", "--proxy-headers", "--forwarded-allow-ips=172.30.0.10"]
