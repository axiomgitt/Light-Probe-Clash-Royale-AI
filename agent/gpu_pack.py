"""The optional graphics card pack: the CUDA build of PyTorch, next to Light AI's own Python.

Light AI comes with the processor build of PyTorch. The pack is the same PyTorch version built for NVIDIA cards, with
the NVIDIA libraries it needs. It is downloaded only when the player asks for it (Setup & settings > AI), into
<Light AI>/runtime-gpu, and only a session started with "--device cuda" uses it. Nobody else runs anything of this file.

Every file is pinned here to its size and its SHA-256, comes over https from one of two hosts, and no redirect is
followed. The pack's PyTorch is never loaded into the window's own process: check() asks Light AI's Python to do it.
No heavy import at the top: the bridge imports this file before anything else.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

TORCH_BUILD = "2.16.0+cu132"
TORCH = TORCH_BUILD.split("+")[0]      # Light AI's own PyTorch must be this version, or the pack is not used
FOLDER = "runtime-gpu"
PART = FOLDER + ".part"                # an install that is not finished: never taken for a pack
MARK = "PACK.json"                     # written last: says the pack is complete, and what it was made for
DONE = "DONE.json"                     # in PART: the files already unpacked, so that a cut download goes on
OLD = FOLDER + ".old"                  # a pack being removed: renamed first, then deleted
SCHEME = "https"
HOSTS = ("download-r2.pytorch.org", "files.pythonhosted.org")
_PYPI = "https://files.pythonhosted.org/packages/"
# name, size, SHA-256, address. Python 3.12 on Windows; what torch 2.16.0+cu132 asks for, each at one exact version.
FILES: list[dict] = [dict(zip(("name", "size", "sha256", "url"), row)) for row in (
    ("torch", 569707858, "ef6e00db6d3577e5c32850276f3317aeeeb18a90bc6c7f150b9deb974c8e8bb7",
     "https://download-r2.pytorch.org/whl/cu132/torch-2.16.0%2Bcu132-cp312-cp312-win_amd64.whl"),
    ("cuda-toolkit", 2607, "d12edc1aad1356236a2ee10c0d794b1aff5d3e79bfeca54867c3bb8e5afd87b0",
     _PYPI + "3d/62/854e4a141f5e87e5425513bad2a742a6260acfe06ef148001b5362148f31/cuda_toolkit-13.2.2-py2.py3-none-any.whl"),
    ("cuda-pathfinder", 65121, "8852df4715c81592b3eda8aa51dc5c1303116507eda5f4e0250305628ae8c8af",
     _PYPI + "57/a1/f429c98a636585afdbfdbcc54b60572b5f355326e2e4d4137640d4fa8bb3/cuda_pathfinder-1.10.2-py3-none-any.whl"),
    ("nvidia-cudnn-cu13", 407065099, "73d874c6bd8a1c75ca040228f77c4e163efe9bab3b65bd85914e2b7334ac68ee",
     _PYPI + "48/9c/26e6bdd31c97c389aa565b49c916be0dec17dd61dad6cd33fee286d1b946/nvidia_cudnn_cu13-9.28.1.4-py3-none-win_amd64.whl"),
    ("nvidia-cusparselt-cu13", 156885164, "5b226f9048b1c3c0c91f11fb7733721b611ff5c4d77b7ee6c578ec12a238cfd9",
     _PYPI + "b9/bd/c0841080fff5a356a16b553c3c2db2db50e69573add84ddf2f6bfccc1536/nvidia_cusparselt_cu13-0.8.1.post1-py3-none-win_amd64.whl"),
    ("nvidia-cublas", 388920654, "7e7f780caf07bde7b36b0d25bdad29e8ccbacfc4b75066907bdb601af1e6d4aa",
     _PYPI + "bc/0f/8982a363ab246d22876f3eb8baccce81f0da6304d39f86d63b67389c5457/nvidia_cublas-13.4.1.3-py3-none-win_amd64.whl"),
    ("nvidia-cuda-nvrtc", 40818138, "bf070582c2d8b03f681cea8d34a9de900d808607deb813a826ecb3a585606f9a",
     _PYPI + "dd/4e/2a19f2aa79ffc822c0d2be7c161fcac5a8b43aebd554c79ff982bb44071e/nvidia_cuda_nvrtc-13.2.86-py3-none-win_amd64.whl"),
    ("nvidia-cuda-runtime", 3154679, "b26f5dd86e67f0eb404ae679185e1c49fe546fa9a47b32dee31312f65ccfe764",
     _PYPI + "1f/7f/0849696e8ea074fd6c30864a235ab232683c71cb8e6a88186d48fc62120f/nvidia_cuda_runtime-13.2.86-py3-none-win_amd64.whl"),
    ("nvidia-cufft", 217463602, "89b78b2b60d6ca1fb7dab7d1a4af135d69d586d18a216ca84e51db5901cd41d0",
     _PYPI + "b2/48/4a943a66093ec0e9e077bf584462d35d9feed297a76078a78582841985f2/nvidia_cufft-12.2.0.57-py3-none-win_amd64.whl"),
    ("nvidia-nvjitlink", 42267627, "999db16f69b485ca0ce1c81fbdd28a308137662d8f6585790ab75b49510c83b8",
     _PYPI + "8c/e0/386cbba6ed9cf24475c44c4e85275c5e3c07fdc7a398c5dc6468cacadb39/nvidia_nvjitlink-13.5.79-py3-none-win_amd64.whl"),
    ("nvidia-cuda-cupti", 8175943, "10837e2910753a7726c0243aa113e2bd65c0edee6f6f3e097db1757a8eac2c9e",
     _PYPI + "fd/7a/7dadeb6faa141c07e608d9ed1dcb355c97b11b42f61106e41937e10da643/nvidia_cuda_cupti-13.2.86-py3-none-win_amd64.whl"),
    ("nvidia-curand", 55524944, "d74b0afb1da0d78c777b11141d2d539dc224126eb6f5b2fe9c1746aa45630460",
     _PYPI + "14/e4/523ea56942c34395f2bafea23c734785d7f7f52680e4fe6b0103404f09a5/nvidia_curand-10.4.2.66-py3-none-win_amd64.whl"),
    ("nvidia-cusolver", 217690140, "364511c9974ef1fcde2ca197caebfe0994ece2cb33bc27117eeb88b8cee5c46d",
     _PYPI + "02/12/c5c52523ec7970b193837b79f4b892122c24dc5ee5a6b1fae26dae1a31ca/nvidia_cusolver-12.2.0.11-py3-none-win_amd64.whl"),
    ("nvidia-cusparse", 149276551, "6b1e82056a0865c5b4f5da6adbebb15244e9a2b8aeea0838a9cf725e16523c53",
     _PYPI + "2c/28/355676e73dd07d1a41cc33904a8b4fbb22b6fe97662e5ec47c535fe7e9e3/nvidia_cusparse-12.7.10.12-py3-none-win_amd64.whl"),
    ("nvidia-nvtx", 142533, "7f3f430a87bb1e2db3371832d21a5c1efcf77bef7cacfd772fd71649e121cd58",
     _PYPI + "df/b3/00239b7a93d2f44dabce1c2b5579d275e83678d6699727ec43de427523ac/nvidia_nvtx-13.2.86-py3-none-win_amd64.whl"),
)]
NEED_FREE = 8 * 10**9                  # asked before the first byte: the download, then several GB once unpacked
MARGIN = 500 * 10**6                   # left free on the disk after each file
CHUNK = 1 << 20
TIMEOUT_S = 30
CHECK_S = 300                          # the first load of the NVIDIA libraries is slow, more so with an antivirus
PUT_TRIES = 360                        # half a second apart: how long the finished pack waits for its files to be let go
RESTART_ON_CPU = 86                    # exit code of the bridge: "a part of the pack is loaded and broken, start me again without it"
# Not needed to run (same choice as outils/setup/build_runtime.py for Light AI's own Python): several GB less on the disk
_NOT_NEEDED = (".lib", ".pdb", ".h", ".hpp", ".pyx", ".pxd")
# Names Windows gives to devices, whatever comes after a dot: a file called so is not written where its path says
_DEVICES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}

# What the card test can say. Whole sentences, so that the page can show them in the player's language.
NO_DRIVER = "No NVIDIA driver was found. Install the driver of your NVIDIA card, then try again."
OLD_DRIVER = "The NVIDIA driver is too old for this pack. Update the driver, then try again."
OLD_CARD = "This NVIDIA card is too old for this pack: it needs a GTX 16 series, an RTX 20 series or newer."
NO_MEMORY = "The graphics card has too little free memory right now. Close other programs, then try again."
NO_CARD = "PyTorch found no NVIDIA card it can use on this PC."
NOT_LOADED = "The pack could not be loaded. Remove it and download it again."
WRONG = "The card gave wrong numbers in the test, so it is not used."
TOO_SLOW = "The test of the card took too long. Close other programs, then try again."


def card_error(text: object) -> bool:
    """These words of an error come from the graphics card or its libraries, not from the game or the model."""
    low = str(text).lower()
    return any(word in low for word in ("cuda error", "cuda out of memory", "cuda kernel", "cudnn", "cublas", "out of memory",
                                        "outofmemoryerror", "device-side assert"))


class PackError(Exception):
    """The pack could not be installed or removed; str(err) is a short reason for the player."""


class Cancelled(PackError):
    pass


class CardError(PackError):
    """The files are all there, but the card test did not pass: the pack stays on the disk, unused, until it does."""


def total() -> int:
    return sum(int(f["size"]) for f in FILES)


def _file(f: dict) -> str:
    return f["url"].rsplit("/", 1)[1].replace("%2B", "+")


def _shas() -> list[str]:
    return [f["sha256"] for f in FILES]


# ---------------------------------------------------------------- what is installed
def runtime_id(root: Path) -> str:
    try:
        return (Path(root) / "runtime" / "RUNTIME_ID").read_text("utf-8").strip()
    except (OSError, ValueError):
        return ""


def runtime_torch(python: Path | str) -> str:
    """The version of the PyTorch that comes with this Python ("2.16.0"), "" when none is found."""
    exe = Path(python)
    for site in (exe.parent / "Lib" / "site-packages", exe.parent.parent / "Lib" / "site-packages"):      # runtime/, then a .venv
        try:
            found = sorted(d.name for d in site.glob("torch-*.dist-info"))
        except OSError:
            found = []
        if found:
            return found[0][len("torch-"):-len(".dist-info")].split("+")[0]
    return ""


def read_mark(root: Path) -> dict | None:
    try:
        mark = json.loads((Path(root) / FOLDER / MARK).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return mark if isinstance(mark, dict) and isinstance(mark.get("dll_dirs"), list) else None


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)                  # all or nothing


def state(root: Path, python: Path | str) -> str:
    """"none", "installed", "unchecked" (every file is there, the card test has not passed) or "stale" (made for
    another PyTorch, another Python of Light AI or another list of files: never used, to download again)."""
    if sys.platform != "win32":
        return "none"
    mark = read_mark(root)
    if mark is None:
        return "none"
    if mark.get("torch") != runtime_torch(python) or mark.get("runtime") != runtime_id(root) or mark.get("files") != _shas():
        return "stale"
    return "installed" if mark.get("checked") is True else "unchecked"


def leftover(root: Path) -> bool:
    """An install that was cut or cancelled left files behind: the next one goes on from there."""
    return (Path(root) / PART).is_dir()


def junk(root: Path) -> bool:
    """Files that are neither a pack nor an install to go on with: a removal that could not finish, a folder without
    its mark. remove() deletes them, and so does the next install."""
    root = Path(root)
    return os.path.lexists(root / OLD) or (os.path.lexists(root / FOLDER) and read_mark(root) is None)


def present(root: Path) -> bool:
    """Something of the pack is on the disk, in whatever state."""
    return any(os.path.lexists(Path(root) / name) for name in (FOLDER, PART, OLD))


def nvidia() -> dict:
    """The NVIDIA card of this PC, as its own driver tells it: {"found", "name", "driver"}. Needs no special rights."""
    out = {"found": False, "name": "", "driver": ""}
    if sys.platform != "win32":
        return out
    import subprocess
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    tools = (system / "nvidia-smi.exe",
             Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
    exe = next((p for p in tools if p.is_file()), None)
    if exe is not None:
        try:
            p = subprocess.run([str(exe), "--query-gpu=name,driver_version", "--format=csv,noheader"], capture_output=True,
                               text=True, errors="replace", timeout=15, stdin=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            line = next((x for x in p.stdout.splitlines() if x.strip()), "") if p.returncode == 0 else ""
            name, _, driver = line.rpartition(",")
            out.update(name=name.strip()[:80], driver=driver.strip()[:20])
        except (OSError, subprocess.SubprocessError):
            pass
    out["found"] = bool(out["name"]) or (system / "nvcuda.dll").is_file()      # the driver's CUDA library: PyTorch needs it
    return out


# ---------------------------------------------------------------- using the pack (bridge and card test only)
def _inside(path: object, folder: Path) -> bool:
    try:
        return os.path.normcase(os.path.realpath(str(path))).startswith(os.path.normcase(os.path.realpath(str(folder))) + os.sep)
    except (OSError, ValueError):
        return False


def _use(pack: Path, dll_dirs: list):
    """Put the pack in front of Light AI's own PyTorch. Returns what undoes it.

    How PyTorch finds the NVIDIA libraries outside the Python's own site-packages is not known for sure, so every
    way is covered: first on sys.path, a site-packages folder for `site`, and every folder with a .dll both in the
    DLL search list and at the front of PATH."""
    import site
    here = str(pack)
    dirs = [str(pack / d) for d in dll_dirs if isinstance(d, str) and (pack / d).is_dir() and _inside(pack / d / "x", pack)]
    old_path = os.environ.get("PATH", "")
    sys.path.insert(0, here)
    site.PREFIXES.append(here)
    os.environ["PATH"] = os.pathsep.join(dirs + [old_path])
    handles = [os.add_dll_directory(d) for d in dirs] if hasattr(os, "add_dll_directory") else []

    def undo() -> None:
        for h in handles:
            h.close()
        os.environ["PATH"] = old_path          # PyTorch adds its own folders there too
        while here in sys.path:
            sys.path.remove(here)
        while here in site.PREFIXES:
            site.PREFIXES.remove(here)
    return undo


def _forget(pack: Path) -> None:
    """Drop what was imported from the pack: the next import looks again, on the usual path."""
    import importlib
    for name, mod in list(sys.modules.items()):
        try:
            places = [getattr(mod, "__file__", None), *list(getattr(mod, "__path__", None) or ())]
        except Exception:                      # a module that loads itself when it is looked at
            places = []
        if name.split(".")[0] in ("torch", "functorch", "torchgen") or any(p and _inside(Path(p) / "x", pack) for p in places):
            sys.modules.pop(name, None)
    sys.path_importer_cache.pop(str(pack), None)
    importlib.invalidate_caches()


def _loaded_from(folder: Path) -> bool:
    """A library of this folder is loaded in this process. Windows then gives it to whoever asks for a library of
    that name: Light AI's own PyTorch would get parts of the pack's. True too when it cannot be known."""
    try:
        import ctypes
        from ctypes import wintypes
        kernel, psapi = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("psapi", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
        psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
        mods, used = (wintypes.HMODULE * 8192)(), wintypes.DWORD()
        if not psapi.EnumProcessModules(kernel.GetCurrentProcess(), mods, ctypes.sizeof(mods), ctypes.byref(used)):
            return True
        name = ctypes.create_unicode_buffer(32768)
        for i in range(min(len(mods), used.value // ctypes.sizeof(wintypes.HMODULE))):
            if mods[i] and kernel.GetModuleFileNameW(mods[i], name, len(name)) and _inside(name.value, folder):
                return True
        return False
    except Exception:
        return True


def _device_at(argv: list) -> int:
    """Where the value of --device is in the command line when it asks for the card, else -1."""
    for i, a in enumerate(argv):
        a = str(a)
        if a == "--device" and i + 1 < len(argv) and str(argv[i + 1]).lower().startswith("cuda"):
            return i + 1
        if a.startswith("--device=") and a[9:].lower().startswith("cuda"):
            return i
    return -1


def activate(argv: list, root: Path | None = None) -> bool:
    """First thing the bridge does, before anything imports PyTorch: with "--device cuda" and a complete pack, the
    pack's PyTorch is the one that gets imported. In every other case nothing is done, and no file is read.

    When the pack's PyTorch does not load, the session plays on the processor: argv is changed to "--device cpu" and
    Light AI's own PyTorch is imported later as usual. If a library of the pack is already loaded by then, that is
    not safe in this process: it ends with RESTART_ON_CPU and the window starts the session again on the processor."""
    at = _device_at(argv)
    if at < 0:
        return False
    root = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    now = state(root, sys.executable)
    if now != "installed":
        if present(root):                      # with no pack at all, "--device cuda" means this Python's own PyTorch, as it always did
            why = {"stale": "it was made for another Light AI", "unchecked": "its card test has not passed"}.get(now, "it is not complete")
            print(f"[WARN] graphics card pack not used: {why}", flush=True)
        return False
    pack = root / FOLDER
    if "torch" in sys.modules:
        print("[WARN] graphics card pack not used: PyTorch was already loaded", flush=True)
        return False
    undo = _use(pack, (read_mark(root) or {}).get("dll_dirs") or [])
    try:
        import torch
    except Exception as err:
        why = f"{type(err).__name__}: {str(err)[:300]}"
        undo()
        _forget(pack)
        if _loaded_from(pack):
            print(f"[WARN] graphics card pack could not be loaded ({why}) -> this session must start again on the processor", flush=True)
            sys.exit(RESTART_ON_CPU)
    else:
        if _inside(torch.__file__, pack):
            print(f"[GPU] graphics card pack loaded (PyTorch {torch.__version__})", flush=True)
            return True
        why = "its PyTorch is missing"        # Light AI's own was found instead, and is loaded: it stays
        undo()
    argv[at] = "--device=cpu" if str(argv[at]).startswith("--device=") else "cpu"
    print(f"[WARN] graphics card pack could not be loaded ({why}) -> playing on the processor", flush=True)
    return False


# ---------------------------------------------------------------- the card test
def _card_test(pack: Path) -> dict:
    """Load the pack's PyTorch and compute once on the card, against the same on the processor."""
    import warnings
    warnings.simplefilter("ignore")
    r: dict = {}
    import torch
    r["torch"], r["from_pack"] = torch.__version__, _inside(torch.__file__, pack)
    r["cuda"] = bool(torch.cuda.is_available())
    if not r["cuda"]:
        try:
            torch.cuda.init()                  # raises with the reason: no driver, driver too old...
        except Exception as err:
            r["error"] = f"{type(err).__name__}: {err}"[:600]
        return r
    r["card"] = torch.cuda.get_device_name(0)
    r["cap"] = list(torch.cuda.get_device_capability(0))
    r["built_for"] = list(torch.cuda.get_arch_list())
    try:
        torch.manual_seed(0)
        a, k, p = torch.rand(64, 64), torch.rand(4, 3, 3, 3), torch.rand(1, 3, 16, 16)
        want = [a @ a, torch.nn.functional.conv2d(p, k)]          # the second one goes through cuDNN
        got = [(a.cuda() @ a.cuda()).cpu(), torch.nn.functional.conv2d(p.cuda(), k.cuda()).cpu()]
        r["same"] = all(bool(torch.allclose(w, g, rtol=1e-3, atol=1e-3)) for w, g in zip(want, got))
    except Exception as err:
        r["error"] = f"{type(err).__name__}: {err}"[:600]
    return r


