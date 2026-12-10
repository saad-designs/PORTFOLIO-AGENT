from datetime import date, datetime
from decimal import Decimal

import httpx
import pytest
import respx
from pywebpush import WebPushException

from pm.alerts.rules import AlertEvent, AlertRule, evaluate_rules
from pm.alerts.service import AlertService
from pm.clock import PKT
from pm.config import Settings
from pm.prices.models import Quote, VerifiedQuote

TODAY = date(2026, 12, 8)
BRIDGE = "http://bridge:3000"


def vq(symbol="SYS", price="125.00", status="live", change_pct="1.0"):
    q = Quote(symbol=symbol, price=Decimal(price), change=None,
              change_pct=None if change_pct is None else Decimal(change_pct),
              ldcp=None, open=None, high=None, low=None, volume=None,
              circuit_low=None, circuit_high=None,
              as_of=datetime(2026, 12, 8, 11, 0, tzinfo=PKT), source="psx",
              received_at=datetime(2026, 12, 8, 11, 0, tzinfo=PKT))
    return VerifiedQuote(symbol=symbol, status=status, reason="", quote=q, tv=None)


def rule(kind="above", threshold="120", last=None, rid=1):
    return AlertRule(id=rid, symbol="SYS", kind=kind, threshold=Decimal(threshold),
                     active=True, last_fired_on=last)


def test_rule_fires_once_per_day():
    out = evaluate_rules([rule()], {"SYS": vq()}, TODAY)
    assert len(out) == 1
    r, ev = out[0]
    assert r.id == 1
    assert ev.dedupe_key == "price:1:2026-12-08"
    assert ev.title == "SYS above Rs 120.00"
    assert "125" in ev.body and "live" in ev.body
    assert evaluate_rules([rule(last=TODAY)], {"SYS": vq()}, TODAY) == []
    assert len(evaluate_rules([rule(last=date(2026, 12, 7))], {"SYS": vq()}, TODAY)) == 1


def test_rule_kinds():
    assert evaluate_rules([rule("above", "125")], {"SYS": vq("125")}, TODAY)
    assert not evaluate_rules([rule("above", "126")], {"SYS": vq("125")}, TODAY)
    assert evaluate_rules([rule("below", "125")], {"SYS": vq("125")}, TODAY)
    assert not evaluate_rules([rule("below", "124")], {"SYS": vq("125")}, TODAY)
    assert evaluate_rules([rule("move_pct", "3")], {"SYS": vq(change_pct="-3.5")}, TODAY)
    assert not evaluate_rules([rule("move_pct", "3")], {"SYS": vq(change_pct="2.9")}, TODAY)
    assert not evaluate_rules([rule("move_pct", "3")], {"SYS": vq(change_pct=None)}, TODAY)


def test_inactive_and_missing_quote_ignored():
    inactive = AlertRule(1, "SYS", "above", Decimal("1"), False, None)
    assert evaluate_rules([inactive], {"SYS": vq()}, TODAY) == []
    assert evaluate_rules([rule()], {}, TODAY) == []


@pytest.mark.parametrize("status", ["stale", "closed", "suspect", "unavailable"])
def test_stale_quote_never_fires(status):
    assert evaluate_rules([rule()], {"SYS": vq(status=status)}, TODAY) == []


def test_delayed_quote_counts():
    assert len(evaluate_rules([rule()], {"SYS": vq(status="delayed")}, TODAY)) == 1


# ---- service ----

class FakeAlerts:
    def __init__(self):
        self.keys = {}
        self.fail = False

    async def record(self, kind, severity, dedupe_key, title, body, channels):
        if self.fail:
            raise RuntimeError("db down")
        if dedupe_key in self.keys:
            return False
        self.keys[dedupe_key] = channels
        return True

    async def update_channels(self, dedupe_key, channels):
        self.keys[dedupe_key] = channels


class FakeSubs:
    def __init__(self, endpoints=("https://push/a",)):
        self.rows = [{"endpoint": e, "keys": {"p256dh": "x", "auth": "y"}} for e in endpoints]
        self.deleted = []

    async def all(self):
        return list(self.rows)

    async def delete(self, endpoint):
        self.deleted.append(endpoint)


