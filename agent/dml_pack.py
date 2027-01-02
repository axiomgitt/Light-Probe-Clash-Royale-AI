"""The optional DirectML pack: ONNX Runtime built for the graphics cards of every brand (AMD, Intel, NVIDIA).

Light AI comes with the processor build of ONNX Runtime. This pack is Microsoft's DirectML build of it: one file of
25 MB, downloaded only when the player asks for it (Setup & settings > AI), into <Light AI>/runtime-gpu-dml. Only a
session started with "--onnx-card" uses it, and only for the ONNX models (GolemSmash, CRYPtonite, the fast mode of
Mastermind and Hog 2.6): see onnx_card.py, which keeps the processor whenever it is the faster of the two.

It is not the NVIDIA pack of gpu_pack.py (PyTorch, for the other models); the two live side by side. The file is
pinned here to its size and its SHA-256 and comes over https from PyPI; gpu_pack.py does the download and the
unpacking. No heavy import at the top: the bridge imports this file before anything else.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import gpu_pack as GP

VERSION = "1.24.4"
FOLDER = "runtime-gpu-dml"
PART = FOLDER + ".part"
OLD = FOLDER + ".old"
MARK = GP.MARK
FLAG = "--onnx-card"
# Python 3.12 on Windows. The last DirectML build on PyPI (2026-03-17).
FILE = {"name": "onnxruntime-directml", "size": 25111930,
        "sha256": "f2ecb68b7b7b259d2ef3112ae760149f9b5a1e7c0fbb73d539da6250a648a614",
        "url": "https://files.pythonhosted.org/packages/88/ea/33814eb0ec96775eda4c1d30b0d86e91d7d2cd0d84c66d3915aef0e06fa3/"
               "onnxruntime_directml-1.24.4-cp312-cp312-win_amd64.whl"}
PYTHON = (3, 12)                       # the wheel is made for this Python only
NEED_FREE = 300 * 10**6                # the download, then 70 MB once unpacked
CHECK_S = 120
# y = relu(x @ w + b) on 8 numbers: the smallest network that makes the card compute something
_TINY = ("CAgSB0xpZ2h0QUk6mAMKEQoBeAoBdxIBbSIGTWF0TXVsCg4KAW0KAWISAWEiA0FkZAoMCgFhEgF5IgRSZWx1EgF0KowCCAgICBABQgF3SoACAACwvwAAwD4AAEC/"
         "AACAPwAAAL4AAKC/AAAAPwAAIL8AAJA/AAAAAAAAkL8AACA/AAAAvwAAoD8AAAA+AACAvwAAQD8AAMC+AACwPwAAgD4AAGC/AABgPwAAgL4AALC/AADAPgAAQL8A"
         "AIA/AAAAvgAAoL8AAAA/AAAgvwAAkD8AAAAAAACQvwAAID8AAAC/AACgPwAAAD4AAIC/AABAPwAAwL4AALA/AACAPgAAYL8AAGA/AACAvgAAsL8AAMA+AABAvwAA"
         "gD8AAAC+AACgvwAAAD8AACC/AACQPwAAAAAAAJC/AAAgPwAAAL8AAKA/AAAAPgAAgL8AAEA/AADAviopCAgQAUIBYkogAABAvwAAAD8AAAAAAAAAvwAAQD8AAIA+"
         "AACAvgAAQL9aEwoBeBIOCgwIARIICgIIAQoCCAhiEwoBeRIOCgwIARIICgIIAQoCCAhCBAoAEA0=")
_TINY_OUT = (0.0, 3.6875, 0.9375, 0.0, 4.375, 0.0, 0.3125, 1.875)      # for x = (0..7 - 3) / 2

# What the card test can say. Whole sentences, so that the page can show them in the player's language.
NO_DIRECTML = "DirectML did not start on this PC's graphics card. Update the driver of the card, then try again."
NOT_LOADED = "The DirectML pack could not be loaded. Remove it and download it again."
WRONG = "The card gave wrong numbers in the test, so it is not used."
TOO_SLOW = "The test of the card took too long. Close other programs, then try again."
# Display adapters that are no graphics card: remote desktops, emulators, Windows' own software one
_NOT_A_CARD = ("virtual", "basic", "remote", "mirror", "parsec", "mumu", "indirect", "citrix", "vmware", "hyper-v", "displaylink")


def total() -> int:
    return int(FILE["size"])


def read_mark(root: Path) -> dict | None:
    try:
        mark = json.loads((Path(root) / FOLDER / MARK).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return mark if isinstance(mark, dict) else None


def state(root: Path) -> str:
    """"none", "installed", "unchecked" (the files are there, the card test has not passed) or "stale" (another file
    than the one pinned here, or made for another Python: never used, to download again)."""
    if sys.platform != "win32":
        return "none"
    mark = read_mark(root)
    if mark is None:
        return "none"
    if mark.get("files") != [FILE["sha256"]] or mark.get("python") != list(PYTHON):
        return "stale"
    return "installed" if mark.get("checked") is True else "unchecked"


def leftover(root: Path) -> bool:
    return (Path(root) / PART).is_dir()


def junk(root: Path) -> bool:
    root = Path(root)
    return os.path.lexists(root / OLD) or (os.path.lexists(root / FOLDER) and read_mark(root) is None)


def present(root: Path) -> bool:
    return any(os.path.lexists(Path(root) / name) for name in (FOLDER, PART, OLD))


def cards() -> list[str]:
    """The graphics cards Windows has a driver for on this PC, by name. Needs no special rights, starts no program."""
    if sys.platform != "win32":
        return []
    import winreg
    names: list[str] = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}") as cls:
            for i in range(64):
                try:
                    sub = winreg.EnumKey(cls, i)
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(cls, sub) as key:
                        name = str(winreg.QueryValueEx(key, "DriverDesc")[0]).strip()[:80]
                except OSError:
                    continue
                if name and name not in names and not any(word in name.lower() for word in _NOT_A_CARD):
                    names.append(name)
    except OSError:
        pass
    return names


# ---------------------------------------------------------------- using the pack (bridge and card test only)
def _use(pack: Path):
    """Put the pack in front of Light AI's own ONNX Runtime. Returns what undoes it."""
    here, lib = str(pack), pack / "onnxruntime" / "capi"
    sys.path.insert(0, here)
    handle = os.add_dll_directory(str(lib)) if hasattr(os, "add_dll_directory") and lib.is_dir() else None

    def undo() -> None:
        if handle is not None:
            handle.close()
        while here in sys.path:
            sys.path.remove(here)
    return undo


