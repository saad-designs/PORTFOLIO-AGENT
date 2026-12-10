// Portfolio data shared by Home and Holdings (one poll for both), the honest-status renderers
// (every number carries the status of the prices behind it), and the Holdings screen + sheet.
import { api } from "../api.js";
import { after, stop } from "../timers.js";
import { esc, money, pct, qty, tone, na, relTime, pkt, hhmm, number } from "../fmt.js";
import { cmp, pctOf, sub } from "../dec.js";
import { icon } from "../icons.js";
import { sheet, seg, enablePull, haptic } from "../ui.js";
import { openTrade } from "./trade.js";

export const SESSION = {
  open: ["Market open", "ok"], pre_open: ["Pre-open", "warn"], break: ["Break", "warn"],
  closed: ["Market closed", "mute"], holiday: ["Holiday", "mute"], weekend: ["Weekend", "mute"],
  unverified: ["Calendar unverified", "bad"],
};
const DEFAULT_REASON = {
  live: "Live price from PSX.",
  delayed: "Delayed price (the live source is behind).",
  stale: "The last update is older than expected while the market is open.",
  closed: "The market is closed; this is the last traded price.",
  suspect: "Two sources disagree, so this price is excluded from every total.",
  unavailable: "No trustworthy price is available, so this is excluded from every total.",
};

// ---------------------------------------------------------------- shared data + polling
let last = null;          // last good /api/portfolio response (kept across tab switches)
let lastFetchedAt = null; // ISO of when we last got it
let health = null;
let netErr = false;
let loading = null;
const subs = new Set();
const shownPrice = new Map(); // symbol -> price string last drawn (for the tick flash)

export function reset() {
  last = null; lastFetchedAt = null; health = null; netErr = false; shownPrice.clear();
}
export function snapshot() { return { p: last, health, netErr, fetchedAt: lastFetchedAt }; }

export function subscribe(fn) {
  subs.add(fn);
  if (last || netErr) fn(snapshot());
  refresh();
  return () => { subs.delete(fn); if (!subs.size) stop("portfolio-poll"); };
}

export async function refresh() {
  if (loading) return loading;
  stop("portfolio-poll");
  loading = (async () => {
    try {
      const [p, h] = await Promise.all([
        api("/api/portfolio"),
        api("/api/health").catch((e) => { if (e.status === 401) throw e; return null; }),
      ]);
      last = p; health = h; netErr = false;
      lastFetchedAt = new Date().toISOString();
    } catch (e) {
      if (e.status === 401) return; // the login screen owns the page now
      netErr = true;
    }
    for (const fn of subs) fn(snapshot());
    if (subs.size) {
      const fast = !document.hidden && last && last.session_state === "open";
      after("portfolio-poll", refresh, fast ? 20000 : 300000);
    }
  })();
  try { await loading; } finally { loading = null; }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && subs.size) refresh(); });

// ---------------------------------------------------------------- honest renderers
export function valueOrNa(v, fmt, why, withTone = false) {
  if (v === null || v === undefined) return na(why);
  const t = fmt(v);
  if (t === null || t === undefined) return na("unreadable value"); // never a blank cell
  return withTone ? `<span class="${tone(v)}">${esc(t)}</span>` : esc(t);
}

export function chip(h) {
  const s = h.status;
  let label = esc(s);
  if (["live", "delayed", "stale"].includes(s) && h.as_of) label += ` · ${relTime(h.as_of, "age")}`;
  else if (s === "closed" && h.as_of) label += ` · ${esc(hhmm(h.as_of))}`;
  return `<span class="chip ${esc(s)}">${s === "live" ? '<i class="dot ok live"></i>' : ""}${label}</span>`;
}

const STATUS_ORDER = ["live", "delayed", "stale", "closed", "suspect", "unavailable"];

// "4 live · 1 stale": every total carries the status of the prices behind it (spec §11)
export function statusSummary(counts) {
  const c = counts || {};
  const keys = [...STATUS_ORDER, ...Object.keys(c).filter((k) => !STATUS_ORDER.includes(k)).sort()];
  const parts = keys.filter((k) => c[k] > 0).map((k) => `${c[k]} ${k}`);
  return parts.length ? parts.join(" · ") : "no prices";
}

export function statusTone(t) {
  const c = (t && t.price_status_counts) || {};
  return (c.suspect || c.unavailable) ? "bad" : (c.stale || c.delayed) ? "warn" : (c.live ? "ok" : "mute");
}

export function statusLine(t) {
  const c = t.price_status_counts || {};
  return `<span class="tstatus ${statusTone(t)}" title="Price status of the holdings behind these totals">${esc(statusSummary(c))}</span>`;
}

export function dayMissing(p) {
  const t = p.totals || {};
  if (Array.isArray(t.day_pnl_missing)) return t.day_pnl_missing;
  return (p.holdings || []).filter((h) => h.day_change === null || h.day_change === undefined).map((h) => h.symbol);
}

