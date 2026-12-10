// More screen: menu + watchlist, alert rules, notifications, logout. Ledger-ish pages live in ledger.js.
import { api } from "../api.js";
import { esc, relTime, number } from "../fmt.js";
import { field, mountLedger, mountOpening, mountReconcile } from "./ledger.js";
import { icon } from "../icons.js";
import { openTrade } from "./trade.js";

const SECTIONS = [
  ["ledger", "Ledger", "Every entry; add or void", "book"],
  ["reconcile", "Reconcile", "Compare with KTrade", "scale"],
  ["alerts", "Alert rules", "Price and move alerts", "bell"],
  ["notifications", "Notifications", "Push on this device", "alert"],
  ["watchlist", "Watchlist", "Track prices without holding", "star"],
  ["opening", "Opening balance", "Set once at the start", "flag"],
];

function mountWatchlist(el) {
  let alive = true;
  let symbols = [];
  el.innerHTML = `<section class="card">
    <p class="muted">Prices are tracked for these symbols even if you don't hold them.</p>
    <div id="wl" class="chips muted">Loading…</div>
    <form id="wl-form" class="row">
      <label class="sr" for="wl-sym">Symbol</label>
      <input id="wl-sym" placeholder="e.g. LUCK" maxlength="10" autocapitalize="characters" required>
      <button class="btn primary" type="submit">Add</button></form>
    <p id="wl-msg" class="err" role="alert" hidden></p></section>`;
  const msg = el.querySelector("#wl-msg");
  const draw = () => {
    const box = el.querySelector("#wl"); box.classList.remove("muted");
    box.innerHTML = symbols.length ? symbols.map((s) => `<span class="tag">${esc(s)} <button class="x" data-rm="${esc(s)}" aria-label="Remove ${esc(s)}">×</button></span>`).join("") : `<span class="muted">Empty.</span>`;
  };
  async function save(next) {
    msg.hidden = true;
    try {
      const r = await api("/api/settings/watchlist", { method: "PUT", body: { symbols: next } });
      symbols = r.symbols; draw();
    } catch (e) { if (e.status !== 401) { msg.textContent = e.message; msg.hidden = false; } }
  }
  api("/api/settings/watchlist").then((r) => { if (alive) { symbols = r.symbols; draw(); } })
    .catch((e) => { if (alive && e.status !== 401) el.querySelector("#wl").textContent = `Could not load: ${e.message}`; });
  el.querySelector("#wl-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const input = el.querySelector("#wl-sym");
    const s = input.value.trim().toUpperCase();
    if (s) { save([...symbols, s]); input.value = ""; }
  });
  el.addEventListener("click", (ev) => {
    const rm = ev.target.closest("[data-rm]");
    if (rm) save(symbols.filter((s) => s !== rm.dataset.rm));
  });
  return () => { alive = false; };
}

const KIND = { above: "price rises above", below: "price falls below", move_pct: "moves by (%) in a day" };

function mountAlerts(el) {
  let alive = true;
  el.innerHTML = `<section class="card"><h2>New rule</h2>
    <form id="ar" class="form">
      ${field("ar-sym", "Symbol", 'autocapitalize="characters" maxlength="10" required')}
      <div class="field"><label for="ar-kind">Alert when</label>
        <select id="ar-kind">${Object.entries(KIND).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select></div>
      ${field("ar-th", "Threshold", 'inputmode="decimal" required')}
      <button class="btn primary" type="submit">Add rule</button>
      <p id="ar-msg" class="err" role="alert" hidden></p></form>
    <h3>Rules</h3><div id="rules" class="muted">Loading…</div></section>
    <section class="card"><h2>Recent alerts</h2><div id="hist" class="muted">Loading…</div></section>`;
  const msg = el.querySelector("#ar-msg");
  async function load() {
    try {
      const [r, a] = await Promise.all([api("/api/alert-rules"), api("/api/alerts")]);
      if (!alive) return;
      const rb = el.querySelector("#rules"); rb.classList.remove("muted");
      rb.innerHTML = r.rules.length ? `<ul class="list">${r.rules.map((x) => `<li class="between">
        <span><b>${esc(x.symbol)}</b> ${esc(KIND[x.kind] || x.kind)} ${esc(number(x.threshold, 2))}${x.active ? "" : ' <span class="badge mute">off</span>'}</span>
        <button class="btn small danger" data-del="${x.id}" aria-label="Delete rule for ${esc(x.symbol)}">Delete</button></li>`).join("")}</ul>` : `<p class="muted">No rules.</p>`;
      const hb = el.querySelector("#hist"); hb.classList.remove("muted");
      hb.innerHTML = a.alerts.length ? `<ul class="list">${a.alerts.map((x) => `<li><b>${esc(x.title)}</b> <span class="muted small">${relTime(x.created_at)}</span><div class="small">${esc(x.body)}</div></li>`).join("")}</ul>` : `<p class="muted">No alerts yet.</p>`;
    } catch (e) { if (alive && e.status !== 401) el.querySelector("#rules").textContent = `Could not load: ${e.message}`; }
  }
  el.querySelector("#ar").addEventListener("submit", async (ev) => {
    ev.preventDefault(); msg.hidden = true;
    try {
      await api("/api/alert-rules", { method: "POST", body: {
        symbol: el.querySelector("#ar-sym").value.trim().toUpperCase(),
        kind: el.querySelector("#ar-kind").value, threshold: el.querySelector("#ar-th").value.trim() } });
      ev.target.reset(); await load();
    } catch (e) { if (e.status !== 401) { msg.textContent = e.message; msg.hidden = false; } }
  });
  el.addEventListener("click", async (ev) => {
    const d = ev.target.closest("[data-del]");
    if (!d) return;
    d.disabled = true;
    try { await api(`/api/alert-rules/${d.dataset.del}`, { method: "DELETE" }); await load(); }
    catch (e) { d.disabled = false; if (e.status !== 401) { msg.textContent = e.message; msg.hidden = false; } }
  });
  load();
  return () => { alive = false; };
}

