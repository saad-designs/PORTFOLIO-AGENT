# Personal Portfolio Manager — Rebuild Design

Date: 2026-12-08 · Status: draft for owner approval

## 1. Intent

Saad wants his own private portfolio manager, modeled on the systems large firms use to run many
client portfolios, but for exactly one account: his PSX brokerage account at KTrade. Automations
collect information (prices, news, YouTube market commentary, email research, KTrade WhatsApp
groups). A central brain, an AI agent, reads all of it together with his holdings and live prices,
and advises him the way a competent human portfolio manager would.

The existing app (FastAPI + one 5,400-line HTML dashboard, ~20k lines of Python, ~25 database
tables with duplicates) has become unreliable: something breaks almost every time he opens it,
each fix is a patch, and the next session breaks again. He asked for a clean rebuild from scratch,
not more patches.

**Why now:** the app is his daily tool for watching prices and getting advice, and it currently
can't be trusted. PSX has also changed its data portal (`dps.psx.com.pk/market-watch` and
`/timeseries/*` now return 404), which is what broke live prices.

## 2. What he does with it (from the owner)

1. **Checks prices**: live prices of his holdings. Most important, so it must be right every time.
2. **Asks the agent**: chats with the central brain.
3. **Runs the systems**: manually triggers automations (YouTube, email, news and others).
4. **Needs feedback (new)**: today he triggers a job and never learns whether it worked. Every run,
   manual or scheduled, must report whether it succeeded, when, what it did and why it failed.

## 3. Goals

- **Correct numbers, always.** Holdings, cost basis, cash, P&L and prices are either correct or
  clearly marked as unavailable or stale, with the reason. Never a guessed, hardcoded or fake value.
- **Live prices that work** during PSX trading hours, from sources that are verified to work today.
- **Works without babysitting.** No manual fix on open; failures in one part never take down others.
- **Visible health.** A Systems screen shows every automation's last runs, status, output and errors.
- **Usable anywhere, anytime.** Reachable from his phone or any computer over HTTPS, with a
  phone-friendly layout and a login that is remembered.
- **Intelligent central brain.** Knows his holdings, prices, rules and all gathered intelligence;
  answers questions and produces reasoned, sourced suggestions.
- **Zero running cost.** Free tiers only.

## 4. Non-goals

- Multiple users or clients. One account, one owner.
- Placing trades. KTrade has no public trading API; the app advises, and he executes in KTrade.
- Keeping the old code. Proven logic may be ported, but nothing is kept just because it exists.

## 5. Anti-goals (what would make this a failure even if it "works")

- Showing a number that looks live but is old or invented.
- An automation that fails silently.
- A deploy that can take the app down: broken code must never reach the server.
- The brain giving advice that breaks his investment rules (section 9).
- Anything that starts costing money.

## 6. Constraints

- **Hosting:** existing Oracle Cloud Always-Free VM (Ubuntu 22.04, ARM64, Docker, ~24 GB RAM tier).
- **Database:** existing Supabase free-tier Postgres (500 MB storage, limited connections).
- **AI:** free tiers only: Groq (about 8k tokens per minute per model) and Google Gemini (per-model daily
  request quotas). Model ids change often, so they must be discovered from each provider's live
  catalog, never hardcoded.
- **PSX data:** no official free API. Verified working on 2026-12-08:
  - `https://dps.psx.com.pk/company/{SYMBOL}`: HTML with the live quote (`quote__close`,
    change, change %) and an "as of" time.
  - `https://www.psx.com.pk/market-summary/`: HTML table with all symbols (~800 KB).
  - TradingView scanner `https://scanner.tradingview.com/pakistan/scan`: JSON, all PSX symbols.
  - Yahoo Finance `.KA` data is unreliable (mislabels instruments); do not use for prices.
- **Market calendar:** PSX sessions are Mon–Thu 09:32–15:30 and Fri 09:17–12:00 plus 14:32–16:30 PKT.
  Holidays come from `data/psx_holidays.json`; 2027 has only the fixed-date holidays so far.
- **Timezone:** everything scheduled in Asia/Karachi; the container must ship tzdata.
- **WhatsApp:** only possible via the existing whatsapp-web.js bridge (Node + headless Chromium)
  with his linked phone session.

## 7. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| **A** | Clean rewrite on the same free stack (Python, Oracle VM, Supabase), modular and tested, run alongside the old app until it's proven, then swapped in | Largest effort; delivered in stages | **Chosen by owner** |
| B | Serverless rebuild (Cloudflare or Supabase free tiers) | Nothing to maintain, but the WhatsApp bridge and some scrapers can't run there and PSX may block those IPs | Rejected: loses features he uses |
| C | Refactor the current app module by module | Keeps the coupling and the patching that caused the problem | Rejected: it's exactly what he wants to stop |

