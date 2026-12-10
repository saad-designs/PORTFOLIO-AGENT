"""No file under pm/ or deploy/ may start with a UTF-8 BOM (it breaks shebangs, JSON, YAML
and env parsing on the Linux server)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules"}


def _files():
    for top in ("pm", "deploy"):
        for p in (ROOT / top).rglob("*"):
            if p.is_file() and not SKIP_DIRS & set(p.parts):
                yield p


def test_no_file_starts_with_bom():
    files = list(_files())
    assert any(p.name == "Dockerfile" for p in files)  # the walk really covers pm/ and deploy/
    assert any(p.name == "compose.pm.yml" for p in files)
    with_bom = [str(p.relative_to(ROOT)) for p in files
                if p.read_bytes()[:3] == b"\xef\xbb\xbf"]
    assert with_bom == []