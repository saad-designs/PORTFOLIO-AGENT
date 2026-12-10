// Agency: the CEO's latest briefing, the agents that report to it, what it has learned,
// and a way to hand it your own notes. "#agency/ask" is the chat with the agent.
import { api } from "../api.js";
import { esc, relTime } from "../fmt.js";
import { icon } from "../icons.js";
import { sheet, toast, haptic, seg, enablePull } from "../ui.js";
import * as chat from "./agent.js";

const ACTION_TONE = { buy: "ok", add: "ok", hold: "", watch: "mute", trim: "warn", sell: "bad" };
const KIND_LABEL = { rule: "Rule", tactic: "Tactic", company: "Company", fact: "Fact" };
const JOB_TONE = { success: "ok", partial: "warn", failed: "bad", interrupted: "bad", running: "warn" };

function recRow(r) {
  const src = r.sources && r.sources.length ? ` · ${r.sources.length} source${r.sources.length > 1 ? "s" : ""}` : "";
  return `<li class="rec">
    <span class="badge ${ACTION_TONE[r.action] ?? ""}">${esc(r.action)}</span>
    <span class="grow"><span class="title">${esc(r.symbol)}</span>
      <span class="why">${esc(r.reason)}</span>
      <span class="meta">${esc(r.confidence)} confidence${src}</span></span></li>`;
}

function briefingBody(b) {
  return `<p class="brief-sum">${esc(b.summary).replace(/\n/g, "<br>")}</p>
    ${b.recommendations.length ? `<h3>Recommendations</h3><ul class="rows recs">${b.recommendations.map(recRow).join("")}</ul>` : ""}
    ${b.risks.length ? `<h3>Risks to watch</h3><ul class="risks">${b.risks.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
    <p class="meta small">${relTime(b.created_at)} · ${b.report_ids.length} report${b.report_ids.length === 1 ? "" : "s"} read${b.model ? ` · ${esc(b.model)}` : ""}</p>`;
}

function ceoSection(d) {
  const c = d.ceo;
  const b = c.briefing;
  const run = c.last_run;
  const runLine = run ? `<span class="${JOB_TONE[run.status] ?? ""}">${esc(run.status)}</span> ${relTime(run.started_at)}${run.status !== "success" && run.summary ? `: ${esc(run.summary)}` : ""}` : "not run yet";
  return `<section class="tile ceo rise" style="--i:0">
    <div class="between"><div class="who"><span class="lead">${icon("agent")}</span><div><h2>CEO</h2>
      <p class="meta small">Last run ${runLine}</p></div></div>
      <button class="btn small" id="run-ceo">${icon("play", "ic-sm")}Brief me</button></div>
    ${b ? `<p class="headline">${esc(b.headline)}</p>${briefingBody(b)}`
      : `<p class="muted" style="margin-top:12px">No briefing yet. The CEO writes one at 8:30 and 17:30 on weekdays, from everything the agents filed. Tap Brief me to get one now.</p>`}
    <div class="ceo-foot">
      <span class="meta small">${c.unseen_reports} unread report${c.unseen_reports === 1 ? "" : "s"} waiting</span>
      ${b ? `<button class="linkbtn" id="past">Past briefings</button>` : ""}
    </div>
  </section>`;
}

function agentRow(a) {
  let status;
  if (!a.live) status = `<span class="meta">Arrives in build step ${a.stage}</span>`;
  else if (a.last_run && JOB_TONE[a.last_run.status] === "bad") status = `<span class="meta bad">Last run ${esc(a.last_run.status)}</span>`;
  else status = `<span class="meta">${a.reports_24h} today · ${a.reports_total} total${a.last_report_at ? ` · last ${relTime(a.last_report_at)}` : ""}</span>`;
  return `<li><button class="rowlink" data-agent="${esc(a.id)}" ${a.live ? "" : "aria-disabled=\"true\""}>
    <span class="st ${a.live ? "ok" : ""}"><i class="dot ${a.live ? "ok" : "mute"}"></i></span>
    <span class="grow"><span class="title">${esc(a.title)}</span><span class="meta wrap">${esc(a.does)}</span>${status}</span>
    ${a.unseen ? `<span class="count">${a.unseen}</span>` : ""}
  </button></li>`;
}

function reportRow(r) {
  const syms = r.symbols && r.symbols.length ? r.symbols.join(", ") : "Market";
  return `<li class="report">
    <span class="grow"><span class="title wrap">${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener noreferrer">${esc(r.title)}</a>` : esc(r.title)}</span>
    ${r.summary ? `<span class="why">${esc(r.summary)}</span>` : ""}
    <span class="meta">${esc(syms)} · importance ${r.importance} · ${relTime(r.published_at || r.created_at)}${r.briefing_id ? " · read by CEO" : ""}</span></span></li>`;
}

function openReports(agent) {
  sheet({
    title: esc(agent.title),
    body: `<p class="muted" style="margin-top:-6px">${esc(agent.does)}</p>
      ${agent.id === "manual" ? `<button class="btn primary block" id="note" style="margin:10px 0">${icon("plus", "ic-sm")}Add a note</button>` : ""}
      <ul class="rows" id="reps"><li><div class="sk" style="height:60px;width:100%"></div></li></ul>`,
    onMount(b, close) {
      let alive = true;
      b.querySelector("#note")?.addEventListener("click", () => { close(); openNote(); });
      api(`/api/reports?agent=${encodeURIComponent(agent.id)}&limit=100`).then((d) => {
        if (!alive) return;
        b.querySelector("#reps").innerHTML = d.reports.length ? d.reports.map(reportRow).join("")
          : `<li class="muted">Nothing filed yet.</li>`;
      }).catch((e) => { if (alive) b.querySelector("#reps").innerHTML = `<li class="err">Couldn't load reports: ${esc(e.message)}</li>`; });
      return () => { alive = false; };
    },
  });
}