// "(partial — excludes SYS)" after Today when some holdings have no day change
export function todayPartial(p) {
  const t = p.totals;
  const missing = t ? dayMissing(p) : [];
  if (!t || t.day_pnl === null || t.day_pnl === undefined || !missing.length) return "";
  return ` <small class="muted" title="No day change for ${esc(missing.join(", "))}">(partial — excludes ${esc(missing.join(", "))})</small>`;
}

export function healthTone(h) { return h ? { ok: "ok", degraded: "warn", down: "bad" }[h.status] || "mute" : "mute"; }

export function healthDetail(h) {
  if (!h) return "Health status has not loaded yet.";
  const bits = [`Overall: ${h.status}`];
  if (h.db) bits.push(`Database: ${h.db.status}${h.db.error ? " (" + h.db.error + ")" : ""}`);
  if (h.prices) bits.push(`Prices: ${h.prices.state}`);
  const failed = Object.entries(h.jobs || {}).filter(([, r]) => r && r.status === "failed").map(([n]) => n);
  if (failed.length) bits.push(`Failed jobs: ${failed.join(", ")}`);
  return bits.join(" · ");
}

export function banners(p, netErrNow, fetchedAt) {
  let out = "";
  if (netErrNow) {
    out += `<div class="banner bad" role="alert">Can't reach the server${fetchedAt ? ` — showing data from ${relTime(fetchedAt)}` : ""}. Retrying.</div>`;
  }
  if (p && p.data_status === "cached") {
    const when = p.data_as_of ? hhmm(p.data_as_of) : "an earlier load";
    out += `<div class="banner warn" role="alert"><b>Database unreachable — showing last known holdings from ${esc(when)}.</b> Prices are still live. ${esc(p.data_error || "")}</div>`;
  } else if (p && p.data_status !== "ok") {
    out += `<div class="banner bad" role="alert"><b>Portfolio data ${esc(p.data_status)}.</b> ${esc(p.data_error || "No reason given.")}</div>`;
  }
  if (p && p.session_state === "unverified") {
    out += `<div class="banner warn">The holiday calendar for this year is missing, so the market state can't be confirmed.</div>`;
  }
  for (const w of (p && p.warnings) || []) out += `<div class="banner warn">${esc(w)}</div>`;
  return out;
}

export const has = (v) => v !== null && v !== undefined; // 0 is a real value, not "missing"
const plainPct = (v) => { const s = pct(v); return s === null ? null : s.replace(/^\+/, ""); };

// ---------------------------------------------------------------- holdings screen
const SORTS = [["value", "Value"], ["pl", "P&L %"], ["today", "Today"], ["az", "A–Z"]];
let sortBy = "value";
let enteredOnce = false;

function sorted(holdings) {
  const rows = [...holdings];
  const desc = (k) => (a, b) => {
    const an = a[k] === null || a[k] === undefined, bn = b[k] === null || b[k] === undefined;
    if (an || bn) return an - bn;
    return cmp(b[k], a[k]);
  };
  if (sortBy === "az") rows.sort((a, b) => a.symbol.localeCompare(b.symbol));
  else if (sortBy === "pl") rows.sort(desc("unrealized_pct"));
  else if (sortBy === "today") rows.sort(desc("day_change_pct"));
  return rows; // "value": the server already sorts by market value
}

function flashClass(h) {
  const prev = shownPrice.get(h.symbol);
  if (h.price !== null && h.price !== undefined) shownPrice.set(h.symbol, h.price);
  if (prev === undefined || h.price === null || h.price === undefined) return "";
  const c = cmp(h.price, prev);
  return c > 0 ? " flash-up" : c < 0 ? " flash-down" : "";
}

function holdingCard(h, i) {
  const excluded = h.status === "suspect" || h.status === "unavailable";
  const why = excluded ? h.status : "n/a";
  const pl = h.unrealized === null ? "" :
    `<span class="c ${tone(h.unrealized)}"><span class="amt">${esc(money(h.unrealized, { sign: true }) || "")}</span>${has(h.unrealized_pct) ? ` · ${esc(pct(h.unrealized_pct))}` : ""}</span>`;
  const todayPct = has(h.day_change_pct) ? pct(h.day_change_pct) : null;
  return `<li class="rise" style="--i:${i}"><button class="hcard" data-sym="${esc(h.symbol)}" aria-label="${esc(h.symbol)} details">
    <div class="hc-top">
      <div class="hc-id"><b>${esc(h.symbol)}</b><span class="name">${esc(h.name || "")}</span></div>
      <div class="hc-val"><span class="v amt">${valueOrNa(h.market_value, (v) => money(v), why)}</span>${pl}</div>
    </div>
    <div class="hc-meta">${h.sector ? `<span class="sector">${esc(h.sector)}</span>` : ""}${chip(h)}</div>
    <div class="hc-stats">
      <span>Curr<b class="${flashClass(h).trim()}">${valueOrNa(h.price, (v) => number(v, 2), why)}</b></span>
      <span>Avg<b class="amt">${valueOrNa(h.avg_cost, (v) => number(v, 2), "unreadable value")}</b></span>
      <span>Qty<b class="amt">${valueOrNa(h.shares, qty, "unreadable value")}</b></span>
      <span>Today<b class="${tone(h.day_change_pct)}">${todayPct ? esc(todayPct) : na(excluded ? why : "no prior close")}</b></span>
    </div>
  </button></li>`;
}

