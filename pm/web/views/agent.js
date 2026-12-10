// Agent: chat over the deterministic portfolio context, with one-tap suggested questions.
import { api } from "../api.js";
import { esc, relTime } from "../fmt.js";
import { icon } from "../icons.js";
import { haptic } from "../ui.js";

const SUGGESTIONS = [
  "How did my portfolio do today?",
  "Which holding is dragging my returns?",
  "Is any price stale or excluded right now?",
  "What should I consider trimming?",
  "Summarise my sector exposure.",
];

function bubble(m) {
  const mine = m.role === "user";
  return `<div class="msg ${mine ? "me" : "ai"}">
    <div class="bubble">${esc(m.content).replace(/\n/g, "<br>")}</div>
    ${!mine && (m.model || m.created_at) ? `<div class="meta">${m.model ? esc(m.model) : ""}${m.model && m.created_at ? " · " : ""}${m.created_at ? relTime(m.created_at) : ""}</div>` : ""}
  </div>`;
}

export function mount(el) {
  let alive = true;
  el.innerHTML = `<div class="chat">
    <a class="back" href="#agency">${icon("back", "ic-sm")}Agency</a>
    <div class="page-head" style="margin-top:0"><div><h1>Ask</h1><p class="sub">Answers from your holdings, prices and system health.</p></div></div>
    <div id="thread" class="thread" aria-live="polite"><div class="sk" style="height:60px;width:70%"></div></div>
    <p id="chat-err" class="err" role="alert" hidden></p>
    <div class="composer">
      <div class="suggest" id="suggest">${SUGGESTIONS.map((s) => `<button type="button" data-q="${esc(s)}">${esc(s)}</button>`).join("")}</div>
      <form id="chat-form">
        <label class="sr" for="q">Ask about your portfolio</label>
        <input id="q" name="q" autocomplete="off" maxlength="4000" placeholder="Ask about your portfolio" required>
        <button class="send" type="submit" aria-label="Send">${icon("send", "ic-sm")}</button>
      </form>
    </div></div>`;
  const thread = el.querySelector("#thread");
  const err = el.querySelector("#chat-err");
  const form = el.querySelector("#chat-form");
  const input = el.querySelector("#q");
  const btn = form.querySelector("button");
  let busy = false;

  const scroll = () => window.scrollTo({ top: document.body.scrollHeight });

  api("/api/chat").then((d) => {
    if (!alive) return;
    thread.innerHTML = d.messages.length ? d.messages.map(bubble).join("")
      : `<div class="empty"><div class="big-ic">${icon("agent")}</div>Ask anything about your portfolio, or tap a suggestion below.</div>`;
    scroll();
  }).catch((e) => {
    if (alive && e.status !== 401) thread.innerHTML = `<p class="err">Could not load chat history: ${esc(e.message)}</p>`;
  });

  async function ask(question) {
    if (!question || busy) return;
    busy = true;
    err.hidden = true;
    btn.disabled = true;
    haptic();
    thread.querySelector(".empty")?.remove();
    thread.insertAdjacentHTML("beforeend", bubble({ role: "user", content: question }));
    thread.insertAdjacentHTML("beforeend", `<div class="msg ai" id="pending"><div class="bubble typing" aria-label="Thinking"><i></i><i></i><i></i></div></div>`);
    input.value = "";
    scroll();
    try {
      const r = await api("/api/chat", { method: "POST", body: { question } });
      el.querySelector("#pending")?.remove();
      thread.insertAdjacentHTML("beforeend", bubble({ role: "assistant", content: r.reply, model: r.model, created_at: new Date().toISOString() }));
    } catch (e) {
      el.querySelector("#pending")?.remove();
      if (e.status !== 401) {
        input.value = question;
        err.textContent = e.status === 503 ? "AI temporarily unavailable. Try again in a minute." : e.message;
        err.hidden = false;
      }
    } finally {
      busy = false;
      btn.disabled = false;
      scroll();
    }
  }

  form.addEventListener("submit", (ev) => { ev.preventDefault(); ask(input.value.trim()); });
  el.querySelector("#suggest").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-q]");
    if (b) ask(b.dataset.q);
  });

  // "Ask the agent about SYS" from a holding sheet lands here with the question filled in
  const pre = sessionStorage.getItem("pm.ask");
  if (pre) { sessionStorage.removeItem("pm.ask"); input.value = pre; input.focus(); }

  return () => { alive = false; };
}
