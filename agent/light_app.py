"""Light AI — desktop launcher (pywebview front-end).

The window shows agent/ui/index.html (Edge WebView2). All game / probe / bridge logic
is reused from light_launcher.py; this file only exposes it to the page through a small
JS API. The page polls `poll()` once a second (paused while minimised), so the
UI never blocks the AI process and costs almost nothing when idle.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import functools
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)

# A windowed .exe has no console: give Python somewhere to write, and keep a crash log.
_CRASH_LOG = None


def _setup_crash_log(agent_dir: Path) -> None:
    global _CRASH_LOG
    try:
        _CRASH_LOG = open(agent_dir / "light_app.log", "a", encoding="utf-8", buffering=1)
    except Exception:
        _CRASH_LOG = open(os.devnull, "w")
    if sys.stdout is None:
        sys.stdout = _CRASH_LOG
    if sys.stderr is None:
        sys.stderr = _CRASH_LOG

    def _hook(exc_type, exc, tb):
        _crash_write("".join(traceback.format_exception(exc_type, exc, tb)))
    sys.excepthook = _hook
    threading.excepthook = lambda a: _hook(a.exc_type, a.exc_value, a.exc_traceback)


def _crash_write(text: str) -> None:
    try:
        if _CRASH_LOG is not None:
            _CRASH_LOG.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text.rstrip()}\n")
    except Exception:
        pass


import light_launcher as L  # noqa: E402
import model_catalog as MC  # noqa: E402
import emotes as EM  # noqa: E402
import session_rules as SR  # noqa: E402
import setup_check as SC  # noqa: E402
import golemsmash_rules  # noqa: E402
import gpu_pack as GP  # noqa: E402
import dml_pack as DP  # noqa: E402
import online_count  # noqa: E402
import phone_firewall as PF  # noqa: E402
import phone_server as PS  # noqa: E402
import telemetry_uploader  # noqa: E402
import updater as UP  # noqa: E402


# ---------------------------------------------------------------------------
# Paths: when packaged as an .exe, the project lives next to the .exe, not in
# the PyInstaller temp folder. Re-point every path constant of light_launcher.
# ---------------------------------------------------------------------------
def _find_agent_dir() -> Path:
    if not FROZEN:
        return Path(__file__).resolve().parent
    start = Path(sys.executable).resolve().parent
    for d in (start, *start.parents):
        for cand in (d, d / "agent"):
            if (cand / "light_bridge.py").is_file():
                return cand
    return start


AGENT_DIR = _find_agent_dir()
_setup_crash_log(AGENT_DIR)
UI_DIR = (Path(sys._MEIPASS) if FROZEN else AGENT_DIR) / "ui"  # type: ignore[attr-defined]
if FROZEN:
    L.AGENT_DIR = AGENT_DIR
    L.SONDE_DIR = AGENT_DIR.parent
    L.MODELE_DIR = L.SONDE_DIR / "modele"
    L.NULLS_MODEL_DIR = L.MODELE_DIR
    L.RUNS_DIR = AGENT_DIR / "runs"
    L.BRIDGE_SCRIPT = AGENT_DIR / "light_bridge.py"
    L.PREFS_PATH = AGENT_DIR / "launcher_prefs.json"
    L.PYTHON_EXE = L.find_python(L.SONDE_DIR, L.SONDE_DIR / "runtime" / "python.exe")
    L.FIRSTLIGHT_ROOT = str(L.SONDE_DIR)
    L.ADB_EXE = L.SONDE_DIR / "outils" / "adb" / "adb.exe"
    L.NULLS_PROBE_PATH = L.SONDE_DIR / "probe" / "out" / "libcrprobe.so"
    L.NULLS_READER_PATH = L.SONDE_DIR / "probe" / "out" / "nulls_reader"
    L.NULLS_FRIDA_SERVER = L.SONDE_DIR / "outils" / "frida" / "frida-server"
    L.NULLS_FRIDA_PY = L.SONDE_DIR / "outils" / "frida_env" / "Scripts" / "python.exe"
    L.NULLS_INJECT_JS = AGENT_DIR / "nulls_inject.js"
    SR.OCR_SCRIPT = AGENT_DIR / "ocr_words.ps1"       # the .exe holds the Python code, not this script

# ---------------------------------------------------------------------------
# Match history: deck of each result (with evolutions / heroes) and game mode
# ---------------------------------------------------------------------------
_FORM_PREFIX = {1: "Evo ", 2: "Hero "}


@functools.lru_cache(maxsize=None)
def _card_label(card_id: int) -> str:
    try:
        import live_view
        import name_maps
        data = Path(L.SONDE_DIR) / "native_runner" / "data" / "competitive"  # exe : dossier du projet
        if name_maps.DATA != data:
            name_maps.DATA = data
            name_maps._tables.cache_clear()
        return live_view.pretty(name_maps.card_name(card_id) or card_id)
    except Exception:
        return str(card_id)


def _deck_cards(ids, forms) -> list[dict]:
    """[{id, name, form}] for a result's deck. Results older than the deck forms keep form 0."""
    out = []
    for i, cid in enumerate(ids or ()):
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            continue
        form = 0
        if forms and i < len(forms):
            try:
                form = int(forms[i] or 0)
            except (TypeError, ValueError):
                form = 0
        out.append({"id": cid, "form": form, "name": _FORM_PREFIX.get(form, "") + _card_label(cid)})
    return out


def _my_crowns(raw, owner, d=None):
    """result.json "crowns" = [crowns[owner], crowns[1-owner]] with the game's crowns array seen from the
    local player (index 0 = mine). So owner 0 stores [mine, theirs] and owner 1 stores [theirs, mine]
    (checked against "won" on 163 results). Returns [mine, theirs].
    Newer results say "mine_first", and Rootless ones always were."""
    try:
        a, b = int(raw[0]), int(raw[1])
    except (TypeError, ValueError, IndexError):
        return None
    d = d or {}
    mine_first = d.get("crowns_order") == "mine_first" or str(d.get("attestation_digest") or "").startswith("rootless:")
    return [b, a] if owner == 1 and not mine_first else [a, b]


_MODE_NAMES = {"ladder": "Trophy Road", "pathoflegend": "Path of Legends", "ranked": "Path of Legends",
               "kingspath": "King's Path", "kings_path": "King's Path", "kingpath": "King's Path",
               "tournament": "Tournament", "classic": "Classic Challenge", "grand": "Grand Challenge",
               "friendly": "Friendly", "training": "Training", "2v2": "2v2", "clanwar": "Clan War",
               "riverrace": "River Race", "boat": "Boat Battle", "duel": "Duel", "draft": "Draft",
               "touchdown": "Touchdown", "party": "Party"}


def _mode_label(d: dict) -> str:
    """Game mode of a result. The bridge reads the match's arena (battle_refs, manager+0xa8 -> +0xd0):
    Arena_L<n> = Trophy Road, Arena_Legendary = Classic Challenge (seen on labelled games).
    Other arenas are shown as read until they are identified."""
    import re
    arena = None
    for r in d.get("battle_refs") or ():
        if (isinstance(r, dict) and r.get("root") == "manager" and r.get("off") == 168
                and (str(r.get("name", "")).startswith("Arena_") or r.get("name") == "TrainingCamp")):
            arena = str(r["name"]); break
    if arena is None:
        return "Unknown"
    if re.fullmatch(r"Arena_L\d+", arena):
        return "Trophy Road"
    if arena == "TrainingCamp":
        return "Training Camp"
    if arena == "Arena_Legendary":
        return "Classic Challenge"
    return arena.replace("_", " ")


# ---------------------------------------------------------------------------
# Deck copy: RoyaleAPI "Copy Deck" link -> the game's own copy-deck screen on MuMu
# (the official clashroyale://copyDeck link, opened by ADB; the player confirms in the game)
# ---------------------------------------------------------------------------
ROYALEAPI_URL = "https://royaleapi.com/decks/popular"
GAME_PACKAGES = {"cr": "com.supercell.clashroyale", "nr": "nullsroyale.rel.free"}
COPIED_DECKS_PATH = lambda: L.RUNS_DIR / "copied_decks.json"  # noqa: E731


CARD_KEYS_PATH = lambda: L.RUNS_DIR / "royaleapi_cards.json"  # noqa: E731
_FORM_OF_SUFFIX = (("-ev1", 1), ("-ev2", 1), ("-hero", 2))


def _split_key(key: str) -> tuple[str, int]:
    for suf, form in _FORM_OF_SUFFIX:
        if key.endswith(suf):
            return key[: -len(suf)], form
    return key, 0


@functools.lru_cache(maxsize=1)
def _slug_keys() -> dict:
    """RoyaleAPI-style key -> card id, from the card names Light knows ("Mini P.E.K.K.A" -> mini-pekka)."""
    import re
    out = {}
    try:
        import name_maps
        _card_label(26000000)  # points name_maps at the project data
        for cid in name_maps._tables()["card_name"]:
            try:
                cid = int(cid)
            except (TypeError, ValueError):
                continue
            if 26_000_000 <= cid < 29_000_000:
                name = _card_label(cid)
                out.setdefault(re.sub(r"[^a-z0-9]+", "-", name.lower().replace(".", "").replace("'", "")).strip("-"), cid)
    except Exception:
        pass
    return out


def _card_keys() -> dict:
    keys = dict(_slug_keys())
    try:
        keys.update({k: int(v) for k, v in json.loads(CARD_KEYS_PATH().read_text(encoding="utf-8")).items()})
    except Exception:
        pass
    return keys


def _learn_card_keys(pairs) -> None:
    """key -> id seen on RoyaleAPI pages (the copy link and the card images are in the same order)."""
    try:
        known = json.loads(CARD_KEYS_PATH().read_text(encoding="utf-8"))
    except Exception:
        known = {}
    new = {k: v for k, v in pairs if known.get(k) != v}
    if new:
        known.update(new)
        try:
            CARD_KEYS_PATH().write_text(json.dumps(known, indent=0, sort_keys=True), encoding="utf-8")
        except Exception:
            pass


def _deck_from_keys(s: str) -> tuple[list, list] | None:
    """8 cards from a RoyaleAPI link or text: /decks/stats/a,b,c… or inc=a&inc=b… (evo -ev1, hero -hero)."""
    import re
    m = re.search(r"/decks/stats/([a-z0-9,-]+)", s)
    toks = m.group(1).split(",") if m else re.findall(r"[?&]inc=([a-z0-9-]+)", s)
    if not toks:
        toks = [t for t in re.split(r"[\s,;|]+", s.strip().lower()) if t]
    toks = [t for t in toks if t][:8]
    if len(toks) != 8:
        return None
    keys, cards = _card_keys(), []
    for t in toks:
        base, form = _split_key(t)
        cid = keys.get(base)
        if cid is None:
            return None
        cards.append((form, cid))
    # evolutions / heroes go to the first slots, as in RoyaleAPI's own copy links
    cards.sort(key=lambda c: (0 if c[0] else 1))
    return [c[1] for c in cards], [c[0] for c in cards]


def _parse_deck_link(text) -> dict | None:
    """8 card ids (+ tower troop) from a Copy Deck link or a RoyaleAPI deck link.
    Only digits go into the link sent to ADB."""
    import re
    from urllib.parse import unquote
    s = unquote(str(text or ""))
    m = re.search(r"copyDeck\?deck=((?:\d{8};){7}\d{8})", s)
    forms = [0] * 8
    if m:
        ids = [int(x) for x in m.group(1).split(";")]
    else:
        got = _deck_from_keys(s)
        if not got:
            return None
        ids, forms = got
    if len(set(ids)) != 8 or not all(26_000_000 <= i < 29_000_000 for i in ids):
        return None
    tt = re.search(r"[?&]tt=(\d{6,10})(?!\d)", s)
    url = "clashroyale://copyDeck?deck=" + ";".join(map(str, ids)) + (f"&tt={tt.group(1)}" if tt else "") + "&l=Royals"
    return {"ids": ids, "url": url,
            "cards": [{"id": i, "form": f, "name": _FORM_PREFIX.get(f, "") + _card_label(i)} for i, f in zip(ids, forms)]}


_RAPI_JS = r"""(()=>{if(window.__lightDeck)return;window.__lightDeck=1;
function note(r){let e=document.getElementById('__light_note');if(!e){e=document.createElement('div');e.id='__light_note';
 e.style.cssText='position:fixed;z-index:2147483647;left:50%;bottom:26px;transform:translateX(-50%);max-width:80vw;background:#12161d;color:#fff;font:600 14px Segoe UI,sans-serif;padding:12px 18px;border-radius:10px;border:1px solid #ffb020;box-shadow:0 8px 30px rgba(0,0,0,.55)';document.body.appendChild(e)}
 e.style.borderColor=r&&r.ok?'#ffb020':'#ff5470';
 e.textContent=r&&r.msg?'Light AI: '+r.msg:r&&r.ok?'Light AI: deck sent to MuMu ('+r.names+'). Tap "Copy to deck" in the game.':'Light AI: '+((r&&r.error)||'copy failed');
 clearTimeout(e._t);e._t=setTimeout(()=>e.remove(),7000)}
const ready=()=>window.pywebview&&window.pywebview.api;
function send(h){if(!ready())return note({ok:false,error:'not ready yet, try again'});
 note({ok:true,msg:'sending…'});window.pywebview.api.copy(String(h)).then(note,()=>note({ok:false}))}
/* RoyaleAPI's own blue "Copy deck" button: copies the link to the clipboard (paste it in Light) */
document.addEventListener('click',ev=>{const a=ev.target.closest&&ev.target.closest('a[href*="copyDeck"]');if(!a)return;
 ev.preventDefault();ev.stopImmediatePropagation();clip(a.href)},true);
const wo=window.open;window.open=function(u,...r){if(u&&String(u).includes('copyDeck')){clip(u);return null}return wo.call(window,u,...r)};
/* every deck shown on the page -> Light's Deck copy page */
function harvest(){const out=[];for(const s of document.querySelectorAll('.deck_segment')){const a=s.querySelector('a[href*="copyDeck"]');if(!a)continue;
  const t=s.innerText.replace(/\s+/g,' ');const m=t.match(/Losses (\d+) ([\d.]+)% ([\d.]+)% ([\d.]+)% ([\d.]+)% ([\d,]+)/);
  const nm=t.match(/^\s*[\d.]+% \d+ (.*?) Avg Elixir/),el=t.match(/Avg Elixir ([\d.]+)/);
  out.push({link:a.href,name:nm?nm[1]:'',elixir:el?+el[1]:null,rating:m?+m[1]:null,usage:m?+m[2]:null,win:m?+m[3]:null,games:m?+m[6].replace(/,/g,''):null,
    forms:[...s.querySelectorAll('img.deck_card')].map(i=>/Evolution/.test(i.alt)?1:/^Hero /.test(i.alt)?2:0),
    keys:[...s.querySelectorAll('img.deck_card')].map(i=>(i.src.match(/\/([a-z0-9-]+)\.png/)||[])[1]||'')})}return out}
function buttons(){for(const s of document.querySelectorAll('.deck_segment')){if(s.querySelector('.__light_bar'))continue;const a=s.querySelector('a[href*="copyDeck"]');if(!a)continue;
  const bar=document.createElement('div');bar.className='__light_bar';bar.style.cssText='display:flex;justify-content:flex-end;gap:8px;margin:0 0 10px';
  const mk=(txt,css,fn)=>{const b=document.createElement('button');b.type='button';b.textContent=txt;b.style.cssText='padding:9px 16px;border-radius:8px;font:800 14px Segoe UI,sans-serif;cursor:pointer;'+css;
    b.addEventListener('click',ev=>{ev.preventDefault();ev.stopPropagation();fn()});bar.appendChild(b)};
  mk('📋 Copy link','border:1px solid #c9ced8;background:#fff;color:#22262e',()=>clip(a.href));
  mk('▶ Copy to MuMu (Light AI)','border:0;background:linear-gradient(180deg,#ffc845,#ff9f1a);color:#1a1205;box-shadow:0 3px 0 #b86e00',()=>send(a.href));
  s.insertBefore(bar,s.firstChild)}}
function clip(h){const done=ok=>note(ok?{ok:true,msg:'deck link copied: paste it in Light (Deck copy) with Ctrl+V.'}:{ok:false,error:'could not copy the link'});
  if(ready())window.pywebview.api.clip(String(h)).then(r=>done(r&&r.ok),()=>done(false));
  else if(navigator.clipboard)navigator.clipboard.writeText(String(h)).then(()=>done(true),()=>done(false));else done(false)}
let last='',tm=0;function push(){buttons();if(!ready())return;const d=harvest();if(!d.length)return;const k=d.map(x=>x.link).join('|');if(k===last)return;last=k;
  const h=(document.querySelector('h1')||{}).innerText||document.title;window.pywebview.api.decks(location.href,String(h).trim(),d)}
push();new MutationObserver(()=>{clearTimeout(tm);tm=setTimeout(push,800)}).observe(document.body,{childList:true,subtree:true});
window.addEventListener('pywebviewready',push);setInterval(push,3000);
})()"""