## 8. Architecture (approach A)

A new, self-contained application in a new top-level folder (`pm/`) of the same repository, with
its own Docker service. The old app keeps running on port 8000 until cutover.

```
            ┌──────────────── Oracle VM (Docker Compose) ─────────────────┐
 phone /    │  Caddy (HTTPS, auto Let's Encrypt)                          │
 laptop ───►│     └──► pm-api  (FastAPI: REST + static web app)            │
            │            ├── price engine        (async worker)           │
            │            ├── job runner + scheduler (APScheduler, PKT)    │
            │            ├── central brain       (LLM router + tools)     │
            │            └── portfolio ledger    (pure Python, tested)    │
            │  pm-whatsapp (Node bridge, loopback only) ──► intel inbox    │
            └──────────────────────────┬──────────────────────────────────┘
                                       ▼
                       Supabase Postgres, schema `pm`
```

### 8.1 Data model (new Postgres schema `pm`, the old tables are left untouched)

Holdings are **derived, never edited**: they are computed from an append-only ledger, so the numbers
always add up and can be explained line by line.

- `pm.ledger_entries`: one row per event: `OPENING_POSITION`, `BUY`, `SELL`, `DEPOSIT`,
  `WITHDRAWAL`, `DIVIDEND` (gross, tax withheld, net), `FEE`, `BONUS_SHARES`, `ADJUSTMENT` (with a
  required note). Includes trade date, symbol, quantity, price, fees/taxes, cash effect, source
  (manual, WhatsApp-parsed, import) and created_at.
- Holdings, average cost, realized P&L and cash are computed from the ledger (average-cost method,
  which is how KTrade reports it). They are cached in memory and recomputed on every ledger change.
- `pm.price_ticks`: latest verified quote per symbol (price, change, previous close, volume,
  source, source timestamp, received at, status), plus an end-of-day close history for charts and
  P&L.
- `pm.job_runs`: id, job name, trigger (scheduled/manual), started_at, finished_at, status
  (running/success/partial/failed/skipped), summary, items produced, error message, log excerpt.
- `pm.intel_items`: everything automations gather, normalized: source type, source name, URL,
  received_at, title, summary, tickers, sentiment, raw-text excerpt, the job run that produced it.
  Postgres full-text index for search (no vector database in stage 1).
- `pm.suggestions`: the brain's recommendations: action, symbol, amount, rationale, cited intel
  items, prices at the time, rule checks passed, status (open/acted/dismissed/expired), later
  outcome.
- `pm.chat_messages`: chat history with the brain.
- `pm.settings`: universe/watchlist, rule parameters, schedules, YouTube channels, news feeds,
  WhatsApp chat ids.

**One-time opening balance.** At cutover, Saad enters (or confirms an import of) his current KTrade
positions (symbol, shares, average cost) and cash as `OPENING_POSITION` and `DEPOSIT` entries, and
the app shows a reconciliation screen to compare against the KTrade app before going live.
Historical trades can be backfilled later from the old `trade_history` table, as a separate import.

### 8.2 Price engine

- **Primary:** PSX company page per held or watched symbol. Parse price, change, change %,
  previous close (LDCP), volume and the page's as-of time.
- **Secondary:** TradingView scanner, one request for all symbols.
- **Cross-check:** when both are present, they must agree within 0.5%. If they disagree, the
  primary wins only when its as-of time is fresh; otherwise the quote is marked `suspect`.
- **Cadence:** every 20 s during market hours (holdings + watchlist, ~10–30 symbols, with polite
  concurrency); every 30 min outside market hours; one end-of-day close capture after each session.
