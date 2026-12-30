/* Languages of the window. The page and Python keep writing English; this file shows it in the language chosen.
   One file per language in ui/lang/: "text" holds whole sentences, "rules" the ones with numbers or names inside
   ([regular expression, translation]; $1 = the part found as it is, {1} = that part translated too).
   A sentence without a translation stays in English, so nothing breaks when the page gets a new one. */
(() => {
const LANGS = window.LIGHT_LANGS = window.LIGHT_LANGS || {};
const ATTRS = ["title", "aria-label", "placeholder"];
let lang = "en", text = new Map(), rules = [];
const seen = new WeakMap();                 // text node or element -> what was written there in English

function tr(s) {
  if (lang === "en" || !s) return s;
  const [, before, key, after] = /^(\s*)([\s\S]*?)(\s*)$/.exec(s);
  if (!key) return s;
  if (text.has(key)) return before + text.get(key) + after;
  for (const [re, to] of rules) {
    const m = re.exec(key);
    if (m) return before + to.replace(/\$(\d)|\{(\d)\}/g, (_, raw, sub) => raw ? m[raw] ?? "" : tr(m[sub] ?? "")) + after;
  }
  return s;
}
/* the English behind what is shown now: ours if we wrote it, else what the page has just put there */
function source(owner, key, now) {
  const r = seen.get(owner)?.[key];
  return r && r.out === now ? r.en : now;
}
function show(owner, key, now, write) {
  const en = source(owner, key, now), out = tr(en);
  if (out === now) return;
  const all = seen.get(owner) || {};
  all[key] = {en, out};
  seen.set(owner, all);
  write(out);
}
const doText = n => show(n, "text", n.data, v => { n.data = v });
const doAttr = (e, a) => { if (e.hasAttribute(a)) show(e, a, e.getAttribute(a), v => e.setAttribute(a, v)) };
function walk(n) {
  if (n.nodeType === 3) return doText(n);
  if (n.nodeType !== 1 || n.tagName === "SCRIPT" || n.tagName === "STYLE" || n.translate === false) return;   // translate="no": names
  ATTRS.forEach(a => doAttr(n, a));
  n.childNodes.forEach(walk);
}
/* runs before the window is drawn again: the English text is never seen */
new MutationObserver(list => {
  if (lang === "en") return;
  for (const m of list) {
    if (m.type === "characterData") doText(m.target);
    else if (m.type === "attributes") doAttr(m.target, m.attributeName);
    else m.addedNodes.forEach(walk);
  }
}).observe(document.documentElement, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS});

window.I18N = {
  set(code) {
    const next = LANGS[code] ? code : "en";
    if (next === lang) return;
    lang = next;
    text = new Map(Object.entries(LANGS[lang]?.text || {}));
    rules = (LANGS[lang]?.rules || []).map(([re, to]) => [new RegExp(re), to]);
    document.documentElement.lang = lang;
    walk(document.body);
  },
  tr,
  /* English text or attribute of an element, whatever the language shown */
  textOf(e) {
    return [...e.childNodes].map(n => n.nodeType === 3 ? source(n, "text", n.data) : I18N.textOf(n)).join("");
  },
  attrOf(e, a) { return source(e, a, e.getAttribute(a) || "") },
};
})();