class _DeckBridge:
    """js_api of the RoyaleAPI window: copy(link) to MuMu, clip(link) to the clipboard, decks(...) to Light.
    Every link is re-checked in Python."""

    def __init__(self, api) -> None:
        self._api = api

    def copy(self, link: str) -> dict:
        return self._api.copy_deck(link)

    def decks(self, page: str, title: str, items: list) -> dict:
        return self._api._set_rapi_decks(page, title, items)

    def clip(self, link: str) -> dict:
        """Put a deck's link in the Windows clipboard (no address bar / right-click in this window)."""
        d = _parse_deck_link(link)
        if not d:
            return {"ok": False}
        text = "https://link.clashroyale.com/en?" + d["url"]  # only digits and fixed words: safe for clip.exe
        try:
            r = subprocess.run(["clip"], input=text.encode("ascii"), timeout=5, creationflags=L.CREATE_NO_WINDOW)
            return {"ok": r.returncode == 0, "link": text}
        except Exception:
            return {"ok": False}


WORLD_KEYS = {"cr": L.GAME_CR, "nr": L.GAME_NULLS}
KEY_OF = {v: k for k, v in WORLD_KEYS.items()}
WORLD_MAP_PATH = lambda: L.RUNS_DIR / "worlds.json"  # noqa: E731
BRIDGES = (L.BRIDGE_ALL, L.BRIDGE_LIGHT_V4, L.BRIDGE_CR_RL, L.BRIDGE_PLANC, L.BRIDGE_BUTTERCUP, L.BRIDGE_GOLEMSMASH, L.BRIDGE_SFNET, L.BRIDGE_MASTERMIND,
           L.BRIDGE_CRYPTONITE)
DECKS = (L.DECK_AUTO, L.DECK_GRAVEYARD, L.DECK_ANY)

VERSION = "1.6.5"
DEFAULT_TELEMETRY_URL = "https://telemetry.ofthevalley.cc/v1/replays"


def _telemetry_url() -> str:
    return (os.environ.get("LIGHT_TELEMETRY_URL") or DEFAULT_TELEMETRY_URL).strip()


def _telemetry_host() -> str:
    """The server the battles go to. A "yes" to sharing only counts for the server it was given for."""
    return telemetry_uploader.host_of(_telemetry_url())


def _yes_for_here(cfg: dict) -> bool:
    host = _telemetry_host()
    return bool(host) and telemetry_uploader.yes_host(cfg) == host


LANGS = ("en", "es", "zh")         # one file each in ui/lang/, except English

DEFAULT_CFG = {
    "lang": "en",
    "world": "cr", "bridge": L.BRIDGE_ALL, "deck": L.DECK_AUTO,
    "adb": L.DEFAULT_ADB_SERIAL, "port": L.DEFAULT_PROBE_PORT,
    "attest": True, "prep": True, "rich": True,
    "dev": "auto", "mode": "Hybrid", "auto": True, "start_first": False, "matches": 10,
    "dml": False,                   # the ONNX models on a graphics card of any brand, through DirectML (dml_pack.py)
    "gem_limit": 0,                 # gems the bot may spend on challenge entries each time PLAY is pressed (0 = never)
    "stop3": False, "top": False, "sound": True,
    "overlay": False, "overlay_trails": False, "compact": False, "c_log": True,      # c_log: the log is shown in the compact window
    "human": True, "human_drag": False, "rootless": True,
    "record_replays": True,
    "telemetry": False, "telemetry_prompted": False,
    "telemetry_host": "",           # the server the player said yes for; another one is asked about again
    "online_count": True, "online_told_sharing": False,      # the anonymous "one more user online" signal, see online_count.py
    # the page for the phone (phone_server.py), touching the game from it, and letting in the home Wi-Fi besides Tailscale
    "phone_on": False, "phone_touch": False, "phone_wifi": False,
    "auto_update": True,            # on: a new version is installed when Light AI starts. Off: it says so and the player clicks
    # Emotes (off / nice_low / nice_medium) and the button that opens the emote menu, on a 900x2000 screen
    "emotes": "off", "emote_btn": EM.DEFAULT_BUTTON,
    # Session stop rules on the rating (0 = off). The ladder says what the end screen's +/- number counts.
    "ladder": "trophies", "drop_from": "peak", "floor_on": False,
    "tr_down": 0, "tr_up": 0, "tr_cur": 0, "tr_floor": 0, "tr_target": 0,
    "md_down": 0, "md_up": 0, "md_cur": 0, "md_floor": 0, "md_target": 0,
    "st_down": 0, "st_up": 0, "st_cur": 0, "st_floor": 0, "st_target": 0,
}
_RULE_INTS = {k for k in SR.CFG_KEYS if k[:3] in ("tr_", "md_", "st_")}
# Settings the running session follows at once, under the name the bridge knows ("set {...}" on its standard input).
# A stop rule on the rating is sent with all the others: together they make one rule.
LIVE_CFG = {"gem_limit": "gem_limit", "auto": "autoplay", "matches": "matches", "stop3": "stop3",
            "record_replays": "record_replays", **{k: k for k in SR.CFG_KEYS}}
AUTO_UPDATE_MARK = "auto_update_since_165"   # in the settings file, beside "app": automatic updates were switched on once
NEXT_PLAY_CFG = {"adb", "port", "attest", "prep", "rich", "dev", "dml", "mode", "start_first", "human", "human_drag", "rootless",
                 "emotes", "emote_btn"}
# These models draw their moves their own way: "Sampling mode" changes nothing for them
OWN_SAMPLING = {L.BRIDGE_GOLEMSMASH, L.BRIDGE_PLANC, L.BRIDGE_SFNET, L.BRIDGE_MASTERMIND, L.BRIDGE_CRYPTONITE}
# The models PyTorch can run on the graphics card (gpu_pack.py). The others stay on the processor: GolemSmash and
# CRYPtonite are ONNX models, Mastermind plays in its fast ONNX mode, and SF-Net gives wrong numbers on a card.
CARD_BRIDGES = {L.BRIDGE_LIGHT_V4, L.BRIDGE_CR_RL, L.BRIDGE_PLANC, L.BRIDGE_BUTTERCUP}
# The ONNX models: DirectML can run them on a graphics card of any brand (dml_pack.py), and the bridge keeps the card
# only when it is faster than the processor (onnx_card.py). Hog 2.6 plays through the Mastermind bridge.
ONNX_BRIDGES = {L.BRIDGE_GOLEMSMASH, L.BRIDGE_CRYPTONITE, L.BRIDGE_MASTERMIND}
FULL_MIN, COMPACT_MIN, COMPACT_SIZE = (1024, 560), (380, 480), (400, 760)


# ---------------------------------------------------------------------------
# Win32 helpers. pywebview changes some window properties from the calling
# thread (e.g. on_top), which crashes WinForms; plain Win32 calls are thread-safe.
# ---------------------------------------------------------------------------
_user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None


def _find_own_hwnd() -> int:
    if _user32 is None:
        return 0
    pid = os.getpid()
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        wpid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and _user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value.startswith("Light AI"):
                found.append(hwnd)
                return False
        return True
    _user32.EnumWindows(proc(_cb), 0)
    return int(found[0]) if found else 0


def _set_topmost(on: bool) -> bool:
    hwnd = _find_own_hwnd()
    if not hwnd:
        return False
    HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
    return bool(_user32.SetWindowPos(hwnd, HWND_TOPMOST if on else HWND_NOTOPMOST, 0, 0, 0, 0,
                                     SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE))


def _window_geometry() -> dict:
    """Window rect in logical pixels, read with Win32 (no cross-thread WinForms access)."""
    hwnd = _find_own_hwnd()
    if not hwnd or _user32.IsIconic(hwnd) or _user32.IsZoomed(hwnd):
        raise RuntimeError("no restorable window")
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    try:
        scale = (_user32.GetDpiForWindow(hwnd) or 96) / 96.0
    except Exception:
        scale = 1.0
    return {"w": int((r.right - r.left) / scale), "h": int((r.bottom - r.top) / scale),
            "x": int(r.left / scale), "y": int(r.top / scale)}


def _work_area(geo: dict) -> tuple[int, int, int, int] | None:
    """Usable part of the screen the window is on (without the taskbar), in logical pixels: x, y, width, height."""
    class _INFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]
    try:
        k = (_user32.GetDpiForSystem() or 96) / 96.0
        at = wintypes.POINT(int((geo.get("x", 0) + geo["w"] / 2) * k), int((geo.get("y", 0) + 10) * k))
        _user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        _user32.MonitorFromPoint.restype = wintypes.HMONITOR
        _user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        info = _INFO(cbSize=ctypes.sizeof(_INFO))
        if not _user32.GetMonitorInfoW(_user32.MonitorFromPoint(at, 2), ctypes.byref(info)):      # 2 = nearest
            return None
        r = info.rcWork
        return int(r.left / k), int(r.top / k), int((r.right - r.left) / k), int((r.bottom - r.top) / k)
    except Exception:
        return None


def _fit_screen(geo: dict, area: tuple[int, int, int, int] | None) -> dict:
    """Never taller or wider than the screen, never with its bottom under the taskbar."""
    if not area:
        return geo
    x, y, w, h = area
    out = {**geo, "w": min(geo["w"], w), "h": min(geo["h"], h)}
    if "x" in geo and "y" in geo:
        out["x"] = max(x - 8, min(geo["x"], x + w - out["w"] + 8))         # 8: the invisible border of Windows
        out["y"] = max(y, min(geo["y"], y + h - out["h"]))
    return out


def _resize_window(window, size: tuple[int, int], min_size: tuple[int, int], pos: tuple[int, int] | None) -> None:
    """Resize on the window's own thread (WinForms crashes otherwise). Sizes are logical pixels."""
    from System import Action
    from System.Drawing import Point, Size
    from System.Windows.Forms import FormWindowState, Screen
    form = window.native

    def _do() -> None:
        try:
            k = (_user32.GetDpiForWindow(_find_own_hwnd()) or 96) / 96.0
            form.WindowState = FormWindowState.Normal
            area = Screen.FromControl(form).WorkingArea
            w, h = min(int(size[0] * k), area.Width), min(int(size[1] * k), area.Height)
            right = form.Right
            form.MinimumSize = Size(min(int(min_size[0] * k), w), min(int(min_size[1] * k), h))
            form.Size = Size(w, h)
            x, y = (int(pos[0] * k), int(pos[1] * k)) if pos else (right - w, form.Top)
            if not any(s.WorkingArea.Contains(Point(x + w // 2, y + 10)) for s in Screen.AllScreens):
                x, y = area.Right - w, area.Top            # that screen is gone
            elif pos is None:
                x = max(area.Left, min(x, area.Right - w))
                y = max(area.Top, min(y, area.Bottom - h))
            form.Location = Point(x, y)
        except Exception:
            _crash_write("resize failed:\n" + traceback.format_exc())
    form.BeginInvoke(Action(_do))


class _OPENFILENAMEW(ctypes.Structure):
    _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND), ("hInstance", wintypes.HINSTANCE),
                ("lpstrFilter", wintypes.LPCWSTR), ("lpstrCustomFilter", wintypes.LPWSTR),
                ("nMaxCustFilter", wintypes.DWORD), ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR),
                ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR), ("nMaxFileTitle", wintypes.DWORD),
                ("lpstrInitialDir", wintypes.LPCWSTR), ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD),
                ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD), ("lpstrDefExt", wintypes.LPCWSTR),
                ("lCustData", wintypes.LPARAM), ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR),
                ("pvReserved", ctypes.c_void_p), ("dwReserved", wintypes.DWORD), ("FlagsEx", wintypes.DWORD)]


def _open_pt_dialog(initial_dir: Path) -> str | None:
    """Native 'Open file' dialog via comdlg32 (safe from any thread, unlike WinForms)."""
    if sys.platform != "win32":
        return None
    buf = ctypes.create_unicode_buffer(4096)
    ofn = _OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
    ofn.hwndOwner = _find_own_hwnd() or None
    ofn.lpstrFilter = "Models (*.pt, *.onnx)\0*.pt;*.onnx\0All files (*.*)\0*.*\0\0"
    ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
    ofn.nMaxFile = 4096
    ofn.lpstrInitialDir = str(initial_dir)
    ofn.lpstrTitle = "Choose a PyTorch model (.pt)"
    ofn.Flags = 0x00001000 | 0x00000800 | 0x00080000 | 0x00000008  # FILEMUSTEXIST|PATHMUSTEXIST|EXPLORER|NOCHANGEDIR
    if ctypes.WinDLL("comdlg32").GetOpenFileNameW(ctypes.byref(ofn)):
        return buf.value or None
    return None


def _free_model_path(src: Path, dst: Path) -> Path:
    """Where to copy `src`: `dst`, or "name (2).pt" when another model has that name. The same file is reused."""
    import filecmp
    filecmp.clear_cache()                  # it remembers by size and time: a file written again at once would look unchanged
    base, n = dst, 2
    while dst.exists() and dst.resolve() != src.resolve() and not filecmp.cmp(src, dst, shallow=False):
        dst, n = base.with_name(f"{base.stem} ({n}){base.suffix}"), n + 1
    return dst


def _child_env() -> dict:
    """Environment for the Python programs: LightAI.exe's own Tcl/Tk folders would break their windows."""
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("TCL_LIBRARY", "TK_LIBRARY", "PYTHONHOME")}
    env["PYTHONNOUSERSITE"] = "1"          # packages of another Python 3.12 on this PC must not mix with ours
    return env


def _recycle(path: Path) -> None:
    """Send a file to the Windows Recycle Bin (undoable), never a hard delete."""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom=str(Path(path).resolve()) + "\0",
                         fFlags=FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0 or op.fAnyOperationsAborted or Path(path).exists():
        raise OSError(f"could not move {Path(path).name} to the Recycle Bin (code {rc})")


def _safe(default=None):
    """Every call from the page goes through this: an error is logged, never fatal."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            try:
                return fn(self, *args, **kwargs)
            except Exception as err:
                _crash_write(f"{fn.__name__} failed:\n{traceback.format_exc()}")
                try:
                    self._log(f"Internal error in {fn.__name__}: {err}", "err")
                except Exception:
                    pass
                return default() if callable(default) else default
        return wrapper
    return deco


class _Var:
    """Tiny stand-in for tk.StringVar/BooleanVar so light_launcher's probe code can be reused as is."""

    def __init__(self, getter):
        self._getter = getter

    def get(self):
        return self._getter()


