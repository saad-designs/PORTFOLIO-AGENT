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
    validate = body.index("dc run --rm --no-deps caddy caddy validate --adapter caddyfile "
                          "--config /etc/caddy/Caddyfile")
    invalid = body.index('log "Caddyfile invalid, keeping current Caddy')
    reload_ = body.index("dc exec -T caddy caddy reload --config /etc/caddy/Caddyfile "
                         "--adapter caddyfile")
    recreate = body.index("dc up -d --force-recreate caddy")
    assert validate < invalid < reload_ < recreate


def test_ci_validates_caddyfile():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "pm-ci.yml").read_text(encoding="utf-8"))
    runs = " ".join(s.get("run", "") for s in ci["jobs"]["pm-tests"]["steps"])
    assert "caddy:2.8.4 caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile" in runs
    assert "-e PM_DOMAIN=example.com" in runs


def test_deploy_text_files_use_lf():
    for p in (ROOT / "deploy").rglob("*"):
        if p.is_file():
            assert b"\r\n" not in p.read_bytes(), p