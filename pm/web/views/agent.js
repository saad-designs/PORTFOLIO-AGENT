// Agent screen: chat thread over the deterministic portfolio context.
import { api } from "../api.js";
import { esc, relTime } from "../fmt.js";

function bubble(m) {
  const mine = m.role === "user";
  return `<div class="msg ${mine ? "me" : "ai"}">
    <div class="bubble">${esc(m.content).replace(/\n/g, "<br>")}</div>
    ${!mine && m.model ? `<div class="meta">${esc(m.model)}</div>` : ""}
    ${m.created_at ? `<div class="meta">${relTime(m.created_at)}</div>` : ""}
  </div>`;
}

export function mount(el) {
  let alive = true;
  el.innerHTML = `
    <section class="card">
      <h2>Agent</h2>
      <div id="thread" class="thread" aria-live="polite"><p class="muted">Loading…</p></div>
      <p id="chat-err" class="err" role="alert" hidden></p>
      <form id="chat-form" class="row">
        <label class="sr" for="q">Ask about your portfolio</label>
        <input id="q" name="q" autocomplete="off" maxlength="4000" placeholder="Ask about your portfolio…" required>
        <button class="btn primary" type="submit">Send</button>
      </form>
    </section>
    <section class="card dashed">
      <h2>Suggestions <span class="badge mute">Stage 3</span></h2>
      <p class="muted">Buy, hold and sell suggestions will appear here once the research stage is built. Until then the agent only answers from your current portfolio, prices and system health.</p>
    </section>`;
  const thread = el.querySelector("#thread");
  const err = el.querySelector("#chat-err");
  const form = el.querySelector("#chat-form");
  const input = el.querySelector("#q");
  const btn = form.querySelector("button");

  function scroll() { thread.scrollTop = thread.scrollHeight; }

  api("/api/chat").then((d) => {
    if (!alive) return;
    thread.innerHTML = d.messages.length ? d.messages.map(bubble).join("")
      : `<p class="muted">No messages yet. Ask something like "which holdings have stale prices?"</p>`;
    scroll();
  }).catch((e) => {
    if (alive && e.status !== 401) thread.innerHTML = `<p class="err">Could not load chat history: ${esc(e.message)}</p>`;
  });

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const question = input.value.trim();
    if (!question) return;
    err.hidden = true;
    btn.disabled = true; input.disabled = true;
    if (thread.querySelector("p.muted")) thread.innerHTML = "";
    thread.insertAdjacentHTML("beforeend", bubble({ role: "user", content: question }));
    thread.insertAdjacentHTML("beforeend", `<div class="msg ai" id="pending"><div class="bubble muted">Thinking…</div></div>`);
    scroll();
    try {
      const r = await api("/api/chat", { method: "POST", body: { question } });
      input.value = "";
      el.querySelector("#pending")?.remove();
      thread.insertAdjacentHTML("beforeend", bubble({ role: "assistant", content: r.reply, model: r.model }));
    } catch (e) {
      el.querySelector("#pending")?.remove();
      if (e.status !== 401) {
        err.textContent = e.status === 503 ? "AI temporarily unavailable. Try again in a minute." : e.message;
        err.hidden = false;
      }
    } finally {
      btn.disabled = false; input.disabled = false;
      if (alive) input.focus();
      scroll();
    }
  });

  return () => { alive = false; };
}
