// Home: net-worth hero (count-up, Today / All time, chart) and a bento of allocation,
// movers, automations and the agent. Every figure keeps its honest price status.
import { api } from "../api.js";
import { esc, money, pct, number, tone, relTime, na } from "../fmt.js";
import { sum, sub, pctOf, cmp, num } from "../dec.js";
import { icon } from "../icons.js";
import { seg, countUp, sparkline, togglePrivacy, amountsHidden, enablePull, haptic, reduced } from "../ui.js";
import { subscribe, snapshot, refresh, banners, statusLine, todayPartial, healthTone, healthDetail,
  valueOrNa, SESSION, openHolding } from "./portfolio.js";
import { openTrade } from "./trade.js";
import { openInbox } from "./inbox.js";

const SEEN_KEY = "pm.nwSeen";
const PALETTE = ["#8fa8ff", "#6fd3c6", "#c59bff", "#ff9f6b", "#7cc4ff", "#d6e36b", "#f28db2", "#b0bccb"];
const JOB_TONE = { success: "ok", partial: "warn", failed: "bad", interrupted: "bad", running: "warn", skipped: "" };

let range = "day";
let firstOpen = true;
let extras = { history: null, jobs: null, briefing: undefined, unread: 0 };

const figure = (v) => `<span class="cur">Rs</span>${esc(number(v, 2) || "")}`;
const frame = (n) => `<span class="cur">Rs</span>${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

function heroValue(t) {
  if (!t) return { label: "Net worth", value: null };
  if (t.partial) return { label: `Holdings value — partial, excludes ${t.excluded.join(", ")} (net worth needs every price)`, value: t.market_value };
  return { label: "Net worth", value: t.net_worth };
}

function change(p) {
  const t = p.totals;
  if (!t) return { html: "", sign: "" };
  if (range === "day") {
    if (t.day_pnl === null || t.day_pnl === undefined) return { html: na("no prior close"), sign: "" };
    const base = sub(t.market_value, t.day_pnl);
    const pc = base ? pctOf(t.day_pnl, base) : null;
    const s = tone(t.day_pnl);
    return { sign: s, html: `<span class="pill ${s}"><span class="amt">${esc(money(t.day_pnl, { sign: true }))}</span>${pc !== null ? ` · ${esc(pct(pc))}` : ""}</span>
      <span class="when">${p.session_state === "open" ? "today" : "last session"}${todayPartial(p)}</span>` };
  }
  // all time = still-held gains + gains already banked from sales (% of what's invested now)
  const total = sum([t.unrealized, t.realized_pnl ?? "0"]);
  const invested = sub(t.market_value, t.unrealized);
  const pc = invested && total !== null ? pctOf(total, invested) : null;
  const s = tone(total);
  return { sign: s, html: `<span class="pill ${s}"><span class="amt">${esc(money(total, { sign: true }) || "")}</span>${pc !== null ? ` · ${esc(pct(pc))}` : ""}</span>
    <span class="when">all time: held + sold${t.partial ? " (priced holdings only)" : ""}</span>` };
}

function chart(sign, draw) {
  if (extras.historyErr) return `<div class="spark-empty">Chart unavailable: ${esc(extras.historyErr)}</div>`;
  const pts = (extras.history || []).filter((x) => x.net_worth);
  if (pts.length >= 2) {
    const first = pts[0].date, lastPt = pts[pts.length - 1].date;
    return sparkline(pts.map((x) => num(x.net_worth)), sign === "neg" ? "neg" : "pos",
      { draw, label: `Net worth from ${first} to ${lastPt}` });
  }
  const start = pts.length ? pts[0].date : "tonight";
  return `<div class="spark-empty">Chart starts ${esc(start === "tonight" ? "after today's close" : start)} · one point per trading day</div>`;
}

function hero(p, h, fetchedAt, draw) {
  const [sLabel, sTone] = SESSION[p.session_state] || [p.session_state, "mute"];
  const { label } = heroValue(p.totals);
  const ch = change(p);
  const hidden = amountsHidden();
  return `<section class="hero ${ch.sign === "pos" ? "up" : ch.sign === "neg" ? "down" : ""}">
    <div class="hero-top">
      <span class="badge ${sTone}"><i class="dot ${sTone}${p.session_state === "open" ? " live" : ""}"></i>${esc(sLabel)}</span>
      <span class="grow"></span>
      <button class="hdot" id="hdot" aria-label="System ${esc(h ? h.status : "status unknown")}, tap for details"><i class="dot ${healthTone(h)}"></i>System</button>
      <button class="iconbtn bellbtn" id="bell" aria-label="Inbox${extras.unread ? `, ${extras.unread} unread` : ""}">${icon("bell")}${extras.unread ? `<span class="nbadge">${extras.unread > 99 ? "99+" : extras.unread}</span>` : ""}</button>
      <button class="iconbtn" id="eye" aria-pressed="${hidden}" aria-label="${hidden ? "Show" : "Hide"} amounts">${icon(hidden ? "eyeOff" : "eye")}</button>
    </div>
    <p class="hero-lbl">${esc(label)}</p>
    <p class="hero-num amt" id="nw">${p.totals ? "" : na("data unavailable")}</p>
    <div class="hero-chg">${ch.html}</div>
    ${chart(ch.sign, draw)}
    <div class="between" style="margin-top:12px">
      ${seg("range", [["day", "Today"], ["all", "All time"]], range, "Change period")}
    </div>
    <p class="hero-fresh">${p.totals ? `Prices: ${statusLine(p.totals)} ·` : ""} updated ${fetchedAt ? relTime(fetchedAt) : "never"}</p>
  </section>
  <div class="hdetail" id="hdetail" hidden></div>`;
}

function allocation(p) {
  const priced = p.holdings.filter((x) => x.weight_pct !== null && x.weight_pct !== undefined);
  if (!priced.length) return "";
  const groups = new Map();
  for (const x of priced) {
    const k = x.sector || "Unclassified";
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(x.weight_pct);
  }
  const rows = [...groups].map(([k, ws]) => [k, sum(ws)]).sort((a, b) => cmp(b[1], a[1]));
  const left = p.holdings.length - priced.length;
  return `<section class="tile span2 rise" style="--i:2">
    <div class="tile-head"><h2>Allocation by sector</h2><a href="#holdings">Holdings</a></div>
    <div class="alloc-bar" role="img" aria-label="${esc(rows.map(([k, w]) => `${k} ${number(w, 1)}%`).join(", "))}">
      ${rows.map(([, w], i) => `<i style="width:${num(w)}%;background:${PALETTE[i % PALETTE.length]}"></i>`).join("")}</div>
    <ul class="legend">${rows.map(([k, w], i) => `<li><span class="sw" style="background:${PALETTE[i % PALETTE.length]}"></span><span>${esc(k)}</span><b>${esc(number(w, 1))}%</b></li>`).join("")}</ul>
    ${left ? `<p class="muted small" style="margin-top:10px">${left} holding(s) without a trusted price are left out.</p>` : ""}
  </section>`;
}

function movers(p) {
  const rows = p.holdings.filter((x) => x.day_change_pct !== null && x.day_change_pct !== undefined);
  if (!rows.length) return "";
  const byPct = [...rows].sort((a, b) => cmp(b.day_change_pct, a.day_change_pct));
  const up = byPct.filter((x) => tone(x.day_change_pct) === "pos").slice(0, 2);
  const down = byPct.filter((x) => tone(x.day_change_pct) === "neg").reverse().slice(0, 2);
  const list = [...up, ...down];
  if (!list.length) return "";
  return `<section class="tile span2 rise" style="--i:3">
    <div class="tile-head"><h2>${p.session_state === "open" ? "Today's movers" : "Last session's movers"}</h2></div>
    <ul class="rows">${list.map((x) => `<li><button class="rowlink" data-sym="${esc(x.symbol)}">
      <span class="st ${tone(x.day_change_pct) === "pos" ? "ok" : "bad"}">${icon(tone(x.day_change_pct) === "pos" ? "up" : "down", "ic-sm")}</span>
      <span class="grow"><span class="title">${esc(x.symbol)}</span><span class="meta">${esc(x.name || "")}</span></span>
      <span style="text-align:right"><b class="${tone(x.day_change_pct)}">${esc(pct(x.day_change_pct))}</b><br><small class="muted amt">${esc(money(x.day_change, { sign: true }) || "")}</small></span>
    </button></li>`).join("")}</ul>
  </section>`;
}

function automations() {
  const jobs = extras.jobs;
  let body;
  if (extras.jobsErr) body = `<p class="err small">Couldn't load automations: ${esc(extras.jobsErr)}</p>`;
  else if (jobs === null) body = `<div class="sk" style="height:96px"></div>`;
  else if (!jobs.length) body = `<p class="muted small">No automations registered.</p>`;
  else {
    body = `<ul class="rows">${jobs.map((j) => {
      const r = j.latest;
      const t = r ? JOB_TONE[r.status] ?? "" : "";
      const ic = !r ? "clock" : r.status === "success" ? "check" : t === "bad" ? "x" : "clock";
      return `<li><span class="st ${t}">${icon(ic, "ic-sm")}</span>
        <span class="grow"><span class="title">${esc(j.title)}</span>
        <span class="meta">${r ? `${esc(r.status)} · ${r.started_at ? relTime(r.started_at) : ""}${r.summary ? ` · ${esc(r.summary)}` : ""}` : "never run"}</span></span></li>`;
    }).join("")}</ul>`;
  }
  return `<section class="tile span2 rise" style="--i:4">
    <div class="tile-head"><h2>Automations</h2><a href="#activity">Activity</a></div>${body}</section>`;
}

