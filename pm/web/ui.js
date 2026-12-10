// Shared UI: bottom sheets, toasts, haptics, count-up, hide-amounts, sparkline, pull to refresh.
import { esc } from "./fmt.js";
import { icon } from "./icons.js";

export const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export function haptic(ms = 8) {
  try { if (navigator.vibrate) navigator.vibrate(ms); } catch (e) { /* not supported */ }
}

// ---------------------------------------------------------------- segmented control
export function seg(name, options, current, label) {
  return `<div class="seg" role="group" aria-label="${esc(label || name)}">${options.map(([v, t]) =>
    `<button type="button" data-seg="${esc(name)}" data-v="${esc(v)}" aria-pressed="${v === current}">${esc(t)}</button>`).join("")}</div>`;
}

// ---------------------------------------------------------------- bottom sheet
let closeOpen = null;
export function closeSheet() { if (closeOpen) closeOpen(); }

// body: HTML string; onMount(bodyEl, close) may return a cleanup function.
export function sheet({ title, body = "", onMount }) {
  closeSheet();
  const scrim = document.createElement("div");
  scrim.className = "scrim";
  const el = document.createElement("section");
  el.className = "sheet";
  el.setAttribute("role", "dialog");
  el.setAttribute("aria-modal", "true");
  el.setAttribute("aria-label", title.replace(/<[^>]+>/g, ""));
  el.innerHTML = `<div class="grab" aria-hidden="true"></div>
    <div class="sheet-head"><h2>${title}</h2><button class="iconbtn" data-close aria-label="Close">${icon("close")}</button></div>
    <div class="sheet-body">${body}</div>`;
  document.body.append(scrim, el);
  const before = document.activeElement;
  document.body.style.overflow = "hidden";
  requestAnimationFrame(() => { scrim.classList.add("in"); el.classList.add("in"); });

  let cleanup = null;
  let closed = false;
  function close() {
    if (closed) return;
    closed = true;
    if (closeOpen === close) closeOpen = null;
    if (cleanup) cleanup();
    document.removeEventListener("keydown", onKey);
    scrim.classList.remove("in");
    el.classList.remove("in");
    document.body.style.overflow = "";
    setTimeout(() => { scrim.remove(); el.remove(); }, reduced() ? 0 : 300);
    if (before && before.focus && document.contains(before)) before.focus();
  }
  function onKey(ev) { if (ev.key === "Escape") close(); }
  document.addEventListener("keydown", onKey);
  scrim.addEventListener("click", close);
  el.querySelector("[data-close]").addEventListener("click", close);

  // drag the sheet down to dismiss (only from the top, when not scrolled)
  let y0 = null, dy = 0;
  el.addEventListener("touchstart", (e) => {
    if (el.scrollTop > 0 || e.target.closest("input, select, textarea")) { y0 = null; return; }
    y0 = e.touches[0].clientY; dy = 0; el.style.transition = "none";
  }, { passive: true });
  el.addEventListener("touchmove", (e) => {
    if (y0 === null) return;
    dy = Math.max(0, e.touches[0].clientY - y0);
    if (dy > 0 && window.innerWidth < 900) el.style.transform = `translateY(${dy}px)`;
  }, { passive: true });
  el.addEventListener("touchend", () => {
    if (y0 === null) return;
    el.style.transition = ""; el.style.transform = "";
    if (dy > 110) close();
    y0 = null;
  });

  closeOpen = close;
  el.querySelector("[data-close]").focus({ preventScroll: true });
  cleanup = onMount ? onMount(el.querySelector(".sheet-body"), close) || null : null;
  return close;
}

// ---------------------------------------------------------------- toast
export function toast(text, tone = "") {
  const t = document.createElement("div");
  t.className = `toast ${tone}`;
  t.setAttribute("role", "status");
  t.innerHTML = (tone ? icon(tone === "ok" ? "check" : "alert", "ic-sm") : "") + `<span>${esc(text)}</span>`;
  document.body.append(t);
  requestAnimationFrame(() => t.classList.add("in"));
  setTimeout(() => { t.classList.remove("in"); setTimeout(() => t.remove(), 300); }, 3200);
}

