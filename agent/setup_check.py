"""Check setup: everything Light AI needs, each with a plain fix.

Made for Light AI's two readers
(Rootless on Clash Royale, ADB + root on Clash Royale or Null's Royale).

Read-only: it asks Windows, MuMu and Android questions and changes nothing (no tap, no install, no restart).
Each check gives one item: {"group", "name", "ok": True / False / None (warning), "detail", "fix"}.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SIZES = ("900x2000", "1080x2400", "720x1600")          # agent/geometry_profiles.json
CR_PACKAGE = "com.supercell.clashroyale"
NULLS_PACKAGE = "nullsroyale.rel.free"
CR_BUILDS = (172612006, 172701002)   # 17.456.261206 and .270102: the builds cr_reader and the full Rootless view know
NULLS_VERSION = "16.635"
MUMU_PROCESSES = ("mumuvmmheadless.exe", "mumunxheadless.exe", "mumunxdevice.exe")
MUMU_PAGE = "mumuplayer.com"

Ask = Callable[[str, str, float], "tuple[int, str] | None"]


def item(group: str, name: str, ok: bool | None, detail: str, fix: str = "") -> dict:
    return {"group": group, "name": name, "ok": ok, "detail": detail, "fix": "" if ok else fix}


def make_adb(adb_exe: str) -> Ask:
    def ask(serial: str, command: str, timeout: float = 8.0) -> tuple[int, str] | None:
        try:
            r = subprocess.run([adb_exe, "-s", serial, "shell", command], capture_output=True, text=True,
                               timeout=timeout, errors="replace", creationflags=CREATE_NO_WINDOW)
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except Exception:
            return None
    return ask


# ------------------------------------------------------------------------------------- PC
def card_items(root: Path, python_exe: Path, cfg: dict) -> list[dict]:
    """The graphics card pack (gpu_pack.py), for the players who downloaded it. No item at all for the others."""
    import gpu_pack
    now = gpu_pack.state(root, python_exe)
    mark = gpu_pack.read_mark(root) or {}
    name = "Graphics card pack"
    if now == "installed":
        use = "used by the PyTorch models" if cfg.get("dev") == "cuda" else "switched off, the AI plays on the processor"
        return [item("PC", name, True, f"{mark.get('card') or 'NVIDIA card'} · {use}")]
    if now == "unchecked":
        return [item("PC", name, None, str(mark.get("why") or "the card test has not passed"),
                     "Open Setup & settings > AI and press Try again, or remove the pack.")]
    if now == "stale":
        return [item("PC", name, None, "made for an older Light AI: not used",
                     "Download it again in Setup & settings > AI, or remove it there.")]
    return []


def mumu_running() -> bool:
    try:
        r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace",
                           timeout=5, creationflags=CREATE_NO_WINDOW)
        low = (r.stdout or "").lower()
        return any(f'"{name}"' in low for name in MUMU_PROCESSES)
    except Exception:
        return False


def safe_torch(version: str) -> bool:
    """PyTorch before 2.10 can be made to run code by a model file, even with weights_only=True."""
    m = re.match(r"(\d+)\.(\d+)", str(version))
    return bool(m) and (int(m[1]), int(m[2])) >= (2, 10)


def python_items(python_exe: Path, model: dict | None) -> list[dict]:
    if not Path(python_exe).is_file():
        return [item("PC", "Light AI's Python", False, f"not found: {python_exe}",
                     "Run LightAI-Setup.exe again (or install.bat if you use the zip), then press Check setup again.")]
    out = [item("PC", "Light AI's Python", True, str(python_exe))]
    code = ("import json\nr={}\ntry:\n import torch;r['torch']=torch.__version__;r['cuda']=bool(torch.cuda.is_available())\n"
            " r['gpu']=torch.cuda.get_device_name(0) if r['cuda'] else ''\nexcept Exception as e: r['torch_err']=str(e)[:160]\n"
            "try:\n import onnxruntime;r['onnx']=onnxruntime.__version__\nexcept Exception as e: r['onnx_err']=str(e)[:160]\n"
            "print('CHECK='+json.dumps(r))")
    try:
        p = subprocess.run([str(python_exe), "-c", code], capture_output=True, text=True, timeout=90, errors="replace",
                           creationflags=CREATE_NO_WINDOW)
        line = next(x for x in p.stdout.splitlines() if x.startswith("CHECK="))
        r = json.loads(line[6:])
    except Exception as err:
        return out + [item("PC", "AI libraries (PyTorch)", False, f"could not be checked: {err}",
                           "Run LightAI-Setup.exe again (or install.bat).")]
    if "torch" in r:
        where = f"CUDA on {r['gpu']}" if r.get("cuda") else "on the processor (fast enough to play)"
        if safe_torch(r["torch"]):
            out.append(item("PC", "PyTorch", True, f"{r['torch']} · runs {where}"))
        else:                                 # a prepared model file could run code on the PC (CVE-2025-32434, CVE-2026-24747)
            out.append(item("PC", "PyTorch", False, f"{r['torch']} is too old: a bad model file could harm this PC",
                            "Run LightAI-Setup.exe again (or install.bat). Until then, only use models from a source you trust."))
    else:
        out.append(item("PC", "PyTorch", False, r.get("torch_err", "missing"), "Run LightAI-Setup.exe again (or install.bat)."))
    is_onnx = bool(model and str(model.get("name", "")).lower().endswith(".onnx"))
    if "onnx" in r:
        out.append(item("PC", "ONNX runtime (.onnx models)", True, r["onnx"]))
    else:
        out.append(item("PC", "ONNX runtime (.onnx models)", False if is_onnx else None,
                        r.get("onnx_err", "missing"), "Run LightAI-Setup.exe again (or install.bat): GolemSmash and CRYPtonite need it."))
    return out


def model_items(model: dict | None) -> list[dict]:
    if model is None:
        return [item("Model", "Selected model", False, "no model selected",
                     "Install one in Models & Bridges, or import a .pt / .onnx file.")]
    path = Path(model.get("path", ""))
    if not path.is_file():
        return [item("Model", "Selected model", False, f"{model['name']}: file missing",
                     "Install it again in Models & Bridges, or pick another model.")]
    if model.get("problem"):
        return [item("Model", "Selected model", False, f"{model['name']}: {model['problem']}", "Pick another model.")]
    return [item("Model", "Selected model", True, f"{model['name']} ({model.get('mb', 0):.1f} MB)")]


def session_items(cfg: dict, ocr_check: Callable[[], tuple[bool, str]]) -> list[dict]:
    out = []
    try:
        import session_rules as SR
        rc = SR.RuleConfig.from_cfg(cfg)
    except Exception:
        rc = None
    if rc is not None and rc.needs_reading:
        ok, seen = ocr_check()
        out.append(item("Session", "End-screen reading (Windows OCR)", ok,
                        "reads the +/- trophies or medals" if ok else f"failed: {seen}",
                        "Windows OCR is missing: Windows Settings > Time & language > Language, add English (United "
                        "States) with its 'Optical character recognition' feature. Or turn the trophy rules off."))
    emotes = str(cfg.get("emotes", "off"))
    if emotes != "off":
        try:
            import emotes as EM
            btn = EM.parse_button(str(cfg.get("emote_btn", "")))
        except Exception:
            btn = None
        out.append(item("Session", "Emote button", btn is not None,
                        f"{cfg.get('emote_btn')} on a 900x2000 screen" if btn else "not set",
                        "Set the emote button position (x,y) in Setup & settings, then press Test emote."))
    return out


# ------------------------------------------------------------------------------------- MuMu / Android
def parse_size(wm_size: str) -> str | None:
    """MuMu's screen as the game sees it ("Override size" wins over "Physical size")."""
    sizes = re.findall(r"(\d+)x(\d+)", wm_size or "")
    if not sizes:
        return None
    w, h = (int(v) for v in sizes[-1])
    return f"{min(w, h)}x{max(w, h)}"