- **Status per quote,** always shown in the UI: `live` (fresh during market), `delayed`
  (1–5 min old), `stale` (>5 min old during market), `closed` (last session's close), `suspect`
  (sources disagree or outside circuit limits), `unavailable`.
- **Parser self-test:** if a source parse fails for every symbol, the engine marks that source
  down and records a failed run in `job_runs`, so a PSX site change shows up on the Systems screen
  immediately instead of as silently wrong prices.

### 8.3 Job runner and Systems screen (the new feedback loop)

- Every automation is a registered job: name, description, schedule in PKT, timeout, function.
- A shared runner wraps every run: creates the `job_runs` row, enforces the timeout, captures
  success/partial/failure, summary, item counts and the error. One job's crash never affects
  another.
- **Manual runs** from the UI return a run id immediately; the UI shows live status until the run
  finishes, then the result. No more "clicked and never knew".
- **Systems screen:** one card per job with last run status, time, duration and summary, next
  scheduled run, a Run now button, and expandable history (last 20 runs with errors).
- **Overall health badge** in the header: green when the price engine is live/closed as expected and
  no job's latest run failed; amber or red otherwise, linking to the Systems screen.

### 8.4 Automations (stage 2, each a job writing `intel_items`)

Ported one at a time from the old app, each with tests on recorded sample inputs:

- **News:** Google News RSS (PSX/local stream + global macro stream, as configured today) and
  Business Recorder RSS; de-duplicated by URL; LLM summary and ticker tagging.
- **YouTube mentors:** configured channels via the public RSS feed; transcript via youtube-transcript
  or Gemini URL ingestion; summarized into takeaways.
- **Email research:** Gmail via IMAP with an app password; broker research and announcements only
  (sender allowlist); attachments summarized.
- **KTrade WhatsApp:** Node bridge forwards messages from whitelisted group ids to the intel inbox
  (loopback only); trade-confirmation messages are parsed into proposed ledger entries that need
  one-tap confirmation (never auto-applied).
- **PSX announcements:** company announcements for held and watched symbols.
- **Fundamentals refresh** (weekly): EPS, dividends, book value for the universe, used by the brain.

LLM usage is size-capped per call (fits Groq's free tier; larger inputs are chunked or routed to
Gemini) and goes through one router with live model discovery, per-model cooldowns and a daily
budget counter, so quota exhaustion is visible on the Systems screen.

### 8.5 Central brain (stage 1 chat, stage 3 suggestions)

- **One agent with tools,** not a fixed prompt: `get_portfolio`, `get_quotes`, `get_price_history`,
  `search_intel`, `get_fundamentals`, `get_job_status`, `check_rules(proposed_action)`,
  `record_suggestion`.
- **Price alerts (stage 1)** and **job-failure alerts (stage 2)** use the alert service in 9a;
  suggestion alerts arrive with stage 3.
- **Chat (stage 1):** answers questions grounded in tool results and cites which data it used
  (prices with timestamps, intel items with links). If data is stale or unavailable, it says so.
- **Scheduled reviews (stage 3):** pre-open (09:00), mid-session (12:30) and post-close (16:45) PKT.
  It reviews holdings vs. prices, new intel since the last review, and rules, then writes 0–N
  suggestions with rationale and sources. "No action" is a valid, recorded outcome.
- **Every suggestion passes `check_rules`** before it's shown; a rule breach is blocked and logged.
- **Learning:** suggestions are scored later against price outcomes (5 and 20 trading days), and the
  track record per source is fed back into the brain's context: what the old `learning_engine`
  attempted, done simply.

## 9. Investment rules (confirmed with the owner 2026-12-08)

1. **Shariah-compliant only:** suggestions limited to KMI All-Share (KMIALLSHR) / KMI-30 members.
2. **No concentration cap.** The old 25% single-stock ceiling is removed. The brain may still point
   out concentration risk in its reasoning, but never blocks a suggestion on weight.
3. **Buy, hold and sell suggestions** are all allowed (the old buy-only mandate is removed). Sell
   suggestions must state the reason (valuation, thesis broken, better use of capital, compliance
   change) and the tax effect where known.
4. **Dividend yields net of withholding tax** (15% standard filer rate; 25% where applicable, e.g.
   IPPs such as HUBC).
5. Rule parameters live in `pm.settings` and are editable on a Settings screen.

## 9a. Alerts (confirmed with the owner 2026-12-08)

The app reaches him when he isn't looking at it. No Telegram.

- **What triggers an alert:** a new brain suggestion; a job failure (including the price engine going
  `stale`/`suspect` during market hours); and price levels he sets per symbol (above/below, or a
  % move in the session).
- **Primary channel: the app itself.** Web Push notifications from the installed phone web app
  (standard browser push with VAPID keys, free; works on Android, and on iPhone once added to
  the home screen). An in-app alerts list keeps every alert even if a push is missed.
- **Backup channel: WhatsApp,** via the existing bridge, sending a message to his own number
  (or a private group he chooses). Used for high-priority alerts, or when push delivery fails.
  Discord webhooks were considered and kept only as a possible later addition.
- **Controls:** per-type on/off, quiet hours (default 22:00–08:00 PKT except critical), and
  de-duplication so one event sends one alert.
- Every alert is recorded in `pm.alerts` (type, payload, channels attempted, delivery result).

## 10. Access, login and security

- **HTTPS everywhere** via Caddy with a free DuckDNS subdomain (e.g. `saad-pm.duckdns.org`) and
  automatic Let's Encrypt certificates. Oracle security list: open 80/443, close 8000 once the old app
  is retired.
- **Login:** a single password (bcrypt hash in env), with a 30-day signed session cookie
  (HttpOnly, Secure, SameSite=Strict). No pasting hex keys. Rate-limited login attempts.
- **Installable on the phone** as a home-screen web app (PWA manifest).
- **Internal endpoints** (WhatsApp ingest) are reachable on loopback only.
- **Secrets** only in the server's `.env`, never in the repo or the UI.

## 11. User interface

A new, phone-first web app served by pm-api. Plain HTML/CSS/JS modules, no build step (builder's
choice of a tiny helper library is fine). Five screens:

1. **Portfolio:** total value, cash, day P&L, unrealized P&L; a holdings table with price, quote
   status and age, change, value, weight, P&L. Market open/closed indicator.
2. **Agent:** chat with the brain; open suggestions with accept/dismiss.
3. **Intel:** feed of gathered items, filterable by source and ticker.
4. **Systems:** jobs, runs, health, Run now (8.3).
5. **Ledger and Settings:** add trades, deposits and dividends; the reconciliation view; rules,
   watchlist, channels, feeds.

Numbers update in place (prices every 20 s while the screen is visible). Every figure that depends
on a price carries the quote status, and nothing renders as a plain "-" without a reason on hover or
tap.

## 12. Reliability and deployment

- **Tests are the gate.** Unit tests for the ledger math, quote parsers (against saved real HTML and
  JSON samples), market calendar, rule checks and job runner; plus an end-to-end smoke test that boots
  the app against a disposable Postgres.
- **CI:** GitHub Actions (free) runs the tests on every push to `main`.
- **Deploy only green builds:** the server's updater pulls `main` only when that commit's CI
  status is success, rebuilds the image when dependencies changed, restarts the container and runs
  the smoke check. If the smoke check fails, it rolls back to the previous image automatically.
- **Pinned dependencies** (lock file) so a rebuild never pulls surprise versions; this is what
  broke production twice this month (`six`, timezone).
- **Health endpoint** for Docker's healthcheck and the header badge.
- **Nightly backup:** `pg_dump` of schema `pm` to the VM disk, keeping 14 days.
- **Logs:** structured, rotated, viewable per run from the Systems screen.

## 13. Stages and acceptance

**Stage 1: Core (usable daily).** Ledger + opening balance + reconciliation, price engine, Portfolio
screen, Systems screen with the price job, login/HTTPS/PWA, brain chat with portfolio and price
tools, price-level alerts (push + WhatsApp backup), CI and safe deploy. *Done when:* during a trading session every holding shows `live` with
prices matching the PSX website, totals reconcile with KTrade, and a full day passes with no
manual fix.

**Stage 2: Automations.** News, YouTube, email, WhatsApp, announcements and fundamentals, each with
run reports and intel output. *Done when:* each job has run on schedule for 3 trading days with its
results visible, and failures show their reason.

**Stage 3: Central brain suggestions.** Scheduled reviews, rule-checked suggestions, outcome
scoring. *Done when:* reviews run on schedule for a week, every suggestion cites its sources and
passes the rules, and outcomes are being recorded.

**Cutover:** after stage 1 acceptance, Caddy points the public URL to pm-api; the old app is stopped
(not deleted) and removed after stage 2.

## 14. Left to the builder

Internal module layout, library choices within the stack (FastAPI, psycopg 3, APScheduler, httpx,
selectolax/BeautifulSoup), exact UI styling (dark theme, consistent with the current look), test
tooling, and how the agent's tool-calling is implemented on Groq/Gemini.

## 15. Calls made by Claude (for the owner to check)

- New schema `pm` in the same Supabase database; old tables untouched for rollback.
- Holdings derived from an append-only ledger, starting from a confirmed opening balance.
- Prices from PSX company pages, cross-checked with TradingView; Yahoo dropped.
- DuckDNS + Caddy for free HTTPS; password login instead of a pasted key.
- WhatsApp trade messages create proposed entries that need his confirmation, never automatic.
- Postgres full-text search instead of a vector database in the first stages.
- Alerts: Web Push from the app first, WhatsApp self-message as backup; quiet hours 22:00–08:00 PKT
  by default. Note: whatsapp-web.js is unofficial automation; it's already in use for reading, and
  sending only to his own number keeps the risk low.
- Stage 1 includes price-level alerts, so alerts are useful from day one.
