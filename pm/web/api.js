// The single fetch wrapper. Every server call goes through api().
// A 401 (from anything except the login call itself) flips authRequired, stops every timer,
// asks the app to show the login screen ONCE, and rejects. While authRequired is set, api()
// refuses to touch the network (except login), so nothing can loop against a dead session.
import { stopAll } from "./timers.js";

let authRequired = false;
let epoch = 0; // bumped on each successful login; a stale 401 from before it is ignored
let authHandler = () => {};

export function isAuthRequired() { return authRequired; }
export function onAuthRequired(fn) { authHandler = fn; }
export function requireLogin() {
  if (authRequired) return;
  authRequired = true;
  stopAll();
  authHandler();
}
export function markAuthenticated() { authRequired = false; epoch += 1; }

export class ApiError extends Error {
  constructor(status, detail, message) {
    super(message || detail || `HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

function describe(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => (d && d.msg ? `${(d.loc || []).slice(1).join(".")}: ${d.msg}` : String(d))).join("; ");
  }
  return detail ? JSON.stringify(detail) : "";
}

export async function api(path, { method = "GET", body } = {}) {
  const isLogin = path === "/api/login";
  if (authRequired && !isLogin) throw new ApiError(401, "login_required", "Login required");
  const myEpoch = epoch;
  let res;
  try {
    res = await fetch(path, {
      method,
      credentials: "same-origin",
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    throw new ApiError(0, "network", "Can't reach the server");
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON body */ }
  if (res.status === 401 && !isLogin) {
    if (myEpoch === epoch && !authRequired) {
      authRequired = true;
      stopAll();
      authHandler();
    }
    throw new ApiError(401, "login_required", "Login required");
  }
  if (!res.ok) {
    const detail = describe(data && data.detail) || res.statusText;
    throw new ApiError(res.status, detail, detail);
  }
  return data;
}
