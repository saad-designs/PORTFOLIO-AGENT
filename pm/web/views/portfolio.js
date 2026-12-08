// Portfolio screen: header totals, holdings with honest status chips, polling.
import { api } from "../api.js";
import { after, stop } from "../timers.js";
import { esc, money, pct, qty, tone, na, relTime, pkt, hhmm } from "../fmt.js";

const SESSION = {
  open: ["Open", "ok"], pre_open: ["Pre-open", "warn"], break: ["Break", "warn"],
  closed: ["Closed", "mute"], holiday: ["Holiday", "mute"], weekend: ["Closed", "mute"],
  unverified: ["Unverified", "bad"],
};
const DEFAULT_REASON = {
  live: "Live price from PSX.",
  delayed: "Delayed price (the live source is behind).",
  stale: "The last update is older than expected while the market is open.",
  closed: "The market is closed; this is the last traded price.",
  suspect: "Two sources disagree, so this price is excluded from every total.",
  unavailable: "No trustworthy price is available, so this is excluded from every total.",
};

let last = null;         // last good /api/portfolio response (kept across tab switches)
let lastFetchedAt = null; // ISO of when we last got it
let health = null;
const openReasons = new Set();

function chip(h) {
  const s = h.status;
  let label = esc(s);
  if (["live", "delayed", "stale"].includes(s) && h.as_of) label += ` · ${relTime(h.as_of, "age")}`;
  else if (s === "closed" && h.as_of) label += ` · ${esc(hhmm(h.as_of))}`;
  return `<button class="chip ${esc(s)}" data-sym="${esc(h.symbol)}" aria-expanded="${openReasons.has(h.symbol)}" aria-label="${esc(h.symbol)} price status ${esc(s)}, tap for reason">${label}</button>`;
}
function reasonPanel(h) {
  const parts = [h.reason || DEFAULT_REASON[h.status] || ""];
  if (h.as_of) parts.push(`Price as of ${pkt(h.as_of)}.`);
  return `<div class="reason" ${openReasons.has(h.symbol) ? "" : "hidden"}>${esc(parts.join(" "))}</div>`;
}

function cell(label, inner) {
  return `<div class="cell"><span class="lbl">${label}</span><span class="val">${inner}</span></div>`;
}

function valueOrNa(v, fmt, why, withTone = false) {
  if (v === null || v === undefined) return na(why);
  const t = fmt(v);
  if (t === null || t === undefined) return na("unreadable value"); // never a blank cell
  return withTone ? `<span class="${tone(v)}">${esc(t)}</span>` : esc(t);
}

export function reset() {
  last = null; lastFetchedAt = null; health = null; openReasons.clear();
}

function holdingRow(h) {
  const excluded = h.status === "suspect" || h.status === "unavailable";
  const why = excluded ? h.status : "n/a";
  const plMoney = valueOrNa(h.unrealized, (v) => money(v, { sign: true }), why, true);
  const plPct = h.unrealized === null ? "" : ` <small>${valueOrNa(h.unrealized_pct, pct, "no cost basis")}</small>`;
  const pl = plMoney + plPct;
  return `<li class="holding" data-sym="${esc(h.symbol)}">
    <div class="h-top">
      <b class="sym">${esc(h.symbol)}</b>
      <span class="price">${valueOrNa(h.price, (v) => money(v), why)}</span>
      ${chip(h)}
    </div>
    <div class="h-grid">
      ${cell("Shares", valueOrNa(h.shares, qty, "unreadable value"))}
      ${cell("Value", valueOrNa(h.market_value, (v) => money(v), why))}
      ${cell("Weight", valueOrNa(h.weight_pct, (v) => { const s = pct(v); return s === null ? null : s.replace(/^\+/, ""); }, why))}
      ${cell("P&amp;L", pl)}
      ${cell("Today", valueOrNa(h.day_change, (v) => money(v, { sign: true }), excluded ? why : "no prior close", true))}
      ${cell("Avg cost", valueOrNa(h.avg_cost, (v) => money(v), "unreadable value"))}
    </div>
    ${reasonPanel(h)}
  </li>`;
}

const STATUS_ORDER = ["live", "delayed", "stale", "closed", "suspect", "unavailable"];

// "4 live · 1 stale": every total carries the status of the prices behind it (spec §11)
export function statusSummary(counts) {
  const c = counts || {};
  const keys = [...STATUS_ORDER, ...Object.keys(c).filter((k) => !STATUS_ORDER.includes(k)).sort()];
  const parts = keys.filter((k) => c[k] > 0).map((k) => `${c[k]} ${k}`);
  return parts.length ? parts.join(" · ") : "no prices";
}

function statusLine(t) {
  const c = t.price_status_counts || {};
  const worst = (c.suspect || c.unavailable) ? "bad" : (c.stale || c.delayed) ? "warn" : "mute";
  return `<span class="tstatus ${worst}" title="Price status of the holdings behind these totals">${esc(statusSummary(c))}</span>`;
}

function dayMissing(p) {
  const t = p.totals || {};
  if (Array.isArray(t.day_pnl_missing)) return t.day_pnl_missing;
  return (p.holdings || []).filter((h) => h.day_change === null || h.day_change === undefined).map((h) => h.symbol);
}

