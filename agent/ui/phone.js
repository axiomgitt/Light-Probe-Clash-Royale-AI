/* The page on the phone: calls to Python go to phone_server.py, plus the "Screen" page (the game, live, and touching it).
   Loaded before the page's own script, which then works as in the window. */
(() => {
const $ = id => document.getElementById(id), root = document.documentElement;
const sleep = ms => new Promise(r => setTimeout(r, ms));
root.classList.add("phone");
/* the code scanned again while already in: the key must not stay in the address, nor in the history */
const noKey = () => { if (location.hash) history.replaceState(null, "", "/") };
noKey(); addEventListener("hashchange", noKey);
document.querySelector(".view").append($("pg-live"));
/* a wide screen (tablet, laptop) keeps the side menu of the window: the Screen page needs its button there too */
{ const b = document.querySelector('.pnav .nav[data-p="live"]').cloneNode(true), first = document.querySelector('.side .nav[data-p="play"]'); if (first) first.after(b) }

/* ---------- calls ---------- */
/* a time limit: a Wi-Fi that went away without a word must show "No connection", not figures that stand still */
const post = (path, data, ms) => fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  signal: ms && AbortSignal.timeout ? AbortSignal.timeout(ms) : undefined});
let fails = 0;
function net(ok) { fails = ok ? 0 : fails + 1; root.classList.toggle("offline", fails >= 2) }
async function api(name, args) {
  let r;
  try { r = await post("/api/" + name, args, name === "poll" ? 8000 : 0) } catch (e) { net(false); if (name === "poll" || name === "ui_error") return null; throw e }
  net(true);
  if (r.status === 401) { location.reload(); return null }             // new key on the PC: enter again
  const j = await r.json();
  if (!r.ok) throw new Error(j && j.error || "HTTP " + r.status);
  if (name === "poll" && j) { last = j; info() }
  if (j && j.phone_may_set) pcOnly(new Set(j.phone_may_set));
  return j;
}
/* settings that stay with the PC (gems, sharing, how Light AI reaches MuMu...): not shown here, and the PC refuses them anyway */
function pcOnly(ok) {
  const hide = e => (e.closest(".tg,.st") || e).classList.add("pconly"), shown = e => !e.classList.contains("pconly");
  document.querySelectorAll("[data-sw],[data-num],[data-txt],[data-segk]").forEach(e => {
    if (!ok.has(e.dataset.sw || e.dataset.num || e.dataset.txt || e.dataset.segk)) hide(e) });
  for (const id of ["em-test", "r-test"]) if ($(id)) hide($(id));     // they use MuMu or the PC
  /* a box with nothing left in it, then a category with no box left, go too (no ":has()" needed) */
  document.querySelectorAll(".spanel .box").forEach(b => { const rows = [...b.querySelectorAll(".tg")];
    if (rows.length && !rows.some(shown)) b.classList.add("pconly") });
  document.querySelectorAll(".scat").forEach(t => { const p = $("sp-" + t.dataset.cat);
    if (p && p.querySelector(".box") && ![...p.querySelectorAll(".box")].some(shown)) t.classList.add("pconly") });
}
/* the calls a phone may make (READ and ACT of phone_server.py); every other one is for the PC's window and does nothing here */
const CALLS = new Set(["init", "poll", "settings", "models", "history", "ui_error", "set_world", "set_cfg", "select_model", "toggle_ai", "stop_after_match"]);
window.pywebview = {api: new Proxy({}, {get: (_, name) => CALLS.has(name) ? (...args) => api(name, args) : undefined})};
/* no certificate at home: the browser hides its clipboard there */
if (!navigator.clipboard) Object.defineProperty(navigator, "clipboard", {value: {writeText: async t => {
  const a = document.createElement("textarea"); a.value = t; a.style.cssText = "position:fixed;opacity:0"; document.body.append(a); a.select();
  const ok = document.execCommand("copy"); a.remove(); if (!ok) throw new Error("copy")}}});
let toastT = 0;
function say(t, ms = 2500) { const e = $("toast"); e.textContent = t; e.classList.add("on"); clearTimeout(toastT); toastT = setTimeout(() => e.classList.remove("on"), ms) }
function text(id, t) { const e = $(id); if (e.dataset.t !== t) { e.dataset.t = t; e.textContent = t } }

