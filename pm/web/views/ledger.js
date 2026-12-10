// Ledger list + add entry + void, opening balance, reconcile.
import { api } from "../api.js";
import { esc, money, qty, na, todayPkt } from "../fmt.js";

export function field(id, label, attrs = "", value = "") {
  return `<div class="field"><label for="${id}">${label}</label><input id="${id}" name="${id}" value="${esc(value)}" ${attrs}></div>`;
}

// No OPENING_POSITION here: opening positions go only through the Opening balance screen.
export const FIELDS_BY_TYPE = {
  BUY: ["symbol", "quantity", "price", "fees"],
  SELL: ["symbol", "quantity", "price", "fees"],
  BONUS_SHARES: ["symbol", "quantity"],
  DIVIDEND: ["symbol", "amount", "tax_withheld"],
  DEPOSIT: ["amount"], WITHDRAWAL: ["amount"], FEE: ["amount"], ADJUSTMENT: ["amount"],
};
export const LABELS = { symbol: "Symbol", quantity: "Quantity", price: "Price per share", fees: "Fees",
  amount: "Amount", tax_withheld: "Tax withheld" };

function entryRow(e) {
  const bits = [];
  if (e.symbol) bits.push(esc(e.symbol));
  if (e.quantity !== null && e.quantity !== undefined) bits.push(`${esc(qty(e.quantity))} sh`);
  if (e.price !== null && e.price !== undefined) bits.push(`@ ${esc(money(e.price))}`);
  if (e.amount !== null && e.amount !== undefined) bits.push(esc(money(e.amount)));
  return `<li class="${e.voided ? "voided" : ""}" data-id="${e.id}">
    <div class="line"><b>${esc(e.entry_type)}</b> <span class="muted">${esc(e.trade_date)}</span>
      ${e.voided ? `<span class="badge mute">voided</span>` : ""}</div>
    <div>${bits.join(" · ") || na("no amount")}</div>
    ${e.note ? `<div class="muted small">${esc(e.note)}</div>` : ""}
    ${e.voided ? "" : `<div class="void-area"><button class="btn small" data-void="${e.id}">Void</button></div>`}
  </li>`;
}

export function mountLedger(el) {
  let alive = true;
  el.innerHTML = `
    <section class="card"><h2>Add entry</h2>
      <form id="add" class="form">
        <div class="field"><label for="f-type">Type</label>
          <select id="f-type">${Object.keys(FIELDS_BY_TYPE).map((t) => `<option>${t}</option>`).join("")}</select></div>
        ${field("f-date", "Trade date", `type="date" required max="${todayPkt()}"`, todayPkt())}
        <div id="dyn"></div>
        ${field("f-note", "Note (optional)", 'maxlength="500"')}
        <button class="btn primary" type="submit">Add entry</button>
        <p id="add-msg" class="err" role="alert" hidden></p>
      </form></section>
    <section class="card"><h2>Entries</h2><div id="list" class="muted">Loading…</div></section>`;
  const dyn = el.querySelector("#dyn");
  const type = el.querySelector("#f-type");
  const msg = el.querySelector("#add-msg");
  type.value = "BUY";

  function drawFields() {
    dyn.innerHTML = FIELDS_BY_TYPE[type.value].map((k) =>
      field(`f-${k}`, LABELS[k] + (k === "amount" && type.value === "ADJUSTMENT" ? " (signed)" : ""),
        k === "symbol" ? 'autocapitalize="characters" maxlength="10" required'
          : `inputmode="decimal" ${["fees", "tax_withheld"].includes(k) ? "" : "required"}`)).join("");
  }
  drawFields();
  type.addEventListener("change", drawFields);

  async function loadList() {
    const box = el.querySelector("#list");
    try {
      const d = await api("/api/ledger");
      if (!alive) return;
      const rows = [...d.entries].sort((a, b) => (a.trade_date < b.trade_date ? 1 : a.trade_date > b.trade_date ? -1 : b.id - a.id));
      box.classList.remove("muted");
      box.innerHTML = rows.length ? `<ul class="list">${rows.map(entryRow).join("")}</ul>` : `<p class="muted">No entries yet.</p>`;
    } catch (e) {
      if (alive && e.status !== 401) box.innerHTML = `<p class="err">Could not load the ledger: ${esc(e.message)}</p>`;
    }
  }

  el.querySelector("#add").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    msg.hidden = true;
    const body = { entry_type: type.value, trade_date: el.querySelector("#f-date").value };
    for (const k of FIELDS_BY_TYPE[type.value]) {
      const v = el.querySelector(`#f-${k}`).value.trim();
      if (v !== "") body[k] = k === "symbol" ? v.toUpperCase() : v; // decimals stay strings
    }
    const note = el.querySelector("#f-note").value.trim();
    if (note) body.note = note;
    const btn = ev.target.querySelector("button[type=submit]");
    btn.disabled = true;
    try {
      await api("/api/ledger", { method: "POST", body });
      ev.target.reset();
      type.value = "BUY";
      drawFields();
      el.querySelector("#f-date").value = todayPkt();
      await loadList();
    } catch (e) {
      if (e.status !== 401) { msg.textContent = e.message; msg.hidden = false; }
    } finally { btn.disabled = false; }
  });

  el.addEventListener("click", async (ev) => {
    const vb = ev.target.closest("[data-void]");
    if (vb) {
      const area = vb.closest(".void-area");
      area.innerHTML = `<label class="sr" for="vr-${vb.dataset.void}">Reason</label>
        <input id="vr-${vb.dataset.void}" placeholder="Reason for voiding" maxlength="500">
        <button class="btn small danger" data-void-ok="${vb.dataset.void}">Confirm void</button>
        <button class="btn small" data-void-cancel>Cancel</button><p class="err small" hidden></p>`;
      area.querySelector("input").focus();
      return;
    }
    if (ev.target.closest("[data-void-cancel]")) { loadList(); return; }
    const ok = ev.target.closest("[data-void-ok]");
    if (ok) {
      const area = ok.closest(".void-area");
      const reason = area.querySelector("input").value.trim();
      const err = area.querySelector("p.err");
      if (!reason) { err.textContent = "A reason is required."; err.hidden = false; return; }
      ok.disabled = true;
      try {
        await api(`/api/ledger/${ok.dataset.voidOk}/void`, { method: "POST", body: { reason } });
        await loadList();
      } catch (e) {
        ok.disabled = false;
        if (e.status !== 401) { err.textContent = e.message; err.hidden = false; }
      }
    }
  });

  loadList();
  return () => { alive = false; };
}

