// App shell: login screen (shown once), tab router, global relative-time ticker.
import { api, ApiError, onAuthRequired, markAuthenticated, requireLogin, isAuthRequired } from "./api.js";
import { every, stopAll } from "./timers.js";
import { tickRelTimes, toggleAbs } from "./fmt.js";
import { icon } from "./icons.js";
import { applyPrivacy, closeSheet } from "./ui.js";
import * as home from "./views/home.js";
import * as portfolio from "./views/portfolio.js";
import * as agency from "./views/agency.js";
import * as activity from "./views/activity.js";
import * as more from "./views/more.js";

const root = document.getElementById("app");
const TABS = [
  ["home", "Home", "home", home],
  ["holdings", "Holdings", "holdings", portfolio],
  ["agency", "Agency", "agent", agency],
  ["activity", "Activity", "activity", activity],
  ["more", "More", "more", more],
];
const ALIASES = { portfolio: "home", systems: "activity" }; // old links and bookmarks

let loginShown = false;
let cleanup = null;
applyPrivacy();

// ---------------------------------------------------------------- login
function showLogin(message = "") {
  // Never rebuild an existing login form: that would clear what is being typed.
  if (loginShown) {
    if (message) setLoginError(message);
    return;
  }
  loginShown = true;
  closeSheet();
  if (cleanup) { cleanup(); cleanup = null; }
  stopAll();
  root.innerHTML = `<main class="login">
    <div class="mark">${icon("holdings")}</div>
    <h1>Portfolio Manager</h1>
    <p class="sub">Your PSX portfolio, priced honestly.</p>
    <form id="login" class="form">
      <div class="field"><label for="pw">Password</label>
        <input id="pw" type="password" autocomplete="current-password" required autofocus></div>
      <button class="btn primary block" type="submit">Log in</button>
      <p id="login-err" class="err" role="alert" hidden></p>
    </form></main>`;
  const form = root.querySelector("#login");
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const pw = root.querySelector("#pw");
    const btn = form.querySelector("button");
    btn.disabled = true;
    try {
      await api("/api/login", { method: "POST", body: { password: pw.value } });
      markAuthenticated();
      loginShown = false;
      startApp();
    } catch (e) {
      btn.disabled = false;
      if (e instanceof ApiError && e.status === 429) setLoginError("Too many attempts — try again in 15 minutes");
      else if (e.status === 401) { setLoginError("Wrong password."); pw.select(); }
      else setLoginError(e.status === 0 ? "Can't reach the server." : `Login failed: ${e.message}`);
    }
  });
  if (message) setLoginError(message);
}

function setLoginError(text) {
  const p = root.querySelector("#login-err");
  if (p) { p.textContent = text; p.hidden = false; }
}

onAuthRequired(() => { portfolio.reset(); showLogin(); });

// ---------------------------------------------------------------- shell + router
function parseHash() {
  let [tab, sub] = location.hash.replace(/^#/, "").split("/");
  if (tab === "agent") { tab = "agency"; sub = "ask"; } // the chat moved under Agency
  tab = ALIASES[tab] || tab;
  return [TABS.some((t) => t[0] === tab) ? tab : "home", sub || ""];
}

function renderView() {
  if (isAuthRequired() || loginShown) return;
  const [tab, sub] = parseHash();
  closeSheet();
  if (cleanup) { cleanup(); cleanup = null; }
  document.querySelectorAll("nav.tabs a").forEach((a) => {
    const on = a.dataset.tab === tab;
    a.classList.toggle("on", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const view = document.getElementById("view");
  view.innerHTML = "";
  const mod = TABS.find((t) => t[0] === tab)[3];
  cleanup = mod.mount(view, sub, { logout }) || null;
  window.scrollTo(0, 0);
}

async function logout() {
  try { await api("/api/logout", { method: "POST" }); } catch (e) { /* cookie may already be gone */ }
  portfolio.reset();
  requireLogin();
}

function startApp() {
  root.innerHTML = `<div class="shell">
    <nav class="tabs" aria-label="Main">
      ${TABS.map(([id, label, ic]) => `<a href="#${id}" data-tab="${id}">${icon(ic)}<span>${label}</span></a>`).join("")}
    </nav>
    <div class="ptr" id="ptr" aria-hidden="true">${icon("refresh")}</div>
    <main id="view"></main></div>`;
  every("tick", () => tickRelTimes(), 1000); // skipped while the page is hidden
  renderView();
}

window.addEventListener("hashchange", renderView);
document.addEventListener("click", (ev) => {
  const t = ev.target.closest("time[data-asof]");
  if (t && !t.closest("button")) toggleAbs(t);
});

if ("serviceWorker" in navigator) {
  // only keeps the app shell cached; push registration happens under More > Notifications
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

startApp();
