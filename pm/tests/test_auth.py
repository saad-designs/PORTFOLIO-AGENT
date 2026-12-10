import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from pm import auth
from pm.auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE_S,
    LoginLimiter,
    hash_password,
    issue_session,
    require_session,
    session_valid,
    verify_password,
)

SECRET = "s" * 32


def test_password_roundtrip():
    h = hash_password("correct horse")
    assert verify_password("correct horse", h)
    assert not verify_password("wrong", h)


@pytest.mark.parametrize("bad", ["", "not-a-hash", "$2b$12$short"])
def test_malformed_hash_is_false_never_raises(bad):
    assert verify_password("anything", bad) is False


def test_password_over_72_bytes_rejected():
    with pytest.raises(ValueError, match="72"):
        hash_password("a" * 73)
    h = hash_password("a" * 72)
    assert verify_password("a" * 73, h) is False
    assert verify_password("é" * 40, h) is False  # 80 bytes


def test_session_roundtrip():
    assert session_valid(issue_session(SECRET), SECRET)


def test_tampered_token_invalid():
    tok = issue_session(SECRET)
    assert not session_valid(tok[:-2] + ("AA" if tok[-2:] != "AA" else "BB"), SECRET)
    assert not session_valid(tok, "other-secret")
    assert not session_valid("", SECRET)
    assert not session_valid("garbage", SECRET)


def test_empty_secret_is_invalid():
    assert not session_valid(issue_session(SECRET), "")
    with pytest.raises(ValueError):
        issue_session("")


def test_expired_token_invalid_fake_time():
    tok = issue_session(SECRET, now=lambda: 1_000_000)
    day = 86400
    assert session_valid(tok, SECRET, now=lambda: 1_000_000 + 29 * day)
    assert not session_valid(tok, SECRET, now=lambda: 1_000_000 + 31 * day)
    assert SESSION_MAX_AGE_S == 30 * day


def test_rate_limit_blocks_sixth_attempt():
    lim = LoginLimiter(clock=lambda: 100.0)
    for _ in range(5):
        assert lim.allowed("1.1.1.1")
        lim.record_failure("1.1.1.1")
    assert not lim.allowed("1.1.1.1")
    assert lim.allowed("2.2.2.2")


def test_success_resets_limiter():
    lim = LoginLimiter(clock=lambda: 100.0)
    for _ in range(4):
        lim.record_failure("1.1.1.1")
    lim.reset("1.1.1.1")
    for _ in range(4):
        lim.record_failure("1.1.1.1")
    assert lim.allowed("1.1.1.1")


def test_limiter_forgets_old_failures_and_stays_bounded():
    t = [0.0]
    lim = LoginLimiter(clock=lambda: t[0])
    for _ in range(5):
        lim.record_failure("1.1.1.1")
    lim.record_failure("9.9.9.9")
    assert not lim.allowed("1.1.1.1")
    t[0] = 901.0
    assert lim.allowed("1.1.1.1")
    lim.allowed("9.9.9.9")
    assert lim._failures == {}


def _app(monkeypatch):
    monkeypatch.setenv("PM_SESSION_SECRET", SECRET)
    from pm.config import get_settings

    get_settings.cache_clear()
    app = FastAPI()

    @app.get("/private", dependencies=[Depends(require_session)])
    def private():
        return {"ok": True}

    return app


def test_require_session_401_without_cookie(monkeypatch):
    c = TestClient(_app(monkeypatch))
    r = c.get("/private")
    assert r.status_code == 401 and r.json() == {"detail": "login_required"}
    c.cookies.set(SESSION_COOKIE, "tampered")
    assert c.get("/private").status_code == 401


def test_require_session_passes_with_valid_cookie(monkeypatch):
    c = TestClient(_app(monkeypatch))
    c.cookies.set(SESSION_COOKIE, issue_session(SECRET))
    assert c.get("/private").json() == {"ok": True}
    from pm.config import get_settings

    get_settings.cache_clear()


def test_cli_hash_prints_verifiable_hash(monkeypatch, capsys):
    answers = iter(["hunter2hunter2", "hunter2hunter2"])
    monkeypatch.setattr(auth.getpass, "getpass", lambda *_: next(answers))
    assert auth.main(["hash"]) == 0
    out = capsys.readouterr().out.strip()
    assert verify_password("hunter2hunter2", out)


def test_cli_hash_mismatch_fails(monkeypatch, capsys):
    answers = iter(["aaaa", "bbbb"])
    monkeypatch.setattr(auth.getpass, "getpass", lambda *_: next(answers))
    assert auth.main(["hash"]) == 1
    assert "$2" not in capsys.readouterr().out