def _forget(pack: Path) -> None:
    import importlib
    for name in [n for n in sys.modules if n.split(".")[0] == "onnxruntime"]:
        sys.modules.pop(name, None)
    sys.path_importer_cache.pop(str(pack), None)
    importlib.invalidate_caches()


def _drop(argv: list) -> None:
    while FLAG in argv:
        argv.remove(FLAG)


def activate(argv: list, root: Path | None = None) -> bool:
    """First thing the bridge does, before anything imports ONNX Runtime: with "--onnx-card" and a complete pack, the
    pack's ONNX Runtime is the one that gets imported. In every other case nothing is done, and no file is read.

    When it does not load, "--onnx-card" is taken out of argv and the session plays on the processor with Light AI's
    own ONNX Runtime. If a library of the pack is already loaded by then, that is not safe in this process: it ends
    with gpu_pack.RESTART_ON_CPU and the window starts the session again without the pack."""
    if FLAG not in argv:
        return False
    root = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    now = state(root)
    if now != "installed" or sys.version_info[:2] != PYTHON or "onnxruntime" in sys.modules:
        why = ("ONNX Runtime was already loaded" if now == "installed" and sys.version_info[:2] == PYTHON else
               {"stale": "it was made for another Light AI", "unchecked": "its card test has not passed",
                "installed": "it is made for another Python"}.get(now, "it is not complete"))
        print(f"[WARN] DirectML pack not used: {why}", flush=True)
        _drop(argv)
        return False
    pack = root / FOLDER
    undo = _use(pack)
    try:
        import onnxruntime as ort
    except Exception as err:
        why = f"{type(err).__name__}: {str(err)[:300]}"
        undo()
        _forget(pack)
        _drop(argv)
        if GP._loaded_from(pack):
            print(f"[WARN] graphics card pack could not be loaded (DirectML, {why}) -> this session must start again on the processor", flush=True)
            sys.exit(GP.RESTART_ON_CPU)
        print(f"[WARN] graphics card pack could not be loaded (DirectML, {why}) -> playing on the processor", flush=True)
        return False
    inside = GP._inside(ort.__file__, pack)
    if inside and "DmlExecutionProvider" in ort.get_available_providers():
        print(f"[GPU] DirectML pack loaded (ONNX Runtime {ort.__version__})", flush=True)
        return True
    if not inside:
        undo()                             # Light AI's own was found instead, and is loaded: it stays
    _drop(argv)                            # what is loaded computes on the processor, whichever of the two it is
    why = "it has no DirectML" if inside else "its ONNX Runtime is missing"
    print(f"[WARN] graphics card pack could not be loaded (DirectML, {why}) -> playing on the processor", flush=True)
    return False


