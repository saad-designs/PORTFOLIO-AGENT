# Build with the pm/ directory as the context:
#   docker build --build-arg PM_GIT_SHA=<sha> -t pm-api:<sha> -f pm/Dockerfile pm
# python:3.12-slim is Debian 13 "trixie" (checked 2026-12-09); pinned so the PostgreSQL apt
# suite below always matches the base image's Debian release.
FROM python:3.12-slim-trixie

# Ruling R13: pg_dump comes from the official PostgreSQL apt repository (postgresql-client-17),
# not Debian's own package, so it can dump the Supabase server version. The signing key is
# checked against its published fingerprint before it is trusted.
ARG PGDG_KEY_FPR=B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates gnupg tzdata; \
    python -c "import urllib.request; urllib.request.urlretrieve('https://www.postgresql.org/media/keys/ACCC4CF8.asc', '/tmp/pgdg.asc')"; \
    gpg --batch --show-keys --with-colons /tmp/pgdg.asc | grep -q "^fpr:::::::::${PGDG_KEY_FPR}:"; \
    gpg --batch --dearmor -o /usr/share/keyrings/postgresql.gpg /tmp/pgdg.asc; \
    . /etc/os-release; \
    echo "deb [signed-by=/usr/share/keyrings/postgresql.gpg] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends postgresql-client-17; \
    apt-get purge -y --auto-remove gnupg; \
    rm -rf /var/lib/apt/lists/* /tmp/pgdg.asc; \
    pg_dump --version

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
CMD ["uvicorn", "pm.api.app:app", "--host", "0.0.0.0", "--port", "8001", "--proxy-headers", "--forwarded-allow-ips=172.30.0.10,172.30.0.1"]
