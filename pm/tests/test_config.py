from datetime import timedelta

import pytest

from pm import config
from pm.clock import now_pkt


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("PM_DATABASE_URL", "SUPABASE_DB_URL", "PM_PASSWORD_HASH", "PM_SESSION_SECRET",
              "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


def test_database_url_falls_back_to_supabase_db_url(monkeypatch):
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://u:p@h:5432/db")
    assert config.get_settings().database_url == "postgresql://u:p@h:5432/db"


def test_pm_database_url_takes_precedence(monkeypatch):
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://old")
    monkeypatch.setenv("PM_DATABASE_URL", "postgresql://new")
    assert config.get_settings().database_url == "postgresql://new"


def test_defaults_do_not_crash_when_env_unset():
    s = config.get_settings()
    assert s.database_url == ""
    assert s.password_hash == "" and s.session_secret == ""
    assert s.groq_max_input_tokens == 5500
    assert s.git_sha == "dev"
    assert s.whatsapp_bridge_url == "http://portfolio-agent:3000"
    assert s.backup_dir == "/backups"


def test_now_pkt_is_karachi_aware():
    assert now_pkt().utcoffset() == timedelta(hours=5)


def test_google_api_key_accepts_gemini_api_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem")
    assert config.get_settings().google_api_key == "gem"
    config.get_settings.cache_clear()
    monkeypatch.setenv("GOOGLE_API_KEY", "goo")
    assert config.get_settings().google_api_key == "goo"  # GOOGLE_API_KEY wins
    assert config.Settings(google_api_key="direct").google_api_key == "direct"