class _Resp:
    def __init__(self, status_code):
        self.status_code = status_code


def settings(vapid=True):
    return Settings(vapid_public_key="pub" if vapid else "",
                    vapid_private_key="priv" if vapid else "",
                    vapid_subject="mailto:a@b.c", whatsapp_bridge_url=BRIDGE,
                    alert_whatsapp_to="x@c.us")


def at(hour):
    return lambda: datetime(2026, 12, 8, hour, 30, tzinfo=PKT)


def make(alerts=None, subs=None, push=None, hour=12, vapid=True):
    sent = []

    def default_push(sub, payload, s):
        sent.append((sub["endpoint"], payload))

    svc = AlertService(alerts or FakeAlerts(), subs or FakeSubs(), settings(vapid),
                       http=httpx.AsyncClient(), clock=at(hour),
                       send_push=push or default_push)
    return svc, sent


def ev(severity="normal", key="k1"):
    return AlertEvent("price", severity, key, "T", "B")


async def test_push_delivered_no_whatsapp_for_normal():
    svc, sent = make()
    with respx.mock(assert_all_called=False) as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev())
    assert res == {"push_sent": 1, "whatsapp": False, "suppressed": False,
                   "recorded": True}
    assert not route.called
    import json
    p = json.loads(sent[0][1])
    assert p == {"title": "T", "body": "B", "kind": "price", "severity": "normal"}


async def test_quiet_hours_suppress_normal_not_critical():
    alerts = FakeAlerts()
    svc, sent = make(alerts=alerts, hour=23)
    with respx.mock(assert_all_called=False) as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev("normal", "n"))
        assert res["suppressed"] is True and res["push_sent"] == 0 and res["whatsapp"] is False
        assert "n" in alerts.keys and not sent and not route.called
        res = await svc.notify(ev("critical", "c"))
    assert res["suppressed"] is False and res["push_sent"] == 1 and res["whatsapp"] is True
    assert route.called


@pytest.mark.parametrize("hour,suppressed", [(22, True), (7, True), (8, False), (21, False)])
async def test_quiet_hour_boundaries(hour, suppressed):
    svc, _ = make(hour=hour)
    clock_dt = datetime(2026, 12, 8, hour, 0, tzinfo=PKT)
    svc._clock = lambda: clock_dt
    with respx.mock(assert_all_called=False):
        res = await svc.notify(ev())
    assert res["suppressed"] is suppressed


DISCORD = "https://discord.com/api/webhooks/1/abc"


async def test_discord_gets_every_delivered_alert_and_replaces_whatsapp_fallback():
    svc, _ = make(subs=FakeSubs(endpoints=()))
    svc._settings = svc._settings.model_copy(update={"discord_webhook_url": DISCORD})
    with respx.mock(assert_all_called=False) as m:
        hook = m.post(DISCORD).respond(204)
        wa = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(AlertEvent("briefing", "normal", "b1", "CEO briefing: Quiet", "B"))
    assert res == {"push_sent": 0, "whatsapp": False, "suppressed": False, "discord": True,
                   "recorded": True}
    assert not wa.called
    import json
    sent = json.loads(hook.calls[0].request.content)
    assert sent["content"].startswith("🧠 **CEO briefing: Quiet**") and sent["allowed_mentions"] == {"parse": []}


async def test_discord_failure_falls_back_to_whatsapp():
    svc, _ = make(subs=FakeSubs(endpoints=()))
    svc._settings = svc._settings.model_copy(update={"discord_webhook_url": DISCORD})
    with respx.mock(assert_all_called=False) as m:
        m.post(DISCORD).respond(500)
        wa = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev())
    assert res["discord"] is False and res["whatsapp"] is True and wa.called


async def test_whatsapp_used_when_no_push_delivered():
    svc, _ = make(subs=FakeSubs(endpoints=()))
    with respx.mock as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev())
    assert res == {"push_sent": 0, "whatsapp": True, "suppressed": False, "recorded": True}
    import json
    assert json.loads(route.calls[0].request.content) == {"text": "T\nB"}


async def test_empty_vapid_keys_skip_push_use_whatsapp():
    svc, sent = make(vapid=False)
    with respx.mock as m:
        m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev())
    assert res == {"push_sent": 0, "whatsapp": True, "suppressed": False, "recorded": True}
    assert sent == []