function holdingsSummary(p) {
  const t = p.totals;
  if (!t) return "";
  const invested = sub(t.market_value, t.unrealized);
  const allPct = invested ? pctOf(t.unrealized, invested) : null;
  return `<div class="hsum">
    <span>Value <b class="amt">${valueOrNa(t.market_value, (v) => money(v), "unreadable value")}</b></span>
    <span>P&amp;L <b class="amt ${tone(t.unrealized)}">${esc(money(t.unrealized, { sign: true }) || "—")}</b>${allPct ? ` <span class="${tone(allPct)}">${esc(pct(allPct))}</span>` : ""}</span>
    <span>Today <b class="amt">${valueOrNa(t.day_pnl, (v) => money(v, { sign: true }), "no prior close", true)}</b>${todayPartial(p)}</span>
  </div>`;
}

export function mount(el) {
  let alive = true;
  let snap = snapshot();

  function render() {
    const { p, netErr: err, fetchedAt } = snap;
    if (!p) {
      el.innerHTML = err ? `<div class="banner bad" role="alert">Can't reach the server. Retrying.</div>`
        : `<div class="page-head"><h1>Holdings</h1></div>${[0, 1, 2, 3].map(() => '<div class="sk" style="height:118px;margin-bottom:10px"></div>').join("")}`;
      return;
    }
    const n = p.holdings.length;
    el.innerHTML = `
      <div class="page-head"><div><h1>Holdings</h1><p class="sub">${n} ${n === 1 ? "stock" : "stocks"} · Prices: ${p.totals ? statusLine(p.totals) : "none"}</p></div>
        <button class="btn small primary" id="add">${icon("plus", "ic-sm")}Trade</button></div>
      ${banners(p, err, fetchedAt)}
      ${holdingsSummary(p)}
      ${n ? `<div class="toolbar">${seg("sort", SORTS, sortBy, "Sort holdings")}</div>
        <ul class="hlist">${sorted(p.holdings).map(holdingCard).join("")}</ul>`
        : `<div class="empty"><div class="big-ic">${icon("holdings")}</div>${p.data_status === "ok" || p.data_status === "cached" ? "No holdings yet. Add your opening balance under More." : "Holdings unavailable (see the banner above)."}</div>`}
      <p class="muted small" style="margin-top:14px">Updated ${fetchedAt ? relTime(fetchedAt) : "never"}. Tap a stock for details and why its price has its status.</p>`;
    // the cards rise in on the first open only; later refreshes must not move the list
    if (enteredOnce) el.querySelectorAll(".rise").forEach((r) => r.classList.remove("rise"));
    else if (n) enteredOnce = true;
  }

  function onClick(ev) {
    const s = ev.target.closest("[data-seg=sort]");
    if (s) { sortBy = s.dataset.v; haptic(); render(); return; }
    const card = ev.target.closest(".hcard");
    if (card) { openHolding(card.dataset.sym); return; }
    if (ev.target.closest("#add")) openTrade({});
  }

  el.addEventListener("click", onClick);
  const unsub = subscribe((s) => { if (alive) { snap = s; render(); } });
  render();
  const unpull = enablePull(refresh);
  return () => { alive = false; unsub(); unpull(); el.removeEventListener("click", onClick); };
}

// ---------------------------------------------------------------- holding detail sheet
const KIND = { above: "rises above", below: "falls below", move_pct: "moves by (%)" };