function openNote(onSaved) {
  let importance = "3";
  sheet({
    title: "Add a note for the CEO",
    body: `<form class="form" id="noteform">
      <div class="field"><label for="n-title">What did you hear or read?</label>
        <input id="n-title" maxlength="300" required></div>
      <div class="field"><label for="n-sum">Details</label>
        <textarea id="n-sum" rows="3" maxlength="2000"></textarea></div>
      <div class="field"><label for="n-url">Link</label>
        <input id="n-url" type="url" inputmode="url" maxlength="1000" placeholder="https://"></div>
      <div class="field"><label for="n-sym">Stocks it concerns</label>
        <input id="n-sym" autocapitalize="characters" placeholder="SYS, OGDC"></div>
      <div class="field"><label>How important?</label>
        ${seg("imp", [["1", "Trivia"], ["3", "Normal"], ["5", "Act now"]], importance, "Importance")}</div>
      <p class="err" id="n-err" role="alert" hidden></p>
      <button class="btn primary block" type="submit">Send to the CEO</button></form>
      <p class="muted small" style="margin-top:10px">The CEO reads it at the next briefing.</p>`,
    onMount(b, close) {
      b.addEventListener("click", (ev) => {
        const s = ev.target.closest("[data-seg=imp]");
        if (!s) return;
        importance = s.dataset.v;
        b.querySelectorAll("[data-seg=imp]").forEach((x) => x.setAttribute("aria-pressed", String(x === s)));
      });
      b.querySelector("#noteform").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const btn = ev.target.querySelector("button[type=submit]");
        const err = b.querySelector("#n-err");
        const url = b.querySelector("#n-url").value.trim();
        const body = {
          title: b.querySelector("#n-title").value.trim(),
          summary: b.querySelector("#n-sum").value.trim(),
          url: url || null,
          symbols: b.querySelector("#n-sym").value.split(/[\s,]+/).filter(Boolean),
          importance: Number(importance),
        };
        btn.disabled = true; err.hidden = true;
        try {
          await api("/api/reports", { method: "POST", body });
          haptic(); close(); toast("Sent to the CEO", "ok");
          if (onSaved) onSaved();
        } catch (e) {
          btn.disabled = false;
          if (e.status !== 401) { err.textContent = e.status === 0 ? "Can't reach the server. Not sent." : e.message; err.hidden = false; }
        }
      });
    },
  });
}

function openPast() {
  sheet({
    title: "Past briefings",
    body: `<div id="past-list"><div class="sk" style="height:80px"></div></div>`,
    onMount(b) {
      let alive = true;
      api("/api/briefings?limit=20").then((d) => {
        if (!alive) return;
        b.querySelector("#past-list").innerHTML = d.briefings.map((x) =>
          `<details class="past"><summary><b>${esc(x.headline)}</b><span class="meta">${relTime(x.created_at)}</span></summary>${briefingBody(x)}</details>`).join("")
          || `<p class="muted">None yet.</p>`;
      }).catch((e) => { if (alive) b.querySelector("#past-list").innerHTML = `<p class="err">Couldn't load: ${esc(e.message)}</p>`; });
      return () => { alive = false; };
    },
  });
}

function lessonRow(k) {
  return `<li class="lesson${k.active ? "" : " off"}">
    <span class="grow"><span class="title wrap">${esc(k.title)}</span>
      <span class="why">${esc(k.content)}</span>
      <span class="meta">${esc(KIND_LABEL[k.kind] || k.kind)}${k.symbol ? ` · ${esc(k.symbol)}` : ""} · ${k.sources.length} source${k.sources.length === 1 ? "" : "s"} · ${relTime(k.updated_at)}</span></span>
    <span class="lesson-acts">
      <button class="btn small" data-toggle="${k.id}" aria-pressed="${k.active}">${k.active ? "On" : "Off"}</button>
      <button class="iconbtn" data-del="${k.id}" aria-label="Forget ${esc(k.title)}">${icon("close", "ic-sm")}</button></span>
  </li>`;
}