/* ---------- figures over the game ---------- */
let last = null;
function info() {
  const r = last, v = r.live, w = root.dataset.world === "nr" ? "Null's Royale" : "Clash Royale";
  text("lv-state", r.running ? r.starting ? "Preparing…" : v ? "Live" : "Waiting for match" : "Idle");
  $("lv-state").classList.toggle("on", !!(r.running && v));
  text("lv-score", v ? v.crowns[0] + " – " + v.crowns[1] : w);
  text("lv-clock", v ? Math.floor(v.left / 60) + ":" + String(v.left % 60).padStart(2, "0") : "");
  $("lv-clock").classList.toggle("ot", !!(v && v.overtime));
  text("lv-ex0", v ? (+r.neural.elixir || 0).toFixed(1) : ""); text("lv-ex1", v ? v.enemy.elixir.toFixed(1) : "");
  text("lv-go", r.running ? "STOP" : "PLAY");
  $("lv-after").disabled = !(r.running && v); $("lv-after").setAttribute("aria-pressed", !!r.stop_after);
}
$("lv-go").addEventListener("click", () => $("go").click());
$("lv-after").addEventListener("click", async () => { const on = !(last && last.stop_after), r = await api("stop_after_match", [on]).catch(() => null);
  say(!(r && r.ok) ? "Only during a match" : on ? "The AI will stop after this match." : "The AI keeps playing after this match") });

/* ---------- pictures ---------- */
const pic = $("lv-pic"), pen = pic.getContext("2d", {alpha: false});
const QS = {fast: "Fast", normal: "Normal", sharp: "Sharp"};
let quality = "normal", number = 0, asked = -1, drawn = 0, shown = 0;
try { quality = QS[localStorage.lightQuality] ? localStorage.lightQuality : "normal" } catch (_) {}
text("lv-qt", QS[quality]);
$("lv-q").addEventListener("click", () => { const k = Object.keys(QS); quality = k[(k.indexOf(quality) + 1) % 3]; text("lv-qt", QS[quality]); try { localStorage.lightQuality = quality } catch (_) {}
  say({fast: "Fast picture: for slow networks", normal: "Normal picture", sharp: "Sharp picture: uses more data"}[quality]) });
const watching = () => $("pg-live").classList.contains("on") && !document.hidden;
function note(t) { text("lv-msg", t); $("lv-msg").hidden = !t }
async function draw(n, blob) {
  const im = await createImageBitmap(blob);
  if (n < drawn) return im.close();                                   // a newer one was faster
  drawn = n; shown++;
  if (pic.width !== im.width || pic.height !== im.height) { pic.width = im.width; pic.height = im.height }
  pen.drawImage(im, 0, 0); im.close();
}
/* several requests at a time, each for the picture after the other's: waiting for the network does not cost pictures,
   and on a slow network never more than LINES of them are on their way (no growing delay) */
const LINES = 4;
async function line() {
  for (;;) {
    if (!watching()) { await sleep(200); continue }
    const after = asked = Math.max(number, asked + 1);
    try {
      const r = await fetch(`/screen?after=${after}&q=${quality}`, {signal: AbortSignal.timeout ? AbortSignal.timeout(12000) : undefined});
      if (r.status === 200) { const n = +r.headers.get("X-Number") || 0; number = Math.max(number, n); await draw(n, await r.blob()); note("") }
      else if (r.status === 204) asked = -1, number = drawn = 0;          // Light AI was started again: its numbers too
      else if (r.status === 401) { location.reload(); return }
      else if (r.status === 503) { const j = await r.json(); asked = -1; console.error("screen:", j.error); note("The game screen is not available: open MuMu on the computer"); await sleep(1500) }
    } catch (e) { asked = -1; note("No connection with the computer. Trying again…"); await sleep(1000) }
  }
}
for (let i = 0; i < LINES; i++) line();
setInterval(() => { text("lv-fps", watching() && shown ? shown + "/s" : ""); shown = 0 }, 1000);