class Api:
    # Probe preparation & stats are reused verbatim from the Tk launcher.
    _cleanup_other_probe = L.LightLauncherApp._cleanup_other_probe
    _ensure_probe_ready = L.LightLauncherApp._ensure_probe_ready
    _ensure_nulls_probe_ready = L.LightLauncherApp._ensure_nulls_probe_ready
    _start_nulls_reader = L.LightLauncherApp._start_nulls_reader
    _compute_model_stats = L.LightLauncherApp._compute_model_stats

    _starting, _ai_proc, _selected = False, None, None
    _notice: dict | None = None               # last message to show on any page of the window
    _log_id = 0
    _end_reason = ""                          # why the session is ending
    _by_user = False
    _told_missing = ""
    _pipe_lock = threading.Lock()
    _rev = 0                                  # grows with every change of the settings: two pages (PC, phone) stay the same
    _phone, _phone_error = None, ""
    _phone_lock = threading.Lock()
    _phone_saved: tuple[str, str] | None = None      # the key and the cookie secret in use (see _phone_key)
    _phone_no_rule = False                    # Windows refused our rule: the page opens without it, as other rules may let phones in
    _phone_fw = (0.0, "")                     # when the firewall was read last, and what it said
    _prefs_lock = threading.RLock()           # the window, the phone page and the start-up all write the settings
    _start_lock = threading.Lock()
    _play_at = -10.0                          # when PLAY last started a session
    _share_moved = False                      # sharing was on for another server: the question is asked again
    _dl_lock = threading.Lock()
    _gpu: dict | None = None                  # the graphics card pack being installed, or how its last install ended
    _gpu_cancel: threading.Event | None = None
    _gpu_card: dict | None = None             # the NVIDIA card of this PC, asked once
    _gpu_off = False                          # the card failed in a session: the processor until the player asks for the card again
    _gpu_run: dict = {}                       # what this session's bridge did with the pack (see _bridge_device)
    _gpu_again = False                        # this session is the one started again on the processor: never a third one
    _dml: dict | None = None                  # the DirectML pack being installed, or how its last install ended
    _dml_cancel: threading.Event | None = None
    _dml_cards: list | None = None            # the graphics cards of this PC, asked once
    _dml_off = False                          # the pack ended the bridge as it loaded: without it until the player asks again

    def _stats_world(self) -> str:
        return self._cfg["world"]

    def __init__(self) -> None:
        self._window = None
        self._lock = threading.Lock()
        self._logs: list[dict] = []
        self._log_id = 0
        self._cfg = dict(DEFAULT_CFG)
        self._world_models: dict[str, str] = {}
        self._prefs: dict = {}
        self._unsaved: set[str] = set()       # settings changed here that could not be written yet
        self._load_prefs()
        self._upload_lock = threading.Lock()
        self._upd: dict = {"state": "none"}   # new version: none / available / downloading / installing
        self._upd_asset: dict | None = None
        self._upd_lock = threading.Lock()

        # Shims used by the reused light_launcher methods
        self._adb_serial_var = _Var(lambda: str(self._cfg["adb"]))
        self._probe_port_var = _Var(lambda: int(self._cfg["port"]))
        self._verify_attest_var = _Var(lambda: bool(self._cfg["attest"]))
        self._prepare_on_start_var = _Var(lambda: bool(self._cfg["prep"] or self._prepare_now))
        self._game_target_var = _Var(lambda: WORLD_KEYS[self._cfg["world"]])
        self._nulls_probe_var = _Var(lambda: str(L.NULLS_PROBE_PATH))

        self._all_models: list[dict] = []
        self._model_stats: dict[str, dict] = {}
        self._selected: dict | None = None
        self._active_deck_cids: list[int] = []

        self._ai_proc: subprocess.Popen | None = None
        self._overlay_proc: subprocess.Popen | None = None
        self._starting = False
        self._cancel_start = False            # STOP pressed while the session is still being prepared
        self._busy_probe = self._prepare_now = False
        self._session_t0: float | None = None
        self._session_world = "cr"
        self._runs_before: set[str] = set()
        self._reset_counters()
        self._live: dict | None = None        # figures of the match being played (compact window)
        self._ui_errors: set[str] = set()
        self._in_match = False                # the bridge found a match (before its first decision)
        self._stop_after = False
        self._run_games = 0                   # matches finished or interrupted since PLAY
        self._session_no = 0                  # one number per PLAY: an ending session never touches the next one
        self._run_losses = 0                  # losses in a row since PLAY (the 3-loss brake counts only these)
        self._neural = {"active": False, "act": 0.0, "chosen": None, "elixir": 0.0,
                        "slots": [{"card": f"Slot {i + 1}", "prob": 0.0, "playable": False} for i in range(4)]}
        self._status = {"ai": False, "adb": False, "probe": False}
        self._status_seq = 0
        self._rating: dict | None = None      # session stop rules: rating change since PLAY (from the bridge)
        self._setup: dict | None = None       # last Check setup result

        MC.clean_partial(L.MODELE_DIR)  # half-downloaded files from a run that was closed mid-download
        self._scan_models()
        self._log("Light AI ready. Pick a world on the left, a model, then click PLAY (F5).", "ok")
        if not self._all_models:  # first start: get the default model without any setup
            self._log(f"No model yet: installing the default model ({MC.entry(MC.DEFAULT_ID)['label']}) automatically.", "system")
            self.download_model(MC.DEFAULT_ID)
        threading.Thread(target=self._status_loop, daemon=True).start()
        self._set_overlay(bool(self._cfg.get("overlay")), bool(self._cfg.get("overlay_trails")))
        # last: it uses the values set above
        if self._cfg.get("telemetry"):
            threading.Thread(target=self.upload_replays, name="telemetry-startup", daemon=True).start()
        self._online = online_count.OnlineSignal(VERSION, lambda: bool(self._cfg.get("online_count")), self._running,
                                                 sharing=lambda: self._may_share())
        if FROZEN:
            threading.Thread(target=self._update_at_start, name="update-check", daemon=True).start()
            if self._cfg.get("online_count") and not self._cfg.get("online_told_sharing"):
                self._log("Light AI now counts how many people are online: a random number, the version, playing or not, "
                          "sharing battles or not. No name, no account. Turn it off in Setup & settings > App & updates.", "system")
                self._cfg["online_told_sharing"] = True
                self._save_prefs(changed="online_told_sharing")
            self._online.start()
        if self._cfg.get("phone_on"):
            threading.Thread(target=self._phone_apply, name="phone-start", daemon=True).start()

    # ------------------------------------------------------------------ prefs
    @staticmethod
    def _read_prefs() -> dict | None:
        """{} when there are none or they are damaged, None when another program keeps the file closed to us."""
        for _ in range(5):
            try:
                prefs = json.loads(L.PREFS_PATH.read_text("utf-8")) if L.PREFS_PATH.exists() else {}
                return prefs if isinstance(prefs, dict) else {}
            except OSError:
                time.sleep(0.05)
            except ValueError:
                return {}
        return None

    def _load_prefs(self) -> None:
        self._prefs = self._read_prefs() or {}
        app = self._prefs.get("app")
        if isinstance(app, dict):
            for k, v in app.items():
                if k in DEFAULT_CFG and type(v) is type(DEFAULT_CFG[k]):
                    self._cfg[k] = v
        if self._prefs.get(AUTO_UPDATE_MARK) is not True:
            # Up to 1.6.4 automatic updates were off unless the player switched them on, so a saved "off" is nobody's
            # choice. 1.6.5 switches them on once; the mark is written with the next save, and from then on the switch
            # of Setup & settings > App & updates is the player's own.
            self._cfg["auto_update"] = True
        if telemetry_uploader.off_mark(L.PREFS_PATH).exists():
            self._cfg["telemetry"] = False
        if self._cfg["telemetry"] and not _yes_for_here(self._cfg):
            # The "yes" was given for another server (before 1.6.5): nothing goes to this one until the player says it
            # again. Not marked as changed here: the answer given meanwhile in another window must not be undone.
            self._cfg["telemetry"] = self._cfg["telemetry_prompted"] = False
            self._share_moved = True
        if self._prefs.get("world") in KEY_OF:
            self._cfg["world"] = KEY_OF[self._prefs["world"]]
        if isinstance(self._prefs.get("world_models"), dict):
            self._world_models.update(self._prefs["world_models"])

    def _save_prefs(self, changed: str = "", **extra) -> bool:
        """Write the settings; False when the file could not be written. Sharing battles is only written by the window
        where it was changed: another Light AI window left open must not switch it back on."""
        with self._prefs_lock:                    # one at a time: two writers would each drop what the other added
            return self._save_prefs_locked(changed, **extra)

    def _save_prefs_locked(self, changed: str = "", **extra) -> bool:
        self._unsaved.add(changed)
        self._rev += 1
        prev = self._read_prefs()
        if prev is None:
            return False
        disk = prev.get("app")
        for k in ("telemetry", "telemetry_prompted"):
            if k != changed and k not in self._unsaved and isinstance(disk, dict) and type(disk.get(k)) is bool:
                self._cfg[k] = disk[k]
                if k == "telemetry":                  # with the server that answer was given for
                    self._cfg["telemetry_host"] = disk["telemetry_host"] if type(disk.get("telemetry_host")) is str else ""
        if self._cfg["telemetry"] and not _yes_for_here(self._cfg):
            self._cfg["telemetry"] = False        # a yes of an older Light AI, for its own server: asked again
            if changed != "telemetry_prompted" and "telemetry_prompted" not in self._unsaved:
                self._cfg["telemetry_prompted"] = False
        off = telemetry_uploader.off_mark(L.PREFS_PATH)
        if changed != "telemetry" and (off.exists() or "telemetry" not in self._unsaved and not isinstance(disk, dict)):
            self._cfg["telemetry"] = False        # a "no" that could not be written, or an answer that was lost
        prev["app"] = self._cfg
        prev[AUTO_UPDATE_MARK] = True             # see _load_prefs: the switch is the player's own from now on
        prev["world"] = WORLD_KEYS[self._cfg["world"]]
        prev["world_models"] = self._world_models
        if self._phone_saved is not None:         # also a new key that could not be written when it was made
            prev["phone"] = dict(zip(("key", "secret"), self._phone_saved))
        prev.update(extra)
        tmp = L.PREFS_PATH.with_name(f"{L.PREFS_PATH.name}.{os.getpid()}.tmp")
        for _ in range(5):
            try:
                tmp.write_text(json.dumps(prev, indent=2), encoding="utf-8")
                os.replace(tmp, L.PREFS_PATH)      # all or nothing: never a half-written file
                self._unsaved.clear()
                off.unlink(missing_ok=True)
                return True
            except OSError:                        # read by the bridge or an antivirus at this very moment
                time.sleep(0.05)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False

    # ------------------------------------------------------------------ logs
    def _log(self, text: str, tag: str = "raw") -> None:
        cls = {"ok": "ok", "win": "win", "warn": "w", "err": "err", "play": "play", "system": "sys"}.get(tag, "")
        with self._lock:
            self._log_id += 1
            self._logs.append({"id": self._log_id, "t": time.strftime("%H:%M:%S"), "m": text, "c": cls})
            if len(self._logs) > 3000:
                del self._logs[:1000]

    def _note(self, text: str) -> None:
        """Shows a short message on whatever page is open. The log keeps the details."""
        self._notice = {"id": (self._notice or {}).get("id", 0) + 1, "text": str(text)[:260]}

    def _refuse(self, text: str, tag: str = "warn") -> dict:
        self._log(text, tag)
        return {"ok": False, "error": text}

    def _last_error(self, since: int) -> str:
        with self._lock:
            return next((e["m"] for e in reversed(self._logs) if e["id"] > since and e["c"] == "err"), "")

    # ------------------------------------------------------------------ models
    def _scan_models(self) -> None:
        import hashlib
        L.MODELE_DIR.mkdir(parents=True, exist_ok=True)
        models, seen = [], set()
        cache = getattr(self, "_hash_cache", {})
        self._hash_cache = cache
        for p in sorted(list(L.MODELE_DIR.glob("*.pt")) + list(L.MODELE_DIR.glob("*.onnx"))):
            if p.name in seen:
                continue
            seen.add(p.name)
            try:
                st = p.stat()
                key = (str(p), st.st_size, st.st_mtime_ns)
                if key not in cache:
                    h = hashlib.sha256()
                    with open(p, "rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            h.update(chunk)
                    br = L.detect_checkpoint_bridge(p)
                    cache[key] = (h.hexdigest(), br, L.checkpoint_problem(p, br))
                sha, bridge, problem = cache[key]
                models.append({"name": p.name, "path": p, "mb": st.st_size / 1048576, "bridge": bridge, "sha256": sha,
                               "problem": problem})
            except Exception:
                continue
        self._all_models = models
        self._model_stats = self._compute_model_stats()
        self._pick_model(self._world_models.get(WORLD_KEYS[self._cfg["world"]]) or (self._selected or {}).get("name"))

    def _filtered_models(self) -> list[dict]:
        b = self._cfg["bridge"]
        now = (self._selected or {}).get("name")          # always in the list: it is the one that plays
        return [m for m in self._all_models if b == L.BRIDGE_ALL or m["bridge"] == b or m["name"] == now]

    def _pick_model(self, name: str | None) -> None:
        """The model of that name, whatever the Bridge filter of the list shows."""
        pool = self._all_models
        sel = next((m for m in pool if m["name"] == name), None)
        if sel is None and self._selected and self._running():
            return                            # its file is gone, but the session has it in memory
        if sel is None:
            # Sans choix enregistre : le premier modele qui peut vraiment se charger.
            sel = next((m for m in pool if not m["problem"]), None) or (pool[0] if pool else None)
            if name and name != self._told_missing:
                self._told_missing = name
                text = f"The model {name} is no longer in the models folder" + (f": {sel['name']} is selected instead." if sel else ".")
                self._log(text, "warn")
                self._note(text)
        self._selected = sel

    def _model_row(self, m: dict) -> dict:
        tag, cls, _ = L.bridge_meta(m["bridge"])
        deck, _ = L.expected_deck_for_model(m["name"], m["bridge"])
        st = self._model_stats.get(m["name"])
        rec = f"{st['wins']}W {st['losses']}L" if st and st["games"] else "—"
        if m["problem"]:
            deck = f"⚠ {m['problem']}"
        return {"name": m["name"], "bridge": m["bridge"], "tag": tag, "cls": cls, "deck": deck,
                "mb": round(m["mb"], 1), "record": rec}

    def _deck_banner(self) -> dict:
        info = self._selected
        if info is None:
            return {"text": "Select a model to see its trained deck", "kind": "mut"}
        if info["problem"]:
            return {"text": f"⚠ {info['name']}: {info['problem']}", "kind": "bad"}
        prof = self._cfg["deck"]
        if prof == L.DECK_GRAVEYARD:
            arch, req = "Graveyard", {L.GRAVEYARD_CID}
        elif prof == L.DECK_ANY:
            arch, req = "Any / Custom", set()
        else:
            arch, req = L.expected_deck_for_model(info["name"], info["bridge"])
            if info["bridge"] == L.BRIDGE_GOLEMSMASH:
                arch, req = self._gs_deck(info.get("path")) or (arch, req)
        if self._active_deck_cids and req:
            if req.issubset(set(self._active_deck_cids)):
                return {"text": f"✓ Active MuMu deck matches {arch}", "kind": "ok"}
            return {"text": f"⚠ Deck mismatch — model expects {arch}", "kind": "bad"}
        return {"text": f"✓ Trained deck: {arch}", "kind": "acc"}

    # ------------------------------------------------------------------ status
    def _gs_root_note(self) -> bool:
        """The author of GolemSmash recommends ADB + root from v3 on (golemsmash_rules.py): the window says so, the user chooses."""
        return self._cfg["world"] == "cr" and self._gs_plain_taps() and self._gs_root_recommended(self._selected["path"])

    def _gs_plain_taps(self, info: dict | None = None) -> bool:
        """Every GolemSmash taps the centre of the tile: the humanized touch settings are for the other models."""
        m = info if info is not None else getattr(self, "_selected", None)
        return isinstance(m, dict) and m.get("bridge") == L.BRIDGE_GOLEMSMASH and self._gs_file(m.get("path"))

    _GS_FILES: dict = {}
    _GS_ROOT: dict = {}

    @classmethod
    def _gs_root_recommended(cls, path) -> bool:
        try:
            p = Path(path)
            st = p.stat()
            key = (str(p), st.st_size, st.st_mtime_ns)
            if key not in cls._GS_ROOT:
                cls._GS_ROOT[key] = golemsmash_rules.root_recommended(hashlib.sha256(p.read_bytes()).hexdigest())
            return cls._GS_ROOT[key]
        except (OSError, TypeError, ValueError):
            return False

    @classmethod
    def _gs_file(cls, path) -> bool:
        """The app calls every .onnx file but CRYPtonite GolemSmash. A real one carries its card list under `crforge.metadata`; other files keep the user's reader."""
        import mmap
        try:
            p = Path(path)
            st = p.stat()
            key = (str(p), st.st_size, st.st_mtime_ns)
            if key not in cls._GS_FILES:
                with p.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                    cls._GS_FILES[key] = mm.rfind(b"crforge.metadata") >= 0
            return cls._GS_FILES[key]
        except (OSError, TypeError, ValueError):
            return False

    # GolemSmash is trained for one deck: the app shows it and compares it with the active deck
    GS_CARDS = {"Golem": (26000009, "Golem"), "MiniPekka": (26000018, "Mini P.E.K.K.A"), "Phoenix": (26000087, "Phoenix"), "Bomber": (26000013, "Bomber"),
                "Fireball": (28000000, "Fireball"), "Zap": (28000008, "Zap"), "AngryBarbarians": (26000043, "Elite Barbarians"), "DarkWitch": (26000048, "Night Witch")}

    @classmethod
    def _gs_deck(cls, path) -> tuple[str, set] | None:
        """The deck written in the model file, or None (older files, other cards)."""
        import mmap
        try:
            with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                def value(key: bytes) -> str:
                    i = mm.rfind(b"\x0a" + bytes([len(key)]) + key + b"\x12") + len(key) + 3
                    return mm[i + 1:i + 1 + mm[i]].decode("ascii") if i > len(key) + 2 and mm[i] < 128 else ""
                names, forms = value(b"crforge.deck").split(","), value(b"crforge.deck_slots").split(",")
            if len(names) != 8 or len(forms) != 8 or not set(names) <= set(cls.GS_CARDS):
                return None
            text = ", ".join({"1": "Evo ", "2": "Hero "}.get(k, "") + cls.GS_CARDS[n][1] for n, k in zip(names, forms))
            return text, {cls.GS_CARDS[n][0] for n in names}
        except (OSError, TypeError, ValueError, IndexError):
            return None

    def _rootless_on(self) -> bool:
        return self._cfg["world"] == "cr" and bool(self._cfg.get("rootless", True))

    def _python_ready(self) -> bool:
        if Path(L.PYTHON_EXE).is_file():
            return True
        self._log("Light AI is not fully installed: run LightAI-Setup.exe again (or install.bat if you use the zip), then try again.", "err")
        return False

    def _rootless_check(self) -> bool:
        """Lecture + toucher verifies pour de vrai (agent/rootless/selftest.py), sans aucun toucher envoye."""
        if not self._python_ready():
            return False
        env = {**_child_env(), "PYTHONPATH": L.FIRSTLIGHT_ROOT, "PYTHONIOENCODING": "utf-8"}
        try:
            r = subprocess.run([str(L.PYTHON_EXE), str(L.AGENT_DIR / "rootless" / "selftest.py"),
                                "--serial", str(self._cfg["adb"])], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=90, env=env, cwd=str(L.AGENT_DIR), creationflags=L.CREATE_NO_WINDOW)
            line = next(x for x in r.stdout.splitlines() if x.startswith("SELFTEST = "))
            res = json.loads(line.split("=", 1)[1])
        except subprocess.TimeoutExpired:
            self._log("Rootless check: MuMu did not answer in 90 s.", "err")
            return False
        except StopIteration:
            detail = (r.stderr or r.stdout or "no output").strip().splitlines()
            self._log(f"Rootless check failed: {detail[-1][:300] if detail else 'no output'}. Run LightAI-Setup.exe again (or install.bat).", "err")
            return False
        ok = bool(res.get("reader") and res.get("touch"))
        if ok:
            self._log(f"Rootless ready · game {res.get('game')} · MuMu instance {res.get('instance') or 0} · "
                      f"screen {res.get('screen')}", "ok")
        if res.get("message"):
            self._log(res["message"], "warn" if ok else "err")
        return ok

    def _rootless_mumu_ready(self) -> bool:
        try:
            r = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, errors="replace", timeout=5, creationflags=L.CREATE_NO_WINDOW,
            )
            low = (r.stdout or "").lower()
            # Android 12 : MuMuVMMHeadless ; Android 15 : MuMuNxHeadless ou MuMuNxDevice
            return any(f'"{name}"' in low for name in ("mumuvmmheadless.exe", "mumunxheadless.exe", "mumunxdevice.exe"))
        except Exception:
            return False

    def _status_loop(self) -> None:
        while True:
            try:
                if self._rootless_on():
                    mumu_ok = self._rootless_mumu_ready()
                    self._status = {"ai": self._selected is not None, "adb": mumu_ok, "probe": mumu_ok}
                else:
                    serial = str(self._cfg["adb"]) or L.DEFAULT_ADB_SERIAL
                    target = WORLD_KEYS[self._cfg["world"]]
                    adb_ok = L.adb_connected(serial)
                    pr_ok = L.probe_attest_ok(port=int(self._cfg["port"]), timeout=1.0, target_game=target)[0] if adb_ok else False
                    self._status = {"ai": self._selected is not None, "adb": adb_ok, "probe": pr_ok}
            except Exception:
                pass
            for _ in range(40):
                time.sleep(0.1)
                if self._status_seq:
                    self._status_seq = 0
                    break

    # ------------------------------------------------------------------ world/run mapping
    def _session_dirs(self) -> set[str]:
        if not L.RUNS_DIR.is_dir():
            return set()
        return {p.name for p in L.RUNS_DIR.iterdir() if p.is_dir()}

    def _tag_new_runs(self) -> None:
        new = self._session_dirs() - self._runs_before
        if not new:
            return
        try:
            m = json.loads(WORLD_MAP_PATH().read_text("utf-8")) if WORLD_MAP_PATH().is_file() else {}
        except Exception:
            m = {}
        for d in new:
            m[d] = self._session_world
        try:
            WORLD_MAP_PATH().write_text(json.dumps(m, indent=2), encoding="utf-8")
        except Exception:
            pass
        self._runs_before |= new

    def _running(self) -> bool:
        return self._starting or (self._ai_proc is not None and self._ai_proc.poll() is None)

    # ================================================================== JS API
    @_safe(dict)
    def init(self) -> dict:
        snap = self.poll(0)
        snap["cfg"] = self._cfg
        snap["models"] = [self._model_row(m) for m in self._all_models]
        snap["bridges"] = list(BRIDGES)
        snap["decks"] = list(DECKS)
        snap["version"] = VERSION
        snap["share_moved"] = self._share_moved
        return snap

    @_safe(dict)
    def settings(self) -> dict:
        """The settings again, for the page that did not make the last change."""
        return {"cfg": self._cfg, "models": [self._model_row(m) for m in self._all_models]}

    @_safe(dict)
    def poll(self, since: int = 0) -> dict:
        with self._lock:
            logs = [e for e in self._logs if e["id"] > since][-400:]
        running = self._running()
        sel = self._selected
        hero = None
        if sel is not None:
            tag, cls, _ = L.bridge_meta(sel["bridge"])
            st = self._model_stats.get(sel["name"])
            hist = (f"History {st['wins']}W {st['losses']}L · {st['wins'] * 100 // st['games']}% WR"
                    if st and st["games"] else "History: no matches yet")
            hero = {"bridge": f"{tag} ({cls})", "model": sel["name"], "mb": round(sel["mb"], 1), "hist": hist}
        return {
            "logs": logs,
            "rev": self._rev,
            "running": running,
            "starting": self._starting,
            "busy_probe": self._busy_probe,
            "world": self._cfg["world"],
            "elapsed": int(time.monotonic() - self._session_t0) if (running and self._session_t0) else 0,
            "status": self._status, "online": self._online.online,
            "notice": self._notice,
            "session": {"wins": self._wins, "losses": self._losses, "draws": self._draws,
                        "games": self._wins + self._losses + self._draws, "run": self._run_games, "plays": self._plays,
                        "streak": self._streak, "best": self._best, "crowns": self._crowns},
            "live": self._live,
            "in_match": self._in_match,
            "stop_after": self._stop_after,
            "neural": self._neural,
            "selected": sel["name"] if sel else None,
            "filtered": [m["name"] for m in self._filtered_models()],
            "hero": hero,
            "deck": self._deck_banner(),
            "rating": self._rating,
            "mode_off": bool(sel) and sel["bridge"] in OWN_SAMPLING,
            "gs_root": self._gs_root_note(),       # GolemSmash v3+ is picked: the window notes that its author recommends root
            "gs_taps": self._gs_plain_taps(),      # any GolemSmash: the two humanized touch switches are locked
            "update": dict(self._upd),
        }

    @_safe(lambda: {"ok": False})
    def set_world(self, key: str) -> dict:
        if key not in WORLD_KEYS or key == self._cfg["world"]:
            return {"ok": True}
        if self._running():
            self._log("Stop the current session before switching worlds.", "warn")
            return {"ok": False}
        old = WORLD_KEYS[self._cfg["world"]]
        if self._selected:
            self._world_models[old] = self._selected["name"]
        self._cfg["world"] = key
        target = WORLD_KEYS[key]
        self._pick_model(self._world_models.get(target) or (self._selected or {}).get("name"))
        self._active_deck_cids = []
        self._model_stats = self._compute_model_stats()
        self._save_prefs()
        self._set_title()
        self._log(f"Active world → {target} — cleaning up the other probe…", "ok")
        serial, port = str(self._cfg["adb"]), int(self._cfg["port"])

        def _bg() -> None:
            try:
                self._cleanup_other_probe(target, serial, port)
            except Exception:
                pass
            self._status_seq = 1
        threading.Thread(target=_bg, daemon=True).start()
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def set_cfg(self, key: str, value) -> dict:
        if key not in DEFAULT_CFG or key in ("world", "compact", "telemetry_host"):
            return {"ok": False}
        if key in ("human", "human_drag") and self._gs_plain_taps():
            return {"ok": True, "value": self._cfg[key]}      # no effect on GolemSmash: the setting of the other models stays as it is
        want = type(DEFAULT_CFG[key])
        if value is None or (want is not str and isinstance(value, str)):
            return {"ok": False, "value": self._cfg[key]}
        try:
            value = want(value)
        except Exception:
            return {"ok": False, "value": self._cfg[key]}
        if key == "matches":
            value = max(1, min(9999, value))
        elif key == "gem_limit":
            value = max(0, min(9999, value))
        elif key == "port":
            if not 1 <= value <= 65535:
                return {"ok": False, "value": self._cfg[key]}
        elif key == "adb":
            value = value.strip() or L.DEFAULT_ADB_SERIAL
        elif key == "lang" and value not in LANGS:
            return {"ok": False, "value": self._cfg[key]}
        elif key == "dev" and value not in ("auto", "cuda", "cpu"):
            return {"ok": False}
        elif key == "mode" and value not in ("Hybrid", "Deterministic", "Stochastic"):
            return {"ok": False}
        elif key == "bridge" and value not in BRIDGES:
            return {"ok": False}
        elif key == "deck" and value not in DECKS:
            return {"ok": False}
        elif key == "emotes" and value not in EM.MODE_NAMES:
            return {"ok": False}
        elif key == "emote_btn":
            value = value.replace(" ", "")
            if EM.parse_button(value) is None:
                return {"ok": False, "value": self._cfg[key]}
        elif key == "ladder" and value not in SR.LADDERS:
            return {"ok": False}
        elif key == "drop_from" and value not in ("peak", "start"):
            return {"ok": False}
        elif key in _RULE_INTS:
            value = max(-99999 if key.endswith("_cur") else 0, min(99999, value))
        self._cfg[key] = value
        if key == "dev":
            self._gpu_off = False                 # asked again: the card is tried again
        if key == "dml":
            self._dml_off = False
        if key == "top":
            _set_topmost(bool(value))
        if key in ("overlay", "overlay_trails"):
            self._set_overlay(bool(self._cfg.get("overlay")), bool(self._cfg.get("overlay_trails")))
        if key in ("adb", "port", "rootless"):
            self._status_seq = 1
        if key == "phone_on" or (key == "phone_wifi" and self._cfg.get("phone_on")):
            self._phone_apply(by_user=key == "phone_on")      # started again: a device that may no longer enter is cut off now
            value = self._cfg[key]                 # off again when the server could not start
        if key == "rootless":
            mode_lbl = "Rootless (Windows RAM + MuMu IPC)" if value else "ADB + Root probe"
            self._log(f"Reader mode → {mode_lbl}", "ok")
        asked = (True, True)
        if key == "telemetry" and value:
            asked = bool(self._cfg.get("telemetry_prompted")), "telemetry_prompted" in self._unsaved
            # A yes is an answer to the question too, written in the same save: never "asked, and off" in between.
            self._cfg["telemetry_host"], self._cfg["telemetry_prompted"] = _telemetry_host(), True
            self._unsaved.add("telemetry_prompted")
        if key in ("telemetry", "telemetry_prompted") and value:
            self._share_moved = False
        if key == "telemetry" and not value:
            try:
                telemetry_uploader.off_mark(L.PREFS_PATH).touch()         # counts at once; removed when the choice is saved
            except OSError:
                pass
        saved = self._save_prefs(changed=key)
        if key == "telemetry" and not saved:
            self._cfg[key] = False                 # never share when the choice could not be written down
            if value and not asked[0]:             # and the question comes back: this yes was lost
                self._cfg["telemetry_prompted"] = False
                if not asked[1]:
                    self._unsaved.discard("telemetry_prompted")
        if key in ("online_count", "telemetry"):
            self._online.changed()
        if key == "telemetry":
            if not saved:
                self._log("Your choice about sharing battles could not be saved (agent\\launcher_prefs.json is locked). "
                          "Sharing is off in this window: close the other Light AI windows and set it again.", "err")
                return {"ok": True, "value": False}
            if value:
                threading.Thread(target=self.upload_replays, name="telemetry-backfill", daemon=True).start()
        if self._running():
            if key in LIVE_CFG:
                self._send_live(key)
            elif key in NEXT_PLAY_CFG:
                return {"ok": True, "value": value, "next_play": True}
        return {"ok": True, "value": value}

    # ------------------------------------------------------------------ phone page (phone_server.py)
    def _phone_key(self, new: bool = False) -> tuple[str, str]:
        """The key of the phone page and the secret of its cookie. Read from the settings once and then kept here: the file can
        be closed to us for a moment (antivirus, OneDrive), and that must never make a new key behind the player's back."""
        with self._prefs_lock:
            prefs = None
            if new or self._phone_saved is None:
                prefs = self._read_prefs()
                saved = (prefs or {}).get("phone")
                if not new and isinstance(saved, dict) and len(PS.clean_key(saved.get("key"))) == 8 and len(str(saved.get("secret"))) >= 32:
                    self._phone_saved = (PS.clean_key(saved["key"]), str(saved["secret"]))
            if new or self._phone_saved is None:
                self._phone_saved = (PS.new_key(), secrets.token_urlsafe(32))
                # written only over settings that were really read: a file closed for a moment keeps the key it has
                if prefs is None or not self._save_prefs(phone=dict(zip(("key", "secret"), self._phone_saved))):
                    self._log("The key of the phone page could not be saved: this one works until Light AI closes.", "warn")
            return self._phone_saved

    def _phone_screen_command(self) -> tuple[list[str], dict]:
        below_normal = 0x4000                      # the AI and MuMu go first
        return ([str(L.PYTHON_EXE), str(L.AGENT_DIR / "phone_screen.py"), "--serial", str(self._cfg["adb"]) or L.DEFAULT_ADB_SERIAL],
                {"env": {**_child_env(), "PYTHONPATH": L.FIRSTLIGHT_ROOT}, "cwd": str(L.AGENT_DIR),
                 "creationflags": L.CREATE_NO_WINDOW | below_normal})

    def _phone_apply(self, by_user: bool = False) -> None:
        with self._phone_lock:
            old, self._phone, self._phone_error = self._phone, None, ""
            if old is not None:
                old.close()
            if not self._cfg.get("phone_on"):
                if old is not None:
                    self._log("Phone page off.", "system")
                return
            wifi = bool(self._cfg.get("phone_wifi"))
            # no rule in the firewall yet: listen on this PC only. Windows then does not ask its own question, whose "Allow
            # access" opens every port of Light AI to every address
            waiting = PF.now(PS.PORT) == "closed" and not self._phone_no_rule
            self._phone_fw = (0.0, "")
            try:
                self._phone = PS.PhoneServer(self, UI_DIR, *self._phone_key(), self._phone_screen_command, log=self._log,
                                             host="127.0.0.1" if waiting else "0.0.0.0", wifi=wifi)
                self._log("Phone page almost ready: press Open the firewall in Setup & settings > Phone." if waiting else
                          "Phone page on: open Setup & settings > Phone and scan the code.", "ok")
            except Exception as err:
                self._phone_error = str(err)[:200]
                if by_user:                        # at the start it stays chosen: a port busy for a moment must not turn it off for good
                    self._cfg["phone_on"] = False
                self._log(f"The phone page could not start: {err}", "err")

    @_safe(lambda: {"on": False, "error": "internal error, see the log"})
    def phone_status(self) -> dict:
        with self._phone_lock:                     # not in the middle of a restart: the window would show "off" for a moment
            phone = self._phone
        if phone is None:
            return {**PS.status(None, "", self._phone_error), "firewall": ""}
        if time.monotonic() - self._phone_fw[0] > 15:      # about a thousand rules to read: not on every look
            self._phone_fw = (time.monotonic(), PF.now(phone.port, phone.wifi))
        firewall = self._phone_fw[1]
        if phone.waiting and firewall in ("open", "wide"):             # the rule was made outside Light AI
            self._phone_apply()
            phone = self._phone
            if phone is None:
                return {**PS.status(None, "", self._phone_error), "firewall": ""}
        if firewall in ("closed", "blocked") and phone.reached():      # a phone is in: it is open
            firewall = "open"
        return {**PS.status(phone, phone.guard.key, self._phone_error), "firewall": firewall, "no_rule": self._phone_no_rule}

    @_safe(lambda: {"ok": False, "why": "failed", "firewall": ""})
    def phone_firewall(self) -> dict:
        """The button of the PC's window: Windows asks Yes / No, then the phone can reach this page."""
        phone = self._phone
        if phone is None:
            return {"ok": False, "why": "off", "firewall": ""}
        r = PF.open_it(phone.port, phone.wifi)
        # "failed": no rule can be made here (a company's policy, another antivirus, the firewall's service is off). The phone may
        # still come in through a rule of its own, as Tailscale has: the page opens, and still answers only the devices chosen
        self._phone_no_rule = r["why"] == "failed"
        if phone.waiting and (self._phone_no_rule or r["firewall"] not in ("closed", "blocked")):
            self._phone_apply()                    # open to the phones now
        self._phone_fw = (time.monotonic(), r["firewall"])
        if r["ok"]:
            self._log("Windows firewall ready for the phone page.", "ok")
        return r

    @_safe(lambda: {"on": False, "error": "internal error, see the log"})
    def phone_new_key(self) -> dict:
        """Every phone has to enter again."""
        self._phone_key(new=True)
        self._phone_apply()
        self._log("New key for the phone page: the phones have to enter again.", "ok")
        return self.phone_status()

    def _tell_bridge(self, line: str) -> bool:
        proc = self._ai_proc
        if proc is None or proc.poll() is not None:
            return False
        try:
            with self._pipe_lock:
                proc.stdin.write(line + "\n")
                proc.stdin.flush()
            return True
        except Exception:
            return False

    def _send_live(self, *keys: str) -> None:
        """Gives the running session the new value of these settings."""
        names = set(keys)
        if "auto" in names:
            names.add("gem_limit")            # given at PLAY only when auto-play was on
        if names & set(SR.CFG_KEYS):
            names |= set(SR.CFG_KEYS)
            rc = SR.RuleConfig.from_cfg(self._cfg)
            shown = getattr(self, "_rating", None)
            if shown and shown.get("unit") != SR.LADDERS[rc.ladder][1]:
                shown = self._rating = None        # trophies and medals are not the same count
            if rc.active and not shown:
                self._rating = self._rating_zero(rc)
        self._tell_bridge("set " + json.dumps({LIVE_CFG[k]: self._cfg[k] for k in LIVE_CFG if k in names and k in self._cfg},
                                              separators=(",", ":")))

    @staticmethod
    def _rating_zero(rc) -> dict:
        return {"unit": SR.LADDERS[rc.ladder][1], "net": 0, "peak": 0, "drawdown": 0, "matches": 0, "unread": 0, "current": rc.current}

    @_safe(lambda: {"ok": False})
    def select_model(self, name: str) -> dict:
        m = next((m for m in self._all_models if m["name"] == name), None)
        if m is None:
            return {"ok": False}
        if self._running() and name != (self._selected or {}).get("name"):
            return self._refuse("Stop the AI first, then change the model.")
        self._selected = m
        self._world_models[WORLD_KEYS[self._cfg["world"]]] = name
        self._save_prefs()
        self._log(f"Model for {WORLD_KEYS[self._cfg['world']]} → {name}", "ok")
        return {"ok": True}

    def _select_new(self, name: str) -> None:
        """A model that has just arrived is selected, but never in the middle of a session."""
        if self._running():
            self._log(f"{name} is ready: select it after this session.", "system")
        else:
            self.select_model(name)

    @_safe(list)
    def models(self) -> list[dict]:
        self._scan_models()
        return [self._model_row(m) for m in self._all_models]

    @_safe(lambda: {"ok": False})
    def import_model(self) -> dict:
        res = _open_pt_dialog(L.MODELE_DIR)
        if not res:
            return {"ok": False}
        src = Path(res)
        if not src.is_file():
            return {"ok": False}
        try:
            bridge = L.detect_checkpoint_bridge(src)
            problem = L.checkpoint_problem(src, bridge) if src.suffix.lower() in (".pt", ".onnx") else "not a .pt or .onnx file"
            if problem:
                self._log(f"{src.name} was not imported: {problem}.", "err")
                return {"ok": False}
            L.MODELE_DIR.mkdir(parents=True, exist_ok=True)
            dst = _free_model_path(src, L.MODELE_DIR / src.name)
            if not dst.exists():
                shutil.copy2(src, dst)
            if dst.name != src.name:
                self._log(f"A different model is already named {src.name}: imported as {dst.name}, nothing was replaced.", "warn")
            self._scan_models()
            self._select_new(dst.name)
            self._log(f"Model imported: {dst.name} (bridge: {L.detect_checkpoint_bridge(dst)})", "ok")
            return {"ok": True}
        except Exception as err:
            self._log(f"Unable to import model: {err}", "err")
            return {"ok": False}

    # ------------------------------------------------------------------ model download
    @_safe(list)
    def model_catalog(self) -> list[dict]:
        """Downloadable models, each marked installed when a file with its SHA-256 is in modele/."""
        self._scan_models()
        have = {m["sha256"]: m["name"] for m in self._all_models if m.get("sha256")}
        errs = getattr(self, "_dl_err", {})
        return [{"id": e["id"], "label": e["label"], "tag": e["bridge_tag"], "deck": e["deck"],
                 "source": ("GitHub" if e.get("release") or e.get("raw") else "Hugging Face") + f" ({e['repo']})",
                 "mb": round(e["size"] / 1048576, 1), "installed": have.get(e["sha256"]),
                 "in_use": bool(self._selected and have.get(e["sha256"]) == self._selected["name"]),
                 "error": errs.get(e["id"])} for e in MC.CATALOG]

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def download_model(self, entry_id: str) -> dict:
        with self._dl_lock:                       # asked on the PC and on the phone at the same moment: one download
            return self._download_model(entry_id)

    def _download_model(self, entry_id: str) -> dict:
        e = MC.entry(entry_id)
        if e is None:
            return {"ok": False, "error": "unknown model"}
        cur = getattr(self, "_dl", None)
        if cur and cur.get("state") == "running":
            return {"ok": False, "error": f"{cur['label']} is still downloading"}
        self._scan_models()
        have = next((m for m in self._all_models if m.get("sha256") == e["sha256"]), None)
        if have:
            self._select_new(have["name"])
            return {"ok": True, "already": have["name"]}
        self._dl_err = getattr(self, "_dl_err", {})
        self._dl_err.pop(e["id"], None)
        cancel = threading.Event()
        st = {"id": e["id"], "label": e["label"], "state": "running", "got": 0, "total": e["size"],
              "error": None, "name": None, "seq": 0}
        self._dl, self._dl_cancel = st, cancel
        self._log(f"Installing {e['label']} ({e['size'] / 1048576:.0f} MB) from {e['page']}…", "system")

        def prog(got: int, total: int) -> None:
            st["got"], st["total"] = got, total

        def tag_of(p: Path) -> str:
            return L.bridge_meta(L.detect_checkpoint_bridge(p))[0]

        def run() -> None:
            try:
                dst = MC.download(e, L.MODELE_DIR, tag_of, prog, cancel)
                self._scan_models()
                self._select_new(dst.name)
                st.update(state="done", name=dst.name)
                self._log(f"Model installed: {e['label']} ({dst.name}, bridge {e['bridge_tag']})", "ok")
            except MC.Cancelled:
                st.update(state="cancelled")
                self._log(f"Download cancelled: {e['label']}", "warn")
            except MC.DownloadError as err:
                st.update(state="error", error=str(err))
                self._dl_err[e["id"]] = str(err)
                self._log(f"Install failed: {e['label']}: {err}", "err")
            except Exception as err:
                _crash_write(f"download_model failed:\n{traceback.format_exc()}")
                st.update(state="error", error=f"unexpected error: {err}")
                self._dl_err[e["id"]] = st["error"]
                self._log(f"Install failed: {e['label']}: unexpected error: {err}", "err")
            st["seq"] += 1
        threading.Thread(target=run, daemon=True, name="model-download").start()
        return {"ok": True}

    @_safe(lambda: {"state": "idle"})
    def download_status(self) -> dict:
        """Progress of the current install; a finished one (done / error / cancelled) is reported once."""
        st = getattr(self, "_dl", None)
        if not st:
            return {"state": "idle"}
        out = dict(st)
        if st["state"] != "running":
            self._dl = None
        return out

    @_safe(lambda: {"ok": False})
    def cancel_download(self) -> dict:
        ev = getattr(self, "_dl_cancel", None)
        if ev is not None:
            ev.set()
        return {"ok": True}

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def uninstall_model(self, entry_id: str) -> dict:
        """Move an installed catalog model to the Recycle Bin (it can be restored from there)."""
        e = MC.entry(entry_id)
        if e is None:
            return {"ok": False, "error": "unknown model"}
        self._scan_models()
        m = next((m for m in self._all_models if m.get("sha256") == e["sha256"]), None)
        if m is None:
            return {"ok": True}
        if self._running() and self._selected and self._selected["name"] == m["name"]:
            return {"ok": False, "error": "Stop the AI first: it is using this model"}
        try:
            _recycle(Path(m["path"]))
        except OSError as err:
            self._log(f"Uninstall failed: {e['label']}: {err}", "err")
            return {"ok": False, "error": str(err)}
        self._scan_models()
        self._log(f"Model uninstalled (moved to the Recycle Bin): {e['label']} ({m['name']})", "ok")
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def ui_error(self, text: str) -> dict:
        """A display error in the window, shown once in the activity log so it can be reported."""
        msg = str(text)[:300]
        if msg not in self._ui_errors:
            self._ui_errors.add(msg)
            self._log(f"Display error: {msg}", "warn")
        return {"ok": True}

    # ------------------------------------------------------------------ graphics card pack (optional, see gpu_pack.py)
    def _gpu_busy(self) -> bool:
        return (self._gpu or {}).get("state") == "running"

    def _bridge_device(self, c: dict, info: dict) -> str:
        """What this session's bridge gets as --device. With the pack: the card only when the player switched it on, the
        pack passed its test and the model can use it, else the processor. Without it: the setting, as it is."""
        # pack: this bridge is given the pack. quiet: it has said nothing yet. played: a battle was looked for.
        self._gpu_run = run = {"pack": False, "dml": False, "again": self._gpu_again, "quiet": True, "played": False, "failed": False}
        if c["dev"] != "cuda" or not GP.present(L.SONDE_DIR):
            # Nothing of the pack is asked for, or nothing of it is on the disk: exactly as before the pack existed. The
            # bridge sorts out "auto" itself, and a "cuda" its PyTorch cannot do (it says so and uses the processor).
            return c["dev"]
        tag = L.bridge_meta(info["bridge"])[0]
        slow_mastermind = info["bridge"] == L.BRIDGE_MASTERMIND and os.environ.get("LIGHT_MASTERMIND_ORT") == "0"
        if info["bridge"] not in CARD_BRIDGES and not slow_mastermind:
            if not (c.get("dml") and info["bridge"] in ONNX_BRIDGES):      # with DirectML on, _bridge_onnx_card says what happens
                self._log(f"[GPU] {tag} runs on the processor: the graphics card is not used for this model.", "system")
            return "cpu"
        if self._gpu_off:
            self._log("[GPU] The graphics card could not be used last time: playing on the processor. "
                      "Switch \"Use the graphics card\" off and on to try it again.", "warn")
            return "cpu"
        if GP.state(L.SONDE_DIR, L.PYTHON_EXE) != "installed":
            self._log("[GPU] The graphics card pack is not ready: playing on the processor. See Setup & settings > AI.", "warn")
            return "cpu"
        card = (GP.read_mark(L.SONDE_DIR) or {}).get("card") or "NVIDIA"
        self._log(f"[GPU] {tag} runs on the graphics card ({card}).", "system")
        run["pack"] = True
        return "cuda"

    @_safe(lambda: {"state": "none", "nvidia": False})
    def gpu_state(self) -> dict:
        """What the "Graphics card" row of the settings shows."""
        if self._gpu_card is None:
            self._gpu_card = GP.nvidia()          # the card does not change while Light AI is open
        job, mark = self._gpu or {}, GP.read_mark(L.SONDE_DIR) or {}
        now = GP.state(L.SONDE_DIR, L.PYTHON_EXE)
        return {"state": "installing" if self._gpu_busy() else now, "nvidia": self._gpu_card["found"] or now != "none",
                "card": mark.get("card") or self._gpu_card["name"], "on": self._cfg.get("dev") == "cuda",
                "gb": round(GP.total() / 1e9, 1), "free_gb": GP.NEED_FREE // 10**9, "partial": GP.leftover(L.SONDE_DIR),
                "junk": GP.junk(L.SONDE_DIR),
                "why": str(mark.get("why") or "") if now == "unchecked" else "", "error": job.get("error") or "",
                "got": job.get("got", 0), "total": job.get("total", 0), "step": job.get("step", "")}

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def gpu_install(self) -> dict:
        """Download the pack, go on with a download that was cut, or test the card again. Never during a session."""
        with self._start_lock:                    # PLAY pressed at the same moment: one of the two is refused
            if self._gpu_busy():
                return {"ok": True}
            if self._running():
                return {"ok": False, "error": "Stop the AI first"}
            if self._upd["state"] in ("downloading", "installing"):
                return {"ok": False, "error": "Light AI is being updated"}
            if not self._python_ready():
                return {"ok": False, "error": "Light AI is not fully installed: run LightAI-Setup.exe again"}
            cancel = threading.Event()
            job = {"state": "running", "got": 0, "total": GP.total(), "step": "download", "error": ""}
            self._gpu, self._gpu_cancel = job, cancel
        self._log(f"[GPU] Installing the graphics card pack ({GP.total() / 1e9:.1f} GB to download)…", "system")

        def test(root: Path, python: Path, cancel: threading.Event | None = None) -> dict:
            return GP.check(root, python, L.AGENT_DIR / "gpu_pack.py", _child_env(), cancel)

        def run() -> None:
            try:
                card = GP.install(L.SONDE_DIR, L.PYTHON_EXE, lambda got, total, step: job.update(got=got, total=total, step=step),
                                  cancel, check_card=test)
                self._gpu_off = False
                job.update(state="done")
                self._log(f"[GPU] Graphics card pack installed and tested on {card}. "
                          "Switch on \"Use the graphics card\" in Setup & settings > AI to use it.", "ok")
            except GP.Cancelled:
                job.update(state="cancelled")
                self._log("[GPU] The card test was stopped. Press Try again to run it." if job["step"] == "check" else
                          "[GPU] Download of the graphics card pack stopped. It goes on from there next time.", "warn")
            except GP.CardError as err:
                job.update(state="error", error=str(err))
                self._log(f"[GPU] The pack is on the disk but the card test did not pass: {err} ({getattr(err, 'detail', '')})", "err")
            except GP.PackError as err:
                job.update(state="error", error=str(err))
                self._log(f"[GPU] The graphics card pack was not installed: {err}", "err")
            except Exception as err:
                _crash_write(f"gpu_install failed:\n{traceback.format_exc()}")
                job.update(state="error", error=f"unexpected error: {err}")
                self._log(f"[GPU] The graphics card pack was not installed: unexpected error: {err}", "err")
        threading.Thread(target=run, daemon=True, name="gpu-pack").start()
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def gpu_cancel(self) -> dict:
        if self._gpu_cancel is not None:
            self._gpu_cancel.set()
        return {"ok": True}

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def gpu_remove(self) -> dict:
        """Delete the pack, and what an unfinished download left. The AI plays on the processor again."""
        with self._start_lock:                    # a session that starts now starts after it, without the pack
            if self._running():
                return {"ok": False, "error": "Stop the AI first"}
            if self._gpu_busy():
                return {"ok": False, "error": "The pack is being installed: cancel it first"}
            try:
                GP.remove(L.SONDE_DIR)
            except GP.PackError as err:
                self._log(f"[GPU] {err}", "err")
                return {"ok": False, "error": str(err)}
            self._gpu = None
            if self._cfg.get("dev") == "cuda":
                self._cfg["dev"] = "auto"
                self._save_prefs()
        self._log("[GPU] Graphics card pack removed. The AI plays on the processor.", "ok")
        return {"ok": True}

    # ------------------------------------------------------------------ DirectML pack (optional, see dml_pack.py)
    def _dml_busy(self) -> bool:
        return (self._dml or {}).get("state") == "running"

    def _bridge_onnx_card(self, c: dict, info: dict) -> bool:
        """This session's bridge gets "--onnx-card": the player switched DirectML on, its pack passed its test and the
        model is an ONNX one. The bridge then lets the card play only when it is faster than the processor (onnx_card.py)."""
        if not c.get("dml") or info["bridge"] not in ONNX_BRIDGES or not DP.present(L.SONDE_DIR):
            return False
        if info["bridge"] == L.BRIDGE_MASTERMIND and os.environ.get("LIGHT_MASTERMIND_ORT") == "0":
            return False                          # Mastermind without its fast mode is a PyTorch model
        if self._dml_off:
            self._log("[GPU] DirectML could not be loaded last time: playing on the processor. Switch it off and on to try it again.", "warn")
            return False
        if DP.state(L.SONDE_DIR) != "installed":
            self._log("[GPU] The DirectML pack is not ready: playing on the processor. See Setup & settings > AI.", "warn")
            return False
        tag = L.bridge_meta(info["bridge"])[0]
        self._log(f"[GPU] DirectML is on for {tag}: the graphics card plays only if it is faster than the processor.", "system")
        self._gpu_run["dml"] = True
        return True

    @_safe(lambda: {"state": "none", "found": False})
    def dml_state(self) -> dict:
        """What the "Graphics card (AMD, Intel, NVIDIA)" row of the settings shows."""
        if self._dml_cards is None:
            self._dml_cards = DP.cards()          # the cards do not change while Light AI is open
        job, mark = self._dml or {}, DP.read_mark(L.SONDE_DIR) or {}
        now = DP.state(L.SONDE_DIR)
        return {"state": "installing" if self._dml_busy() else now, "found": bool(self._dml_cards) or now != "none",
                "cards": " / ".join(self._dml_cards), "on": bool(self._cfg.get("dml")), "mb": round(DP.total() / 1e6),
                "partial": DP.leftover(L.SONDE_DIR), "junk": DP.junk(L.SONDE_DIR),
                "why": str(mark.get("why") or "") if now == "unchecked" else "", "error": job.get("error") or "",
                "got": job.get("got", 0), "total": job.get("total", 0), "step": job.get("step", "")}

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def dml_install(self) -> dict:
        """Download the DirectML pack, go on with a download that was cut, or test the card again. Never during a session."""
        with self._start_lock:                    # PLAY pressed at the same moment: one of the two is refused
            if self._dml_busy():
                return {"ok": True}
            if self._running():
                return {"ok": False, "error": "Stop the AI first"}
            if self._upd["state"] in ("downloading", "installing"):
                return {"ok": False, "error": "Light AI is being updated"}
            if not self._python_ready():
                return {"ok": False, "error": "Light AI is not fully installed: run LightAI-Setup.exe again"}
            cancel = threading.Event()
            job = {"state": "running", "got": 0, "total": DP.total(), "step": "download", "error": ""}
            self._dml, self._dml_cancel = job, cancel
        self._log(f"[GPU] Installing the DirectML pack ({DP.total() / 1e6:.0f} MB to download)…", "system")

        def test(root: Path, python: Path, cancel: threading.Event | None = None) -> dict:
            return DP.check(root, python, L.AGENT_DIR / "dml_pack.py", _child_env(), cancel)

        def run() -> None:
            try:
                card = DP.install(L.SONDE_DIR, L.PYTHON_EXE, lambda got, total, step: job.update(got=got, total=total, step=step),
                                  cancel, check_card=test)
                self._dml_off = False
                job.update(state="done")
                self._log(f"[GPU] DirectML pack installed and tested on {card}. Switch it on in Setup & settings > AI to use it.", "ok")
            except GP.Cancelled:
                job.update(state="cancelled")
                self._log("[GPU] The card test was stopped. Press Try again to run it." if job["step"] == "check" else
                          "[GPU] Download of the graphics card pack stopped. It goes on from there next time.", "warn")
            except GP.CardError as err:
                job.update(state="error", error=str(err))
                self._log(f"[GPU] The pack is on the disk but the card test did not pass: {err} ({getattr(err, 'detail', '')})", "err")
            except GP.PackError as err:
                job.update(state="error", error=str(err))
                self._log(f"[GPU] The DirectML pack was not installed: {err}", "err")
            except Exception as err:
                _crash_write(f"dml_install failed:\n{traceback.format_exc()}")
                job.update(state="error", error=f"unexpected error: {err}")
                self._log(f"[GPU] The DirectML pack was not installed: unexpected error: {err}", "err")
        threading.Thread(target=run, daemon=True, name="dml-pack").start()
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def dml_cancel(self) -> dict:
        if self._dml_cancel is not None:
            self._dml_cancel.set()
        return {"ok": True}

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def dml_remove(self) -> dict:
        """Delete the DirectML pack, and what an unfinished download left. The ONNX models play on the processor again."""
        with self._start_lock:                    # a session that starts now starts after it, without the pack
            if self._running():
                return {"ok": False, "error": "Stop the AI first"}
            if self._dml_busy():
                return {"ok": False, "error": "The pack is being installed: cancel it first"}
            try:
                DP.remove(L.SONDE_DIR)
            except GP.PackError as err:
                self._log(f"[GPU] {err}", "err")
                return {"ok": False, "error": str(err)}
            self._dml = None
            if self._cfg.get("dml"):
                self._cfg["dml"] = False
                self._save_prefs()
        self._log("[GPU] DirectML pack removed.", "ok")
        return {"ok": True}

    # ------------------------------------------------------------------ new version of Light AI
    def _update_at_start(self) -> None:
        time.sleep(3.0)
        self.check_update(manual=False)
        if not self._cfg.get("auto_update") or self._upd["state"] != "available":
            return
        tried = self._prefs.get("update_tried") == self._upd["version"]
        if self._upd_asset and not self._running() and not tried and self.install_update().get("ok"):
            return
        if tried:
            self._log(f"The automatic update to {self._upd['version']} did not finish last time: update from the window.", "warn")
        self._upd = {**self._upd, "ask": True, "tried": tried}       # not by itself: the window asks the player

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def check_update(self, manual: bool = True) -> dict:
        """Ask GitHub if a newer Light AI exists. Changes nothing on the PC."""
        if self._upd["state"] in ("downloading", "installing"):
            return {"ok": True, **self._upd}
        try:
            new = UP.check(VERSION, L.SONDE_DIR)
        except Exception as err:
            if manual:
                self._log(f"Update check failed: {err}", "warn")
            return {"ok": False, "error": "GitHub could not be reached. Check your Internet connection."}
        if new is None:
            self._upd, self._upd_asset = {"state": "none"}, None
            return {"ok": True, "state": "none"}
        self._upd_asset = new["asset"]
        self._upd = {"state": "available", "version": new["version"], "notes": new["notes"],
                     "mb": round(new["asset"]["size"] / 1048576) if new["asset"] else 0, "error": None}
        self._log(f"Light AI {new['version']} is available (you have {VERSION}).", "ok")
        return {"ok": True, **self._upd}

    @_safe(lambda: {"ok": False, "error": "internal error, see the log"})
    def install_update(self) -> dict:
        """Download the Setup of the new version, check it, start it and close Light AI (it opens again by itself)."""
        if self._running():
            return {"ok": False, "error": "Stop the AI first"}
        if (getattr(self, "_dl", None) or {}).get("state") == "running":
            return {"ok": False, "error": "A model is still downloading"}
        if self._gpu_busy() or self._dml_busy():
            return {"ok": False, "error": "The graphics card pack is still being installed"}
        if not FROZEN or not self._upd_asset:      # started from the source files, or a release without a Setup
            os.startfile(UP.PAGE)
            return {"ok": True, "page": True}
        if not self._upd_lock.acquire(blocking=False):
            return {"ok": True}
        asset, self._upd = self._upd_asset, {**self._upd, "state": "downloading", "got": 0, "total": self._upd_asset["size"], "error": None}

        def prog(got: int, total: int) -> None:
            self._upd = {**self._upd, "got": got, "total": total}

        def run() -> None:
            try:
                setup = UP.download(asset, L.RUNS_DIR / "update", prog)
                if self._running():
                    raise MC.DownloadError("the AI is playing: update after this session")
                self._upd = {**self._upd, "state": "installing"}
                self._log(f"Installing Light AI {self._upd['version']}: this window closes and opens again.", "ok")
                time.sleep(1.5)                    # time to read it
                if self._running():
                    raise MC.DownloadError("the AI is playing: update after this session")
                self._save_prefs(update_tried=self._upd["version"])
                UP.install(setup, L.SONDE_DIR)
                self._close_other_windows()        # Light AI only ends with its last window, and the Setup waits for that
                if self._window is not None:
                    self._window.destroy()
            except Exception as err:
                self._log(f"Update failed: {err}", "err")
                self._note(f"Update failed: {err}")
                self._upd = {**self._upd, "state": "available", "error": str(err)}
            finally:
                self._upd_lock.release()
        threading.Thread(target=run, daemon=True, name="update").start()
        return {"ok": True}

    # ------------------------------------------------------------------ sharing battles (opt-in)
    def _may_share(self) -> bool:
        """Read again from the file each time: "off" in one window stops the others too."""
        return bool(self._cfg.get("telemetry")) and telemetry_uploader.still_allowed(L.PREFS_PATH, _telemetry_url())

    @_safe(lambda: {"ok": False, "error": "upload failed", "total": 0, "uploaded": [], "failed": []})
    def upload_replays(self) -> dict:
        url = _telemetry_url()
        if not url:
            return {"ok": False, "error": "Set a telemetry endpoint URL first.", "total": 0, "uploaded": [], "failed": []}
        db_path = L.SONDE_DIR / "recordings" / "replays.db"
        if not self._upload_lock.acquire(blocking=False):
            return {"ok": True, "total": 0, "uploaded": [], "failed": []}      # already sending
        try:
            total = {"ok": True, "total": 0, "uploaded": [], "failed": []}
            while self._may_share():
                res = telemetry_uploader.upload_pending(
                    db_path, url, should_pause=lambda: self._running() or not self._may_share(),
                    models_dir=L.MODELE_DIR)
                total["ok"] = res["ok"]
                total["total"] = max(total["total"], res["total"])
                total["uploaded"] += res["uploaded"]
                total["failed"] = res["failed"]
                if not res["paused"]:
                    break
                while self._may_share() and self._running():      # a session is running: go on after it
                    time.sleep(5.0)
            if total["uploaded"] or total["failed"]:
                bad = len(total["failed"])
                self._log(f"Battles shared: {len(total['uploaded'])}" + (f", {bad} not sent yet (tried again later)" if bad else ""),
                          "warn" if bad else "ok")
            return total
        finally:
            self._upload_lock.release()

    @_safe(lambda: {"ok": False})
    def open_folder(self, which: str) -> None:
        if which == "models":
            d = L.MODELE_DIR
        elif which == "recordings":
            d = L.SONDE_DIR / "recordings"
        else:
            d = L.RUNS_DIR
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))
        return {"ok": True}

    @_safe(None)
    # ------------------------------------------------------------------ deck copy
    def parse_deck(self, text: str) -> dict:
        d = _parse_deck_link(text)
        return {"ok": True, "cards": d["cards"]} if d else {"ok": False, "error": "No deck in this link"}

    def copy_deck(self, text: str) -> dict:
        d = _parse_deck_link(text)
        if not d:
            return {"ok": False, "error": "No deck found: use a deck's Copy Deck link"}
        if self._running():
            return {"ok": False, "error": "Stop the AI first: copying a deck opens the game's deck screen"}
        serial = str(self._cfg["adb"]) or L.DEFAULT_ADB_SERIAL
        if not L.adb_connected(serial):
            return {"ok": False, "error": f"Deck copy needs MuMu's ADB, even in Rootless mode, and nothing answered on {serial}. "
                                          "Open MuMu and check the ADB address in Settings"}
        last = getattr(self, "_last_copy", (None, 0.0))
        if last[0] == d["url"] and time.time() - last[1] < 5:
            return {"ok": True, "names": "already sent", "cards": d["cards"]}
        world = self._cfg["world"]
        pkg = GAME_PACKAGES.get(world, GAME_PACKAGES["cr"])
        try:
            r = subprocess.run([str(L.ADB_EXE), "-s", serial, "shell",
                                f"am start -a android.intent.action.VIEW -p {pkg} -d '{d['url']}'"],
                               capture_output=True, text=True, timeout=15, creationflags=L.CREATE_NO_WINDOW)
            out = (r.stdout + r.stderr).strip()
            ok = r.returncode == 0 and "Error" not in out
        except Exception as err:
            ok, out = False, str(err)
        self._last_copy = (d["url"], time.time()) if ok else (None, 0.0)
        names = ", ".join(c["name"] for c in d["cards"][:4]) + "…"
        if not ok:
            why = "the game does not accept copy links" if "unable to resolve" in out.lower() else out[-160:]
            self._log(f"Deck copy failed: {why}", "err")
            return {"ok": False, "error": f"Not sent: {why}"}
        try:
            path = COPIED_DECKS_PATH()
            items = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
            # the link of a deck does not say which cards are Evo or Hero: the page it was copied from does
            forms = [c["form"] for c in d["cards"]]
            for x in [*self.rapi_decks().get("decks", []), *items]:
                if any(forms):
                    break
                if x.get("url") == d["url"]:
                    forms = x.get("forms") or [c.get("form", 0) for c in x.get("cards", ())]
            items = [x for x in items if x.get("ids") != d["ids"]]
            items.insert(0, {"ids": d["ids"], "url": d["url"], "forms": forms, "world": world, "t": time.strftime("%Y-%m-%d %H:%M")})
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(items[:40], indent=1), encoding="utf-8")
        except Exception:
            pass
        self._log(f"Deck sent to MuMu: {', '.join(c['name'] for c in d['cards'])}", "ok")
        if self._window is not None:
            try:
                self._window.evaluate_js("window.__deckCopied&&window.__deckCopied()")
            except Exception:
                pass
        return {"ok": True, "names": names, "cards": d["cards"]}

    def copied_decks(self) -> list:
        try:
            items = json.loads(COPIED_DECKS_PATH().read_text(encoding="utf-8"))
        except Exception:
            return []
        out = []
        for x in items:
            d = _parse_deck_link(x.get("url", ""))
            if d:
                for c, f in zip(d["cards"], x.get("forms") or ()):
                    if f in (1, 2) and not c["form"]:
                        c.update(form=f, name=_FORM_PREFIX.get(f, "") + c["name"])
                out.append({"cards": d["cards"], "url": d["url"], "t": x.get("t", ""), "world": x.get("world", "cr")})
        return out

    def _set_rapi_decks(self, page, title, items) -> dict:
        """Decks harvested from a RoyaleAPI page (data from the site: every field is checked)."""
        def num(v):
            try:
                v = float(v)
                return v if v == v and abs(v) < 1e9 else None
            except (TypeError, ValueError):
                return None
        decks = []
        for it in (items or [])[:60]:
            if not isinstance(it, dict):
                continue
            d = _parse_deck_link(it.get("link"))
            if not d:
                continue
            forms = it.get("forms") if isinstance(it.get("forms"), list) else []
            ks = it.get("keys") if isinstance(it.get("keys"), list) else []
            if len(ks) == 8 and all(isinstance(k, str) and len(k) < 40 for k in ks):
                import re as _re
                pairs = [(_split_key(k)[0], i) for k, i in zip(ks, d["ids"]) if _re.fullmatch(r"[a-z0-9-]+", k)]
                if len(pairs) == 8:
                    _learn_card_keys(pairs)
            cards = []
            for i, c in enumerate(d["cards"]):
                f = forms[i] if i < len(forms) and forms[i] in (0, 1, 2) else 0
                cards.append({"id": c["id"], "form": f, "name": _FORM_PREFIX.get(f, "") + c["name"]})
            decks.append({"url": d["url"], "cards": cards, "name": str(it.get("name") or "")[:60],
                          "elixir": num(it.get("elixir")), "win": num(it.get("win")), "usage": num(it.get("usage")),
                          "games": num(it.get("games")), "rating": num(it.get("rating"))})
        if not decks:
            return {"ok": False}
        page = str(page or "")
        data = {"page": page if page.startswith("https://royaleapi.com/") else ROYALEAPI_URL,
                "title": str(title or "")[:80], "t": time.strftime("%H:%M"), "decks": decks}
        self._rapi_decks = data
        try:
            (L.RUNS_DIR / "royaleapi_decks.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
        except Exception:
            pass
        ev = getattr(self, "_rapi_loaded", None)
        if ev is not None:
            ev.set()
        if self._window is not None:
            try:
                self._window.evaluate_js("window.__rapiDecks&&window.__rapiDecks()")
            except Exception:
                pass
        return {"ok": True, "n": len(decks)}

    def rapi_decks(self) -> dict:
        data = getattr(self, "_rapi_decks", None)
        if data is None:
            try:
                data = json.loads((L.RUNS_DIR / "royaleapi_decks.json").read_text(encoding="utf-8"))
            except Exception:
                data = {"decks": []}
            self._rapi_decks = data
        return data

    def load_rapi_decks(self) -> dict:
        """Load RoyaleAPI's popular decks in a hidden window, read them, close it (about 10-30 s)."""
        import webview
        self._rapi_loaded = threading.Event()
        win = webview.create_window("RoyaleAPI (loading)", ROYALEAPI_URL, js_api=_DeckBridge(self), hidden=True,
                                    width=1280, height=860)

        def _inject():
            try:
                win.evaluate_js(_RAPI_JS)
            except Exception:
                pass

        win.events.loaded += _inject
        ok = self._rapi_loaded.wait(60)
        self._rapi_loaded = None
        try:
            win.destroy()
        except Exception:
            pass
        if not ok:
            return {"ok": False, "error": "RoyaleAPI did not answer: try Open RoyaleAPI"}
        return {"ok": True, "n": len(self.rapi_decks().get("decks", []))}

    def open_royaleapi(self) -> dict:
        import webview
        win = getattr(self, "_rapi_win", None)
        if win is not None:
            try:
                win.restore(); win.show()
                return {"ok": True}
            except Exception:
                self._rapi_win = None
        win = webview.create_window("RoyaleAPI — blue button: copy the link · orange button: send to MuMu", ROYALEAPI_URL,
                                    js_api=_DeckBridge(self), width=1280, height=860, background_color="#0e1116")

        def _inject():
            try:
                win.evaluate_js(_RAPI_JS)
            except Exception:
                pass

        def _closed():
            self._rapi_win = None

        win.events.loaded += _inject
        win.events.closed += _closed
        self._rapi_win = win
        return {"ok": True}

    def history(self) -> dict:
        """Matches of the current world (runs without a world tag are legacy Clash Royale runs)."""
        self._model_stats = self._compute_model_stats()
        try:
            wmap = json.loads(WORLD_MAP_PATH().read_text("utf-8")) if WORLD_MAP_PATH().is_file() else {}
        except Exception:
            wmap = {}
        world = self._cfg["world"]
        sha_to_name = {m["sha256"]: m["name"] for m in self._all_models if m.get("sha256")}
        # results live at runs/<session>/[match_NN/]result.json: a shallow search avoids walking every frame folder
        found = list(L.RUNS_DIR.glob("*/*/result.json")) + list(L.RUNS_DIR.glob("*/result.json")) if L.RUNS_DIR.is_dir() else []
        files = sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
        rows, cmp, by_deck, by_mode, draws = [], {}, {}, {}, 0
        deck_of: dict = {}
        for rp in files:
            try:
                d = json.loads(rp.read_text("utf-8"))
                if L.run_world(rp, d, wmap) != world:
                    continue
                won = d.get("won")
                mname = d.get("checkpoint")
                if not mname:
                    sha = d.get("checkpoint_sha256")
                    if not sha and (rp.parent / "identity.json").is_file():
                        sha = json.loads((rp.parent / "identity.json").read_text("utf-8")).get("checkpoint_sha256")
                    mname = sha_to_name.get(sha, "older / unknown")
                ck = (mname, d.get("bridge"))
                if ck not in deck_of:  # opening each model file per match was most of the page's load time
                    bridge = d.get("bridge") or (L.detect_checkpoint_bridge(L.MODELE_DIR / mname)
                                                 if (L.MODELE_DIR / mname).is_file() else L.BRIDGE_LIGHT_V4)
                    deck_of[ck] = L.expected_deck_for_model(mname, bridge)[0]
                deck = deck_of[ck]
                cards = _deck_cards(d.get("deck") or (), d.get("deck_forms"))
                deck_key = "|".join(f"{c['id']}:{c['form']}" for c in sorted(cards, key=lambda c: c["id"]))
                mode = _mode_label(d)
                rows.append({"won": won, "draw": won is None and bool(d.get("terminated")), "model": mname, "deck": deck, "cards": cards, "deck_key": deck_key,
                             "mode": mode, "crowns": _my_crowns(d.get("crowns"), d.get("owner"), d),
                             "plays": L.plays_text(d),
                             "elixir": d.get("avg_elixir"),
                             "played": dt.datetime.fromtimestamp(rp.stat().st_mtime).strftime("%Y-%m-%d %H:%M")})
                if won is not None or d.get("terminated"):
                    i = 2 if won is None else 0 if won else 1        # wins, losses, draws
                    cmp.setdefault(mname, [0, 0, 0])[i] += 1
                    if deck_key:
                        by_deck.setdefault(deck_key, {"cards": cards, "w": 0, "l": 0, "d": 0})["wld"[i]] += 1
                    by_mode.setdefault(mode, [0, 0, 0])[i] += 1
                    draws += i == 2
            except Exception:
                pass
        w = sum(1 for r in rows if r["won"] is True)
        lo = sum(1 for r in rows if r["won"] is False)
        best = cur = 0
        for r in reversed(rows):
            if r["won"] is True:
                cur += 1
                best = max(best, cur)
            elif r["won"] is False:
                cur = 0
        cmp_list = sorted(([n, *c] for n, c in cmp.items()), key=lambda x: -sum(x[1:]))
        decks = sorted(({"key": k, **v} for k, v in by_deck.items()), key=lambda x: -(x["w"] + x["l"] + x["d"]))
        modes = sorted(([m, *c] for m, c in by_mode.items()), key=lambda x: -sum(x[1:]))
        return {"rows": rows[:5000], "wins": w, "losses": lo, "draws": draws, "best": best, "cmp": cmp_list,
                "decks": decks, "modes": modes}

    @_safe(lambda: {"ok": False})
    def test_adb(self) -> dict:
        if self._rootless_on():
            return {"ok": self._rootless_check()}
        ok = L.adb_connected(str(self._cfg["adb"]))
        self._log(f"ADB test ({self._cfg['adb']}): {'connected' if ok else 'offline'}", "ok" if ok else "err")
        self._status_seq = 1
        return {"ok": ok}

    @_safe(lambda: {"ok": False})
    def prepare_probe(self) -> dict:
        if self._busy_probe or self._running():
            return {"ok": False}
        self._busy_probe = True
        since = self._log_id

        def _w() -> None:
            try:
                if self._rootless_on():
                    ok = self._rootless_check()
                else:
                    self._prepare_now = True          # asked by hand: start it even if "on start" is off
                    ok = self._ensure_probe_ready()
                self._note("MuMu is ready" if ok else self._last_error(since) or "MuMu is not ready: see Session activity")
            except Exception as err:
                self._log(f"Probe preparation failed: {err}", "err")
                self._note(f"Probe preparation failed: {err}")
            finally:
                self._busy_probe = self._prepare_now = False
                self._status_seq = 1
        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def toggle_ai(self) -> dict:
        if self._running():
            if time.monotonic() - self._play_at < 0.6:      # PLAY on the PC and on the phone at nearly the same moment:
                return {"ok": True}                         # the second press must not stop what the first one started
            return self.stop_ai()
        self._play_at = time.monotonic()
        return self.start_ai()

    @_safe(lambda: {"ok": False})
    def stop_after_match(self, on: bool) -> dict:
        self._stop_after = bool(on) and self._running() and self._live is not None
        self._tell_bridge(f"finish {'on' if self._stop_after else 'off'}")      # an interrupted match sends no result
        if self._stop_after:
            self._log("The AI will stop after this match.", "system")
        return {"ok": self._stop_after == bool(on)}

    @_safe(lambda: {"ok": False})
    def set_compact(self, on: bool) -> dict:
        on = bool(on)
        if on == self._cfg["compact"] or self._window is None:
            return {"ok": True, "value": self._cfg["compact"]}
        self._save_geometry()
        self._cfg["compact"] = on
        geo = self._geometry(on)
        _resize_window(self._window, (geo["w"], geo["h"]), COMPACT_MIN if on else FULL_MIN,
                       (geo["x"], geo["y"]) if "x" in geo else None)
        self._save_prefs()
        return {"ok": True, "value": on}

    def _geometry(self, compact: bool) -> dict:
        geo = self._prefs.get("compact_window" if compact else "app_window")
        geo = dict(geo) if isinstance(geo, dict) else {}
        low, size = (COMPACT_MIN, COMPACT_SIZE) if compact else (FULL_MIN, (1366, 768))
        out = {"w": max(low[0], int(geo.get("w", size[0]))), "h": max(low[1], int(geo.get("h", size[1])))}
        if "x" in geo and "y" in geo and int(geo["x"]) > -5000 and int(geo["y"]) > -5000:
            out.update(x=int(geo["x"]), y=int(geo["y"]))
        return _fit_screen(out, _work_area(out))

    def _save_geometry(self) -> None:
        try:
            geo = _window_geometry()
        except Exception:
            return                            # minimised or maximised: keep the last good one
        if geo["x"] > -5000 and geo["y"] > -5000 and (self._cfg["compact"] or (geo["w"] >= 800 and geo["h"] >= 500)):
            key = "compact_window" if self._cfg["compact"] else "app_window"
            self._prefs[key] = geo
            self._save_prefs(**{key: geo})

    @staticmethod
    def _end_bridge(proc) -> None:
        """Demande au bridge de finir son geste puis de quitter ; force l'arret s'il ne repond pas."""
        try:
            proc.stdin.write("stop\n")
            proc.stdin.flush()
            proc.wait(timeout=3)
            return
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    @_safe(lambda: {"ok": False})
    def stop_ai(self) -> dict:
        self._by_user = True
        return self._stop("Stopped by user. Bridge detached.")

    def _stop(self, text: str) -> dict:
        self._cancel_start = True             # read by _run_session, before and just after the bridge starts
        proc = self._ai_proc
        if proc is None and self._starting:
            self._log("Stop requested: the AI will not start.", "system")
        if proc is not None and proc.poll() is None:
            self._log(text, "system")
            threading.Thread(target=self._end_bridge, args=(proc,), daemon=True).start()
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def start_ai(self) -> dict:
        with self._start_lock:                    # PLAY on the PC and on the phone at the same moment: one session, not two
            return self._start_ai()

    def _start_ai(self, again: bool = False) -> dict:
        """again: the session that starts by itself after the graphics card pack ended the bridge. A STOP pressed around
        that moment is kept: the new session reads it before it starts anything."""
        if self._running():
            return {"ok": False}
        if self._upd["state"] == "installing":
            return self._refuse("Light AI is being updated: press PLAY once it has opened again.")
        if self._gpu_busy() or self._dml_busy():      # 2 GB to download and unpack would slow the game
            return self._refuse("The graphics card pack is being installed: press PLAY when it is done, or cancel it in Setup & settings > AI.")
        if self._busy_probe:
            return self._refuse("The probe is being prepared: press PLAY again when it is done.")
        info = self._selected
        if info is not None and not info["path"].is_file():
            self._scan_models()  # the file was deleted or moved outside Light AI: forget it
            return self._refuse(f"The model file {info['name']} is no longer in the models folder. "
                                "Pick another model, or install it again in Models & Bridges.", "err")
        if info is None:
            return self._refuse("Select or import a model first (.pt or .onnx). See README, Models.", "err")
        if info["problem"]:
            return self._refuse(f"{info['name']}: {info['problem']}. Pick another model.", "err")
        if not self._python_ready():
            return {"ok": False, "error": "Light AI is not fully installed: run LightAI-Setup.exe again"}
        self._starting, self._cancel_start, self._gpu_again = True, again and self._cancel_start, again
        self._stop_after, self._live, self._in_match = False, None, False
        self._end_reason, self._by_user, self._active_deck_cids = "", again and self._by_user, []
        self._reset_counters()
        self._run_losses = self._run_games = 0
        self._session_no += 1
        self._session_t0 = time.monotonic()
        if self._session_no > 1:              # an ending session may not have done it yet
            self._tag_new_runs()
        self._session_world = self._cfg["world"]
        self._runs_before = self._session_dirs()
        self._log(f"Start requested · {WORLD_KEYS[self._session_world]} · model {info['name']}", "system")
        threading.Thread(target=self._run_session, args=(info, self._session_no), daemon=True).start()
        return {"ok": True}

    def _reset_counters(self) -> None:
        """The figures of the "current session": from zero at each PLAY."""
        self._wins = self._losses = self._draws = self._plays = self._streak = self._best = 0
        self._crowns = [0, 0]

    def _run_session(self, info: dict, number: int) -> None:
        since, code, again = self._log_id, None, False
        try:
            c = dict(self._cfg)               # what this session starts with; a change made meanwhile is sent below
            rootless = self._rootless_on()
            if not rootless and not self._ensure_probe_ready():
                return
            if self._cancel_start:
                self._log("Stopped before the AI started.", "system")
                return
            dev = self._bridge_device(c, info)
            cmd = [str(L.PYTHON_EXE), "-u", str(L.BRIDGE_SCRIPT), "--serial", str(c["adb"]),
                   "--port", str(c["port"]), "--checkpoint", str(info["path"]),
                   "--device", dev, "--loop-matches", str(max(1, int(c["matches"])))]
            if self._bridge_onnx_card(c, info):
                cmd.append(DP.FLAG)
            if c["world"] == "nr":
                if getattr(self, "_nulls_backend", "") == "reader":
                    # Lecteur externe sans Frida (lecture seule, vue riche legere)
                    cmd += ["--probe", str(L.NULLS_READER_PATH), "--no-strict-gate"]
                else:
                    cmd += ["--probe", str(L.NULLS_PROBE_PATH), "--no-strict-gate"]
            if c["mode"] == "Hybrid":
                cmd.append("--hybrid")
            elif c["mode"] == "Stochastic":
                cmd.append("--stochastic")
            if not c["rich"]:
                cmd.append("--no-rich")
            if c["auto"]:
                cmd.append("--auto-ui")
            if c.get("start_first"):
                cmd.append("--start-battle")
            # Le bridge ne s'arrete sur une serie de defaites que si l'option est cochee dans l'app.
            cmd += ["--stop-after-losses", "3" if c["stop3"] else "0"]
            gems = max(0, min(9999, int(c.get("gem_limit", 0))))
            if gems and c["auto"]:
                cmd += ["--gem-limit", str(gems)]
                self._log(f"[GEMS] The bot may spend up to {gems} gems on challenge entries this session.", "warn")
                if int(c["matches"]) < 15:
                    self._log(f"[GEMS] One challenge can last 14 matches, and the bot stops after {int(c['matches'])}: raise "
                              "\"Matches to play\" in the settings to play several challenges.", "warn")
            elif gems:
                self._log("[GEMS] Auto-play is off: the bot will not enter a challenge, so it spends no gems.", "warn")
            if not c.get("record_replays", True):
                cmd.append("--no-record")
            elif c.get("telemetry") and _telemetry_url():
                cmd += ["--telemetry-url", _telemetry_url()]
            if c.get("emotes", "off") != "off":
                cmd += ["--emotes", c["emotes"], "--emote-button", str(c.get("emote_btn") or EM.DEFAULT_BUTTON)]
            rc = SR.RuleConfig.from_cfg(c)
            self._rating = None
            if rc.floor_on and (rc.floor or rc.target) and not rc.knows_current:
                if c["world"] == "cr" and rc.ladder == "trophies":
                    self._log("[SESSION] Floor / target: your trophies are read from the game in the first battle.", "system")
                else:
                    self._log(f"[SESSION] Floor / target ignored: fill in your current {SR.LADDERS[rc.ladder][1]} in "
                              "Setup & settings first.", "warn")
            if rc.active:
                cmd += ["--rating-rules", json.dumps(rc.to_dict())]
                self._rating = self._rating_zero(rc)
                self._log(f"[SESSION] Stop rules on {SR.LADDERS[rc.ladder][1]}: " + ", ".join(
                    t for t in (f"up +{rc.up}" if rc.up else "", f"drop {rc.down} from the "
                                f"{'session best' if rc.drop_from == 'peak' else 'start'}" if rc.down else "",
                                f"floor {rc.floor}" if rc.floor_on and rc.floor else "",
                                f"target {rc.target}" if rc.floor_on and rc.target else "") if t), "system")
            env = _child_env()
            env["PYTHONPATH"] = L.FIRSTLIGHT_ROOT
            env["PYTHONIOENCODING"] = "utf-8"
            env["LIGHT_HUMAN_TOUCH"] = "1" if c.get("human", True) else "0"
            env["LIGHT_HUMAN_DRAG_RATE"] = "0.25" if c.get("human_drag", False) else "0"
            env["LIGHT_STOP_PIPE"] = "1"
            env["LIGHT_ROOTLESS"] = "1" if rootless else "0"
            self._log(f"Starting bridge {info['bridge']} · model {info['name']} ({info['mb']:.1f} MB)", "ok")
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace", env=env, cwd=str(L.AGENT_DIR),
                                    creationflags=L.CREATE_NO_WINDOW)
            self._ai_proc = proc
            late = [k for k in LIVE_CFG if self._cfg.get(k) != c.get(k)]
            if late:
                self._send_live(*late)
            if self._cancel_start:            # STOP arrived while the bridge was being launched
                threading.Thread(target=self._end_bridge, args=(proc,), daemon=True).start()
            self._starting = False
            assert proc.stdout is not None
            _MUMU_NOISE = (
                "after convert, x_point:",
                "product: MuMuPlayer",
                "nemu_connect instance_name:",
                "connect not same day",
            )
            for raw in proc.stdout:
                line = raw.rstrip()
                if not line:
                    continue
                if line.startswith(_MUMU_NOISE) or (", rotation:" in line and "product_major:" in line):
                    continue
                if number == self._session_no:
                    self._handle_line(line)
            code = proc.wait()
            self._log(f"AI exited (code {code}).", "system" if code == 0 else "warn")
            # The pack's PyTorch ended the bridge as it loaded (a library that is missing, or that crashes without a word):
            # once more, without it. Never after the bridge said anything else or looked for a battle, and never twice.
            run = self._gpu_run
            again = bool((run.get("pack") or run.get("dml")) and number == self._session_no and not self._by_user and not self._cancel_start
                         and not run["again"] and not run["played"] and (code == GP.RESTART_ON_CPU or (code != 0 and run["quiet"])))
            if again:
                self._gpu_off, self._dml_off = self._gpu_off or bool(run.get("pack")), self._dml_off or bool(run.get("dml"))
                self._end_reason = "The graphics card could not be used: the AI starts again on the processor"
                self._log(f"[GPU] {self._end_reason}.", "warn")
            elif run.get("pack") and number == self._session_no and run["failed"]:
                self._gpu_off = True              # the next PLAY does not run into it again
                self._log("[GPU] The graphics card failed in this session: the next ones play on the processor. "
                          "Switch \"Use the graphics card\" off and on to try it again.", "warn")
        except Exception as err:
            self._log(f"Failed to launch AI: {err}", "err")
        finally:
            # PLAY may already have been pressed again: the new session then owns all of this
            if number == self._session_no:
                self._starting = False
                self._ai_proc = None
                self._stop_after, self._live, self._in_match = False, None, False
                self._active_deck_cids = []       # the player may change the deck before the next PLAY
                if not self._by_user:             # it ended by itself: say why on any page
                    self._note(self._end_reason or (code != 0 and f"The AI stopped: {self._last_error(since) or 'see Session activity'}")
                               or f"Session finished: {self._wins}W {self._losses}L")
                self._tag_new_runs()
                self._neural = {**self._neural, "active": False, "act": 0.0, "chosen": None}
                self._status_seq = 1
                if self._cfg.get("telemetry"):         # what the bridge had no time to send
                    threading.Thread(target=self.upload_replays, name="telemetry-session-end", daemon=True).start()
        if again:
            with self._start_lock:
                if number == self._session_no and not self._by_user and not self._cancel_start:      # STOP pressed meanwhile
                    self._start_ai(again=True)

    def _handle_line(self, line: str) -> None:
        run = self._gpu_run
        if run.get("pack") or run.get("dml"):     # only for a session that was given one of the two packs
            if line.startswith(("MATCH ", "AI side = ")):
                run["played"] = True
            if line.startswith("[WARN] the graphics card ") or GP.card_error(line):
                run["failed"] = True              # the bridge went on with the processor, or stopped on it
            if not line.startswith("[WARN] graphics card pack could not be loaded"):
                run["quiet"] = False
        if line.startswith("AI side = "):
            self._in_match = True
        if line.startswith("MATCH ") and " interrupted:" in line:
            self._live, self._in_match = None, False
            self._neural = {**self._neural, "active": False, "act": 0.0, "chosen": None}
            self._log(line, "warn")
            return
        if line.startswith("MATCH ") and "/" in line:
            try:
                self._run_games = int(line.split()[1].split("/")[0]) - 1
            except (ValueError, IndexError):
                pass
        if line.startswith("AI_VIZ = "):
            try:
                p = json.loads(line.split("=", 1)[1].strip())
                slots = p.get("slots")
                self._live = p.get("live") if isinstance(p.get("live"), dict) else None
                self._neural = {
                    "active": True,
                    "act": max(0.0, min(1.0, float(p.get("act_prob", 0.0)))),
                    "chosen": p.get("chosen_slot"),
                    "elixir": float(p.get("elixir", 0.0)),
                    "slots": slots if isinstance(slots, list) and len(slots) == 4 else self._neural["slots"],
                }
            except Exception:
                pass
            return
        if line.startswith("DECK_ACTIVE = "):
            try:
                self._active_deck_cids = [int(x) for x in json.loads(line.split("=", 1)[1].strip())]
            except Exception:
                pass
            return
        if line.startswith("RATING = "):
            self._on_rating(line.split("=", 1)[1].strip())
            return
        if line.startswith("AUTO STOP:"):
            self._end_reason = self._end_reason or "The AI stopped: " + line.split(":", 1)[1].strip()
            self._log(line, "warn")
            return
        if line.startswith("[SLOW]"):
            self._note(line[6:].strip())
            self._log(line, "warn")
            return
        if line.startswith("[GEMS]"):
            self._log(line, "warn")
            return
        if line.startswith("[EMOTE]"):
            self._log(line, "system")
            return
        if line.startswith("{") and '"terminated"' in line:
            try:
                res = json.loads(line)
                won = res.get("won")
                if won is True:
                    self._wins += 1
                    self._streak = self._streak + 1 if self._streak >= 0 else 1
                    self._best = max(self._best, self._streak)
                    tag, status = "win", "✅ WIN"
                    self._run_losses = 0
                elif won is False:
                    self._losses += 1
                    self._streak = self._streak - 1 if self._streak <= 0 else -1
                    tag, status = "warn", "❌ LOSS"
                    self._run_losses += 1
                else:
                    self._draws += bool(res.get("terminated"))
                    tag, status = "info", "🏁 FINISHED"
                self._run_games += 1
                self._live, self._in_match = None, False
                self._neural = {**self._neural, "active": False, "act": 0.0, "chosen": None}
                crowns = _my_crowns(res.get("crowns"), res.get("owner"), res)
                if isinstance(crowns, list) and len(crowns) == 2:
                    self._crowns = [self._crowns[0] + int(crowns[0]), self._crowns[1] + int(crowns[1])]
                self._plays += int(res.get("confirmed_plays") or res.get("plays") or 0)
                self._log(f"Match finished → {status} | plays {L.plays_text(res)} | "
                          f"avg elixir {res.get('avg_elixir')}", tag)
                if self._stop_after:
                    self._stop_after = False
                    self._end_reason = "The AI stopped after this match, as you asked."
                    self._stop(self._end_reason)
                self._tag_new_runs()
                self._model_stats = self._compute_model_stats()
                if self._cfg["sound"] and L._HAS_WINSOUND:
                    try:
                        L.winsound.MessageBeep(L.winsound.MB_OK)
                    except Exception:
                        pass
                if self._cfg["stop3"] and self._run_losses >= 3:
                    self._end_reason = self._end_reason or "The AI stopped: 3 losses in a row."
                    self._stop("Safety brake: 3 losses in a row, the AI stops.")
                return
            except Exception:
                pass
        if "AI side =" in line or "probe attested" in line or "IA = camp" in line or "sonde attestee" in line:
            self._log(line, "ok")
        elif "Played" in line or "PLAY_CARD" in line:
            self._log(line, "play")
        elif "STOP" in line or "ARRET" in line or "Traceback" in line or "Error" in line:
            self._log(line, "err")
        else:
            self._log(line, "raw")

    # ------------------------------------------------------------------ session stop rules
    def _on_rating(self, payload: str) -> None:
        """RATING = {...} from the bridge after each match: the +/- read on the end screen and the session total.
        The bridge itself stops when a rule is met; the app keeps the current rating for the next session."""
        try:
            r = json.loads(payload)
        except Exception:
            return
        self._rating = r
        unit = r.get("unit", "trophies")
        if r.get("delta") is None:
            return                           # the bridge logs why it could not read it
        if r.get("track_current") and r.get("ladder") in SR.LADDERS:
            key = f"{SR.LADDERS[r['ladder']][0]}_cur"
            self._cfg[key] = int(r.get("current", self._cfg.get(key, 0)))
            self._save_prefs()
        now = f" · now {r['current']}" if r.get("track_current") else ""
        self._log(f"[SESSION] {unit} {int(r['delta']):+d} · session {int(r.get('net', 0)):+d} · best "
                  f"{int(r.get('peak', 0)):+d} · drop from best {int(r.get('drawdown', 0))}{now}", "system")

    # ------------------------------------------------------------------ check setup & tests
    def _venv_tool(self, args: list[str], timeout: float) -> dict | None:
        """Runs agent/<script> with Light AI's own Python; returns the JSON of its RESULT/SELFTEST line."""
        env = {**_child_env(), "PYTHONPATH": L.FIRSTLIGHT_ROOT, "PYTHONIOENCODING": "utf-8"}
        try:
            r = subprocess.run([str(L.PYTHON_EXE), *args], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, env=env, cwd=str(L.AGENT_DIR),
                               creationflags=L.CREATE_NO_WINDOW)
        except Exception:
            return None
        for ln in (r.stdout or "").splitlines():
            for tag in ("RESULT = ", "SELFTEST = "):
                if ln.startswith(tag):
                    try:
                        return json.loads(ln[len(tag):])
                    except Exception:
                        return None
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        return {"ok": False, "error": tail[-1][:300] if tail else "no answer"}

    def _screen_args(self) -> list[str]:
        args = ["--serial", str(self._cfg["adb"]) or L.DEFAULT_ADB_SERIAL]
        return args + (["--rootless"] if self._rootless_on() else [])

    @_safe(lambda: {"ok": False, "items": []})
    def check_setup(self) -> dict:
        """One click: everything the AI needs, each with a plain fix (setup_check.py). Read-only."""
        if self._running():
            return {"ok": False, "items": [], "error": "Stop the AI first"}
        if not self._python_ready():
            return {"ok": False, "items": [], "error": "Light AI is not fully installed: run LightAI-Setup.exe again"}
        world = self._cfg["world"]
        self._log("Check setup: looking at MuMu, the game, the model and the PC (read-only)…", "system")
        items = SC.run(
            world=world, rootless=self._rootless_on(), serial=str(self._cfg["adb"]) or L.DEFAULT_ADB_SERIAL,
            model=self._selected, cfg=self._cfg, python_exe=Path(L.PYTHON_EXE), connected=L.adb_connected, root=L.SONDE_DIR,
            ask=SC.make_adb(str(L.ADB_EXE)),
            selftest=lambda: self._venv_tool([str(L.AGENT_DIR / "rootless" / "selftest.py"), "--serial",
                                              str(self._cfg["adb"])], 90),
            ocr_check=SR.ocr_available)
        summ = SC.summary(items)
        text = SC.report(items, world, VERSION, self._rootless_on())
        self._setup = {"items": items, "summary": summ, "report": text, "t": time.strftime("%H:%M")}
        for i in items:
            if i["ok"] is False:
                self._log(f"Check setup · {i['name']}: {i['detail']} → {i['fix']}", "err")
            elif i["ok"] is None and i.get("fix"):
                self._log(f"Check setup · {i['name']}: {i['detail']} → {i['fix']}", "warn")
        self._log(f"Check setup: {summ['text']}.", "ok" if summ["ok"] else "warn")
        self._status_seq = 1
        return {"ok": True, **self._setup}

    @_safe(lambda: {"ok": False})
    def test_emote(self, btn: str = "") -> dict:
        """Settings button: opens the emote menu and sends one emote. Use it in a friendly match, not in Training Camp."""
        if self._running():
            return {"ok": False, "error": "Stop the AI first"}
        if btn and btn != self._cfg["emote_btn"]:
            r = self.set_cfg("emote_btn", btn)
            if not r.get("ok"):
                return {"ok": False, "error": "The emote button must look like 86,1770"}
        b = EM.parse_button(str(self._cfg["emote_btn"]))
        if b is None:
            return {"ok": False, "error": "Set the emote button position first"}
        import random
        key = random.choice(EM.PICTURES) if self._cfg.get("emotes") == "random" else "goblin_kiss"
        kx, ky = EM.POINTS_900x2000[key]
        res = self._venv_tool([str(L.AGENT_DIR / "screen_tools.py"), "tap", *self._screen_args(), "--gap",
                               str(EM.MENU_OPEN_S + 0.2), "--points", f"{b[0]},{b[1]}", f"{kx},{ky}"], 30) or {}
        if res.get("ok"):
            self._log(f"[EMOTE] Test: menu opened at {b[0]},{b[1]}, {EM.LABEL[key]} tapped at {kx},{ky} (900x2000).", "ok")
        else:
            self._log(f"[EMOTE] Test failed: {res.get('error', 'no answer')}", "err")
        return {"ok": bool(res.get("ok")), "error": res.get("error")}

    @_safe(lambda: {"ok": False})
    def test_rating_read(self, won: bool = True) -> dict:
        """Settings button: reads the +/- number on the screen shown now (open an end screen first)."""
        if self._running():
            return {"ok": False, "error": "Stop the AI first"}
        res = self._venv_tool([str(L.AGENT_DIR / "screen_tools.py"), "rating", *self._screen_args(),
                               "--won", "1" if won else "0"], 60) or {}
        unit = SR.LADDERS.get(self._cfg["ladder"], SR.LADDERS["trophies"])[1]
        if res.get("ok"):
            self._log(f"[SESSION] Test read: {unit} {int(res['delta']):+d} (OCR: {res.get('text', '')[:80]})", "ok")
        else:
            self._log(f"[SESSION] Test read: no {'win' if won else 'loss'} +/- found "
                      f"({res.get('error') or res.get('text', '')[:120]})", "warn")
        return res

    # ------------------------------------------------------------------ window
    def _set_title(self) -> None:
        if self._window is not None:
            try:
                self._window.set_title(f"Light AI — {WORLD_KEYS[self._cfg['world']]}")
            except Exception:
                pass

    # ------------------------------------------------------------------ board overlay
    def _set_overlay(self, units_on: bool, trails_on: bool | None = None) -> None:
        """Interrupteurs "Show unit names" et "Show touch trails" : fenetre transparente sur MuMu."""
        if trails_on is None:
            trails_on = False
        flag_units = L.AGENT_DIR / "overlay.flag"
        flag_trails = L.AGENT_DIR / "overlay_trails.flag"
        for fl, on in ((flag_units, units_on), (flag_trails, trails_on)):
            try:
                if on:
                    fl.write_text("on", "utf-8")
                else:
                    fl.unlink(missing_ok=True)
            except Exception:
                pass

        want_proc = bool(units_on or trails_on)
        proc = self._overlay_proc
        if want_proc:
            if proc is None or proc.poll() is not None:
                pyw = Path(L.PYTHON_EXE).with_name("pythonw.exe")
                exe = pyw if pyw.exists() else Path(L.PYTHON_EXE)
                try:
                    self._overlay_proc = subprocess.Popen(
                        [str(exe), str(L.AGENT_DIR / "board_overlay.py")], cwd=str(L.AGENT_DIR), env=_child_env(),
                        creationflags=L.CREATE_NO_WINDOW)
                except Exception as err:
                    self._log(f"Board overlay failed to start: {err}", "err")
                    return
            parts = ([p for p, on in (("unit names", units_on), ("touch trails", trails_on)) if on])
            self._log(f"Board overlay ON: {' + '.join(parts)} over MuMu.", "ok")
        else:
            if proc is not None and proc.poll() is None:
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                self._log("Board overlay OFF.", "system")
            self._overlay_proc = None

    def _close_other_windows(self) -> None:
        """RoyaleAPI's windows. Left open, they keep Light AI alive without its main window, and an update then fails."""
        loading = getattr(self, "_rapi_loaded", None)
        if loading is not None:
            loading.set()                     # a page being read in the background: stop waiting for it
        for win in list(getattr(sys.modules.get("webview"), "windows", ())):
            if win is not self._window:
                try:
                    win.destroy()
                except Exception:
                    pass

    def _on_closing(self) -> None:
        self._close_other_windows()
        try:
            self._set_overlay(False, False)
        except Exception:
            pass
        if self._window is not None:
            self._save_geometry()
        self._cancel_start = True
        proc = self._ai_proc
        if proc is not None and proc.poll() is None:
            self._end_bridge(proc)
        phone, self._phone = self._phone, None
        if phone is not None:
            try:
                phone.close()
            except Exception:
                pass