def size_item(size: str | None) -> dict:
    if size is None:
        return item("MuMu", "Screen size", None, "unknown", "")
    return item("MuMu", "Screen size", size in SIZES, size,
                "In MuMu: Settings > Display > Custom, width 900, height 2000, DPI 320 (or 1080x2400 / 720x1600), "
                "then restart the MuMu device.")


def android_item(version: str) -> dict:
    v = (version or "").strip()
    if not v:
        return item("MuMu", "Android version", None, "unknown")
    major = v.split(".")[0]
    return item("MuMu", "Android version", True if major in ("12", "15") else None, f"Android {v}",
                "Light AI is tested on Android 12 (and 15). In MuMu's Multi-instance, create an Android 12 device.")


def package_version(dumpsys: str) -> tuple[int | None, str]:
    code = re.search(r"\bversionCode=(\d+)", dumpsys or "")
    name = re.search(r"\bversionName=(\S+)", dumpsys or "")
    return (int(code.group(1)) if code else None), (name.group(1) if name else "")


def game_version_item(world: str, code: int | None, name: str, rootless: bool) -> dict:
    label = f"{name or '?'} (build {code or '?'})"
    known = " or ".join(map(str, CR_BUILDS))
    if world == "nr":
        return item("Game", "Null's Royale version", name.startswith(NULLS_VERSION), label,
                    f"Install Null's Royale {NULLS_VERSION}: the reader only knows this version.")
    if rootless:
        return item("Game", "Clash Royale version", True if code in CR_BUILDS else None, label,
                    f"Rootless gives the full view (abilities, evolutions, spells) on build {known} only. "
                    "Other versions keep the basic view.")
    return item("Game", "Clash Royale version", code in CR_BUILDS, label,
                f"ADB + root mode needs Clash Royale build {known}. For a newer game, look for a Light AI update.")