const ACTION_TONE = { buy: "ok", add: "ok", hold: "", watch: "mute", trim: "warn", sell: "bad" };

function ceoTile() {
  const b = extras.briefing;
  let body;
  if (extras.briefingErr) body = `<p class="err small">Couldn't load the CEO's briefing: ${esc(extras.briefingErr)}</p>`;
  else if (b === undefined) body = `<div class="sk" style="height:60px"></div>`;
  else if (!b) body = `<p class="muted small">No briefing yet. The CEO writes one at 8:30 and 17:30 on weekdays.</p>`;
  else {
    const recs = b.recommendations.slice(0, 3);
    body = `<p class="insight"><b>${esc(b.headline)}</b></p>
      ${recs.length ? `<p class="recline">${recs.map((r) => `<span class="badge ${ACTION_TONE[r.action] ?? ""}">${esc(r.action)} ${esc(r.symbol)}</span>`).join("")}</p>` : ""}
      <p class="meta" style="margin:8px 0 0">${relTime(b.created_at)}</p>`;
  }
  return `<section class="tile span2 rise" style="--i:5">
    <div class="tile-head"><h2>CEO briefing</h2><a href="#agency">Agency</a></div>${body}</section>`;
}

function tiles(p) {
  const t = p.totals;
  if (!t) return "";
  return `<div class="tile rise" style="--i:0"><p class="t-lbl">Cash</p><p class="t-val amt">${valueOrNa(t.cash, (v) => money(v), "unreadable value")}</p></div>
    <div class="tile rise" style="--i:1"><p class="t-lbl">Holdings value</p><p class="t-val amt">${valueOrNa(t.market_value, (v) => money(v), "unreadable value")}</p>
      <p class="t-sub ${tone(t.realized_pnl)}">${t.realized_pnl && tone(t.realized_pnl) ? `<span class="amt">${esc(money(t.realized_pnl, { sign: true }))}</span> realized` : ""}</p></div>`;
}

