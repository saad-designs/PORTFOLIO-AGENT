# Portfolio Manager — Stage 1 (Core) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new, self-contained `pm/` app that shows Saad's PSX portfolio with verified live prices, reports every job's result, answers questions through the central-brain chat, sends price alerts, and deploys only tested builds over HTTPS.

**Architecture:** FastAPI app (`pm/`) with pure, unit-tested domain modules (ledger, market calendar, quote status, alert rules), thin Postgres repositories (schema `pm` in the existing Supabase DB), an async price engine and job runner inside the API process, a no-build phone-first web UI, and a separate Docker Compose project (`pm`) behind Caddy. The old app keeps running on port 8000 until cutover.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, psycopg 3 (+pool), httpx, selectolax, APScheduler 3.x, pydantic-settings, bcrypt, itsdangerous, pywebpush, tzdata; pytest, pytest-asyncio, respx; vanilla JS + service worker; Caddy; GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-08-portfolio-manager-rebuild-design.md`

## Global Constraints

- Zero running cost: free tiers only (Oracle Always-Free VM, Supabase free Postgres, Groq + Gemini free, GitHub Actions free, DuckDNS, Let's Encrypt).
- All schedules and session logic in `Asia/Karachi`; the image ships `tzdata`; never a POSIX TZ string.
- PSX sessions: Mon–Thu 09:32–15:30, Fri 09:17–12:00 and 14:32–16:30 PKT; holidays from `data/psx_holidays.json` (moved to `pm/data/psx_holidays.json`); a year missing from the file means status "unverified", never "open".
- Never display a guessed, hardcoded or fake number: a value is either verified or shown as unavailable/stale/suspect with a reason.
- New tables live only in Postgres schema `pm`; existing `public.*` tables are read-only to `pm` (used once, for the opening-balance draft).
- Investment rules (spec §9): Shariah-compliant only (KMI All-Share / KMI-30); no concentration cap; buy, hold and sell suggestions allowed; dividend yields net of withholding tax (15% standard, 25% where applicable, e.g. IPPs such as HUBC).
- Alerts (spec §9a): Web Push first, WhatsApp self-message as backup; quiet hours 22:00–08:00 PKT except critical; one alert per event.
- LLM ids are discovered from live provider catalogs, never hardcoded as the only option; prompts above `GROQ_MAX_INPUT_TOKENS` (default 5500, estimate = chars/4) skip Groq.
- Dependencies pinned with hashes (`pm/requirements.txt` compiled from `pm/requirements.in`).
- A commit reaches the server only if its CI run succeeded; a failed post-deploy health check rolls back automatically.
- Login: one password (bcrypt hash in env), 30-day signed `pm_session` cookie (HttpOnly, Secure, SameSite=Strict), 5 failed attempts per 15 min per client IP.

**Deviation from spec, decided while planning:** TradingView's free PSX feed is 15-minute delayed (`update_mode: "delayed_streaming_900"`), so it is a sanity cross-check only (flag `suspect` above 3% divergence), not a 0.5% tolerance check. Stage 1 brain chat answers from a deterministic context bundle (portfolio, quotes, health) instead of tool calls; tool calling arrives with stage 3, when intel search makes the context too large to bundle.

## Review Focus

1. **PSX returns a 200 page without a quote** (maintenance page, layout change): the parser raises `QuoteParseError`, the quote becomes `unavailable` with a reason, and when every symbol fails the price job records a failed run. Never a price of 0. *(Task 4, Task 7)*
2. **Friday midday break, holidays and the gap between sessions:** status is `closed`/`break`, never `stale`, and no stale-price alerts fire. *(Task 2, Task 5, Task 10)*
3. **Ledger entries that can't be true** (sell more than held, bonus on an unheld symbol, negative quantity): rejected with a clear message and never produce negative shares; voided entries drop out of every total. *(Task 3)*
4. **Database unreachable** (Supabase down or out of connections): the API answers with `data_status: "unavailable"` and a reason, the price engine keeps quotes in memory, and the process doesn't crash-loop. *(Task 6, Task 11)*
5. **Session expires or the password is wrong while the app is open:** the UI shows the login screen once (no prompt loop), polling stops until login, and repeated failures hit the rate limit. *(Task 9, Task 14)*

---

## File Structure

```
pm/
  __init__.py
  config.py                 Settings (env)
  clock.py                  now_pkt(), PKT tz
  market_calendar.py        session state from calendar + hours
  data/psx_holidays.json    moved from data/
  ledger/models.py          LedgerEntry, Position, LedgerState, LedgerError
  ledger/compute.py         compute_ledger()
  prices/models.py          Quote, TvQuote, VerifiedQuote, QuoteStatus
  prices/psx.py             parse_company_page(), fetch_company_quotes()
  prices/tradingview.py     parse_scan(), fetch_scan()
  prices/status.py          classify_quote()
  prices/engine.py          PriceEngine
  portfolio/valuation.py    value_portfolio()
  portfolio/reconcile.py    reconcile()
  store/db.py               Database (pool, migrations)
  store/migrations/001_init.sql
  store/repos.py            LedgerRepo, QuoteRepo, JobRunRepo, SettingsRepo, ChatRepo, AlertRepo, AlertRuleRepo, PushSubRepo
  jobs/runner.py            JobSpec, JobResult, RunContext, JobRunner
  jobs/builtin.py           eod_close, backup jobs; register_builtin_jobs()
  alerts/rules.py           AlertRule, AlertEvent, evaluate_rules()
  alerts/service.py         AlertService (push, WhatsApp, quiet hours, dedupe)
  llm/router.py             LLMRouter (Groq + Gemini REST, live catalogs)
  brain/chat.py             build_context(), BrainChat
  auth.py                   password check, session cookie, rate limit, CLI
  api/app.py                create_app(), lifespan wiring
  api/routes_*.py           auth, portfolio, ledger, jobs, chat, alerts, health
  web/index.html, web/app.js, web/styles.css, web/sw.js, web/manifest.webmanifest, web/icon-192.png, web/icon-512.png
  smoke.py                  post-deploy smoke check
  requirements.in, requirements.txt, pytest.ini, Dockerfile
  tests/...                 one test module per source module; fixtures/ (already saved)