def adb_items(serial: str, world: str, connected: bool, ask: Ask) -> list[dict]:
    if not connected:
        return [item("MuMu", "ADB connection", False, f"{serial}: offline",
                     "Start MuMu and the device. With several MuMu devices, the ADB address picks one: "
                     "16384 + 32 x its number (see MuMu's Multi-instance).")]
    out = [item("MuMu", "ADB connection", True, serial)]
    r = ask(serial, "getprop ro.build.version.release", 6.0)
    out.append(android_item(r[1].strip() if r else ""))
    r = ask(serial, "wm size", 6.0)
    out.append(size_item(parse_size(r[1]) if r else None))
    r = ask(serial, "su -c id 2>/dev/null || su 0 id 2>/dev/null", 8.0)
    root = bool(r and "uid=0" in r[1])
    out.append(item("MuMu", "Root", root, "on" if root else "off",
                    "In MuMu: Settings > Other (developer options), switch on Enable root, save and restart the device. "
                    "Allow root when the game asks."))
    package = NULLS_PACKAGE if world == "nr" else CR_PACKAGE
    r = ask(serial, f"dumpsys package {package} | grep -E 'versionCode|versionName'", 10.0)
    code, name = package_version(r[1] if r else "")
    if code is None and not name:
        out.append(item("Game", "Game installed", False, f"{package} not found",
                        "Drag the game's APK onto the MuMu window to install it."))
        return out
    out.append(game_version_item(world, code, name, rootless=False))
    r = ask(serial, f"pidof {package}", 5.0)
    running = bool(r and r[1].strip())
    out.append(item("Game", "Game open", True if running else None, "running" if running else "not running",
                    "Open the game in MuMu and wait for the main screen."))
    return out