async def test_gone_subscription_deleted():
    def push(sub, payload, s):
        raise WebPushException("gone", response=_Resp(410))

    subs = FakeSubs(endpoints=("https://push/a", "https://push/b"))
    svc, _ = make(subs=subs, push=push)
    with respx.mock as m:
        m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev())
    assert subs.deleted == ["https://push/a", "https://push/b"]
    assert res["push_sent"] == 0 and res["whatsapp"] is True


async def test_other_push_error_counted_not_raised_not_deleted():
    def push(sub, payload, s):
        raise WebPushException("boom", response=_Resp(500))

    subs = FakeSubs()
    svc, _ = make(subs=subs, push=push)
    with respx.mock as m:
        m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev())
    assert subs.deleted == [] and res["push_sent"] == 0


async def test_duplicate_event_sends_nothing():
    svc, sent = make()
    with respx.mock(assert_all_called=False) as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        await svc.notify(ev())
        sent.clear()
        res = await svc.notify(ev())
    assert res == {"push_sent": 0, "whatsapp": False, "suppressed": False, "duplicate": True,
                   "recorded": True}
    assert sent == [] and not route.called


async def test_bridge_error_whatsapp_false_no_raise():
    svc, _ = make(subs=FakeSubs(endpoints=()))
    with respx.mock as m:
        m.post(f"{BRIDGE}/api/send-alert").respond(503, json={"error": "not ready"})
        res = await svc.notify(ev())
        assert res["whatsapp"] is False
        m.post(f"{BRIDGE}/api/send-alert").mock(side_effect=httpx.ConnectError("down"))
        res = await svc.notify(ev("normal", "k2"))
    assert res["whatsapp"] is False


async def test_channels_recorded():
    alerts = FakeAlerts()
    svc, _ = make(alerts=alerts)
    with respx.mock(assert_all_called=False):
        await svc.notify(ev())
    assert alerts.keys["k1"]["push_sent"] == 1


async def test_job_failed_dedupes_per_hour():
    alerts = FakeAlerts()
    svc, _ = make(alerts=alerts, hour=12)
    with respx.mock as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        await svc.job_failed("prices", "x" * 900)
        await svc.job_failed("prices", "again")
        assert list(alerts.keys) == ["job:prices:2026-12-08T12"]
        assert route.call_count == 1  # critical -> whatsapp, once
        text = __import__("json").loads(route.calls[0].request.content)["text"]
        assert text.startswith("prices failed\n") and len(text) == len("prices failed\n") + 500
        await svc.job_failed("backup", "e")
        svc._clock = at(13)
        await svc.job_failed("prices", "later")
    assert len(alerts.keys) == 3


async def test_subs_lookup_failure_still_uses_whatsapp():
    class BadSubs(FakeSubs):
        async def all(self):
            raise RuntimeError("db down")

    svc, _ = make(subs=BadSubs())
    with respx.mock as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        res = await svc.notify(ev())
    assert route.called and res == {"push_sent": 0, "whatsapp": True, "suppressed": False,
                                     "recorded": True}


async def test_update_channels_failure_is_logged_only():
    class BadAlerts(FakeAlerts):
        async def update_channels(self, dedupe_key, channels):
            raise RuntimeError("db down")

    svc, _ = make(alerts=BadAlerts())
    with respx.mock(assert_all_called=False):
        res = await svc.notify(ev())
    assert res["push_sent"] == 1


async def test_token_header_sent_when_ingest_token_set():
    svc, _ = make(subs=FakeSubs(endpoints=()))
    svc._settings = settings().model_copy(update={"ingest_token": "tok"})
    with respx.mock as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        await svc.notify(ev())
        assert route.calls[0].request.headers["x-alert-token"] == "tok"
        svc._settings = settings()
        await svc.notify(ev("normal", "k9"))
        assert "x-alert-token" not in route.calls[1].request.headers


async def test_job_failed_never_raises():
    alerts = FakeAlerts()
    alerts.fail = True
    svc, _ = make(alerts=alerts)
    await svc.job_failed("prices", "boom")


# ---- database unreachable: deliver anyway, dedupe in memory (item 1c) ----