/* ---------- touching the game ---------- */
let touchOn = false, held = null, queue = [], sending = false, before = 0;
$("lv-touch").addEventListener("click", () => { touchOn = !touchOn; $("lv-touch").setAttribute("aria-pressed", touchOn); $("lv-box").classList.toggle("touch", touchOn);
  say(!touchOn ? "Touch off: you only watch" : last && last.running ? "Touch on. During a battle of the AI your touches are not sent" : "Touch on: tap the picture to touch the game", 3500) });
function where(e) {
  /* the picture keeps its shape inside its box: on a very long phone there are black bands, which are not the game */
  const b = pic.getBoundingClientRect(), shape = pic.width / pic.height;
  let x0 = b.left, y0 = b.top, w = b.width, h = b.height;
  if (w / h > shape) { x0 += (w - h * shape) / 2; w = h * shape } else { y0 += (h - w / shape) / 2; h = w / shape }
  if (e.type === "pointerdown" && (e.clientX < x0 || e.clientX > x0 + w || e.clientY < y0 || e.clientY > y0 + h)) return null;      // a black band: not the game
  return [Math.min(1, Math.max(0, (e.clientX - x0) / w)), Math.min(1, Math.max(0, (e.clientY - y0) / h))].map(v => Math.round(v * 1e4) / 1e4);
}
function add(kind, xy) {
  const now = performance.now(), ms = kind === "down" ? 0 : Math.min(200, Math.round(now - before)), end = queue[queue.length - 1];
  before = now;
  if (kind === "move" && end && end[0] === "move" && queue.length > 12) { end[1] = xy[0]; end[2] = xy[1] }        // slow network: only the latest place counts
  else queue.push([kind, ...xy, ms]);
  send();
}
async function send() {
  if (sending) return;
  sending = true;
  while (queue.length) {
    const part = queue.splice(0, 100);
    try { const r = await post("/touch", part, 3000);                     // a touch that arrives seconds late is worse than one that is lost
      if (r.status === 403) { say("Touching the game is off on the computer: Setup & settings › Phone", 4000); if (touchOn) $("lv-touch").click(); queue = []; held = null }
      else if (r.status === 409) { say("The AI is in a battle: you can touch the game between two battles", 3500); queue = []; held = null } }
    catch (_) { queue = []; held = null }                                                                             // the PC lifts the finger by itself
  }
  sending = false;
}
pic.addEventListener("pointerdown", e => { if (!touchOn || held) return; const xy = where(e); if (!xy) return; e.preventDefault(); try { pic.setPointerCapture(e.pointerId) } catch (_) {}
  held = {id: e.pointerId, xy}; add("down", held.xy) });
pic.addEventListener("pointermove", e => { if (!held || e.pointerId !== held.id) return; held.xy = where(e); add("move", held.xy) });
for (const k of ["pointerup", "pointercancel", "lostpointercapture"]) pic.addEventListener(k, e => { if (!held || e.pointerId !== held.id) return; const xy = held.xy; held = null; add("up", xy) });
setInterval(() => { if (held && performance.now() - before > 400) add("move", held.xy) }, 200);                        // still holding
document.addEventListener("visibilitychange", () => { if (document.hidden && held) { const xy = held.xy; held = null; add("up", xy) } });

/* ---------- full screen ---------- */
function full(on) { root.classList.toggle("lvfull", on); const d = document;
  try { if (on && root.requestFullscreen) root.requestFullscreen().catch(() => {}); else if (!on && d.fullscreenElement) d.exitFullscreen() } catch (_) {} }
$("lv-full").addEventListener("click", () => full(!root.classList.contains("lvfull")));
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) root.classList.remove("lvfull") });
document.addEventListener("click", e => { const b = e.target.closest(".nav"); if (b && b.dataset.p !== "live") full(false);
  if (b && b.dataset.p === "live") setTimeout(() => { const c = $("cp"); if (c) c.textContent = "Screen" }, 0);      // the page's own names do not know this one
  const c = e.target.closest(".scat"); if (c) c.scrollIntoView({inline: "center", block: "nearest", behavior: "smooth"}) });
})();