def rootless_items(selftest: Callable[[], dict | None]) -> list[dict]:
    res = selftest()
    if res is None:
        return [item("MuMu", "Rootless reader", False, "the check did not answer in 90 s",
                     "Start MuMu and open Clash Royale, then press Check setup again.")]
    msg = str(res.get("message") or res.get("error") or "")
    out = [item("MuMu", "Rootless reader", bool(res.get("reader")),
                f"MuMu instance {res.get('instance') or 0}" if res.get("reader") else (msg or "the game is not readable"),
                "Open Clash Royale in MuMu (main screen). Do not run MuMu as administrator.")]
    if not res.get("reader"):
        return out
    out.append(item("MuMu", "Rootless touch", bool(res.get("touch")),
                    "MuMu touch control ready" if res.get("touch") else msg,
                    "Restart MuMu (MuMu Player 12 is needed). If MuMu is in another folder, set LIGHT_MUMU_DIR."))
    screen = res.get("screen")
    if screen:
        out.append(size_item(parse_size(str(screen))))
    game = res.get("game")                     # the build the reader recognised, e.g. 172612006
    if game:
        try:
            code = int(game)
        except (TypeError, ValueError):
            code = None
        out.append(game_version_item("cr", code, "", rootless=True))
    return out


# ------------------------------------------------------------------------------------- report
def summary(items: list[dict]) -> dict:
    bad = [i for i in items if i["ok"] is False]
    warn = [i for i in items if i["ok"] is None and i.get("fix")]
    return {"bad": len(bad), "warn": len(warn), "ok": not bad,
            "text": ("Everything is ready" if not bad and not warn else
                     f"{len(bad)} problem{'s' * (len(bad) != 1)}, {len(warn)} warning{'s' * (len(warn) != 1)}")}


def report(items: list[dict], world: str, version: str, rootless: bool) -> str:
    """Text for "Copy report": no account, device or Windows user names in it."""
    mark = {True: "OK  ", False: "FAIL", None: "WARN"}
    lines = [f"Light AI {version} · Check setup · {time.strftime('%Y-%m-%d %H:%M')}",
             f"World: {'Null' + chr(39) + 's Royale' if world == 'nr' else 'Clash Royale'} · reader: "
             f"{'Rootless' if rootless else 'ADB + root'}", ""]
    home = str(Path.home())
    for i in items:
        detail = str(i["detail"]).replace(home, "%USERPROFILE%")
        lines.append(f"[{mark[i['ok']]}] {i['group']} · {i['name']}: {detail}")
        if i.get("fix") and i["ok"] is not True:
            lines.append(f"       fix: {i['fix']}")
    return "\n".join(lines)


def run(*, world: str, rootless: bool, serial: str, model: dict | None, cfg: dict, python_exe: Path,
        connected: Callable[[str], bool], ask: Ask, selftest: Callable[[], dict | None],
        ocr_check: Callable[[], tuple[bool, str]], root: Path | None = None) -> list[dict]:
    up = mumu_running()
    items = [item("MuMu", "MuMu Player running", up, "found" if up else "not running",
                  f"Start MuMu Player 12 (free, {MUMU_PAGE}) and its Android device.")]
    if world == "cr" and rootless:
        items += rootless_items(selftest)
    else:
        items += adb_items(serial, world, connected(serial), ask)
    items += model_items(model)
    items += python_items(python_exe, model)
    if root is not None:
        items += card_items(root, python_exe, cfg)
    items += session_items(cfg, ocr_check)
    return items


if __name__ == "__main__":        # quick manual run: python setup_check.py
    import light_launcher as L
    for it in run(world="cr", rootless=os.environ.get("LIGHT_ROOTLESS", "1") != "0", serial=L.DEFAULT_ADB_SERIAL,
                  model=None, cfg={}, python_exe=L.PYTHON_EXE, connected=L.adb_connected,
                  ask=make_adb(str(L.ADB_EXE)), selftest=lambda: None, ocr_check=lambda: (False, "skipped")):
        print(it)
