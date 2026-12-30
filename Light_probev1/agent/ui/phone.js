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
  if (name === "poll" && j) { last = j; info(); keep(false) }
  if (name === "init" && j) setTimeout(restore);                       // once the page has drawn its first tab
  if (name === "copy_deck" && j && j.ok) await confirmCopy(j.without || []);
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

/* ---------- every tab has its link (#live, #settings/touch): reloading, coming back later or "back" find the same one ---------- */
const SUB = {settings: [".scat", "cat", "aria-selected"], history: ["#h-tabs button", "hview", "aria-pressed"], decks: ["#d-tabs button", "dview", "aria-pressed"]};
const pageTab = p => [...document.querySelectorAll(".pnav .nav")].find(b => b.dataset.p === p);
const subTabs = p => SUB[p] ? [...document.querySelectorAll(SUB[p][0])].filter(b => b.id !== "st-phone") : [];
function here() {
  const p = document.querySelector(".page.on").id.slice(3), on = subTabs(p).find(b => b.getAttribute(SUB[p][2]) === "true");
  return p + (on ? "/" + on.dataset[SUB[p][1]] : "");
}
function go(route) {
  const [p, k] = route.split("/"), b = pageTab(p);
  if (!b) return;
  if (here().split("/")[0] !== p) b.click();
  const s = subTabs(p).find(x => x.dataset[SUB[p][1]] === k);
  if (s && s.getAttribute(SUB[p][2]) !== "true") s.click();
}
const asked0 = location.hash.slice(1);
let start = pageTab(asked0.split("/")[0]) ? asked0 : "", restored = false;
try { start = start || localStorage.lightTab || "play" } catch (_) { start = start || "play" }
root.classList.toggle("wait", start.split("/")[0] !== "play");          // not a glimpse of the first tab before the right one
setTimeout(() => root.classList.remove("wait"), 4000);
function restore() { if (restored) return; go(start); restored = true; root.classList.remove("wait"); keep(false) }
function keep(isNew) {
  if (!restored) return;
  const r = here();
  if (r !== "live") endCopy();
  if (location.hash === "#" + r) return;
  history[isNew ? "pushState" : "replaceState"](null, "", "#" + r);
  try { localStorage.lightTab = r } catch (_) {}
}
document.addEventListener("click", e => { if (e.isTrusted && e.target.closest("button")) setTimeout(() => keep(true)) });
addEventListener("popstate", () => { go(location.hash.slice(1)); keep(false); try { localStorage.lightTab = here() } catch (_) {} });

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
  cups(r.trophies);
  $("lv-after").disabled = !r.running; $("lv-after").setAttribute("aria-pressed", !!r.stop_after);
}
/* trophies of the session, beside the picture: only Clash Royale gives them */
const signed = n => (n > 0 ? "+" : n < 0 ? "−" : "") + Math.abs(n), side = n => n > 0 ? "up" : n < 0 ? "down" : "";
function cups(t) {
  $("lv-cups").hidden = !t;
  if (!t) return;
  text("cu-now", t.now === null ? "—" : t.now); text("cu-net", signed(t.net)); $("cu-net").className = side(t.net);
  text("cu-start", t.start === null ? "" : t.start); $("cu-from").hidden = $("cu-net").hidden = t.start === null; $("cu-wait").hidden = t.start !== null;
  const rows = t.battles.map(n => n === null ? "?" : signed(n)).reverse(), k = rows.join();
  if ($("cu-list").dataset.k === k) return;
  $("cu-list").dataset.k = k;
  $("cu-list").replaceChildren(...rows.map((s, i) => { const li = document.createElement("li"); li.textContent = s; li.className = side(t.battles[t.battles.length - 1 - i]); return li }));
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
function setTouch(on) { touchOn = on; $("lv-touch").setAttribute("aria-pressed", on); $("lv-box").classList.toggle("touch", on) }
$("lv-touch").addEventListener("click", () => { setTouch(!touchOn); touchForCopy = false;
  say(!touchOn ? "Touch off: you only watch" : last && last.running ? "Touch on. The AI is playing too: your touches can get in its way" : "Touch on: tap the picture to touch the game", 3500) });
function where(e) {
  const b = pic.getBoundingClientRect(), s = Math.min(b.width / pic.width, b.height / pic.height), w = pic.width * s, h = pic.height * s;     // without the black edges
  return [(e.clientX - b.left - (b.width - w) / 2) / w, (e.clientY - b.top - (b.height - h) / 2) / h].map(v => Math.min(1, Math.max(0, v))).map(v => Math.round(v * 1e4) / 1e4);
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

/* ---------- a deck was sent: the game asks to confirm it, so show the game, ready to be touched ---------- */
let touchForCopy = false;
async function confirmCopy(without) {
  const may = await post("/touch", []).then(r => r.status !== 403, () => true), names = without.join(", ");
  text("lv-copy-t", may ? "Deck sent: one tap left" : "Touching the game is off: confirm it on the PC");
  text("lv-copy-no", !names ? "" : without.length > 1 ? `Without ${names}: you don't have them, their places stay empty` : `Without ${names}: you don't have it, its place stays empty`);
  go("live"); keep(true);
  $("lv-copy").hidden = false;
  if (may && !touchOn) { setTouch(true); touchForCopy = true }
  setTimeout(() => $("toast").classList.remove("on"));                 // says the same, over the game
}
function endCopy() { $("lv-copy").hidden = true; if (touchForCopy) { touchForCopy = false; setTouch(false) } }
$("lv-copy-ok").addEventListener("click", endCopy);

/* ---------- full screen ---------- */
function full(on) { root.classList.toggle("lvfull", on); const d = document;
  try { if (on && root.requestFullscreen) root.requestFullscreen().catch(() => {}); else if (!on && d.fullscreenElement) d.exitFullscreen() } catch (_) {} }
$("lv-full").addEventListener("click", () => full(!root.classList.contains("lvfull")));
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) root.classList.remove("lvfull") });
document.addEventListener("click", e => { const b = e.target.closest(".nav"); if (b && b.dataset.p !== "live") full(false);
  const c = e.target.closest(".scat"); if (c) c.scrollIntoView({inline: "center", block: "nearest", behavior: "smooth"}) });
})();