// ---------------------------------------------------------------- count-up
// Frames are approximate (visual only); the last frame is always the exact server string.
export function countUp(el, from, to, finalHtml, frame) {
  if (!el) return;
  if (reduced() || !Number.isFinite(from) || !Number.isFinite(to) || from === to) { el.innerHTML = finalHtml; return; }
  const t0 = performance.now();
  const d = 800;
  const step = (now) => {
    if (!el.isConnected) return;
    const k = Math.min(1, (now - t0) / d);
    const e = 1 - Math.pow(1 - k, 3);
    if (k < 1) { el.innerHTML = frame(from + (to - from) * e); requestAnimationFrame(step); }
    else el.innerHTML = finalHtml;
  };
  el.innerHTML = frame(from);
  requestAnimationFrame(step);
}

// ---------------------------------------------------------------- hide amounts
const HIDE_KEY = "pm.hideAmounts";
export function amountsHidden() { return localStorage.getItem(HIDE_KEY) === "1"; }
export function applyPrivacy() { document.documentElement.classList.toggle("privacy", amountsHidden()); }
export function togglePrivacy() {
  localStorage.setItem(HIDE_KEY, amountsHidden() ? "0" : "1");
  applyPrivacy();
  haptic();
  return amountsHidden();
}

// ---------------------------------------------------------------- sparkline
let gid = 0;
export function sparkline(values, toneName, { draw = false, label = "" } = {}) {
  if (values.length < 2) return "";
  const w = 300, h = 72, p = 4;
  const min = Math.min(...values), max = Math.max(...values);
  const span = max - min || 1;
  const pts = values.map((v, i) => [(i / (values.length - 1)) * w, p + (h - 2 * p) * (1 - (v - min) / span)]);
  const d = pts.map((q, i) => `${i ? "L" : "M"}${q[0].toFixed(1)} ${q[1].toFixed(1)}`).join(" ");
  const color = toneName === "neg" ? "var(--loss)" : "var(--gain)";
  const id = `sg${++gid}`;
  return `<svg class="spark${draw && !reduced() ? " draw" : ""}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${esc(label)}">
    <defs><linearGradient id="${id}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".22"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
    <path d="${d} L${w} ${h} L0 ${h} Z" fill="url(#${id})"/>
    <path class="spark-line" pathLength="1" d="${d}" fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
}

// ---------------------------------------------------------------- pull to refresh
export function enablePull(onRefresh) {
  const ptr = document.getElementById("ptr");
  if (!ptr || !("ontouchstart" in window)) return () => {};
  let y0 = null, dy = 0, busy = false;
  const ic = () => ptr.querySelector(".ic");
  const start = (e) => {
    if (busy || window.scrollY > 0 || document.querySelector(".sheet")) { y0 = null; return; }
    y0 = e.touches[0].clientY; dy = 0; ptr.style.transition = "none";
  };
  const move = (e) => {
    if (y0 === null) return;
    dy = Math.max(0, e.touches[0].clientY - y0);
    ptr.style.height = `${Math.min(72, dy * 0.45)}px`;
    if (ic()) ic().style.transform = `rotate(${dy * 2}deg)`;
  };
  const end = async () => {
    if (y0 === null) return;
    y0 = null;
    ptr.style.transition = "height .2s";
    if (dy * 0.45 >= 56) {
      busy = true; haptic(); ptr.style.height = "48px"; ptr.classList.add("busy");
      try { await onRefresh(); } finally { busy = false; ptr.style.height = "0"; ptr.classList.remove("busy"); }
    } else ptr.style.height = "0";
  };
  window.addEventListener("touchstart", start, { passive: true });
  window.addEventListener("touchmove", move, { passive: true });
  window.addEventListener("touchend", end);
  return () => {
    window.removeEventListener("touchstart", start);
    window.removeEventListener("touchmove", move);
    window.removeEventListener("touchend", end);
  };
}