// ---------------------------------------------------------------- opening balance
function holdingInputs(prefix, h, i) {
  return `<div class="hrow" data-i="${i}">
    ${field(`${prefix}-s${i}`, "Symbol", 'autocapitalize="characters" maxlength="10"', h.symbol)}
    ${field(`${prefix}-q${i}`, "Shares", 'inputmode="decimal"', h.shares)}
    ${field(`${prefix}-c${i}`, "Avg cost", 'inputmode="decimal"', h.avg_cost)}
    <button type="button" class="btn small" data-rm="${i}" aria-label="Remove row">Remove</button>
  </div>`;
}

function readHoldings(el, prefix) {
  const out = [];
  el.querySelectorAll(".hrow").forEach((row) => {
    const i = row.dataset.i;
    const symbol = el.querySelector(`#${prefix}-s${i}`).value.trim().toUpperCase();
    const shares = el.querySelector(`#${prefix}-q${i}`).value.trim();
    const avg_cost = el.querySelector(`#${prefix}-c${i}`).value.trim();
    if (symbol || shares || avg_cost) out.push({ symbol, shares, avg_cost });
  });
  return out;
}

function holdingsEditor(el, box, prefix, rows) {
  let seq = 0;
  const draw = (list) => {
    box.innerHTML = list.map((h) => holdingInputs(prefix, h, seq++)).join("") +
      `<button type="button" class="btn small" data-add-row>Add holding</button>`;
  };
  draw(rows);
  box.addEventListener("click", (ev) => {
    if (ev.target.closest("[data-add-row]")) {
      const cur = readHoldings(box, prefix); cur.push({ symbol: "", shares: "", avg_cost: "" }); draw(cur);
    }
    const rm = ev.target.closest("[data-rm]");
    if (rm) { rm.closest(".hrow").remove(); }
  });
}