def _check_main(root: Path) -> int:
    """Runs in Light AI's Python, alone in its process: says how the card test went, on one line."""
    pack = Path(root) / FOLDER
    try:
        _use(pack, (read_mark(root) or {}).get("dll_dirs") or [])
        r = _card_test(pack)
    except BaseException as err:
        r = {"error": f"{type(err).__name__}: {err}"[:600]}
    print("CHECK=" + json.dumps(r), flush=True)
    return 0


def _verdict(r: dict) -> dict:
    """The answer of the card test in plain words."""
    err = str(r.get("error") or "")
    low = err.lower()
    detail = err or json.dumps(r)
    if r.get("cuda") and r.get("same") and r.get("from_pack") and not err:
        return {"ok": True, "card": str(r.get("card") or "NVIDIA card")[:80], "why": "", "detail": ""}
    cap, built = r.get("cap") or [], [int(a[3:]) for a in r.get("built_for") or () if str(a).startswith("sm_") and a[3:].isdigit()]
    if "out of memory" in low:
        why = NO_MEMORY
    elif "too old" in low and "driver" in low:
        why = OLD_DRIVER
    elif "no kernel image" in low or "not compatible" in low or (len(cap) == 2 and built and cap[0] * 10 + cap[1] < min(built)):
        why = OLD_CARD
    elif "no nvidia driver" in low:
        why = NO_DRIVER
    elif "torch" not in r or r.get("from_pack") is False or "not compiled with cuda" in low:
        why = NOT_LOADED
    elif not r.get("cuda"):
        why = NO_CARD
    elif r.get("same") is False:
        why = WRONG
    else:
        why = NO_CARD
    return {"ok": False, "card": str(r.get("card") or "")[:80], "why": why, "detail": detail[:600]}