function openKnowledge(onChange) {
  sheet({
    title: "What the CEO has learned",
    body: `<p class="muted" style="margin-top:-6px">Rules, tactics and company facts picked up from the agents' reports. Switch one off and the CEO stops using it.</p>
      <ul class="rows" id="kn"><li><div class="sk" style="height:60px;width:100%"></div></li></ul>`,
    onMount(b) {
      let alive = true;
      const list = b.querySelector("#kn");
      const load = () => api("/api/knowledge").then((d) => {
        if (!alive) return;
        list.innerHTML = d.knowledge.length ? d.knowledge.map(lessonRow).join("")
          : `<li class="muted">Nothing learned yet. Lessons appear after briefings.</li>`;
      }).catch((e) => { if (alive) list.innerHTML = `<li class="err">Couldn't load: ${esc(e.message)}</li>`; });
      b.addEventListener("click", async (ev) => {
        const t = ev.target.closest("[data-toggle]");
        const d = ev.target.closest("[data-del]");
        try {
          if (t) {
            await api(`/api/knowledge/${t.dataset.toggle}`, { method: "PATCH", body: { active: t.getAttribute("aria-pressed") !== "true" } });
          } else if (d) {
            if (!confirm("Forget this lesson? This can't be undone.")) return;
            await api(`/api/knowledge/${d.dataset.del}`, { method: "DELETE" });
          } else return;
          haptic(); load(); onChange();
        } catch (e) { if (e.status !== 401) toast(`Not saved: ${e.message}`, "bad"); }
      });
      load();
      return () => { alive = false; };
    },
  });
}

function mountAgency(el) {
  let alive = true;
  let data = null;
  el.innerHTML = `<div class="page-head"><h1>Agency</h1></div><div class="sk" style="height:200px;margin-bottom:12px"></div><div class="sk" style="height:260px"></div>`;

  async function load() {
    try {
      const d = await api("/api/agency");
      if (!alive) return;
      data = d;
      render();
    } catch (e) {
      if (alive && e.status !== 401) {
        el.innerHTML = `<div class="page-head"><h1>Agency</h1></div><div class="banner bad" role="alert">Couldn't load the agency: ${esc(e.status === 0 ? "can't reach the server" : e.message)}</div>`;
      }
    }
  }

  function render() {
    const d = data;
    el.innerHTML = `<div class="page-head"><div><h1>Agency</h1><p class="sub">Agents gather, the CEO decides what matters. You place the trades.</p></div>
        <a class="btn small" href="#agency/ask">${icon("send", "ic-sm")}Ask</a></div>
      ${ceoSection(d)}
      <section class="tile rise" style="--i:1;margin-top:12px">
        <div class="tile-head"><h2>Agents</h2></div>
        <ul class="rows">${d.agents.map(agentRow).join("")}</ul>
      </section>
      <div class="bento" style="margin-top:12px">
        <button class="tile action rise" id="kn-open" style="--i:2"><span class="t-lbl">Learned</span><span class="t-val">${d.ceo.lessons} lesson${d.ceo.lessons === 1 ? "" : "s"}</span></button>
        <button class="tile action rise" id="note-open" style="--i:3"><span class="t-lbl">Tip the CEO</span><span class="t-val">Add a note</span></button>
      </div>`;
  }

  async function runCeo(btn) {
    btn.disabled = true;
    haptic();
    try {
      await api("/api/jobs/ceo_briefing/run", { method: "POST" });
      toast("The CEO is reading the reports. Your briefing lands in a minute or two.");
      const started = Date.now();
      const poll = async () => {
        if (!alive || Date.now() - started > 300000) return;
        const d = await api("/api/agency").catch(() => null);
        if (!alive) return;
        if (d && d.ceo.last_run && d.ceo.last_run.status !== "running") { data = d; render(); return; }
        setTimeout(poll, 4000);
      };
      setTimeout(poll, 4000);
    } catch (e) {
      btn.disabled = false;
      if (e.status === 409) toast("A briefing is already being written.");
      else if (e.status !== 401) toast(`Couldn't start: ${e.message}`, "bad");
    }
  }

  function onClick(ev) {
    if (!data) return;
    const r = ev.target.closest("#run-ceo");
    if (r) { runCeo(r); return; }
    if (ev.target.closest("#past")) { openPast(); return; }
    if (ev.target.closest("#kn-open")) { openKnowledge(load); return; }
    if (ev.target.closest("#note-open")) { openNote(load); return; }
    const a = ev.target.closest("[data-agent]");
    if (a) {
      const agent = data.agents.find((x) => x.id === a.dataset.agent);
      if (agent && agent.live) openReports(agent);
      else if (agent) toast(`${agent.title} arrives in build step ${agent.stage}.`);
    }
  }

  el.addEventListener("click", onClick);
  load();
  const unpull = enablePull(load);
  return () => { alive = false; unpull(); el.removeEventListener("click", onClick); };
}

export function mount(el, sub) {
  if (sub === "ask") return chat.mount(el);
  return mountAgency(el);
}
