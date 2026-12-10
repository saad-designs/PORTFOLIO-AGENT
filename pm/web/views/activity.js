// Activity: did my automations actually run? One row per job (Run now with live progress)
// and a day-grouped feed of recent runs; tap a run for its full summary, error and log.
import { api } from "../api.js";
import { after, stopPrefix } from "../timers.js";
import { esc, relTime, pkt, duration, ageText, parseTime } from "../fmt.js";
import { icon } from "../icons.js";
import { seg, sheet, toast, haptic, enablePull } from "../ui.js";

const TONE = { success: "ok", partial: "warn", failed: "bad", skipped: "", running: "warn", interrupted: "bad" };
const ICON = { success: "check", partial: "alert", failed: "x", interrupted: "x", skipped: "clock", running: "clock" };
let filter = "all";

function stIcon(status) {
  if (status === "running") return `<span class="st warn"><i class="spin"></i></span>`;
  return `<span class="st ${TONE[status] ?? ""}">${icon(ICON[status] || "clock", "ic-sm")}</span>`;
}

function dayLabel(iso) {
  const t = parseTime(iso);
  if (Number.isNaN(t)) return "Unknown date";
  const f = (d) => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Karachi" }).format(d);
  const day = f(new Date(t));
  if (day === f(new Date())) return "Today";
  if (day === f(new Date(Date.now() - 86400000))) return "Yesterday";
  return new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Karachi", weekday: "short", day: "numeric", month: "short" }).format(new Date(t));
}

function jobRow(j) {
  const r = j.latest;
  const next = j.next_run_time ? `next in ${esc(ageText(parseTime(j.next_run_time) - Date.now()))}` : "not scheduled";
  return `<li class="jobrow" data-job="${esc(j.name)}">${stIcon(r ? r.status : "")}
    <span class="grow"><span class="title">${esc(j.title)}</span>
      <span class="meta" id="jm-${esc(j.name)}">${r ? `${esc(r.status)} ${r.started_at ? relTime(r.started_at) : ""}` : "never run"} · ${next}</span></span>
    <button class="btn small runbtn" data-run="${esc(j.name)}">${icon("play", "ic-sm")}Run</button></li>`;
}

function runRow(r) {
  const dur = r.finished_at ? duration(r.started_at, r.finished_at) : "";
  return `<li><button class="rowlink" data-runid="${r.id}">${stIcon(r.status)}
    <span class="grow"><span class="title">${esc(r.title || r.job)}</span>
      <span class="meta">${r.summary ? esc(r.summary) : r.error ? esc(r.error) : esc(r.status)}</span></span>
    <span class="meta" style="text-align:right">${r.started_at ? esc(pkt(r.started_at, { date: false, seconds: false }).replace(" PKT", "")) : ""}${dur ? `<br>${esc(dur)}` : ""}</span>
  </button></li>`;
}