def _webview2_missing() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        keys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        ]
        for hive, path in keys:
            try:
                with winreg.OpenKey(hive, path) as k:
                    v, _ = winreg.QueryValueEx(k, "pv")
                    if v and v != "0.0.0.0":
                        return False
            except OSError:
                continue
        return True
    except Exception:
        return False


def _free_port(preferred: int = 42001) -> int:
    """Port de la page locale. Le port fixe de pywebview faisait afficher la page d'un autre Light deja ouvert."""
    import socket
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return preferred


def main() -> None:
    import webview

    if _webview2_missing():
        import ctypes
        if ctypes.windll.user32.MessageBoxW(
            0, "Light AI needs the Microsoft Edge WebView2 Runtime (free, ~2 MB installer).\n\n"
               "Open the download page now?", "Light AI", 0x34) == 6:
            os.startfile("https://developer.microsoft.com/microsoft-edge/webview2/#download-section")
        return

    api = Api()
    compact = bool(api._cfg["compact"])
    geo = api._geometry(compact)
    low = COMPACT_MIN if compact else FULL_MIN
    kw = {k: geo[k] for k in ("x", "y") if k in geo}
    window = webview.create_window(
        f"Light AI — {WORLD_KEYS[api._cfg['world']]}", url=str(UI_DIR / "index.html"), js_api=api,
        width=geo["w"], height=geo["h"], min_size=(min(low[0], geo["w"]), min(low[1], geo["h"])),
        background_color="#0e1116", text_select=False, **kw,
    )
    api._window = window
    window.events.closing += api._on_closing
    if api._cfg["top"]:
        window.events.shown += lambda: threading.Timer(0.5, lambda: _set_topmost(True)).start()
    icon = AGENT_DIR / "assets" / "light_logo.ico"
    # not private: RoyaleAPI's cookie-consent answer is kept, so its dialog does not lock the page every time
    webview_data = L.RUNS_DIR / "webview"
    webview_data.mkdir(parents=True, exist_ok=True)
    # Page cache only (cookies stay): after an update the window kept showing the old interface.
    for name in ("Cache", "Code Cache"):
        shutil.rmtree(webview_data / "EBWebView" / "Default" / name, ignore_errors=True)
    webview.start(http_server=True, http_port=_free_port(), debug=bool(os.environ.get("LIGHT_UI_DEBUG")),
                  private_mode=False, storage_path=str(webview_data),
                  icon=str(icon) if icon.is_file() else None)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _crash_write("Fatal error at startup:\n" + traceback.format_exc())
        try:
            ctypes.windll.user32.MessageBoxW(0, "Light AI could not start. Details were written to agent\\light_app.log.",
                                             "Light AI", 0x10)
        except Exception:
            pass
