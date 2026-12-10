// "Add trade" bottom sheet: buy / sell / dividend / cash entries, with an exact server-side
// preview of the result (shares, average cost, cash) before anything is saved.
import { api } from "../api.js";
import { esc, money, qty, todayPkt } from "../fmt.js";
import { sheet, seg, toast, haptic } from "../ui.js";
import { FIELDS_BY_TYPE, LABELS, field } from "./ledger.js";
import { refresh, snapshot } from "./portfolio.js";

const TYPES = [["BUY", "Buy"], ["SELL", "Sell"], ["DIVIDEND", "Dividend"], ["DEPOSIT", "Deposit"],
  ["WITHDRAWAL", "Withdraw"], ["FEE", "Fee"]];
const OPTIONAL = new Set(["fees", "tax_withheld"]);
const VERB = { BUY: "buy", SELL: "sell", DIVIDEND: "dividend", DEPOSIT: "deposit", WITHDRAWAL: "withdrawal", FEE: "fee" };

export function openTrade({ symbol = "", type = "BUY" } = {}) {
  let current = TYPES.some(([t]) => t === type) ? type : "BUY";
  const values = { symbol };
  const held = ((snapshot().p || {}).holdings || []).map((h) => h.symbol);

  sheet({
    title: "Add trade",
    body: `${seg("ttype", TYPES, current, "Entry type")}
      <form id="tf" class="form" style="margin-top:16px">
        <div id="tf-fields"></div>
        ${field("tf-date", "Date", `type="date" required max="${todayPkt()}"`, todayPkt())}
        ${field("tf-note", "Note (optional)", 'maxlength="500" autocomplete="off"')}
        <div id="tf-preview" class="note" aria-live="polite" hidden></div>
        <p id="tf-err" class="err" role="alert" hidden></p>
        <button class="btn primary block" type="submit">Save</button>
      </form>
      <datalist id="tf-syms">${held.map((s) => `<option value="${esc(s)}">`).join("")}</datalist>`,
    onMount(b, close) {
      let alive = true;
      let seq = 0;
      let timer = null;
      const form = b.querySelector("#tf");
      const box = b.querySelector("#tf-fields");
      const preview = b.querySelector("#tf-preview");
      const err = b.querySelector("#tf-err");

      api("/api/settings/watchlist").then((r) => {
        if (!alive) return;
        const extra = (r.symbols || []).filter((s) => !held.includes(s));
        b.querySelector("#tf-syms").insertAdjacentHTML("beforeend", extra.map((s) => `<option value="${esc(s)}">`).join(""));
      }).catch(() => {});

      function draw() {
        const keys = FIELDS_BY_TYPE[current];
        const one = (k) => field(`tf-${k}`, LABELS[k] + (OPTIONAL.has(k) ? " (optional)" : ""),
          k === "symbol" ? 'list="tf-syms" autocapitalize="characters" autocomplete="off" maxlength="10" required'
            : `inputmode="decimal" autocomplete="off" ${OPTIONAL.has(k) ? "" : "required"}`, values[k] || "");
        const pairs = keys.filter((k) => k !== "symbol");
        box.innerHTML = (keys.includes("symbol") ? one("symbol") : "")
          + (pairs.length > 1 ? `<div class="grid2">${pairs.map(one).join("")}</div>` : pairs.map(one).join(""));
        schedule();
      }

      function body() {
        const out = { entry_type: current, trade_date: b.querySelector("#tf-date").value };
        for (const k of FIELDS_BY_TYPE[current]) {
          const v = (values[k] || "").trim();
          if (v !== "") out[k] = k === "symbol" ? v.toUpperCase() : v; // decimals stay strings
        }
        const note = b.querySelector("#tf-note").value.trim();
        if (note) out.note = note;
        return out;
      }
      const complete = (o) => FIELDS_BY_TYPE[current].every((k) => OPTIONAL.has(k) || (o[k] !== undefined && o[k] !== ""));

      function schedule() {
        // any edit invalidates the shown and in-flight preview at once
        seq += 1;
        preview.hidden = true;
        clearTimeout(timer);
        timer = setTimeout(runPreview, 350);
      }

      async function runPreview() {
        const o = body();
        if (!complete(o) || !o.trade_date) { preview.hidden = true; return; }
        const mine = seq;
        try {
          const r = await api("/api/ledger/preview", { method: "POST", body: o });
          if (!alive || mine !== seq) return;
          const lines = [];
          if (r.symbol) {
            const a = r.after, was = r.before;
            lines.push(a && a.shares !== "0" && !/^0(\.0+)?$/.test(a.shares)
              ? `After this: <b class="amt">${esc(qty(a.shares))}</b> <b>${esc(r.symbol)}</b> at avg <b class="amt">${esc(money(a.avg_cost))}</b>`
              : `After this: no ${esc(r.symbol)} shares left`);
            if (was) lines.push(`Now: <span class="amt">${esc(qty(was.shares))}</span> at avg <span class="amt">${esc(money(was.avg_cost))}</span>`);
          }
          lines.push(`Cash: <span class="amt">${esc(money(r.cash_before))}</span> → <b class="amt">${esc(money(r.cash_after))}</b>`);
          preview.className = "note";
          preview.innerHTML = lines.join("<br>");
          preview.hidden = false;
        } catch (e) {
          if (!alive || mine !== seq || e.status === 401) return;
          preview.className = "note bad";
          preview.textContent = e.status === 422 ? e.message : `Preview unavailable: ${e.message}`;
          preview.hidden = false;
        }
      }

      b.addEventListener("click", (ev) => {
        const s = ev.target.closest("[data-seg=ttype]");
        if (!s) return;
        current = s.dataset.v;
        b.querySelectorAll("[data-seg=ttype]").forEach((x) => x.setAttribute("aria-pressed", String(x === s)));
        haptic();
        draw();
      });
      form.addEventListener("input", (ev) => {
        const id = ev.target.id || "";
        if (id.startsWith("tf-") && id !== "tf-date" && id !== "tf-note") values[id.slice(3)] = ev.target.value;
        schedule();
      });
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        err.hidden = true;
        const o = body();
        const btn = form.querySelector("button[type=submit]");
        btn.disabled = true;
        try {
          await api("/api/ledger", { method: "POST", body: o });
          haptic(15);
          toast(`Saved: ${VERB[current]}${o.symbol ? " " + o.symbol : ""}`, "ok");
          close();
          refresh();
        } catch (e) {
          if (e.status === 0) {
            // the request may have reached the server: never invite a blind retry
            err.textContent = "No answer from the server, so the save may or may not have gone through. Check Holdings (or More › Ledger) before saving again.";
            err.hidden = false;
            refresh();
          } else if (e.status !== 401) { err.textContent = e.message; err.hidden = false; }
        } finally { btn.disabled = false; }
      });

      draw();
      const first = box.querySelector("input");
      if (first && !values.symbol) first.focus({ preventScroll: true });
      return () => { alive = false; clearTimeout(timer); };
    },
  });
}