function header(p) {
  const t = p.totals;
  const [sLabel, sTone] = SESSION[p.session_state] || [p.session_state, "mute"];
  const hdot = health ? { ok: "ok", degraded: "warn", down: "bad" }[health.status] || "mute" : "mute";
  const hlabel = health ? `System ${health.status}` : "System status unknown";
  let main;
  if (!t) {
    main = `<div class="nw"><span class="lbl">Net worth</span><span class="big">${na("data unavailable")}</span></div>`;
  } else if (t.partial) {
    main = `<div class="nw">
        <span class="lbl">Partial — excludes ${esc(t.excluded.join(", "))}</span>
        <span class="big">${valueOrNa(t.market_value, (v) => money(v), "unreadable value")}</span>
        <span class="sub">Net worth: ${na("needs all prices")}</span>
      </div>`;
  } else {
    main = `<div class="nw"><span class="lbl">Net worth</span><span class="big">${valueOrNa(t.net_worth, (v) => money(v), "unreadable value")}</span></div>`;
  }
  const part = t && t.partial ? " <small>(priced holdings only)</small>" : "";
  const missing = t ? dayMissing(p) : [];
  const todayPart = t && t.day_pnl !== null && t.day_pnl !== undefined && missing.length
    ? ` <small title="No day change for ${esc(missing.join(", "))}">(partial — excludes ${esc(missing.join(", "))})</small>`
    : part;
  const stats = t ? `
    <div class="stats">
      ${cell("Cash", valueOrNa(t.cash, (v) => money(v), "unreadable value"))}
      ${cell("Today", valueOrNa(t.day_pnl, (v) => money(v, { sign: true }), "no prior close", true) + todayPart)}
      ${cell("Unrealized", valueOrNa(t.unrealized, (v) => money(v, { sign: true }), "unreadable value", true) + part)}
    </div>
    <div class="tstatus-row">Prices: ${statusLine(t)}</div>` : "";
  return `<section class="card head">
    <div class="head-top">
      <span class="badge ${sTone}" id="sess">${esc(sLabel)}</span>
      <button class="hdot ${hdot}" id="hdot" aria-label="${esc(hlabel)}, tap for details"><i></i><span>${esc(health ? health.status : "?")}</span></button>
    </div>
    ${main}${stats}
    <div class="hdetail" id="hdetail" hidden></div>
  </section>`;
}

function healthDetail() {
  if (!health) return "Health status has not loaded yet.";
  const bits = [`Overall: ${health.status}`];
  if (health.db) bits.push(`Database: ${health.db.status}${health.db.error ? " (" + health.db.error + ")" : ""}`);
  if (health.prices) bits.push(`Prices: ${health.prices.state}`);
  const failed = Object.entries(health.jobs || {}).filter(([, r]) => r && r.status === "failed").map(([n]) => n);
  if (failed.length) bits.push(`Failed jobs: ${failed.join(", ")}`);
  return bits.join(" · ");
}

function banners(p, netErr) {
  let out = "";
  if (netErr) {
    out += `<div class="banner bad" role="alert">Can't reach the server${lastFetchedAt ? ` — showing data from ${relTime(lastFetchedAt)}` : ""}. Retrying.</div>`;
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

function render(el, netErr) {
  if (!last) { el.innerHTML = `<p class="muted pad">${netErr ? "Can't reach the server." : "Loading…"}</p>`; return; }
  const p = last;
  const rows = p.holdings.map(holdingRow).join("");
  el.innerHTML = `${banners(p, netErr)}${header(p)}
    <section class="card">
      <h2>Holdings</h2>
      ${p.holdings.length ? `<ul class="holdings">${rows}</ul>`
        : `<p class="muted">${p.data_status === "ok" || p.data_status === "cached" ? "No holdings yet. Add your opening balance under More." : "Holdings unavailable (see the banner above)."}</p>`}
      <p class="muted small">Updated ${lastFetchedAt ? relTime(lastFetchedAt) : "never"}. Tap a status chip to see why a price has that status.</p>
    </section>`;
}

export function mount(el) {
  let alive = true;
  let netErr = false;

  async function load() {
    stop("portfolio-poll");
    try {
      const [p, h] = await Promise.all([
        api("/api/portfolio"),
        api("/api/health").catch((e) => { if (e.status === 401) throw e; return null; }),
      ]);
      if (!alive) return;
      last = p; health = h; netErr = false;
      lastFetchedAt = new Date().toISOString();
    } catch (e) {
      if (!alive || e.status === 401) return; // 401: the login screen owns the page now
      netErr = true;
    }
    if (!alive) return;
    render(el, netErr);
    const fast = !document.hidden && last && last.session_state === "open";
    after("portfolio-poll", load, fast ? 20000 : 300000);
  }

  function onClick(ev) {
    const chipEl = ev.target.closest(".chip");
    if (chipEl) {
      const sym = chipEl.dataset.sym;
      const panel = chipEl.closest(".holding").querySelector(".reason");
      if (openReasons.has(sym)) openReasons.delete(sym); else openReasons.add(sym);
      panel.hidden = !openReasons.has(sym);
      chipEl.setAttribute("aria-expanded", String(openReasons.has(sym)));
      return;
    }
    if (ev.target.closest("#hdot")) {
      const d = el.querySelector("#hdetail");
      d.textContent = healthDetail();
      d.hidden = !d.hidden;
    }
  }
  function onVisible() { if (!document.hidden && alive) load(); }

  el.addEventListener("click", onClick);
  document.addEventListener("visibilitychange", onVisible);
  if (last) render(el, false);
  else el.innerHTML = `<p class="muted pad">Loading…</p>`;
  load();

  return () => {
    alive = false;
    stop("portfolio-poll");
    el.removeEventListener("click", onClick);
    document.removeEventListener("visibilitychange", onVisible);
  };
}
