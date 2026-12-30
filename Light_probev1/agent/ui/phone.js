/* The page on the phone: calls to Python go to phone_server.py, plus the "Screen" page (the game, live, and touching it).
   Loaded before the page's own script, which then works as in the window. */
(() => {
const $ = id => document.getElementById(id), root = document.documentElement;
const sleep = ms => new Promise(r => setTimeout(r, ms));
root.classList.add("phone");
document.querySelector(".view").append($("pg-live"));

/* ---------- calls ---------- */
const post = (path, data) => fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)});
let fails = 0;
function net(ok) { fails = ok ? 0 : fails + 1; root.classList.toggle("offline", fails >= 2) }
async function api(name, args) {
  let r;
  try { r = await post("/api/" + name, args) } catch (e) { net(false); if (name === "poll" || name === "ui_error") return null; throw e }
  net(true);
  if (r.status === 401) { location.reload(); return null }             // new key on the PC: enter again
  const j = await r.json();
  if (!r.ok) throw new Error(j && j.error || "HTTP " + r.status);
  if (name === "poll" && j) { last = j; info() }
  return j;
}
window.pywebview = {api: new Proxy({}, {get: (_, name) => typeof name !== "string" || name === "then" ? undefined : (...args) => api(name, args)})};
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
  $("lv-after").disabled = !r.running; $("lv-after").setAttribute("aria-pressed", !!r.stop_after);
}
$("lv-go").addEventListener("click", () => $("go").click());
$("lv-after").addEventListener("click", async () => { const on = !(last && last.stop_after); await api("stop_after_match", [on]).catch(() => {}); say(on ? "The AI will stop after this match." : "The AI keeps playing after this match") });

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
      const r = await fetch(`/screen?after=${after}&q=${quality}`);
      if (r.status === 200) { const n = +r.headers.get("X-Number") || 0; number = Math.max(number, n); await draw(n, await r.blob()); note("") }
      else if (r.status === 204) asked = -1, number = drawn = 0;          // Light AI was started again: its numbers too
      else if (r.status === 401) { location.reload(); return }
      else if (r.status === 503) { const j = await r.json(); asked = -1; console.error("screen:", j.error); note("The game screen is not available: open MuMu on the PC"); await sleep(1500) }
    } catch (e) { asked = -1; note("No connection with the PC. Trying again…"); await sleep(1000) }
  }
}
for (let i = 0; i < LINES; i++) line();
setInterval(() => { text("lv-fps", watching() && shown ? shown + "/s" : ""); shown = 0 }, 1000);

/* ---------- touching the game ---------- */
let touchOn = false, held = null, queue = [], sending = false, before = 0;
$("lv-touch").addEventListener("click", () => { touchOn = !touchOn; $("lv-touch").setAttribute("aria-pressed", touchOn); $("lv-box").classList.toggle("touch", touchOn);
  say(!touchOn ? "Touch off: you only watch" : last && last.running ? "Touch on. The AI is playing too: your touches can get in its way" : "Touch on: tap the picture to touch the game", 3500) });
function where(e) {
  const b = pic.getBoundingClientRect();
  return [Math.min(1, Math.max(0, (e.clientX - b.left) / b.width)), Math.min(1, Math.max(0, (e.clientY - b.top) / b.height))].map(v => Math.round(v * 1e4) / 1e4);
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
    try { const r = await post("/touch", part); if (r.status === 403) { say("Touching the game is off on the PC: Setup & settings › Phone", 4000); if (touchOn) $("lv-touch").click(); queue = [] } }
    catch (_) { queue = []; held = null }                                                                             // the PC lifts the finger by itself
  }
  sending = false;
}
pic.addEventListener("pointerdown", e => { if (!touchOn || held) return; e.preventDefault(); try { pic.setPointerCapture(e.pointerId) } catch (_) {}
  held = {id: e.pointerId, xy: where(e)}; add("down", held.xy) });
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
  const c = e.target.closest(".scat"); if (c) c.scrollIntoView({inline: "center", block: "nearest", behavior: "smooth"}) });
})();