def check(root: Path, python: Path | str, script: Path | None = None, env: dict | None = None, cancel=None) -> dict:
    """Ask Light AI's Python, in its own process, to load the pack and compute once on the card.
    {"ok": True, "card": its name} or {"ok": False, "why": one sentence for the player, "detail": for the log}.
    Raises Cancelled when cancel is set meanwhile: the test is ended at once."""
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
                p.communicate()                # ended for good, nothing of it stays behind
                if stop:
                    raise Cancelled("cancelled")
                return {"ok": False, "card": "", "why": TOO_SLOW, "detail": f"no answer after {CHECK_S} s"}
    line = next((x for x in out.splitlines() if x.startswith("CHECK=")), "")
    try:
        r = json.loads(line[6:])
    except ValueError:                         # it ended without a word: a library that crashes as it loads
        r = {"error": f"the test ended with code {p.returncode}: {(said or out).strip()[-400:]}"}
    return _verdict(r if isinstance(r, dict) else {})


# ---------------------------------------------------------------- download
def _allowed(url: str) -> None:
    from urllib.parse import urlsplit
    u = urlsplit(url)
    if u.scheme != SCHEME or u.netloc not in HOSTS:
        raise PackError(f"this address is not one the pack may come from: {url[:120]}")


class _Curl:
    """The same answer from Windows' own curl.exe: status, headers, read(). It follows no redirect either."""

    def __init__(self, exe: Path, req, timeout: int) -> None:
        import subprocess
        cmd = [str(exe), "-q", "-4", "-sS", "-D", "-", "--proto", "=" + SCHEME, "--connect-timeout", str(timeout),
               "--speed-limit", "1", "--speed-time", str(timeout), "-A", "LightAI-gpu-pack"]
        if req.get_header("Range"):
            cmd += ["-H", "Range: " + req.get_header("Range")]
        self.p = subprocess.Popen(cmd + ["--url", req.full_url], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        head: list[str] = []
        while True:                            # the headers come first; a proxy may put its own answer before them
            line = self.p.stdout.readline().decode("latin-1").strip()
            if line:
                head.append(line)
            elif not head or not self.p.stdout.peek(5).startswith(b"HTTP/"):
                break
            else:
                head = []
        try:
            self.status = int(head[0].split()[1])
        except (IndexError, ValueError):
            self.read()                        # raises with what curl said
            raise ConnectionError("no answer from the server")
        self.headers = {k.strip().title(): v.strip() for k, _, v in (h.partition(":") for h in head[1:])}

    def read(self, size: int = -1) -> bytes:
        data = self.p.stdout.read(size)
        if not data and self.p.wait():
            msg = self.p.stderr.read().decode("utf-8", "replace").strip()
            raise TimeoutError(msg) if self.p.returncode == 28 else ConnectionError(msg)
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()
        self.p.stdout.close()
        self.p.stderr.close()


def _open(req, timeout: int):
    """urlopen that follows no redirect, or Windows' curl.exe over IPv4 when Python cannot connect (the same two
    cases as model_catalog._open: a root certificate Python misses, IPv6 that is cut)."""
    import socket
    import urllib.error
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_a, **_k):
            return None                        # urllib then raises the 30x as an error

    try:
        return urllib.request.build_opener(NoRedirect).open(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except OSError as err:
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
        if isinstance(getattr(err, "reason", None), socket.gaierror) or not exe.is_file():
            raise
        return _Curl(exe, req, timeout)


def _net_reason(err: BaseException) -> str:
    import urllib.error
    import model_catalog as MC
    if isinstance(err, urllib.error.HTTPError):
        if 300 <= err.code < 400:
            return f"the server points to another address (HTTP {err.code}): Light AI does not follow it"
        if err.code != 429:
            return f"the server refused the file (HTTP {err.code})"
    return MC._reason(err)


def _sha256(path: Path, cancel) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            if cancel is not None and cancel.is_set():
                raise Cancelled("cancelled")
            h.update(chunk)
    return h.hexdigest()


def _download(f: dict, dest: Path, before: int, progress, cancel, opener) -> None:
    """One file of the pack into dest. What is already there is kept and only the rest is asked for; the whole file
    is then checked against its size and its SHA-256, and deleted when it is not the expected one."""
    import urllib.error
    import urllib.request
    _allowed(f["url"])
    size = int(f["size"])
    have = dest.stat().st_size if dest.is_file() else 0
    if have > size:
        dest.unlink()
        have = 0
    if have < size:
        head = {"User-Agent": "LightAI-gpu-pack", **({"Range": f"bytes={have}-"} if have else {})}
        try:
            with opener(urllib.request.Request(f["url"], headers=head), timeout=TIMEOUT_S) as resp:
                status = getattr(resp, "status", 200)
                part = str((getattr(resp, "headers", None) or {}).get("Content-Range") or "")
                if status == 416:              # our part of the file makes no sense to the server: from the start next time
                    dest.unlink(missing_ok=True)
                if have and status == 200:
                    have = 0                   # the server sends the whole file again
                elif status != 200 and not (status == 206 and have and part.startswith(f"bytes {have}-")):
                    raise PackError(f"the server gave an answer Light AI did not ask for (HTTP {status})")
                with open(dest, "ab" if have else "wb") as fh:
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise Cancelled("cancelled")
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        have += len(chunk)
                        if have > size:
                            break
                        fh.write(chunk)
                        if progress:
                            progress(before + have, total(), "download")
        except PackError:
            raise
        except urllib.error.HTTPError as err:
            if err.code == 416:
                dest.unlink(missing_ok=True)
            raise PackError(_net_reason(err)) from err
        except Exception as err:
            raise PackError(_net_reason(err)) from err
    if have > size:
        dest.unlink(missing_ok=True)
        raise PackError(f"the server sent more data than expected for {_file(f)}: it was deleted")
    if have < size:
        raise PackError(f"the download stopped early ({have:,} of {size:,} bytes of {_file(f)}): start it again to go on")
    if _sha256(dest, cancel) != f["sha256"]:
        dest.unlink(missing_ok=True)
        raise PackError(f"{_file(f)} is damaged or not the expected file (SHA-256 does not match): it was deleted")


# ---------------------------------------------------------------- unpack
def _target(name: str) -> str | None:
    """Where a file of a wheel goes in the pack, None when it is not needed to run. A path that could leave the
    pack (absolute, "..", a drive or a stream) is refused."""
    parts = name.replace("\\", "/").split("/")
    # Windows drops a dot or a space at the end of a name, and sends a device name somewhere else: such a name is not the file it says
    ok = bool(name) and not any(p in ("", ".", "..") or ":" in p or "\0" in p or p[-1] in ". " or p.split(".")[0].strip().lower() in _DEVICES
                                for p in parts)
    if ok and parts[0].endswith(".data") and len(parts) > 2:
        if parts[1] in ("purelib", "platlib"):
            parts = parts[2:]                  # where pip puts them: at the root of site-packages
        elif parts[1] in ("scripts", "headers"):
            return None
    if not ok or parts[0].lower() in (MARK.lower(), DONE.lower(), ".download"):      # after the move: these are the pack's own files
        raise PackError(f"a file of the pack has a path that is not allowed ({name[:80]!r}): nothing of it was kept")
    if parts[-1].lower().endswith(_NOT_NEEDED) or (parts[0] == "torch" and len(parts) > 2 and parts[1] in ("include", "share", "test")):
        return None
    return "/".join(parts)


def _free(folder: Path) -> int:
    import shutil
    return shutil.disk_usage(folder).free


def _gb(n: int) -> str:
    return f"{n / 1e9:.1f} GB"


def _unpack(wheel: Path, into: Path, cancel) -> None:
    import zipfile
    try:
        with zipfile.ZipFile(wheel) as z:
            todo = [(i, t) for i in z.infolist() if not i.is_dir() for t in [_target(i.filename)] if t]      # every name is looked at first
            need = sum(i.file_size for i, _ in todo)
            if _free(into) < need + MARGIN:
                raise PackError(f"not enough free disk space: {_gb(need + MARGIN)} needed for {wheel.stem}, {_gb(_free(into))} free")
            base = os.path.realpath(into)
            for info, rel in todo:
                dest = os.path.realpath(os.path.join(base, *rel.split("/")))
                if not dest.startswith(base + os.sep):
                    raise PackError(f"a file of the pack has a path that is not allowed ({info.filename[:80]!r})")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(info) as src, open(dest, "wb") as out:
                    for chunk in iter(lambda: src.read(CHUNK), b""):
                        if cancel is not None and cancel.is_set():
                            raise Cancelled("cancelled")
                        out.write(chunk)
    except zipfile.BadZipFile as err:
        raise PackError(f"{wheel.stem} could not be unpacked ({err})") from err


# ---------------------------------------------------------------- install and remove
def _rmtree(folder: Path) -> None:
    import shutil
    import stat

    def writable(fn, path, _exc) -> None:      # a read-only file
        os.chmod(path, stat.S_IWRITE)
        fn(path)
    if os.path.lexists(folder):
        shutil.rmtree(folder, onerror=writable)


def _is_link(path: Path) -> bool:
    import stat
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _no_links(root: Path) -> None:
    """A folder of the pack that is a link or a junction leads to files that are not ours to write or delete."""
    for name in (FOLDER, PART, OLD):
        if _is_link(root / name):
            raise PackError(f"{name} is a link to another folder: Light AI does not install or remove the pack through a link. "
                            "Delete the link yourself, then try again.")


def _discard(root: Path) -> None:
    """Take the pack away. It is renamed first: Windows refuses that as a whole while a program has one of its files
    open, so nothing is deleted then. What a removal could not finish earlier goes too."""
    _rmtree(root / OLD)
    if os.path.lexists(root / FOLDER):
        os.replace(root / FOLDER, root / OLD)
        _rmtree(root / OLD)


def remove(root: Path) -> None:
    """Delete the pack and what an unfinished install or removal left. A pack in use is left whole."""
    root = Path(root)
    _no_links(root)
    try:
        _discard(root)
        _rmtree(root / PART)
    except OSError as err:
        raise PackError(f"the pack could not be removed ({err}): close the programs that use it, then try again") from err


def _put(part: Path, pack: Path, cancel) -> None:
    """The finished folder takes its name. Windows refuses while any file inside is open, and an antivirus reads the
    new files for a while: wait for it, but not for ever. Nothing is lost when it fails: the next install ends here."""
    import time
    for tries in range(PUT_TRIES):
        try:
            os.replace(part, pack)
            return
        except OSError as err:
            if cancel is not None and cancel.is_set():
                raise Cancelled("cancelled") from err
            if tries == PUT_TRIES - 1:
                raise PackError(f"the pack is complete but another program keeps its files open ({err}): "
                                "start it again in a moment, nothing is downloaded again") from err
            time.sleep(0.5)


def _test_card(root: Path, python, check_card, cancel=None) -> str:
    """Run the card test and write its result in the mark. Returns the card's name, raises CardError when it fails."""
    r = check_card(root, python, cancel=cancel)
    mark = read_mark(root) or {}
    mark.update(checked=bool(r.get("ok")), card=str(r.get("card") or ""), why=str(r.get("why") or ""))
    _write_json(root / FOLDER / MARK, mark)
    if not r.get("ok"):
        err = CardError(r.get("why") or NO_CARD)
        err.detail = str(r.get("detail") or "")
        raise err
    return mark["card"]


def install(root: Path, python: Path | str, progress=None, cancel=None, check_card=check, opener=_open) -> str:
    """Download, check and unpack the pack into <root>/runtime-gpu, then test the card. Returns the card's name.

    progress(bytes done, bytes in all, "download" / "unpack" / "check"). Raises PackError with a reason for the player;
    Cancelled and a cut connection keep what was done, and the next call goes on from there."""
    root = Path(root)
    pack, part = root / FOLDER, root / PART
    if sys.platform != "win32":
        raise PackError("the graphics card pack is for Windows only")
    have = runtime_torch(python)
    if have != TORCH:
        raise PackError(f"this pack needs PyTorch {TORCH} and this Light AI has {have or 'none'}: install the latest Light AI with LightAI-Setup first")
    made_for = runtime_id(root)                # read once, now: the pack is made for this one
    if not made_for and os.path.normcase(str(Path(python).parent)) == os.path.normcase(str(root / "runtime")):
        raise PackError("Light AI's own Python is not complete (runtime/RUNTIME_ID cannot be read): run LightAI-Setup again first")
    _no_links(root)
    try:
        now = state(root, python)
        if now == "installed":
            return str(read_mark(root).get("card") or "")
        if now == "unchecked":
            (pack / DONE).unlink(missing_ok=True)
            if progress:
                progress(total(), total(), "check")
            return _test_card(root, python, check_card, cancel)
        try:
            _discard(root)                     # a stale pack, a folder without its mark, a removal that did not finish
        except OSError as err:
            raise PackError(f"the pack could not be removed ({err}): close the programs that use it, then try again") from err
        done: list[str] = []
        try:
            kept = json.loads((part / DONE).read_text("utf-8"))
            done = [s for s in kept["done"] if s in _shas()] if kept.get("files") == _shas() else []
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        if not done and part.is_dir():         # only a first file that was cut can go on: what else was left is cleaned
            for old in part.iterdir():
                if old.name != ".download":
                    _rmtree(old) if old.is_dir() else old.unlink()
        left = sum(int(f["size"]) for f in FILES if f["sha256"] not in done)
        need = NEED_FREE * left // max(1, total())
        if _free(root) < need:
            raise PackError(f"not enough free disk space: {_gb(need)} needed, {_gb(_free(root))} free")
        (part / ".download").mkdir(parents=True, exist_ok=True)
        before = 0
        try:
            for f in FILES:
                if cancel is not None and cancel.is_set():
                    raise Cancelled("cancelled")
                if f["sha256"] not in done:
                    wheel = part / ".download" / _file(f)
                    if _free(root) < int(f["size"]) + MARGIN:
                        raise PackError(f"not enough free disk space: {_gb(int(f['size']) + MARGIN)} needed, {_gb(_free(root))} free")
                    _download(f, wheel, before, progress, cancel, opener)
                    if progress:
                        progress(before + int(f["size"]), total(), "unpack")
                    _unpack(wheel, part, cancel)
                    done.append(f["sha256"])
                    _write_json(part / DONE, {"files": _shas(), "done": done})
                    wheel.unlink()             # after it is written down: never unpacked twice, never asked for twice
                before += int(f["size"])
                if progress:
                    progress(before, total(), "download")
        except BaseException:
            if not done and not list((part / ".download").glob("*")):
                _rmtree(part)                  # nothing worth keeping: no trace is left
            raise
        dirs = sorted({p.parent.relative_to(part).as_posix() for p in part.rglob("*.dll")})
        _rmtree(part / ".download")
        _write_json(part / MARK, {"torch": TORCH, "build": TORCH_BUILD, "runtime": made_for, "files": _shas(),
                                  "dll_dirs": dirs, "checked": False, "card": "", "why": ""})
        _put(part, pack, cancel)
        (pack / DONE).unlink(missing_ok=True)  # kept until here: a rename that failed finds every file done and only renames
        if progress:
            progress(total(), total(), "check")
        return _test_card(root, python, check_card, cancel)
    except PackError:
        raise
    except OSError as err:
        import model_catalog as MC
        raise PackError(MC._reason(err)) from err


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        sys.exit(_check_main(Path(sys.argv[2])))
    sys.exit(2)
