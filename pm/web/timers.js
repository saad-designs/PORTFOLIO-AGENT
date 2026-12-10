// Named timers. stopAll() is called on any 401 so nothing keeps polling behind the login screen.
const handles = new Map();

export function every(name, fn, ms) {
  stop(name);
  handles.set(name, { id: setInterval(fn, ms), kind: "i" });
}

export function after(name, fn, ms) {
  stop(name);
  handles.set(name, { id: setTimeout(() => { handles.delete(name); fn(); }, ms), kind: "t" });
}

export function stop(name) {
  const h = handles.get(name);
  if (!h) return;
  (h.kind === "i" ? clearInterval : clearTimeout)(h.id);
  handles.delete(name);
}

export function stopPrefix(prefix) {
  for (const name of [...handles.keys()]) if (name.startsWith(prefix)) stop(name);
}

export function stopAll() {
  for (const name of [...handles.keys()]) stop(name);
}