export function openHolding(symbol) {
  const h = last && last.holdings.find((x) => x.symbol === symbol);
  if (!h) return;
  const excluded = h.status === "suspect" || h.status === "unavailable";
  const why = excluded ? h.status : "n/a";
  const reason = [h.reason || DEFAULT_REASON[h.status] || ""];
  if (h.as_of) reason.push(`Price as of ${pkt(h.as_of)}.`);
  const noteTone = { live: "ok", delayed: "warn", stale: "warn", suspect: "bad", unavailable: "bad" }[h.status] || "";
  const body = `
    ${h.name ? `<p class="muted" style="margin-top:-6px">${esc(h.name)}${h.sector ? ` · ${esc(h.sector)}` : ""}</p>` : ""}
    <div class="between" style="margin-top:14px">
      <div><div class="hero-num" style="font-size:2rem;margin:0">${valueOrNa(h.price, (v) => number(v, 2), why)}</div>
      <div class="${tone(h.day_change_pct)}" style="font-weight:650">${has(h.day_change_pct) ? `${esc(pct(h.day_change_pct))} today` : ""}</div></div>
      ${chip(h)}
    </div>
    <div class="note ${noteTone}">${esc(reason.join(" "))}</div>
    <div class="kv">
      <div>Shares<b class="amt">${valueOrNa(h.shares, qty, "unreadable value")}</b></div>
      <div>Avg cost<b class="amt">${valueOrNa(h.avg_cost, (v) => money(v), "unreadable value")}</b></div>
      <div>Invested<b class="amt">${valueOrNa(h.invested, (v) => money(v), "unreadable value")}</b></div>
      <div>Value<b class="amt">${valueOrNa(h.market_value, (v) => money(v), why)}</b></div>
      <div>P&amp;L<b class="amt">${valueOrNa(h.unrealized, (v) => money(v, { sign: true }), why, true)}${has(h.unrealized_pct) ? ` <small class="${tone(h.unrealized_pct)}">${esc(pct(h.unrealized_pct))}</small>` : ""}</b></div>
      <div>Today<b class="amt">${valueOrNa(h.day_change, (v) => money(v, { sign: true }), excluded ? why : "no prior close", true)}</b></div>
      <div>Weight<b>${valueOrNa(h.weight_pct, plainPct, why)}</b></div>
    </div>
    <div class="actions">
      <button class="btn primary" data-act="trade">${icon("plus", "ic-sm")}Trade</button>
      <button class="btn" data-act="ask">${icon("agent", "ic-sm")}Ask agent</button>
    </div>
    <h3>Trades</h3><div id="h-trades" class="muted small">Loading…</div>
    <h3>Alerts</h3><div id="h-alerts" class="muted small">Loading…</div>`;

  sheet({
    title: esc(symbol),
    body,
    onMount(b, close) {
      let alive = true;
      b.addEventListener("click", (ev) => {
        const a = ev.target.closest("[data-act]");
        if (!a) return;
        if (a.dataset.act === "trade") { close(); openTrade({ symbol }); }
        if (a.dataset.act === "ask") {
          sessionStorage.setItem("pm.ask", `How is ${symbol} doing in my portfolio, and should I hold, add or trim it?`);
          close(); location.hash = "#agency/ask";
        }
        if (a.dataset.act === "alerts") { close(); location.hash = "#more/alerts"; }
      });
      api("/api/ledger").then((d) => {
        if (!alive) return;
        const rows = d.entries.filter((e) => e.symbol === symbol && !e.voided)
          .sort((x, y) => (x.trade_date < y.trade_date ? 1 : x.trade_date > y.trade_date ? -1 : y.id - x.id));
        const box = b.querySelector("#h-trades");
        box.classList.remove("muted", "small");
        box.innerHTML = rows.length ? `<ul class="rows">${rows.map((e) => `<li><div class="grow">
            <div class="title">${esc(e.entry_type.replace("_", " ").toLowerCase().replace(/^./, (c) => c.toUpperCase()))}${e.quantity ? ` · <span class="amt">${esc(qty(e.quantity))}</span> sh` : ""}</div>
            <div class="meta">${esc(e.trade_date)}${e.price ? ` · @ <span class="amt">${esc(money(e.price))}</span>` : ""}</div></div>
            <b class="amt">${e.amount ? esc(money(e.amount)) : ""}</b></li>`).join("")}</ul>` : `<p class="muted small">No trades recorded.</p>`;
      }).catch((e) => { if (alive && e.status !== 401) b.querySelector("#h-trades").textContent = `Could not load trades: ${e.message}`; });
      api("/api/alert-rules").then((d) => {
        if (!alive) return;
        const rules = d.rules.filter((r) => r.symbol === symbol);
        const box = b.querySelector("#h-alerts");
        box.classList.remove("muted", "small");
        box.innerHTML = (rules.length ? `<ul class="rows">${rules.map((r) => `<li><span class="st ${r.active ? "ok" : ""}">${icon("bell", "ic-sm")}</span>
            <div class="grow title">Price ${esc(KIND[r.kind] || r.kind)} ${esc(number(r.threshold, 2))}</div></li>`).join("")}</ul>` : `<p class="muted small">No alerts for ${esc(symbol)}.</p>`)
          + `<button class="btn small" data-act="alerts" style="margin-top:10px">Manage alerts</button>`;
      }).catch((e) => { if (alive && e.status !== 401) b.querySelector("#h-alerts").textContent = `Could not load alerts: ${e.message}`; });
      return () => { alive = false; };
    },
  });
}