deploy/
  compose.pm.yml            pm-api, caddy, duckdns
  Caddyfile
  pm-updater.sh             CI-gated deploy with rollback
  pm-updater.service, pm-updater.timer
  RUNBOOK.md                server setup, cutover, opening balance
.github/workflows/pm-ci.yml
whatsapp_bridge/whatsapp_bridge.js   (+ POST /api/send-alert)
docker-compose.yml                   (old app: BRIDGE_HOST=0.0.0.0, no published 3000)
```

---

### Task 1: Scaffold, settings, pinned dependencies, CI

**Files:**
- Create: `pm/__init__.py`, `pm/config.py`, `pm/clock.py`, `pm/requirements.in`, `pm/requirements.txt`, `pm/pytest.ini`, `.github/workflows/pm-ci.yml`, `pm/tests/test_config.py`

**Interfaces:**
- Produces: `Settings` (pydantic-settings, env prefix none) with fields `database_url: str` (env `PM_DATABASE_URL`, falling back to `SUPABASE_DB_URL`), `password_hash: str` (`PM_PASSWORD_HASH`), `session_secret: str` (`PM_SESSION_SECRET`), `domain: str = ""` (`PM_DOMAIN`), `groq_api_key: str = ""`, `google_api_key: str = ""`, `groq_max_input_tokens: int = 5500`, `vapid_public_key: str = ""`, `vapid_private_key: str = ""`, `vapid_subject: str = ""`, `whatsapp_bridge_url: str = "http://portfolio-agent:3000"`, `alert_whatsapp_to: str = ""`, `git_sha: str = "dev"` (`PM_GIT_SHA`), `backup_dir: str = "/backups"`. `get_settings() -> Settings` (cached).
- Produces: `PKT = ZoneInfo("Asia/Karachi")`, `now_pkt() -> datetime` (aware).

- [ ] **Step 1: Write failing tests** `test_database_url_falls_back_to_supabase_db_url` (set only `SUPABASE_DB_URL`, assert `get_settings().database_url` equals it) and `test_now_pkt_is_karachi_aware` (`now_pkt().utcoffset() == timedelta(hours=5)`).
- [ ] **Step 2: Run** `python -m pytest -c pm/pytest.ini pm/tests/test_config.py -v` → FAIL (module missing).
- [ ] **Step 3: Implement** `pm/config.py`, `pm/clock.py`; write `pm/requirements.in` (fastapi, uvicorn[standard], psycopg[binary,pool], httpx, selectolax, apscheduler<4, pydantic-settings, bcrypt, itsdangerous, pywebpush, tzdata, pytest, pytest-asyncio, respx) and compile `pm/requirements.txt` with `pip-compile --generate-hashes`. `pm/pytest.ini`: `testpaths = pm/tests`, `asyncio_mode = auto`.
- [ ] **Step 4: Run** the same command → PASS.
- [ ] **Step 5: CI** `.github/workflows/pm-ci.yml`: on push/PR touching `pm/**`, `deploy/**`, `whatsapp_bridge/**`; job on ubuntu-latest with service `postgres:16` (env `PM_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres`); steps: setup-python 3.12, `pip install --require-hashes -r pm/requirements.txt`, `python -m pytest -c pm/pytest.ini`, `node --check pm/web/app.js pm/web/sw.js whatsapp_bridge/whatsapp_bridge.js`. Job name `pm-tests` (the updater checks this name).
- [ ] **Step 6: Commit** `feat(pm): scaffold settings, clock, pinned deps and CI`.

### Task 2: Market calendar

**Files:** Create `pm/market_calendar.py`, move `data/psx_holidays.json` → `pm/data/psx_holidays.json` (keep a copy at the old path until the old app is retired), `pm/tests/test_market_calendar.py`.

**Interfaces:**
- Produces: `SessionState = Literal["pre_open", "open", "break", "closed", "holiday", "weekend", "unverified"]`; `session_state(dt: datetime) -> SessionState`; `is_open(dt) -> bool | None` (None when unverified); `trading_day(d: date) -> bool | None`; `last_session_close(dt) -> datetime | None` (the most recent session end at or before `dt`).

- [ ] **Step 1: Failing tests** with these exact cases: Mon 2026-11-23 09:31 → `pre_open`, 09:32 → `open`, 15:29 → `open`, 15:30 → `closed`; Fri 2026-11-27 09:17 → `open`, 12:00 → `break`, 14:32 → `open`, 16:30 → `closed`; 2026-02-05 10:00 → `holiday`; 2026-11-21 (Sat) → `weekend`; 2028-01-04 10:00 → `unverified`; 2027-03-23 10:00 → `holiday`; UTC 2026-11-23 04:32 → `open`; `last_session_close(Fri 2026-11-27 13:00 PKT)` → Fri 12:00 PKT; `last_session_close(Mon 2026-11-30 08:00)` → Fri 2026-11-27 16:30.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**; naive datetimes are treated as PKT; aware ones converted.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): PSX market calendar`.

### Task 3: Ledger domain (pure)

**Files:** Create `pm/ledger/models.py`, `pm/ledger/compute.py`, `pm/tests/test_ledger.py`.

**Interfaces:**
- Produces: `EntryType = Literal["OPENING_POSITION","BUY","SELL","DEPOSIT","WITHDRAWAL","DIVIDEND","FEE","BONUS_SHARES","ADJUSTMENT"]`.
- `@dataclass(frozen=True) LedgerEntry(id: int | None, entry_type: EntryType, trade_date: date, symbol: str | None = None, quantity: Decimal | None = None, price: Decimal | None = None, fees: Decimal = Decimal(0), amount: Decimal | None = None, tax_withheld: Decimal = Decimal(0), note: str | None = None, source: str = "manual", voided: bool = False)`. `amount` = cash amount for DEPOSIT/WITHDRAWAL/FEE, gross for DIVIDEND, signed cash delta for ADJUSTMENT.
- `@dataclass Position(symbol: str, shares: Decimal, avg_cost: Decimal, realized_pnl: Decimal, dividends_net: Decimal)` with property `invested = shares * avg_cost`.
- `@dataclass LedgerState(positions: dict[str, Position], cash: Decimal, realized_pnl: Decimal, net_deposits: Decimal, warnings: list[str])` (positions with 0 shares are dropped from `positions` but their realized P&L stays in the total).
- `class LedgerError(ValueError)` with `entry_id` and message.
- `validate_entry(e: LedgerEntry, state: LedgerState) -> None` (raises LedgerError); `compute_ledger(entries: Sequence[LedgerEntry]) -> LedgerState` (sorts by `(trade_date, id or 0)`, skips voided).

Rules (average-cost, as KTrade reports): OPENING_POSITION sets shares/avg_cost, no cash effect; BUY cost = qty×price + fees, avg_cost = (old invested + cost)/new shares, cash −cost; SELL proceeds = qty×price − fees, realized += proceeds − qty×avg_cost, avg_cost unchanged, cash +proceeds; BONUS_SHARES adds qty at zero cost (avg_cost = invested/new shares); DIVIDEND cash += amount − tax_withheld, position.dividends_net += same; DEPOSIT/WITHDRAWAL/FEE ± amount; ADJUSTMENT applies signed `amount` to cash and/or signed `quantity` to shares at unchanged invested value, and requires `note`. Negative cash adds a warning (not an error).

- [ ] **Step 1: Failing tests:** `test_buy_then_sell_average_cost` (BUY 100 @ 10 fee 5 → avg 10.05, cash −1005; SELL 40 @ 12 fee 2 → realized 76.00, 60 shares left at 10.05, cash −527); `test_bonus_shares_lower_avg_cost` (then BONUS 6 → 66 shares, avg = 603/66); `test_dividend_net_of_tax` (DIVIDEND amount 150 tax 22.50 → cash +127.50); `test_sell_more_than_held_raises` (LedgerError, message contains "only 60 held"); `test_negative_quantity_rejected`; `test_bonus_on_unheld_symbol_rejected`; `test_voided_entry_ignored`; `test_adjustment_requires_note`; `test_negative_cash_is_warning_not_error`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** with `Decimal` throughout (no floats).
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): ledger domain with average-cost positions`.

### Task 4: Quote models and parsers (PSX + TradingView)

**Files:** Create `pm/prices/models.py`, `pm/prices/psx.py`, `pm/prices/tradingview.py`, `pm/tests/test_price_parsers.py` (fixtures already in `pm/tests/fixtures/`).

**Interfaces:**
- `@dataclass(frozen=True) Quote(symbol: str, price: Decimal, change: Decimal | None, change_pct: Decimal | None, ldcp: Decimal | None, open: Decimal | None, high: Decimal | None, low: Decimal | None, volume: int | None, circuit_low: Decimal | None, circuit_high: Decimal | None, as_of: datetime | None, source: str, received_at: datetime)`.
- `@dataclass(frozen=True) TvQuote(symbol: str, price: Decimal, change_pct: Decimal | None, volume: int | None, provider_time: datetime, delay_seconds: int)`.
- `QuoteStatus = Literal["live","delayed","stale","closed","suspect","unavailable"]`; `@dataclass(frozen=True) VerifiedQuote(symbol: str, status: QuoteStatus, reason: str, quote: Quote | None, tv: TvQuote | None)`.
- `class QuoteParseError(ValueError)`.
- `parse_company_page(symbol: str, html: str, received_at: datetime) -> Quote`: price from `.quote__close` (strip `Rs.` and commas), change `.change__value` (sign from `change__text--neg`/`--pos`), change % from `.change__percent`, `.quote__date` text `As of Tue, Dec 8, 2026 3:03 PM` parsed as PKT, stats from the `REG` panel's `.stats_label`/`.stats_value` pairs: `Open`, `High`, `Low`, `Volume`, `LDCP`, `CIRCUIT BREAKER` ("104.99 — 128.33"). Raises `QuoteParseError` if price is missing, non-positive or unparsable.
- `async fetch_company_quotes(symbols: Sequence[str], client: httpx.AsyncClient, concurrency: int = 4, timeout_s: float = 8.0) -> dict[str, Quote | QuoteParseError | Exception]` (URL `https://dps.psx.com.pk/company/{SYMBOL}`, browser User-Agent).
- `parse_scan(payload: dict) -> dict[str, TvQuote]` (columns in order `close, change, change_abs, volume, update_mode, time`; `delayed_streaming_900` → `delay_seconds=900`; symbol strips `PSX:`); `async fetch_scan(symbols, client) -> dict[str, TvQuote]` (POST `https://scanner.tradingview.com/pakistan/scan`).

- [ ] **Step 1: Failing tests:** `test_parse_sys_fixture` (price 116.98, change 0.32, change_pct 0.27, ldcp 116.66, volume 1339574, circuit 104.99/128.33, as_of 2026-12-08 15:03 PKT; values from the saved fixture); `test_parse_ogdc_fixture` (price > 0, ldcp present, as_of present); `test_parse_page_without_quote_raises` (`"<html><body>Maintenance</body></html>"` → QuoteParseError); `test_parse_zero_price_raises`; `test_parse_scan_fixture` (SYS 116.9, delay 900, provider_time 1796704200 as aware UTC).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** with selectolax.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): PSX and TradingView quote parsers with real fixtures`.

### Task 5: Quote status classification (pure)

**Files:** Create `pm/prices/status.py`, `pm/tests/test_quote_status.py`.

**Interfaces:** `classify_quote(symbol: str, quote: Quote | None, error: str | None, tv: TvQuote | None, now: datetime, session: SessionState) -> VerifiedQuote`.

Rules, in order: no quote → `unavailable` (reason = error or "no data"); price outside `[circuit_low, circuit_high]` → `suspect`; TV present and `now - tv.provider_time <= 20 min` and divergence `|price - tv.price| / tv.price > 3%` → `suspect`; session `open` → age = now − as_of (as_of None → `stale`): ≤ 120 s `live`, ≤ 300 s `delayed`, else `stale`; session `pre_open`/`break`/`closed`/`holiday`/`weekend` → `closed` (reason names the session state and as_of); `unverified` → `delayed` with reason "PSX calendar for this year not loaded".

- [ ] **Step 1: Failing tests:** one per rule above, plus `test_friday_break_is_closed_not_stale` (session `break`, as_of 60 min old → `closed`) and `test_tv_divergence_ignored_when_tv_older_than_20min`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): quote freshness and sanity classification`.

### Task 6: Database, migrations and repositories

**Files:** Create `pm/store/db.py`, `pm/store/migrations/001_init.sql`, `pm/store/repos.py`, `pm/tests/test_store.py` (skipped unless `PM_TEST_DATABASE_URL` is set; CI sets it).

**Interfaces:**
- `class Database(url: str, min_size: int = 1, max_size: int = 4)`: `async open()`, `async close()`, `async migrate()` (applies `migrations/*.sql` in name order, recorded in `pm.schema_migrations`), `connection()` async context manager, `async ping() -> bool`. Pool max 4 (Supabase free connection limit). On connect failure `open()` raises `DatabaseUnavailable`; it doesn't retry forever.
- `001_init.sql` creates schema `pm` and tables: `ledger_entries` (columns mirror LedgerEntry, plus `created_at`, `voided_at`, `void_reason`), `quotes_latest` (symbol PK + Quote fields + status, reason, updated_at), `price_closes` (symbol, session_date, close, PK both), `job_runs` (id bigserial, job, trigger, status, started_at, finished_at, summary, items int, error, log text), `settings` (key PK, value jsonb), `chat_messages` (id, role, content, model, created_at), `alert_rules` (id, symbol, kind, threshold numeric, active bool, last_fired_on date), `alerts` (id, kind, severity, dedupe_key unique, title, body, channels jsonb, created_at), `push_subscriptions` (endpoint PK, keys jsonb, created_at). Indexes on `job_runs(job, started_at desc)`, `alerts(created_at desc)`.
- Repos (each takes `Database`): `LedgerRepo.list_entries() -> list[LedgerEntry]`, `add(entry) -> LedgerEntry`, `add_many(entries) -> list[LedgerEntry]` (one transaction), `void(entry_id, reason)`; `QuoteRepo.upsert(vq: VerifiedQuote)`, `latest() -> dict[str, VerifiedQuote]`, `save_close(symbol, session_date, close)`; `JobRunRepo.start(job, trigger) -> int`, `finish(run_id, status, summary, items, error, log)`, `get(run_id) -> dict`, `recent(job, limit=20) -> list[dict]`, `latest_per_job() -> dict[str, dict]`, `mark_interrupted()` (sets status `failed`, error "interrupted by restart" for rows still `running` at startup); `SettingsRepo.get(key, default)`, `set(key, value)`; `ChatRepo.add(role, content, model=None)`, `recent(limit=20)`; `AlertRuleRepo` CRUD + `mark_fired(rule_id, day)`; `AlertRepo.record(...) -> bool` (False when dedupe_key exists), `recent(limit=50)`; `PushSubRepo.upsert/delete/all`.

- [ ] **Step 1: Failing tests:** `test_migrate_is_idempotent`; `test_ledger_roundtrip_and_void`; `test_add_many_is_atomic` (second entry invalid → nothing stored); `test_job_run_lifecycle`; `test_mark_interrupted`; `test_alert_dedupe_key`.
- [ ] **Step 2: Run** with `PM_TEST_DATABASE_URL` set (CI or local Postgres) → FAIL.
- [ ] **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): pm schema, migrations and repositories`.

### Task 7: Job runner and built-in jobs

**Files:** Create `pm/jobs/runner.py`, `pm/jobs/builtin.py`, `pm/tests/test_job_runner.py`.

**Interfaces:**
- `JobResult(status: Literal["success","partial","failed","skipped"], summary: str, items: int = 0)`.
- `RunContext(run_id: int, trigger: str)` with `log(msg: str)` (keeps the last 8 KB).
- `JobSpec(name: str, title: str, description: str, func: Callable[[RunContext], Awaitable[JobResult]], cron: str | None, timeout_s: int)` (`cron` is a 5-field crontab in PKT).
- `JobRunner(runs: JobRunRepo, on_failure: Callable[[str, str], Awaitable[None]])`: `register(spec)`, `specs() -> list[JobSpec]`, `async start(name, trigger) -> int` (creates the run row and returns at once; executes in a background task), `async run_and_wait(name, trigger) -> dict`, `schedule_all(scheduler: AsyncIOScheduler)`. Exceptions and timeouts → status `failed` with the error text, then `on_failure(job_name, error)`. A second start of a job already running returns the running run's id instead of launching another.
- Built-ins: `eod_close` (cron `45 16 * * 1-5`; skipped on non-trading days; saves each held symbol's last PSX price dated today into `price_closes`), `backup` (cron `30 2 * * *`; `pg_dump --schema=pm` to `{backup_dir}/pm-YYYYMMDD.sql.gz`, keeps 14 newest); `register_builtin_jobs(runner, deps)`.

- [ ] **Step 1: Failing tests** (with an in-memory fake `JobRunRepo`): `test_success_recorded`, `test_exception_records_failed_and_calls_on_failure`, `test_timeout_records_failed`, `test_start_returns_before_job_finishes`, `test_concurrent_start_returns_same_run`, `test_eod_close_skips_holiday`, `test_backup_keeps_14_files`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): job runner with run records and built-in jobs`.

### Task 8: Price engine

**Files:** Create `pm/prices/engine.py`, `pm/tests/test_price_engine.py`.

**Interfaces:**
- `PriceEngine(fetch_psx, fetch_tv, quotes: QuoteRepo | None, runs: JobRunRepo, symbols_provider: Callable[[], Awaitable[set[str]]], on_alert_check: Callable[[dict[str, VerifiedQuote]], Awaitable[None]], clock=now_pkt)`.
- `async cycle() -> dict[str, VerifiedQuote]`: fetch PSX for all symbols and TV in one call, classify each, keep `self.latest` in memory, persist (a DB failure is logged, not raised), call `on_alert_check`.
- `async run_forever()`: loop; interval 20 s while session is `open`, 1800 s otherwise (first cycle runs immediately on start).
- `health() -> dict`: `{"state": "ok"|"degraded"|"down", "last_cycle_at", "counts": {status: n}, "source_down": bool}`.
- Job-run bookkeeping: one `prices` run row every 15 min summarizing cycles (success if ≥1 symbol live/closed, partial if some unavailable/suspect, failed if all unavailable), plus an immediate failed run, and `on_failure("prices", ...)`, when PSX parsing fails for every symbol in a cycle (source down). "All quotes stale or unavailable for 3 consecutive cycles while open" also triggers `on_failure("prices", "stale during market hours")`.

- [ ] **Step 1: Failing tests** (fake fetchers, fake clock): `test_cycle_classifies_and_keeps_latest`, `test_interval_20s_open_1800s_closed`, `test_all_parse_failures_record_failed_run_and_alert`, `test_three_stale_cycles_alert_once`, `test_no_stale_alert_during_friday_break`, `test_db_failure_keeps_memory_quotes`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): verified price engine`.

### Task 9: Auth

**Files:** Create `pm/auth.py`, `pm/tests/test_auth.py`.

**Interfaces:** `hash_password(pw: str) -> str`; `verify_password(pw, hash) -> bool`; `issue_session(secret) -> str`; `session_valid(token, secret, max_age_s=30*86400) -> bool`; `class LoginLimiter(max_failures=5, window_s=900)` with `allowed(ip) -> bool`, `record_failure(ip)`, `reset(ip)`; `require_session` FastAPI dependency (raises 401 JSON `{"detail":"login_required"}`); CLI `python -m pm.auth hash` prompts for a password and prints the bcrypt hash.

- [ ] **Step 1: Failing tests:** password roundtrip, tampered token invalid, expired token invalid (fake time), `test_rate_limit_blocks_sixth_attempt`, `test_success_resets_limiter`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): password login, signed sessions, rate limit`.

### Task 10: Valuation and reconciliation (pure)

**Files:** Create `pm/portfolio/valuation.py`, `pm/portfolio/reconcile.py`, `pm/tests/test_valuation.py`.

**Interfaces:**
- `value_portfolio(state: LedgerState, quotes: dict[str, VerifiedQuote]) -> dict` with `holdings: list[dict]` (symbol, shares, avg_cost, invested, price, status, reason, as_of, market_value, unrealized, unrealized_pct, day_change, weight_pct) and `totals` (`market_value`, `cash`, `net_worth`, `unrealized`, `day_pnl`, `realized_pnl`, `partial: bool`, `excluded: list[str]`). Holdings whose status is `suspect` or `unavailable` have `market_value=None` and are listed in `excluded`; `net_worth` is None when anything is excluded (the UI shows the partial sum separately, labelled). `day_change = shares × (price − ldcp)` only when `ldcp` is present. Weights use priced holdings only.
- `reconcile(state: LedgerState, ktrade_cash: Decimal, ktrade_holdings: list[dict]) -> dict`: per symbol `{symbol, app_shares, ktrade_shares, app_avg_cost, ktrade_avg_cost, match}` (match = shares equal and avg cost within 0.01), plus `cash_diff` and `all_match`.

- [ ] **Step 1: Failing tests:** `test_totals_with_all_live`; `test_suspect_excluded_and_net_worth_none`; `test_day_change_uses_ldcp`; `test_reconcile_flags_share_mismatch`; `test_reconcile_all_match`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): portfolio valuation and KTrade reconciliation`.

### Task 11: Alerts

**Files:** Create `pm/alerts/rules.py`, `pm/alerts/service.py`, `pm/tests/test_alerts.py`; Modify `whatsapp_bridge/whatsapp_bridge.js` (add `POST /api/send-alert`), `docker-compose.yml` (old service env `BRIDGE_HOST=0.0.0.0`; port 3000 stays unpublished).

**Interfaces:**
- `AlertRule(id, symbol, kind: Literal["above","below","move_pct"], threshold: Decimal, active: bool, last_fired_on: date | None)`; `AlertEvent(kind: str, severity: Literal["normal","critical"], dedupe_key: str, title: str, body: str)`.
- `evaluate_rules(rules, quotes: dict[str, VerifiedQuote], today: date) -> list[tuple[AlertRule, AlertEvent]]`: only `live`/`delayed` quotes count; each rule fires at most once per session day; `move_pct` compares `|change_pct| >= threshold`; dedupe_key `price:{rule_id}:{date}`.
- `AlertService(alerts: AlertRepo, subs: PushSubRepo, settings: Settings, http: httpx.AsyncClient, clock=now_pkt)`: `async notify(event) -> dict` — records first (skip if dedupe exists); quiet hours 22:00–08:00 PKT suppress `normal` push/WhatsApp (still recorded); sends Web Push to all subscriptions (pywebpush in a thread; a 404/410 response deletes the subscription); sends WhatsApp via `POST {whatsapp_bridge_url}/api/send-alert {"text": ...}` when severity is `critical` or zero pushes were delivered; returns `{"push_sent": n, "whatsapp": bool, "suppressed": bool}`. `async job_failed(job, error)` builds a `critical` event with dedupe key `job:{job}:{YYYY-MM-DDTHH}` (at most one per job per hour).
- Bridge: `POST /api/send-alert` sends `text` to `process.env.ALERT_WHATSAPP_TO`; 503 when the client isn't ready or the env is unset.

- [ ] **Step 1: Failing tests:** `test_rule_fires_once_per_day`, `test_stale_quote_never_fires`, `test_quiet_hours_suppress_normal_not_critical`, `test_whatsapp_used_when_no_push_delivered`, `test_gone_subscription_deleted`, `test_job_failed_dedupes_per_hour`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** (respx for HTTP). **Step 4: Run** → PASS; `node --check whatsapp_bridge/whatsapp_bridge.js`.
- [ ] **Step 5: Commit** `feat(pm): alert rules and delivery (push + WhatsApp backup)`.

### Task 12: LLM router and brain chat

**Files:** Create `pm/llm/router.py`, `pm/brain/chat.py`, `pm/tests/test_llm_router.py`, `pm/tests/test_brain_chat.py`.

**Interfaces:**
- `LLMReply(text: str, provider: str, model: str)`; `class LLMUnavailable(RuntimeError)`.
- `LLMRouter(settings, http: httpx.AsyncClient, clock=time.time)`: `async complete(system: str, messages: list[dict], max_output_tokens: int = 900) -> LLMReply`. Groq over REST (`https://api.groq.com/openai/v1/chat/completions`, catalog `GET /openai/v1/models`), Gemini over REST (`https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`, catalog `GET /v1beta/models`). Catalogs refreshed every 6 h (retry after 10 min on failure). Groq preference order: `openai/gpt-oss-120b`, `meta-llama/llama-4-maverick-17b-128e-instruct`, `qwen/qwen3-32b`, `openai/gpt-oss-20b`, then any other live chat model (excluding ids containing whisper, guard, tts, playai, distil, compound, embed, allam). Gemini: live models containing `flash`, excluding image/tts/audio/live/embedding/exp/omni, newest version first, `-lite` after the full model of the same version. Groq skipped when estimated input > `groq_max_input_tokens`. Error handling: 404 → blacklist model; 413 → skip for this request only; 429 → cooldown `retry-after` or 60 s; daily-quota 429 → cooldown 1 h; 401 → disable provider for 24 h. `usage() -> dict` (calls/failures per model today, cooldowns) for the health endpoint.
- `build_context(view: dict, health: dict, now: datetime) -> str`: holdings table with price, status and as_of, totals, cash, session state, and which jobs failed last; under ~3,000 tokens.
- `BrainChat(router, chats: ChatRepo)`: `async answer(question: str, context: str) -> dict` returning `{"reply", "model", "provider", "context_as_of"}`; stores both messages; uses the last 10 messages as history. System prompt states the §9 rules verbatim and these instructions: cite prices with their as_of time; if a price is stale/suspect/unavailable, say so instead of using it; never invent numbers; KTrade executes trades, the app only advises.

- [ ] **Step 1: Failing tests:** `test_groq_order_filters_retired_models`, `test_oversized_prompt_goes_to_gemini`, `test_413_does_not_cooldown`, `test_404_blacklists`, `test_all_down_raises_llm_unavailable`, `test_context_marks_stale_prices`, `test_answer_persists_messages`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): LLM router with live catalogs and brain chat`.

### Task 13: API

**Files:** Create `pm/api/app.py`, `pm/api/routes_auth.py`, `routes_portfolio.py`, `routes_ledger.py`, `routes_jobs.py`, `routes_chat.py`, `routes_alerts.py`, `routes_health.py`, `pm/tests/test_api.py`.

**Interfaces:** `create_app(settings, deps: AppDeps | None = None) -> FastAPI` (tests pass fakes through `AppDeps`; lifespan opens the DB (on failure the app still starts with `data_status: "unavailable"` and retries every 60 s), migrates, marks interrupted runs, starts PriceEngine and APScheduler (timezone Asia/Karachi), registers jobs `prices` (manual run = one cycle), `eod_close`, `backup`). The engine's `symbols_provider` returns held symbols ∪ the `watchlist` setting (list of symbols, default empty) ∪ symbols of active alert rules. Static files from `pm/web` at `/`.

Endpoints (all JSON; all but login, logout, public health and static require the session):
- `POST /api/login {password}` → 200 + cookie | 401 | 429; `POST /api/logout`.
- `GET /api/health` → public `{"status"}`; with a session adds `db`, `prices` (engine health), `jobs` (latest per job), `llm` (router usage), `version` (git sha).
- `GET /api/portfolio` → `value_portfolio(...)` + `session_state` + `data_status`.
- `GET /api/ledger`, `POST /api/ledger` (one entry; 422 with the LedgerError message on rejection), `POST /api/ledger/{id}/void {reason}`, `GET /api/ledger/opening-draft` (reads `public.portfolio_holdings` shares/avg_buy_price and the old capital-ledger cash formula, read-only; returns a draft, never writes), `POST /api/ledger/opening {cash, holdings:[{symbol, shares, avg_cost}], trade_date}` (409 if opening entries already exist), `POST /api/reconcile`.
- `GET /api/jobs` (spec + latest run + next run time per job), `POST /api/jobs/{name}/run` → `{"run_id"}`, `GET /api/runs/{id}`, `GET /api/jobs/{name}/runs`.
- `POST /api/chat {question}`, `GET /api/chat`.
- `GET /api/settings/watchlist`, `PUT /api/settings/watchlist {symbols: [..]}` (upper-cased, deduped, validated against `^[A-Z0-9]{2,10}$`).
- `GET/POST/DELETE /api/alert-rules`, `GET /api/alerts`, `GET /api/push/vapid-key`, `POST /api/push/subscribe`, `POST /api/push/unsubscribe`.

- [ ] **Step 1: Failing tests** (TestClient + fakes): `test_protected_routes_401_without_session`, `test_login_sets_cookie_and_rate_limits`, `test_portfolio_unavailable_when_db_down`, `test_ledger_rejects_oversell_with_message`, `test_opening_twice_409`, `test_job_run_returns_id_then_result`, `test_public_health_has_no_details`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(pm): HTTP API`.

### Task 14: Web app (phone-first PWA)

**Files:** Create `pm/web/index.html`, `app.js`, `styles.css`, `sw.js`, `manifest.webmanifest`, `icon-192.png`, `icon-512.png`; `pm/tests/test_web_static.py`.

Screens (bottom tab bar on phones, side rail on desktop; dark theme):
1. **Login:** password field + button; shown whenever any call returns 401; while shown, all polling stops (Review Focus 5).
2. **Portfolio:** header with net worth (or "Partial: Rs X, excludes SYS (suspect)"), cash, day P&L, unrealized P&L, session badge (Open / Break / Closed / Holiday / Unverified) and health dot. Holdings list: symbol, price, status chip with age ("live · 18 s", "stale · 7 min", "closed · 15:30"), change %, value, weight, P&L. Every status chip shows its reason on tap. Polls `/api/portfolio` every 20 s while the tab is visible and the session is open, every 5 min otherwise.
3. **Agent:** chat thread, input, model name under each reply; "Stage 3" placeholder card for suggestions.
4. **Systems:** one card per job: title, last status/time/duration/summary, next run, Run now. Run now posts, then polls `/api/runs/{id}` every 2 s until it finishes and shows the result inline. Expandable last 20 runs with errors.
5. **More:** Ledger (list + add entry form + void), Opening balance (prefilled from the draft endpoint, editable, Confirm), Reconcile (enter KTrade numbers, see matches/mismatches), Watchlist (symbols tracked without holding them), Alert rules (add/remove), Notifications (enable push, test alert), Logout.

`sw.js`: caches the app shell; handles `push` (show notification) and `notificationclick` (open the app). `manifest.webmanifest`: name "Portfolio Manager", `display: standalone`, theme dark.

- [ ] **Step 1: Failing test** `test_static_files_served_and_manifest_valid` (GET `/` 200 contains `id="app"`, `/manifest.webmanifest` parses as JSON with `display == "standalone"`, `/sw.js` 200).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS; `node --check pm/web/app.js pm/web/sw.js`.
- [ ] **Step 5: Manual check** in the browser pane against a local run with a test DB: login, opening balance, portfolio statuses, Run now on `prices` shows the result, wrong password shows one error (no loop).
- [ ] **Step 6: Commit** `feat(pm): phone-first web app with push notifications`.

### Task 15: Container, HTTPS and CI-gated deploy

**Files:** Create `pm/Dockerfile`, `pm/smoke.py`, `deploy/compose.pm.yml`, `deploy/Caddyfile`, `deploy/pm-updater.sh`, `deploy/pm-updater.service`, `deploy/pm-updater.timer`, `deploy/RUNBOOK.md`; `pm/tests/test_smoke.py`.

- `pm/Dockerfile`: `python:3.12-slim`; apt `tzdata postgresql-client ca-certificates`; `pip install --require-hashes -r pm/requirements.txt`; `ENV TZ=Asia/Karachi`; non-root user; `HEALTHCHECK` curling `http://127.0.0.1:8001/api/health`; CMD `uvicorn pm.api.app:app --host 0.0.0.0 --port 8001 --proxy-headers --forwarded-allow-ips=*`.
- `deploy/compose.pm.yml` (project `pm`): `pm-api` (image `pm-api:${PM_TAG}`, env_file `~/PORTFOLIO-AGENT/.env` plus `~/pm-deploy/pm.env`, volume `pm-backups:/backups`, networks `pm` and external `portfolio-agent_default`, restart unless-stopped, no published port); `caddy` (`caddy:2.8` pinned, ports 80/443, Caddyfile, volumes for data/config); `duckdns` (`curlimages/curl` pinned, loop: update `https://www.duckdns.org/update?domains=$DUCKDNS_SUBDOMAIN&token=$DUCKDNS_TOKEN` every 300 s).
- `deploy/Caddyfile`: `{$PM_DOMAIN} { encode gzip; reverse_proxy pm-api:8001 }`.
- `pm/smoke.py`: `python -m pm.smoke --url http://127.0.0.1:8001` exits 0 when public health is `ok` or `degraded` within 60 s, else 1.
- `deploy/pm-updater.sh` (run every 2 min by the systemd timer, in its own checkout `~/pm-deploy`): `git fetch`; if `origin/main` SHA equals the deployed SHA, exit; query `https://api.github.com/repos/saad-designs/PORTFOLIO-AGENT/commits/{sha}/check-runs`, require the `pm-tests` check `conclusion == success`, otherwise exit (retry next tick; log "waiting for CI" or "CI failed, not deploying"); `git checkout {sha}`; `docker build -t pm-api:{sha} -f pm/Dockerfile .`; `PM_TAG={sha} docker compose -p pm -f deploy/compose.pm.yml up -d pm-api`; run the smoke check; on failure redeploy the previous tag and log "rolled back"; on success record the SHA and keep the 3 newest images. Writes a line to `~/pm-deploy/deploy.log` for each outcome.
- `deploy/RUNBOOK.md`: one-time server setup (clone to `~/pm-deploy`; create `pm.env` with `PM_PASSWORD_HASH` from `python -m pm.auth hash`, `PM_SESSION_SECRET`, VAPID keys from `pywebpush`'s `vapid --gen`, `DUCKDNS_*`, `PM_DOMAIN`, `ALERT_WHATSAPP_TO`; open 80/443 in the Oracle security list and `iptables` + `netfilter-persistent save`; install and enable the systemd timer); first login; opening balance and reconcile; cutover (Caddy already serves the new app; stop the old container's public port 8000 by removing its `ports:` mapping after stage 2); rollback (`PM_TAG=<old sha> docker compose ... up -d`).

- [ ] **Step 1: Failing test** `test_smoke_exits_nonzero_when_unhealthy` (respx returns `down`).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** all files. **Step 4: Run** → PASS; `bash -n deploy/pm-updater.sh`; `docker compose -f deploy/compose.pm.yml config` in CI.
- [ ] **Step 5: Commit** `feat(pm): container, HTTPS and CI-gated deploy with rollback`.

### Task 16: Stage 1 acceptance

- [ ] **Step 1:** Follow RUNBOOK setup on the Oracle VM with Saad (he runs the commands; secrets never pasted into chat).
- [ ] **Step 2:** Push to `main`; confirm the `pm-tests` CI run passes and `deploy.log` shows "deployed {sha}".
- [ ] **Step 3:** Saad opens `https://{PM_DOMAIN}` on his phone, logs in, installs it to the home screen, enables notifications, sends a test alert (push and WhatsApp).
- [ ] **Step 4:** Opening balance from the draft, corrected against KTrade; Reconcile shows `all_match`.
- [ ] **Step 5:** During a trading session: every holding is `live` and matches `dps.psx.com.pk/company/{SYMBOL}`; Systems shows `prices`, `eod_close` and `backup` runs with results.
- [ ] **Step 6:** One full trading day with no manual fix → stage 1 accepted (spec §13). Record the outcome in `deploy/RUNBOOK.md`'s log section and commit.