class DownAlerts(FakeAlerts):
    """record() works until `down` is set, then raises like a lost database."""
    def __init__(self, exc=None):
        super().__init__()
        self.down = False
        self.exc = exc
        self.updates = 0

    async def record(self, kind, severity, dedupe_key, title, body, channels):
        if self.down:
            from pm.store.db import DatabaseUnavailable
            raise self.exc or DatabaseUnavailable("no database connection available")
        return await super().record(kind, severity, dedupe_key, title, body, channels)

    async def update_channels(self, dedupe_key, channels):
        self.updates += 1
        await super().update_channels(dedupe_key, channels)


class DownSubs(FakeSubs):
    def __init__(self):
        super().__init__(endpoints=("https://push/a", "https://push/b"))
        self.down = False

    async def all(self):
        if self.down:
            from pm.store.db import DatabaseUnavailable
            raise DatabaseUnavailable("down")
        return await super().all()


async def test_db_down_alert_still_delivered_with_cached_subs_and_not_recorded():
    alerts, subs = DownAlerts(), DownSubs()
    svc, sent = make(alerts=alerts, subs=subs)
    with respx.mock(assert_all_called=False) as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        await svc.notify(ev("normal", "warmup"))  # loads and caches the subscription list
        sent.clear()
        alerts.down = subs.down = True
        updates = alerts.updates
        res = await svc.notify(ev("critical", "while-down"))
    assert res == {"push_sent": 2, "whatsapp": True, "suppressed": False, "recorded": False}
    assert [e for e, _ in sent] == ["https://push/a", "https://push/b"]
    assert route.call_count == 1
    assert alerts.updates == updates  # no channel update attempted without a row


async def test_db_down_dedupes_in_memory():
    alerts = DownAlerts()
    alerts.down = True
    svc, sent = make(alerts=alerts, subs=FakeSubs(endpoints=()))
    with respx.mock as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        first = await svc.notify(ev("critical", "same"))
        second = await svc.notify(ev("critical", "same"))
    assert first["recorded"] is False and first["whatsapp"] is True
    assert second == {"push_sent": 0, "whatsapp": False, "suppressed": False, "duplicate": True,
                      "recorded": False}
    assert route.call_count == 1


async def test_db_down_after_recorded_alert_does_not_resend():
    alerts = DownAlerts()
    svc, sent = make(alerts=alerts)
    with respx.mock(assert_all_called=False):
        await svc.notify(ev("normal", "k"))
        alerts.down = True
        sent.clear()
        res = await svc.notify(ev("normal", "k"))
    assert res["duplicate"] is True and sent == []


async def test_db_operational_error_also_delivers():
    import psycopg
    alerts = DownAlerts(exc=psycopg.OperationalError("server closed the connection"))
    alerts.down = True
    svc, sent = make(alerts=alerts)
    with respx.mock(assert_all_called=False):
        res = await svc.notify(ev("normal", "op"))
    assert res["recorded"] is False and res["push_sent"] == 1


async def test_memory_dedupe_is_bounded():
    from pm.alerts import service as svcmod
    alerts = DownAlerts()
    alerts.down = True
    svc, sent = make(alerts=alerts)
    with respx.mock(assert_all_called=False):
        for i in range(svcmod.MEMORY_DEDUPE_SIZE + 10):
            await svc.notify(ev("normal", f"k{i}"))
    assert len(svc._sent_keys) == svcmod.MEMORY_DEDUPE_SIZE
    assert "k0" not in svc._sent_keys and f"k{svcmod.MEMORY_DEDUPE_SIZE + 9}" in svc._sent_keys


async def test_non_db_record_error_still_raises_to_caller():
    alerts = FakeAlerts()
    alerts.fail = True  # RuntimeError: a bug, not an outage
    svc, _ = make(alerts=alerts)
    with pytest.raises(RuntimeError):
        await svc.notify(ev())


# ---- R12: job_failed severity ----

def _clock(y, mo, d, h, mi):
    return lambda: datetime(y, mo, d, h, mi, tzinfo=PKT)


