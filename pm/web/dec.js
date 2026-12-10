// Exact decimal helpers on the server's decimal strings (BigInt, 8 places). Used for derived
// display figures (sector weights, day %), so no money figure ever passes through a float.
const S = 8;
const F = 10n ** BigInt(S);
const NUM = /^([+-]?)(\d+)(?:\.(\d+))?$/;

export function big(str) {
  const m = NUM.exec(String(str ?? "").trim());
  if (!m) return null;
  const v = BigInt(m[2]) * F + BigInt((m[3] || "").slice(0, S).padEnd(S, "0"));
  return m[1] === "-" ? -v : v;
}

export function str(b) {
  if (b === null || b === undefined) return null;
  const neg = b < 0n;
  const a = neg ? -b : b;
  return `${neg ? "-" : ""}${a / F}.${(a % F).toString().padStart(S, "0")}`;
}

export function sum(list) {
  let t = 0n;
  for (const s of list) { const b = big(s); if (b === null) return null; t += b; }
  return str(t);
}

export function sub(a, b) {
  const A = big(a), B = big(b);
  return A === null || B === null ? null : str(A - B);
}

// a / b * 100, or null when b is zero or unreadable
export function pctOf(a, b) {
  const A = big(a), B = big(b);
  if (A === null || B === null || B === 0n) return null;
  return str((A * 100n * F) / B);
}

export function cmp(a, b) {
  const A = big(a) ?? 0n, B = big(b) ?? 0n;
  return A < B ? -1 : A > B ? 1 : 0;
}

// for visuals only (bar widths, chart coordinates)
export function num(s) { const n = Number(s); return Number.isFinite(n) ? n : 0; }
