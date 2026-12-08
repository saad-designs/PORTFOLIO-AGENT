// Formatting only. The server sends exact decimal strings; we never convert them to floats
// and never do arithmetic on them (rounding a string for display uses BigInt on its digits).

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const NUM = /^([+-]?)(\d+)(?:\.(\d+))?$/;

// Round a decimal string half away from zero to dp places; returns {neg, int, frac} digit strings.
function round(str, dp) {
  const m = NUM.exec(String(str).trim());
  if (!m) return null;
  let [, sign, int, frac = ""] = m;
  const next = frac.charAt(dp);
  frac = frac.slice(0, dp).padEnd(dp, "0");
  let digits = BigInt(int + frac);
  if (next && next >= "5") digits += 1n;
  let s = digits.toString().padStart(dp + 1, "0");
  const i = s.slice(0, s.length - dp);
  const f = dp ? s.slice(s.length - dp) : "";
  const zero = /^0*$/.test(i + f);
  return { neg: sign === "-" && !zero, int: i, frac: f };
}

function group(int) { return int.replace(/\B(?=(\d{3})+(?!\d))/g, ","); }

export function number(str, dp = 2) {
  const r = round(str, dp);
  if (!r) return null;
  return `${r.neg ? "-" : ""}${group(r.int)}${dp ? "." + r.frac : ""}`;
}

export function money(str, { sign = false } = {}) {
  const r = round(str, 2);
  if (!r) return null;
  const lead = r.neg ? "-" : (sign && /[1-9]/.test(r.int + r.frac) ? "+" : "");
  return `${lead}Rs ${group(r.int)}.${r.frac}`;
}

export function pct(str) {
  const r = round(str, 2);
  if (!r) return null;
  const lead = r.neg ? "-" : (/[1-9]/.test(r.int + r.frac) ? "+" : "");
  return `${lead}${group(r.int)}.${r.frac}%`;
}

export function qty(str) {
  const m = NUM.exec(String(str).trim());
  if (!m) return null;
  const frac = (m[3] || "").replace(/0+$/, "");
  return `${m[1] === "-" ? "-" : ""}${group(m[2])}${frac ? "." + frac : ""}`;
}

// "pos" / "neg" / "" from the string's sign alone
export function tone(str) {
  const m = NUM.exec(String(str ?? "").trim());
  if (!m || !/[1-9]/.test(m[2] + (m[3] || ""))) return "";
  return m[1] === "-" ? "neg" : "pos";
}

// A missing value is never a bare dash: it always carries a short reason.
export function na(reason) {
  return `<span class="na">—<small>${esc(reason || "unavailable")}</small></span>`;
}

// ---- time (display only; ISO strings from the server vs the device clock)
export function parseTime(iso) {
  if (!iso) return NaN;
  return Date.parse(String(iso).replace(/(\.\d{3})\d+/, "$1"));
}

export function ageText(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  return `${Math.floor(s / 86400)} d`;
}

export function pkt(iso, { date = true, seconds = true } = {}) {
  const t = parseTime(iso);
  if (Number.isNaN(t)) return "";
  const opts = { timeZone: "Asia/Karachi", hour: "2-digit", minute: "2-digit", hour12: false };
  if (seconds) opts.second = "2-digit";
  if (date) { opts.day = "2-digit"; opts.month = "short"; }
  return new Intl.DateTimeFormat("en-GB", opts).format(new Date(t)) + " PKT";
}

export function hhmm(iso) {
  return pkt(iso, { date: false, seconds: false }).replace(" PKT", "");
}

export function todayPkt() {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Karachi" }).format(new Date());
}

export function duration(startIso, endIso) {
  const a = parseTime(startIso), b = parseTime(endIso);
  if (Number.isNaN(a) || Number.isNaN(b)) return "";
  const s = (b - a) / 1000;
  if (s < 60) return `${s.toFixed(1)} s`;
  return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

// Element that keeps itself current: <time data-asof data-mode="age|ago">
export function relTime(iso, mode = "ago") {
  const t = parseTime(iso);
  if (Number.isNaN(t)) return "";
  const txt = ageText(Date.now() - t);
  const inner = mode === "ago" ? `${txt} ago` : txt;
  return `<time class="rel" data-asof="${esc(iso)}" data-mode="${mode}" title="${esc(pkt(iso))}">${inner}</time>`;
}

export function tickRelTimes(root = document) {
  if (document.hidden) return;
  root.querySelectorAll("time[data-asof]").forEach((el) => {
    if (el.dataset.abs) return;
    const t = parseTime(el.dataset.asof);
    if (Number.isNaN(t)) return;
    const txt = ageText(Date.now() - t);
    el.textContent = el.dataset.mode === "age" ? txt : `${txt} ago`;
  });
}

// Tap on a relative time swaps it for the absolute PKT time (and back).
export function toggleAbs(el) {
  if (el.dataset.abs) { delete el.dataset.abs; tickRelTimes(el.parentNode || document); return; }
  el.dataset.abs = "1";
  el.textContent = pkt(el.dataset.asof);
}