async def test_prices_failure_during_open_session_is_critical():
    alerts = FakeAlerts()
    svc, _ = make(alerts=alerts)
    seen = []
    orig = svc.notify

    async def spy(event):
        seen.append(event)
        return await orig(event)

    svc.notify = spy
    svc._clock = _clock(2026, 12, 8, 11, 0)  # Tuesday, open
    with respx.mock(assert_all_called=False):
        await svc.job_failed("prices", "down")
        await svc.job_failed("backup", "pg_dump failed")
    assert [(e.dedupe_key, e.severity) for e in seen] == [
        ("job:prices:2026-12-08T11", "critical"), ("job:backup:2026-12-08T11", "normal")]


@pytest.mark.parametrize("when", [
    (2026, 12, 8, 23, 0),   # Tuesday night: closed, quiet hours
    (2026, 12, 12, 23, 0),  # Saturday
    (2026, 12, 11, 13, 0),  # Friday midday break
])
async def test_prices_failure_outside_session_is_normal(when):
    alerts = FakeAlerts()
    svc, sent = make(alerts=alerts)
    seen = []
    orig = svc.notify

    async def spy(event):
        seen.append(event)
        return await orig(event)

    svc.notify = spy
    svc._clock = _clock(*when)
    with respx.mock(assert_all_called=False) as m:
        route = m.post(f"{BRIDGE}/api/send-alert").respond(200, json={"status": "sent"})
        await svc.job_failed("prices", "down")
    assert seen[0].severity == "normal"
    if when[3] >= 22:
        assert sent == [] and not route.called  # quiet hours apply


# ---- database outage monitor (item 1d) ----

class _Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 8, 11, 0, tzinfo=PKT)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        from datetime import timedelta
        self.t += timedelta(**kw)


class _Notified:
    def __init__(self):
        self.events = []

    async def notify(self, event):
        self.events.append(event)
        return {}


def _monitor():
    from pm.alerts.db_watch import DbOutageMonitor
    state = {"up": True}

    async def ping():
        if state["up"] is None:
            raise OSError("boom")
        return state["up"]

    clock, notes = _Clock(), _Notified()
    mon = DbOutageMonitor(ping, lambda: "cannot connect to database: refused", notes, clock)
    return mon, state, clock, notes


async def test_db_outage_alert_after_10_minutes_once_then_recovery():
    mon, state, clock, notes = _monitor()
    await mon.check()
    state["up"] = False
    for _ in range(19):  # 9.5 min of failures, 30 s apart
        await mon.check()
        clock.advance(seconds=30)
    assert notes.events == []
    await mon.check()  # 10 min reached
    clock.advance(seconds=30)
    await mon.check()
    clock.advance(minutes=30)
    await mon.check()
    assert len(notes.events) == 1
    down = notes.events[0]
    assert (down.kind, down.severity, down.title) == ("db_down", "critical", "Database unreachable")
    assert "refused" in down.body and "11:00" in down.body
    state["up"] = True
    await mon.check()
    await mon.check()
    assert len(notes.events) == 2
    up = notes.events[1]
    assert (up.kind, up.severity, up.title) == ("db_up", "normal", "Database reachable again")


async def test_db_short_blip_sends_nothing_and_new_outage_alerts_again():
    mon, state, clock, notes = _monitor()
    state["up"] = False
    await mon.check()
    clock.advance(minutes=5)
    await mon.check()
    state["up"] = True
    await mon.check()
    assert notes.events == []
    # second, long outage: its own dedupe key
    state["up"] = None  # ping raising counts as down
    await mon.check()
    clock.advance(minutes=11)
    await mon.check()
    state["up"] = True
    await mon.check()
    state["up"] = False
    await mon.check()
    clock.advance(minutes=10)
    await mon.check()
    kinds = [e.kind for e in notes.events]
    assert kinds == ["db_down", "db_up", "db_down"]
    assert notes.events[0].dedupe_key != notes.events[2].dedupe_key


async def test_db_monitor_never_raises_when_notify_fails():
    from pm.alerts.db_watch import DbOutageMonitor

    class Boom:
        async def notify(self, event):
            raise RuntimeError("x")

    clock = _Clock()

    async def ping():
        return False

    mon = DbOutageMonitor(ping, lambda: None, Boom(), clock)
    await mon.check()
    clock.advance(minutes=11)
    await mon.check()  # must not raise