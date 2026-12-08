"""Static web app: served at "/", manifest valid, service worker present, no external scripts."""
from __future__ import annotations

import json
import re
from pathlib import Path

from pm.tests.test_api import client_for

WEB = Path(__file__).resolve().parent.parent / "web"


def test_static_files_served_and_manifest_valid():
    with client_for(login=False) as c:
        r = c.get("/")
        assert r.status_code == 200
        assert 'id="app"' in r.text
        m = c.get("/manifest.webmanifest")
        assert m.status_code == 200
        manifest = json.loads(m.text)
        assert manifest["display"] == "standalone"
        assert manifest["name"] == "Portfolio Manager"
        assert c.get("/sw.js").status_code == 200
        for icon in manifest["icons"]:
            assert c.get("/" + icon["src"].lstrip("/")).status_code == 200


def test_pages_have_no_external_scripts_and_no_bom():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    for src in re.findall(r"<script[^>]+src=\"([^\"]+)\"", html):
        assert not src.startswith(("http:", "https:", "//")), src
    for p in WEB.rglob("*"):
        if p.suffix in {".html", ".js", ".css", ".webmanifest", ".py"}:
            assert not p.read_bytes().startswith(b"\xef\xbb\xbf"), p


def test_devserver_builds_its_app_without_serving():
    from pm.tests.devserver import PASSWORD, build_dev_app

    app = build_dev_app()
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200
        assert c.get("/api/portfolio").status_code == 401
        assert c.post("/api/login", json={"password": PASSWORD}).status_code == 200
        body = c.get("/api/portfolio").json()
        assert {h["status"] for h in body["holdings"]} == {"live", "stale", "suspect"}
        assert len(c.get("/api/jobs").json()["jobs"]) == 2
