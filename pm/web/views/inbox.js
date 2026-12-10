// In-app inbox: every alert the app has raised (price rules, failed jobs, CEO briefings),
// newest first. Opening it marks everything read.
import { api } from "../api.js";
import { esc, relTime } from "../fmt.js";
import { icon } from "../icons.js";
import { sheet } from "../ui.js";

const KIND_ICON = { briefing: "agent", price: "up", job_failed: "alert", db_down: "alert", test: "bell" };

export async function unreadCount() {
  const d = await api("/api/alerts?limit=1");
  return d.unread || 0;
}

function row(a) {
  const tone = a.severity === "critical" ? "bad" : a.kind === "briefing" ? "ok" : "";
  const link = a.kind === "briefing" ? ` <a href="#agency">Open</a>` : "";
  return `<li class="inbox-row${a.read_at ? "" : " unread"}">
    <span class="st ${tone}">${icon(KIND_ICON[a.kind] || "bell", "ic-sm")}</span>
    <span class="grow"><span class="title wrap">${esc(a.title)}</span>
      ${a.body ? `<span class="why">${esc(a.body)}</span>` : ""}
      <span class="meta">${relTime(a.created_at)}${link}</span></span></li>`;
}

export function openInbox(onRead) {
  sheet({
    title: "Inbox",
    body: `<ul class="rows" id="inbox"><li><div class="sk" style="height:60px;width:100%"></div></li></ul>`,
    onMount(b, close) {
      let alive = true;
      b.addEventListener("click", (ev) => { if (ev.target.closest("a[href^='#']")) close(); });
      api("/api/alerts?limit=100").then(async (d) => {
        if (!alive) return;
        b.querySelector("#inbox").innerHTML = d.alerts.length ? d.alerts.map(row).join("")
          : `<li class="muted">Nothing yet. Alerts and CEO briefings land here.</li>`;
        if (d.unread) {
          await api("/api/alerts/read", { method: "POST" }).catch(() => {});
          if (onRead) onRead();
        }
      }).catch((e) => { if (alive && e.status !== 401) b.querySelector("#inbox").innerHTML = `<li class="err">Couldn't load the inbox: ${esc(e.message)}</li>`; });
      return () => { alive = false; };
    },
  });
}