export function mountOpening(el) {
  let alive = true;
  el.innerHTML = `<section class="card"><h2>Starting position</h2><div id="body" class="muted">Loading the draft…</div></section>`;
  const body = el.querySelector("#body");
  api("/api/ledger/opening-draft").then((d) => {
    if (!alive) return;
    body.classList.remove("muted");
    body.innerHTML = `
      <p class="muted">Draft source: ${esc(d.source)}. Check every number against KTrade, edit what is wrong, then confirm. This can only be recorded once.</p>
      ${(d.warnings || []).map((w) => `<div class="banner warn">${esc(w)}</div>`).join("")}
      <form id="open" class="form">
        ${field("o-date", "Opening date", `type="date" required max="${todayPkt()}"`, todayPkt())}
        ${field("o-cash", "Cash (Rs)" + (d.cash === null ? " — draft unavailable, enter from KTrade" : ""), 'inputmode="decimal" required', d.cash ?? "")}
        <h3>Holdings</h3><div id="hold"></div>
        <label class="check"><input type="checkbox" id="o-ok" required> I checked these numbers against KTrade</label>
        <button class="btn primary" type="submit">Confirm opening balance</button>
        <p id="o-msg" class="err" role="alert" hidden></p>
      </form>`;
    holdingsEditor(body, body.querySelector("#hold"), "o", d.holdings || []);
    body.querySelector("#open").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const msg = body.querySelector("#o-msg"); msg.hidden = true;
      const holdings = readHoldings(body, "o");
      if (holdings.some((h) => !h.symbol || !h.shares || !h.avg_cost)) {
        msg.textContent = "Every holding row needs a symbol, shares and average cost."; msg.hidden = false; return;
      }
      const btn = ev.target.querySelector("button[type=submit]"); btn.disabled = true;
      try {
        await api("/api/ledger/opening", { method: "POST", body: { cash: body.querySelector("#o-cash").value.trim(), holdings, trade_date: body.querySelector("#o-date").value } });
        body.innerHTML = `<div class="banner ok">Opening balance recorded. See the Portfolio tab.</div>`;
      } catch (e) {
        btn.disabled = false;
        if (e.status !== 401) { msg.textContent = e.message; msg.hidden = false; }
      }
    });
  }).catch((e) => {
    if (alive && e.status !== 401) body.innerHTML = `<p class="err">Could not load the draft: ${esc(e.message)}</p>`;
  });
  return () => { alive = false; };
}

// ---------------------------------------------------------------- reconcile
export function mountReconcile(el) {
  el.innerHTML = `<section class="card"><h2>Your KTrade figures</h2>
    <p class="muted">Type what KTrade shows right now; the app compares it with the ledger.</p>
    <form id="rec" class="form">
      ${field("r-cash", "KTrade cash (Rs)", 'inputmode="decimal" required')}
      <h3>Holdings</h3><div id="hold"></div>
      <button class="btn primary" type="submit">Compare</button>
      <p id="r-msg" class="err" role="alert" hidden></p>
    </form><div id="result"></div></section>`;
  holdingsEditor(el, el.querySelector("#hold"), "r", [{ symbol: "", shares: "", avg_cost: "" }]);
  el.querySelector("#rec").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const msg = el.querySelector("#r-msg"); msg.hidden = true;
    const holdings = readHoldings(el, "r");
    if (holdings.some((h) => !h.symbol || !h.shares || !h.avg_cost)) {
      msg.textContent = "Every holding row needs a symbol, shares and average cost."; msg.hidden = false; return;
    }
    try {
      const r = await api("/api/reconcile", { method: "POST", body: { cash: el.querySelector("#r-cash").value.trim(), holdings } });
      const rows = r.symbols.map((s) => `<tr class="${s.match ? "" : "mismatch"}">
        <td>${esc(s.symbol)}</td>
        <td>${esc(qty(s.app_shares))} / ${esc(qty(s.ktrade_shares))}</td>
        <td>${s.app_avg_cost === null ? na("not in app") : esc(money(s.app_avg_cost))} / ${s.ktrade_avg_cost === null ? na("not in KTrade") : esc(money(s.ktrade_avg_cost))}</td>
        <td>${s.match ? "match" : "MISMATCH"}${s.note ? `<br><small>${esc(s.note)}</small>` : ""}</td></tr>`).join("");
      el.querySelector("#result").innerHTML = `
        <div class="banner ${r.all_match ? "ok" : "bad"}">${r.all_match ? "Everything matches." : "Mismatches found."}</div>
        <p>Cash difference (app minus KTrade): <b>${esc(money(r.cash_diff, { sign: true }))}</b></p>
        <div class="tablewrap"><table><thead><tr><th>Symbol</th><th>Shares app / KT</th><th>Avg cost app / KT</th><th>Result</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    } catch (e) {
      if (e.status !== 401) { msg.textContent = e.message; msg.hidden = false; }
    }
  });
  return () => {};
}