# ---------------------------------------------------------------- the card test
def _card_test(pack: Path) -> dict:
    """Load the pack's ONNX Runtime and compute the tiny network once on the card."""
    import base64
    r: dict = {}
    import numpy as np
    import onnxruntime as ort
    r["ort"], r["from_pack"] = ort.__version__, GP._inside(ort.__file__, pack)
    r["directml"] = "DmlExecutionProvider" in ort.get_available_providers()
    if not r["directml"]:
        return r
    try:
        import onnx_card
        o = ort.SessionOptions()
        o.log_severity_level = 3
        o.enable_mem_pattern = False
        o.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        sess = ort.InferenceSession(base64.b64decode(_TINY), o, providers=[("DmlExecutionProvider", dict(onnx_card.OPTIONS)),
                                                                            "CPUExecutionProvider"])
        r["on_card"] = sess.get_providers()[0] == "DmlExecutionProvider"
        got = sess.run(None, {"x": (np.arange(8, dtype=np.float32)[None] - 3) / 2})[0][0]
        r["same"] = bool(np.allclose(got, np.array(_TINY_OUT, np.float32), rtol=1e-3, atol=1e-3))
    except Exception as err:
        r["error"] = f"{type(err).__name__}: {err}"[:600]
    return r


def _check_main(root: Path) -> int:
    """Runs in Light AI's Python, alone in its process: says how the card test went, on one line."""
    pack = Path(root) / FOLDER
    try:
        _use(pack)
        r = _card_test(pack)
    except BaseException as err:
        r = {"error": f"{type(err).__name__}: {err}"[:600]}
    print("CHECK=" + json.dumps(r), flush=True)
    return 0


def _verdict(r: dict, names: list[str]) -> dict:
    err = str(r.get("error") or "")
    card = " / ".join(names)[:120]
    if r.get("directml") and r.get("on_card") and r.get("same") and r.get("from_pack") and not err:
        return {"ok": True, "card": card or "graphics card", "why": "", "detail": ""}
    if "ort" not in r or r.get("from_pack") is False or r.get("directml") is False:
        why = NOT_LOADED
    elif r.get("same") is False:
        why = WRONG
    else:
        why = NO_DIRECTML                  # no DirectX 12 card, a driver that is too old, a remote desktop session
    return {"ok": False, "card": card, "why": why, "detail": (err or json.dumps(r))[:600]}


def check(root: Path, python: Path | str, script: Path | None = None, env: dict | None = None, cancel=None) -> dict:
    """Ask Light AI's Python, in its own process, to load the pack and compute once on the card.
    {"ok": True, "card": the names} or {"ok": False, "why": one sentence for the player, "detail": for the log}.
    Raises gpu_pack.Cancelled when cancel is set meanwhile: the test is ended at once."""
    import subprocess
    import time
    env = dict(os.environ if env is None else env)
    for k in [k for k in env if k.upper() in ("PYTHONHOME", "PYTHONPATH", "TCL_LIBRARY", "TK_LIBRARY")]:
        del env[k]
    env.update(PYTHONNOUSERSITE="1", PYTHONIOENCODING="utf-8")
    cmd = [str(python), "-u", str(script or Path(__file__).resolve()), "--check", str(root)]
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
                             stdin=subprocess.DEVNULL, cwd=str(root), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as err:
        return {"ok": False, "card": "", "why": NOT_LOADED, "detail": f"Light AI's Python did not start: {err}"}
    end = time.monotonic() + CHECK_S
    while True:                                # a short wait each time, to hear Cancel
        try:
            out, said = p.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            stop = cancel is not None and cancel.is_set()
            if stop or time.monotonic() >= end:
                p.kill()
                p.communicate()
                if stop:
                    raise GP.Cancelled("cancelled")
                return {"ok": False, "card": "", "why": TOO_SLOW, "detail": f"no answer after {CHECK_S} s"}
    line = next((x for x in out.splitlines() if x.startswith("CHECK=")), "")
    try:
        r = json.loads(line[6:])
    except ValueError:                         # it ended without a word: a library that crashes as it loads
        r = {"error": f"the test ended with code {p.returncode}: {(said or out).strip()[-400:]}"}
    return _verdict(r if isinstance(r, dict) else {}, cards())