export function mount(el) {
  let alive = true;
  let jobs = [];
  let runs = [];
  let loadErr = "";
  let missingRuns = [];
  let gen = 0;

  function render() {
    const problem = (s) => ["bad", "warn"].includes(TONE[s]) && s !== "running"; // partial counts
    const failed24 = runs.filter((r) => problem(r.status) && Date.now() - parseTime(r.started_at) < 86400000);
    const latestBad = jobs.filter((j) => j.latest && problem(j.latest.status));
    const healthy = !latestBad.length;
    const anyFailed = latestBad.some((j) => TONE[j.latest.status] === "bad");
    const shown = filter === "problems" ? runs.filter((r) => ["bad", "warn"].includes(TONE[r.status])) : runs;
    const groups = [];
    for (const r of shown.slice(0, 60)) {
      const d = dayLabel(r.started_at);
      if (!groups.length || groups[groups.length - 1][0] !== d) groups.push([d, []]);
      groups[groups.length - 1][1].push(r);
    }
    el.innerHTML = `<div class="page-head"><div><h1>Activity</h1><p class="sub">What your automations did, and when.</p></div></div>
      ${loadErr ? `<div class="banner bad" role="alert">${esc(loadErr)}</div>` : ""}
      ${jobs.length ? `<div class="health-line">${stIcon(healthy ? "success" : anyFailed ? "failed" : "partial")}<div>
        <b>${healthy ? "All automations healthy" : latestBad.map((j) => `${j.title} ${j.latest.status === "partial" ? "only partly worked" : "failed"}`).join(", ") + " last time"}</b>
        <span class="muted small">${failed24.length ? `${failed24.length} failed or partial run(s) in the last 24 h` : "No problems in the last 24 h"}</span></div></div>` : ""}
      ${missingRuns.length ? `<div class="banner warn">Couldn't load the run history of ${esc(missingRuns.join(", "))}.</div>` : ""}
      <section class="card"><h2>Automations</h2><ul class="rows">${jobs.map(jobRow).join("") || '<li class="muted">Loading…</li>'}</ul></section>
      <div class="between" style="margin:18px 0 0"><h2 style="margin:0">Recent runs</h2>${seg("filter", [["all", "All"], ["problems", "Problems"]], filter, "Filter runs")}</div>
      ${groups.length ? groups.map(([d, rs]) => `<p class="day-lbl">${esc(d)}</p><div class="feed"><ul class="rows">${rs.map(runRow).join("")}</ul></div>`).join("")
        : `<div class="empty">${filter === "problems" ? "No problems in recent runs." : "No runs recorded yet."}</div>`}`;
    for (const j of jobs) if (j.latest && j.latest.status === "running") follow(j.name, j.latest.id, false);
  }

  async function load() {
    const mine = ++gen; // an older, slower load must not overwrite a newer one
    try {
      const d = await api("/api/jobs");
      if (!alive || mine !== gen) return;
      const js = d.jobs || [];
      const err = d.data_status && d.data_status !== "ok" ? `Job history unavailable: ${d.data_error || ""}` : "";
      const failedNames = [];
      const lists = await Promise.all(js.map((j) => api(`/api/jobs/${encodeURIComponent(j.name)}/runs?limit=20`)
        .then((x) => x.runs.map((r) => ({ ...r, title: j.title })))
        .catch(() => { failedNames.push(j.title); return []; })));
      if (!alive || mine !== gen) return;
      jobs = js; loadErr = err; missingRuns = failedNames;
      runs = lists.flat().sort((a, b) => parseTime(b.started_at) - parseTime(a.started_at));
    } catch (e) {
      if (!alive || mine !== gen || e.status === 401) return;
      loadErr = `Could not load automations: ${e.message}`;
    }
    render();
  }

  function setRunning(name, on, started) {
    const row = el.querySelector(`[data-job="${CSS.escape(name)}"]`);
    if (!row) return;
    const b = row.querySelector("[data-run]");
    b.disabled = on;
    b.innerHTML = on ? "Running" : `${icon("play", "ic-sm")}Run`;
    row.querySelector(".st").outerHTML = on ? stIcon("running") : row.querySelector(".st").outerHTML;
    if (on) {
      const meta = row.querySelector(".meta");
      const tick = () => {
        if (!alive || !meta.isConnected || !b.disabled) return;
        meta.textContent = `running · ${Math.round((Date.now() - started) / 1000)} s`;
        after(`run-tick-${name}`, tick, 1000);
      };
      tick();
    }
  }

  // poll a run every 2 s until it is no longer "running", then toast the outcome
  function follow(name, runId, announce = true) {
    const started = Date.now();
    setRunning(name, true, started);
    const key = `run-${name}`;
    const tick = async () => {
      try {
        const r = await api(`/api/runs/${runId}`);
        if (!alive) return;
        if (r.status === "running") { after(key, tick, 2000); return; }
        const job = jobs.find((j) => j.name === name);
        if (announce) {
          haptic(15);
          toast(`${job ? job.title : name}: ${r.status}${r.summary ? ` · ${r.summary}` : ""}`, r.status === "success" ? "ok" : "bad");
        }
        await load();
      } catch (e) {
        if (!alive || e.status === 401) return;
        toast(`Lost track of the run: ${e.message}`, "bad");
        await load();
      }
    };
    after(key, tick, 2000);
  }

  function openRun(id) {
    const base = runs.find((r) => String(r.id) === String(id));
    sheet({
      title: esc(base ? base.title || base.job : "Run"),
      body: `<div id="rd" class="muted">Loading…</div>`,
      onMount(b) {
        let ok = true;
        api(`/api/runs/${id}`).then((r) => {
          if (!ok) return;
          const dur = r.finished_at ? duration(r.started_at, r.finished_at) : "";
          b.querySelector("#rd").outerHTML = `<div class="between">${stIcon(r.status)}<span class="grow" style="margin-left:10px"><b>${esc(r.status)}</b><br>
              <span class="muted small">${r.started_at ? esc(pkt(r.started_at)) : ""}${dur ? ` · took ${esc(dur)}` : ""} · ${esc(r.trigger || "")}</span></span></div>
            ${r.summary ? `<div class="note ${TONE[r.status] || ""}">${esc(r.summary)}</div>` : ""}
            ${r.error ? `<div class="note bad">${esc(r.error)}</div>` : ""}
            ${r.items !== null && r.items !== undefined ? `<p class="small muted">Items processed: ${esc(r.items)}</p>` : ""}
            ${r.log ? `<h3>Log</h3><pre class="log">${esc(r.log)}</pre>` : ""}`;
        }).catch((e) => { if (ok && e.status !== 401) b.querySelector("#rd").textContent = `Could not load the run: ${e.message}`; });
        return () => { ok = false; };
      },
    });
  }

  async function onClick(ev) {
    const f = ev.target.closest("[data-seg=filter]");
    if (f) { filter = f.dataset.v; haptic(); render(); return; }
    const rr = ev.target.closest("[data-runid]");
    if (rr) { openRun(rr.dataset.runid); return; }
    const b = ev.target.closest("[data-run]");
    if (!b || b.disabled) return;
    const name = b.dataset.run;
    haptic();
    b.disabled = true;
    try {
      const { run_id } = await api(`/api/jobs/${encodeURIComponent(name)}/run`, { method: "POST" });
      follow(name, run_id);
    } catch (e) {
      b.disabled = false;
      if (e.status !== 401) toast(`Could not start: ${e.message}`, "bad");
    }
  }

  el.addEventListener("click", onClick);
  el.innerHTML = `<div class="page-head"><h1>Activity</h1></div><div class="sk" style="height:64px;margin-bottom:12px"></div><div class="sk" style="height:180px"></div>`;
  load();
  const unpull = enablePull(load);
  return () => { alive = false; stopPrefix("run-"); unpull(); el.removeEventListener("click", onClick); };
}