function urlBase64ToUint8Array(b64) {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
}

function mountNotifications(el) {
  el.innerHTML = `<section class="card">
    <p class="muted">Alerts arrive as push notifications on this device (WhatsApp is the backup).</p>
    <p id="n-state" aria-live="polite"></p>
    <div class="row"><button class="btn primary" id="n-enable">Enable notifications</button>
    <button class="btn" id="n-test">Send test alert</button></div>
    <p id="n-result" class="small" aria-live="polite"></p></section>`;
  const state = el.querySelector("#n-state");
  const say = (t, cls = "") => { state.className = cls; state.textContent = t; };
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const iosNotInstalled = /iPhone|iPad|iPod/.test(navigator.userAgent) && !navigator.standalone;

  async function refresh() {
    if (!supported) {
      say(iosNotInstalled ? "On iPhone, add this app to the Home Screen first (Share, then Add to Home Screen), open it from there, then enable notifications."
        : "This browser does not support push notifications.", "err");
      return;
    }
    if (Notification.permission === "denied") { say("Notifications are blocked for this site. Allow them in the browser or phone settings.", "err"); return; }
    const reg = await navigator.serviceWorker.getRegistration();
    const sub = reg && await reg.pushManager.getSubscription();
    say(sub ? "Notifications are enabled on this device." : "Notifications are not enabled on this device.", sub ? "ok" : "");
  }

  el.querySelector("#n-enable").addEventListener("click", async () => {
    if (!supported) { await refresh(); return; }
    try {
      // iOS needs the permission prompt started synchronously from the tap, before any await
      const permPromise = Notification.requestPermission();
      const perm = await permPromise;
      if (perm !== "granted") { say("Permission was not granted.", "err"); return; }
      const { key } = await api("/api/push/vapid-key");
      if (!key) { say("The server has no push key configured (VAPID), so notifications can't be enabled yet.", "err"); return; }
      const reg = await navigator.serviceWorker.register("/sw.js");
      await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlBase64ToUint8Array(key) });
      await api("/api/push/subscribe", { method: "POST", body: sub.toJSON() });
      say("Notifications are enabled on this device.", "ok");
    } catch (e) {
      if (e.status !== 401) say(`Could not enable notifications: ${e.message}`, "err");
    }
  });
  el.querySelector("#n-test").addEventListener("click", async () => {
    const out = el.querySelector("#n-result");
    const btn = el.querySelector("#n-test");
    out.className = "small"; out.textContent = "Sending…"; btn.disabled = true;
    try {
      const r = await api("/api/alerts/test", { method: "POST" });
      const wa = r.whatsapp ? "sent" : "failed";
      out.textContent = r.duplicate ? "Already sent a moment ago; try again." : `Push sent to ${r.push_sent} device(s) · WhatsApp: ${wa}`;
      out.className = "small " + (r.push_sent > 0 || r.whatsapp ? "ok" : "err");
      if (r.push_sent === 0 && !r.duplicate) {
        out.textContent += ". No device received a push; enable notifications above (this device can still show a local test below).";
        if (supported && Notification.permission === "granted") {
          const reg = await navigator.serviceWorker.ready;
          reg.showNotification("Portfolio Manager", { body: "Local test: this device can show alerts.", icon: "/icon-192.png" });
        }
      }
    } catch (e) {
      if (e.status !== 401) { out.textContent = `Test failed: ${e.message}`; out.className = "small err"; }
    } finally { btn.disabled = false; }
  });  refresh();
  return () => {};
}

export function mount(el, sub, ctx) {
  if (!sub) {
    el.innerHTML = `<div class="page-head"><h1>More</h1></div>
      <section class="card"><ul class="menu">
      <li><a href="#" id="trade"><span class="lead">${icon("plus")}</span><span class="txt"><b>Add trade</b><span>Buy, sell, dividend or cash</span></span><span class="chev">${icon("chevron", "ic-sm")}</span></a></li>
      ${SECTIONS.map(([id, t, d, ic]) => `<li><a href="#more/${id}"><span class="lead">${icon(ic)}</span><span class="txt"><b>${t}</b><span>${d}</span></span><span class="chev">${icon("chevron", "ic-sm")}</span></a></li>`).join("")}
      </ul></section>
      <section class="card"><ul class="menu"><li><button class="linklike" id="logout" style="border-top:0"><span class="lead" style="color:var(--loss)">${icon("logout")}</span><span class="txt"><b>Log out</b><span>End this session</span></span></button></li></ul></section>`;
    el.querySelector("#logout").addEventListener("click", () => ctx.logout());
    el.querySelector("#trade").addEventListener("click", (ev) => { ev.preventDefault(); openTrade({}); });
    return () => {};
  }
  const fns = { ledger: mountLedger, opening: mountOpening, reconcile: mountReconcile,
    watchlist: mountWatchlist, alerts: mountAlerts, notifications: mountNotifications };
  const title = (SECTIONS.find((s) => s[0] === sub) || [])[1] || "";
  const back = document.createElement("div");
  back.innerHTML = `<a class="back" href="#more">${icon("back", "ic-sm")}More</a><div class="page-head" style="margin-top:0"><h1>${esc(title)}</h1></div>`;
  const body = document.createElement("div");
  el.replaceChildren(back, body);
  return (fns[sub] || (() => () => {}))(body);
}
