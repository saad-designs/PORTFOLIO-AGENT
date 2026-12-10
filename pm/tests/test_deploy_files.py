"""Static checks of the deploy files (Docker, Caddy and bash are not available in every test
environment; CI additionally runs `docker compose config`, `bash -n` and `caddy validate`)."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_every_compose_service_rotates_logs():
    compose = yaml.safe_load((ROOT / "deploy" / "compose.pm.yml").read_text(encoding="utf-8"))
    for name, svc in compose["services"].items():
        assert svc.get("logging") == {"driver": "json-file",
                                      "options": {"max-size": "10m", "max-file": "5"}}, name


def test_dockerfile_uses_official_postgres_17_client():
    text = (ROOT / "pm" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM python:3\.12-slim-trixie$", text, re.M)
    assert "postgresql-client-17" in text
    assert "https://www.postgresql.org/media/keys/ACCC4CF8.asc" in text
    assert "/usr/share/keyrings/postgresql.gpg" in text
    assert "https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" in text
    assert "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8" in text
    assert not re.search(r"install[^\n]*\bpostgresql-client\s", text)  # not Debian's package


def test_updater_validates_caddyfile_before_reload():
    text = (ROOT / "deploy" / "pm-updater.sh").read_text(encoding="utf-8")
    body = text[text.index("caddy_refresh() {"):]
    body = body[:body.index("\n}\n")]
    # Standalone container: `dc run caddy` would claim the running Caddy's fixed IP and fail.
    assert "dc run" not in body
    validate = body.index('docker run --rm -v "$DIR/deploy/caddy:/etc/caddy:ro" caddy:2.8.4')
    assert body.index("caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile") > validate
    invalid = body.index('log "Caddyfile invalid, keeping current Caddy')
    reload_ = body.index("dc exec -T caddy caddy reload --config /etc/caddy/Caddyfile "
                         "--adapter caddyfile")
    recreate = body.index("dc up -d --force-recreate caddy")
    assert validate < invalid < reload_ < recreate


def test_ci_validates_caddyfile():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "pm-ci.yml").read_text(encoding="utf-8"))
    runs = " ".join(s.get("run", "") for s in ci["jobs"]["pm-tests"]["steps"])
    assert "caddy:2.8.4 caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile" in runs


def test_tailscale_funnel_layout():
    """Public HTTPS comes from Tailscale Funnel on the host; nothing is exposed publicly here."""
    compose = yaml.safe_load((ROOT / "deploy" / "compose.pm.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services) == {"pm-api", "caddy"}  # no DuckDNS updater any more
    assert "ports" not in services["pm-api"]
    assert services["caddy"]["ports"] == ["127.0.0.1:8080:8080"]  # loopback only
    assert services["caddy"]["networks"]["pm"]["ipv4_address"] == "172.30.0.10"
    ipam = compose["networks"]["pm"]["ipam"]["config"][0]
    assert ipam == {"subnet": "172.30.0.0/24", "gateway": "172.30.0.1"}

    caddyfile = (ROOT / "deploy" / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    assert "auto_https off" in caddyfile
    assert "trusted_proxies static 172.30.0.1/32" in caddyfile
    assert ":8080 {" in caddyfile
    assert "reverse_proxy pm-api:8001" in caddyfile
    assert "header_up X-Forwarded-Proto https" in caddyfile

    dockerfile = (ROOT / "pm" / "Dockerfile").read_text(encoding="utf-8")
    assert "--forwarded-allow-ips=172.30.0.10,172.30.0.1" in dockerfile


def test_deploy_text_files_use_lf():
    for p in (ROOT / "deploy").rglob("*"):
        if p.is_file():
            assert b"\r\n" not in p.read_bytes(), p