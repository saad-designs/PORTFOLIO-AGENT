// Systems screen: one card per job, Run now with inline result, last 20 runs.
import { api } from "../api.js";
import { after, stopPrefix } from "../timers.js";
import { esc, relTime, pkt, duration, ageText, parseTime } from "../fmt.js";

const STATUS_TONE = { success: "ok", partial: "warn", failed: "bad", skipped: "mute", running: "warn", interrupted: "bad" };

function runLine(r) {
  const dur = r.finished_at ? duration(r.started_at, r.finished_at) : "";
  return `<span class="badge ${STATUS_TONE[r.status] || "mute"}">${esc(r.status)}</span>
    ${r.started_at ? relTime(r.started_at) : ""}${dur ? ` · ${esc(dur)}` : ""}`;
}

function latestBlock(name, r) {
  if (!r) return `<p class="muted" id="last-${esc(name)}">Never run.</p>`;
  return `<div id="last-${esc(name)}">
    <p>${runLine(r)}</p>
    ${r.summary ? `<p class="summary">${esc(r.summary)}</p>` : ""}
    ${r.error ? `<p class="err">${esc(r.error)}</p>` : ""}
  </div>`;
}

function card(j) {
  const next = j.next_run_time ? ageText(parseTime(j.next_run_time) - Date.now()) : "";
  const nextTxt = j.next_run_time ? `in ${next} <span class="muted">(${esc(pkt(j.next_run_time))})</span>` : `<span class="na">—<small>not scheduled</small></span>`;
  return `<section class="card job" data-job="${esc(j.name)}">
    <div class="job-head">
      <div><h2>${esc(j.title)}</h2><p class="muted small">${esc(j.description || "")}</p></div>
      <button class="btn run" data-run="${esc(j.name)}">Run now</button>
    </div>
    ${latestBlock(j.name, j.latest)}
    <p class="small">Next run: ${nextTxt}</p>
    <div class="inline-result" id="res-${esc(j.name)}" aria-live="polite"></div>
    <details class="runs" data-name="${esc(j.name)}">
      <summary>Last 20 runs</summary>
      <div class="runs-body muted">Loading…</div>
    </details>
  </section>`;
}

function runsList(runs) {
  if (!runs.length) return `<p class="muted">No runs recorded.</p>`;
  return `<ul class="list">${runs.map((r) => `<li>
    <div>${runLine(r)} <span class="muted small">${esc(r.trigger || "")}</span></div>
    ${r.summary ? `<div class="small">${esc(r.summary)}</div>` : ""}
    ${r.error ? `<div class="err small">${esc(r.error)}</div>` : ""}
  </li>`).join("")}</ul>`;
}

export function mount(el) {
  let alive = true;
  el.innerHTML = `<div id="jobs"><p class="muted pad">Loading…</p></div>`;
  const box = el.querySelector("#jobs");

  async function load() {
    try {
      const d = await api("/api/jobs");
      if (!alive) return;
      const warn = d.data_status !== "ok" ? `<div class="banner bad" role="alert">Job history unavailable: ${esc(d.data_error || "")}</div>` : "";
      box.innerHTML = warn + d.jobs.map(card).join("");
      for (const j of d.jobs) if (j.latest && j.latest.status === "running") follow(j.name, j.latest.id);
    } catch (e) {
      if (alive && e.status !== 401) box.innerHTML = `<div class="banner bad" role="alert">Could not load jobs: ${esc(e.message)}</div>`;
    }
  }

  function setRunning(name, running) {
    const b = el.querySelector(`[data-run="${CSS.escape(name)}"]`);
    if (b) { b.disabled = running; b.textContent = running ? "Running…" : "Run now"; }
  }

  // poll one run every 2 s until it is no longer "running"
  function follow(name, runId) {
    setRunning(name, true);
    const res = el.querySelector(`#res-${CSS.escape(name)}`);
    if (res) res.innerHTML = `<p class="muted">Running…</p>`;
    const key = `run-${name}`;
    const tick = async () => {
      try {
        const r = await api(`/api/runs/${runId}`);
        if (!alive) return;
        if (r.status === "running") { after(key, tick, 2000); return; }
        setRunning(name, false);
        if (res) res.innerHTML = `<p>${runLine(r)}</p>${r.summary ? `<p class="summary">${esc(r.summary)}</p>` : ""}${r.error ? `<p class="err">${esc(r.error)}</p>` : ""}`;
        const last = el.querySelector(`#last-${CSS.escape(name)}`);
        if (last) last.outerHTML = latestBlock(name, r);
      } catch (e) {
        if (!alive || e.status === 401) return;
        setRunning(name, false);
        if (res) res.innerHTML = `<p class="err">Lost track of the run: ${esc(e.message)}</p>`;
      }
    };
    after(key, tick, 2000);
  }

  async function onClick(ev) {
    const b = ev.target.closest("[data-run]");
    if (!b || b.disabled) return;
    const name = b.dataset.run;
    setRunning(name, true);
    try {
      const { run_id } = await api(`/api/jobs/${encodeURIComponent(name)}/run`, { method: "POST" });
      follow(name, run_id);
    } catch (e) {
      setRunning(name, false);
      const res = el.querySelector(`#res-${CSS.escape(name)}`);
      if (res && e.status !== 401) res.innerHTML = `<p class="err">Could not start: ${esc(e.message)}</p>`;
    }
  }

  async function onToggle(ev) {
    const d = ev.target;
    if (!(d instanceof HTMLDetailsElement) || !d.open) return;
    const body = d.querySelector(".runs-body");
    try {
      const r = await api(`/api/jobs/${encodeURIComponent(d.dataset.name)}/runs?limit=20`);
      body.classList.remove("muted");
      body.innerHTML = runsList(r.runs);
    } catch (e) {
      if (e.status !== 401) body.innerHTML = `<p class="err">${esc(e.message)}</p>`;
    }
  }

  el.addEventListener("click", onClick);
  el.addEventListener("toggle", onToggle, true);
  load();
  return () => {
    alive = false;
    stopPrefix("run-");
    el.removeEventListener("click", onClick);
    el.removeEventListener("toggle", onToggle, true);
  };
}