export function mount(el) {
  let alive = true;
  let snap = snapshot();

  async function loadExtras() {
    // a failed request is shown as "couldn't load", never as an empty (healthy-looking) tile
    const fail = (e) => ({ err: e.status === 401 ? null : e.message || "unavailable" });
    const [hist, jobs, brief, inbox] = await Promise.all([
      api("/api/history/networth").catch(fail),
      api("/api/jobs").catch(fail),
      api("/api/briefings?limit=1").catch(fail),
      api("/api/alerts?limit=1").catch(fail),
    ]);
    if (!alive) return;
    extras = {
      history: hist.points || [],
      historyErr: hist.err || hist.error || null,
      jobs: jobs.jobs || [],
      jobsErr: jobs.err || (jobs.data_status && jobs.data_status !== "ok" ? jobs.data_error || jobs.data_status : null),
      briefing: brief.err === undefined ? (brief.briefings || [])[0] || null : undefined,
      briefingErr: brief.err || null,
      unread: inbox.unread || 0,
    };
    render();
  }

  function render() {
    const { p, health, netErr, fetchedAt } = snap;
    if (!p) {
      el.innerHTML = netErr ? `<div class="banner bad" role="alert">Can't reach the server. Retrying.</div>`
        : `<div class="sk" style="height:220px;margin-bottom:16px"></div><div class="bento"><div class="sk" style="height:76px"></div><div class="sk" style="height:76px"></div><div class="sk span2" style="height:140px"></div></div>`;
      return;
    }
    const draw = firstOpen && !reduced();
    el.innerHTML = `${banners(p, netErr, fetchedAt)}${hero(p, health, fetchedAt, draw && extras.history !== null)}
      <div class="bento">${tiles(p)}${allocation(p)}${movers(p)}${automations()}${ceoTile()}</div>
      <button class="btn primary fab" id="fab">${icon("plus", "ic-sm")}Add trade</button>`;
    if (!firstOpen) el.querySelectorAll(".rise").forEach((r) => r.classList.remove("rise"));
    else if (extras.history !== null) firstOpen = false;

    // signature moment: the number counts up from what you last saw to now
    const { value } = heroValue(p.totals);
    const nw = el.querySelector("#nw");
    if (value !== null && value !== undefined && nw) {
      const seen = localStorage.getItem(SEEN_KEY);
      const fromN = seen === null ? num(value) * 0.96 : num(seen);
      if (nw.dataset.v !== value) countUp(nw, fromN, num(value), figure(value), frame);
      nw.dataset.v = value;
      localStorage.setItem(SEEN_KEY, value);
    }
  }

  function onClick(ev) {
    const s = ev.target.closest("[data-seg=range]");
    if (s) { range = s.dataset.v; haptic(); render(); return; }
    if (ev.target.closest("#eye")) { togglePrivacy(); render(); return; }
    if (ev.target.closest("#bell")) { openInbox(() => { extras.unread = 0; if (alive) render(); }); return; }
    if (ev.target.closest("#hdot")) {
      const d = el.querySelector("#hdetail");
      d.textContent = healthDetail(snap.health);
      d.hidden = !d.hidden;
      return;
    }
    if (ev.target.closest("#fab")) { openTrade({}); return; }
    const m = ev.target.closest("[data-sym]");
    if (m) openHolding(m.dataset.sym);
  }

  el.addEventListener("click", onClick);
  const unsub = subscribe((s) => { if (alive) { snap = s; render(); } });
  render();
  loadExtras();
  const unpull = enablePull(() => Promise.all([refresh(), loadExtras()]));
  return () => { alive = false; unsub(); unpull(); el.removeEventListener("click", onClick); };
}