# ---------------------------------------------------------------- install and remove
def _no_links(root: Path) -> None:
    for name in (FOLDER, PART, OLD):
        if GP._is_link(root / name):
            raise GP.PackError(f"{name} is a link to another folder: Light AI does not install or remove the pack through a link. "
                               "Delete the link yourself, then try again.")


def _discard(root: Path) -> None:
    """Take the pack away: renamed first (Windows refuses that while a program has one of its files open), then deleted."""
    GP._rmtree(root / OLD)
    if os.path.lexists(root / FOLDER):
        os.replace(root / FOLDER, root / OLD)
        GP._rmtree(root / OLD)


def remove(root: Path) -> None:
    """Delete the pack and what an unfinished install or removal left. A pack in use is left whole."""
    root = Path(root)
    _no_links(root)
    try:
        _discard(root)
        GP._rmtree(root / PART)
    except OSError as err:
        raise GP.PackError(f"the pack could not be removed ({err}): close the programs that use it, then try again") from err


def _test_card(root: Path, python, check_card, cancel=None) -> str:
    r = check_card(root, python, cancel=cancel)
    mark = read_mark(root) or {}
    mark.update(checked=bool(r.get("ok")), card=str(r.get("card") or ""), why=str(r.get("why") or ""))
    GP._write_json(root / FOLDER / MARK, mark)
    if not r.get("ok"):
        err = GP.CardError(r.get("why") or NO_DIRECTML)
        err.detail = str(r.get("detail") or "")
        raise err
    return mark["card"]


def install(root: Path, python: Path | str, progress=None, cancel=None, check_card=check, opener=GP._open) -> str:
    """Download, check and unpack the pack into <root>/runtime-gpu-dml, then test the card. Returns the cards' names.

    progress(bytes done, bytes in all, "download" / "unpack" / "check"). Raises gpu_pack.PackError with a reason for
    the player; Cancelled and a cut connection keep the part of the file that came, and the next call goes on from there."""
    root = Path(root)
    pack, part = root / FOLDER, root / PART
    if sys.platform != "win32":
        raise GP.PackError("the DirectML pack is for Windows only")
    _no_links(root)
    try:
        now = state(root)
        if now == "installed":
            return str(read_mark(root).get("card") or "")
        if now == "unchecked":
            if progress:
                progress(total(), total(), "check")
            return _test_card(root, python, check_card, cancel)
        try:
            _discard(root)                     # a stale pack, a folder without its mark, a removal that did not finish
        except OSError as err:
            raise GP.PackError(f"the pack could not be removed ({err}): close the programs that use it, then try again") from err
        if part.is_dir():                      # only the file being downloaded can go on: what else was left is cleaned
            for old in part.iterdir():
                if old.name != ".download":
                    GP._rmtree(old) if old.is_dir() else old.unlink()
        if GP._free(root) < NEED_FREE:
            raise GP.PackError(f"not enough free disk space: {GP._gb(NEED_FREE)} needed, {GP._gb(GP._free(root))} free")
        (part / ".download").mkdir(parents=True, exist_ok=True)
        wheel = part / ".download" / GP._file(FILE)
        try:
            GP._download(FILE, wheel, 0, (lambda got, _all, step: progress(got, total(), step)) if progress else None, cancel, opener)
            if progress:
                progress(total(), total(), "unpack")
            GP._unpack(wheel, part, cancel)
        except BaseException:
            if not wheel.is_file():
                GP._rmtree(part)               # nothing worth keeping: no trace is left
            raise
        GP._rmtree(part / ".download")
        GP._write_json(part / MARK, {"version": VERSION, "files": [FILE["sha256"]], "python": list(PYTHON),
                                     "checked": False, "card": "", "why": ""})
        GP._put(part, pack, cancel)
        if progress:
            progress(total(), total(), "check")
        return _test_card(root, python, check_card, cancel)
    except GP.PackError:
        raise
    except OSError as err:
        import model_catalog as MC
        raise GP.PackError(MC._reason(err)) from err


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        sys.exit(_check_main(Path(sys.argv[2])))
    sys.exit(2)
