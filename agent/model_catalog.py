"""Models Light AI can download by itself, and the download itself.

Each entry is pinned to an exact file: its URL, its size and its SHA-256 (the Hugging Face
LFS id). A download is written to ``modele/.download/<name>`` first (the models scan does not
look in subfolders) and only becomes ``modele/<name>``
when the size, the hash and the bridge detection all match. Anything else raises
``DownloadError`` with a message that can be shown to the user as is.
"""
from __future__ import annotations

import hashlib
import http.client
import os
import re
import shutil
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

HF = "https://huggingface.co"

# label: the model's name on TowerBench; cr-rl BC and Light Probe v3 are not listed there.
# bridge_tag is the short tag of L.bridge_meta() for the file once it is installed.
CATALOG: list[dict] = [
    {"id": "light-v7", "file": "v7_upd_300.pt", "bridge_tag": "Light V4", "deck": "Graveyard",
     "label": "Light Probe v7", "repo": "axiomgitt/clash-royale-graveyard-ai",
     "size": 67697811, "sha256": "8c1da4ec171a65178de97de8ede12ed700844dafec3ca6af14d22dc60c38e3ba"},
    {"id": "light-v3", "file": "v3_upd_300.pt", "bridge_tag": "Light V4", "deck": "Graveyard",
     "label": "Light Probe v3", "repo": "axiomgitt/clash-royale-graveyard-ai",
     "size": 67677021, "sha256": "67ed18a6e3f9451a1085952b5b9c02341ef2b76dcf6d301b76cd8bf91777eb1c"},
    {"id": "golemsmash-v3", "file": "golemsmash_s90.onnx", "bridge_tag": "GolemSmash", "deck": "Golem",
     "label": "GolemSmash v3", "repo": "willyy5/GolemSmash",
     "size": 71802838, "sha256": "36f75c62d2ff4cbf57b8fb54e49582d0c135916ccdc56264004c8431056f6da6"},
    {"id": "golemsmash-v2", "file": "golemsmash_v2.onnx", "bridge_tag": "GolemSmash", "deck": "Golem",
     "label": "GolemSmash v2", "repo": "willyy5/GolemSmash",
     "size": 36429723, "sha256": "c18d6988a061694575f7752b5d85b02efb68a508649cd44c5929c9bf5526d95c"},
    {"id": "golemsmash-v1", "file": "model.onnx", "bridge_tag": "GolemSmash", "deck": "Golem",
     "label": "GolemSmash", "repo": "willyy5/GolemSmash",
     "size": 34350426, "sha256": "8553771c3d9bf231cba6f3b5c396ee3f4988f56d858e7ad414d32f3da4031514"},
    {"id": "cr-rl-ppo724m", "file": "ppo_step724051358.pt", "bridge_tag": "cr-rl", "deck": "Any deck",
     "label": "cr-rl PPO", "repo": "Superbaaaaber/cr-rl-public", "release": "weights-2026-10-31",
     "size": 141636354, "sha256": "eb93bd3b44cefc18a059682aff80e82b435087bab05e46120e83e60eed90fef5"},
    {"id": "cr-rl-bc", "file": "bc_v2_ft3.pt", "bridge_tag": "cr-rl", "deck": "Any deck",
     "label": "cr-rl BC", "repo": "Superbaaaaber/cr-rl-public", "release": "weights-2026-10-31",
     "size": 58798330, "sha256": "fd47990ac1b7620fdaa033c85b44c00013dc872886dafeb0ca46471e59847683"},
    {"id": "mastermind-v1", "file": "mastermind_v1.pt", "bridge_tag": "Mastermind", "deck": "Any deck",
     "label": "Mastermind v1", "repo": "Mr-Badass2/mastermind-v1",
     "raw": "ca07ef4e56e1af3bc80d3e6a61b13f8f03bda0f8/weights",
     "size": 77502779, "sha256": "b6cdfdbeb722ad5202749f63187d874ef12c1113d7c7d38af689fc4946186514"},
    {"id": "hog26-specialist-v0.2", "file": "hog26-specialist-v0.2.pt", "bridge_tag": "Mastermind", "deck": "Hog 2.6",
     "label": "Hog 2.6 Specialist v0.2", "repo": "riccont/crai",
     "raw": "e8713a3ce7c9044648967bff40cb228703fd96b3/checkpoints/2_6hog_expert",
     "size": 77484367, "sha256": "69f9756b678d44cf72a3837066a34dc6b5bad11fbbf70920a05646a6f8adc7fb"},
    {"id": "hog26-specialist-v0.1", "file": "hog26-specialist-v0.1.pt", "bridge_tag": "Mastermind", "deck": "Hog 2.6",
     "label": "Hog 2.6 Specialist v0.1", "repo": "riccont/crai",
     "raw": "e8713a3ce7c9044648967bff40cb228703fd96b3/checkpoints/2_6hog_expert",
     "size": 77484367, "sha256": "e6332937b406614069dc32cc91832aa06447d4732bdcab2c7bd1c9a4cac19435"},
    {"id": "planc-entity-v2", "file": "PlanC-EntityV2-106780410.pt", "bridge_tag": "Plan C", "deck": "Graveyard Poison",
     "label": "Plan C", "repo": "kylmaroclash/kylmaro-ai", "release": "models",
     "size": 53464083, "sha256": "a0d98905dcdb51c50def569b33c96351b5f7ce6d17078ef439e19d7ac75ac0b3"},
    {"id": "kylmaro-planc-u280", "file": "Kylmaro-PlanC-u280.pt", "bridge_tag": "Plan C", "deck": "Evo Furnace / Hero E-Wiz",
     "label": "Kylmaro Plan C", "repo": "kylmaroclash/kylmaro-ai", "release": "models",
     "size": 53456953, "sha256": "bae7ce0d1844835ef3d23a3d1c50fb1904f0fe83687a3a8293a01549ec49d676"},
    {"id": "buttercup-e8", "file": "buttercup-e8.pt", "bridge_tag": "Buttercup", "deck": "Evo E-Barbs / Battle Ram",
     "label": "Buttercup", "repo": "beeahk/buttercup-clash-royale-ai-model",
     "size": 130436449, "sha256": "59d9221f90a27f2e9ba860c8e954569c8e239b1f844aafd80478416a292de770"},
    {"id": "cryptonite-v0.6", "file": "CRYPtonite-v0.6.onnx", "bridge_tag": "CRYPtonite", "deck": "Any deck",
     "label": "CRYPtonite v0.6", "repo": "crip-torium/CRYPtonite", "commit": "6e7163c49c5071b8f0346a6d1e5b0c1f5fc3adb1",
     "size": 69237845, "sha256": "7e237ef08dac2227ea7584c965257794314b90d7a912cd54c4a360ad7abfad08"},
    {"id": "cryptonite-v0.5", "file": "CRYPtonite-v0.5.onnx", "bridge_tag": "CRYPtonite", "deck": "Any deck",
     "label": "CRYPtonite v0.5", "repo": "crip-torium/CRYPtonite", "commit": "5d4f3053c192e7f42b7f718d1998b10e43b60604",
     "size": 69230178, "sha256": "8d2cb3658615f3edbee77e044957ae5ea7029a9363f58a1c6c3f6623f2b5f44a"},
]
# Hugging Face files ("commit" = one exact version, else the latest), GitHub release assets when "release" is set, or a file of a GitHub repo ("raw" = commit/folder). Not listed: SF-Net (its author asked
# that the model stay private) and Hog 2.6 (its adapter, daybreak_adapter, is not in this repo).
for _e in CATALOG:
    if _e.get("release"):
        _e["url"] = f"https://github.com/{_e['repo']}/releases/download/{_e['release']}/{_e['file']}"
        _e["page"] = f"https://github.com/{_e['repo']}"
    elif _e.get("raw"):
        _e["url"] = f"https://github.com/{_e['repo']}/raw/{_e['raw']}/{_e['file']}"
        _e["page"] = f"https://github.com/{_e['repo']}"
    else:
        _e["url"] = f"{HF}/{_e['repo']}/resolve/{_e.get('commit', 'main')}/{_e['file']}"
        _e["page"] = f"{HF}/{_e['repo']}"

# Installed by itself on first start, when modele/ has no model. It plays any deck, so it works for a new player
# whatever deck the game gives them. It comes from its author's own page, like every model (CC BY-NC 4.0, see CREDITS.md).
DEFAULT_ID = "cryptonite-v0.6"
CHUNK = 1 << 20
TIMEOUT_S = 30


class DownloadError(Exception):
    """A download failed; str(err) is a short, user-facing reason."""


class Cancelled(DownloadError):
    pass


def entry(entry_id: str) -> dict | None:
    return next((e for e in CATALOG if e["id"] == entry_id), None)


def onnx_name(path: str | Path) -> str:
    """`crforge.name` in the metadata of an .onnx model ("CRYPtonite v0.5"), "" when it has none (every GolemSmash).
    ONNX files end with their metadata, about 120 KB here: only the end of the file is read, without any library."""
    key = b"\x0a\x0ccrforge.name\x12"        # protobuf: field 1 of 12 bytes, then field 2, whose length comes next
    try:
        if Path(path).suffix.lower() != ".onnx":
            return ""
        with open(path, "rb") as fh:
            fh.seek(max(0, fh.seek(0, os.SEEK_END) - (1 << 20)))
            tail = fh.read()
        i = tail.rfind(key) + len(key)
        return tail[i + 1:i + 1 + tail[i]].decode("utf-8", "replace") if i >= len(key) and i < len(tail) else ""
    except (OSError, TypeError):
        return ""


def clean_partial(dest_dir: Path) -> None:
    """Remove half-downloaded files left by a download the app did not finish (closed, crashed)."""
    shutil.rmtree(Path(dest_dir) / ".download", ignore_errors=True)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def target_path(e: dict, dest_dir: Path) -> Path:
    """Where entry e is installed: its own file name, or <name>_<id> when another file already has that name."""
    dest = Path(dest_dir) / e["file"]
    if dest.exists() and _sha256(dest) != e["sha256"]:
        dest = dest.with_name(f"{dest.stem}_{e['id']}{dest.suffix}")
    return dest


def _reason(err: BaseException) -> str:
    if isinstance(err, (ConnectionError, http.client.IncompleteRead, http.client.RemoteDisconnected)):
        return "the connection was lost during the download; check your internet and retry"
    if isinstance(err, urllib.error.HTTPError):
        if err.code in (401, 403):
            return (f"the model is no longer available from its source (HTTP {err.code}): "
                    "it was removed or made private; use + Import model if you have the file")
        if err.code == 404:
            return ("the model is no longer available from its source (HTTP 404): "
                    "it was removed or renamed; use + Import model if you have the file")
        if err.code == 429:
            return "the server is rate-limiting downloads (HTTP 429); try again in a few minutes"
        return f"server error (HTTP {err.code})"
    if isinstance(err, urllib.error.URLError):
        r = err.reason
        if isinstance(r, socket.gaierror):
            return "no internet connection (could not reach the download server)"
        if isinstance(r, (TimeoutError, socket.timeout)):
            return "the connection timed out"
        if "CERTIFICATE" in str(r).upper():
            return f"secure connection failed ({r})"
        return f"could not connect ({r})"
    if isinstance(err, (TimeoutError, socket.timeout)):
        return "the connection timed out"
    if isinstance(err, OSError) and getattr(err, "errno", None) == 28:
        return "the disk is full"
    return str(err) or err.__class__.__name__


class _CurlResponse:
    """The download as Windows' own curl.exe gives it: same two things as urlopen's answer, read() and status."""
    status, headers = 200, None

    def __init__(self, exe: Path, url: str, timeout: int):
        self.url = url
        self.p = subprocess.Popen(
            [str(exe), "-q", "-4", "-sS", "-L", "--fail", "--proto", "=https", "--proto-redir", "=https",
             "--connect-timeout", str(timeout), "--speed-limit", "1", "--speed-time", str(timeout),
             "-A", "LightAI-model-download", "--url", url],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def read(self, size: int = -1) -> bytes:
        data = self.p.stdout.read(size)
        if not data and self.p.wait():
            msg = self.p.stderr.read().decode("utf-8", "replace").strip()
            code = re.search(r"returned error: (\d{3})", msg)
            if code:
                raise urllib.error.HTTPError(self.url, int(code.group(1)), msg, None, None)
            if self.p.returncode == 28:
                raise TimeoutError(msg)
            raise ConnectionError(msg)
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()
        self.p.stdout.close()
        self.p.stderr.close()


def _open(req: urllib.request.Request, timeout: int):
    """urlopen, or Windows' curl.exe over IPv4 when Python cannot connect.

    Seen on real PCs: Python misses a root certificate that Windows has (GitHub), or IPv6 is cut (Hugging Face).
    curl checks the certificate too, and the size and SHA-256 are checked after the download either way.
    """
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except OSError as err:
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
        if isinstance(getattr(err, "reason", None), socket.gaierror) or not exe.is_file():
            raise
        return _CurlResponse(exe, req.full_url, timeout)


def download(e: dict, dest_dir: Path, detect_tag: Callable[[Path], str],
             progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None,
             opener: Callable[..., object] = _open) -> Path:
    """Download catalog entry ``e`` into ``dest_dir`` and return the installed path.

    ``detect_tag(path)`` returns the bridge tag Light AI would use for a file; the file is
    only installed when it equals ``e["bridge_tag"]``. Raises DownloadError on any failure,
    leaving no partial file behind.
    """
    dest_dir = Path(dest_dir)
    part = dest_dir / ".download" / e["file"]
    total = int(e["size"])
    try:
        part.parent.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        raise DownloadError(f"cannot create the models folder: {_reason(err)}") from err
    try:
        dest = target_path(e, dest_dir)
    except OSError as err:
        raise DownloadError(f"cannot read the models folder: {_reason(err)}") from err
    if dest.exists():
        if _sha256(dest) == e["sha256"]:
            return dest  # already installed under this name
        raise DownloadError(f"{e['file']} and {dest.name} are both taken by other files in the models folder; "
                            "rename or remove one of them")
    h = hashlib.sha256()
    got = 0
    try:
        req = urllib.request.Request(e["url"], headers={"User-Agent": "LightAI-model-download"})
        with opener(req, timeout=TIMEOUT_S) as resp, open(part, "wb") as fh:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise DownloadError(f"server error (HTTP {status})")
            length = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
            if length is not None and length.isdigit() and int(length) != total:
                raise DownloadError(f"the server is offering a different file ({int(length):,} bytes "
                                    f"instead of {total:,}); it may have been updated upstream")
            if progress:
                progress(0, total)
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled("download cancelled")
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                got += len(chunk)
                if got > total:
                    raise DownloadError("the server sent more data than expected; download stopped")
                h.update(chunk)
                fh.write(chunk)
                if progress:
                    progress(got, total)
        if got != total:
            raise DownloadError(f"the download stopped early ({got:,} of {total:,} bytes)")
        if h.hexdigest() != e["sha256"]:
            raise DownloadError("the file is damaged or not the expected one (SHA-256 does not match)")
        tag = detect_tag(part)
        if tag != e["bridge_tag"]:
            raise DownloadError(f"the file is not a {e['bridge_tag']} model (Light AI reads it as {tag})")
        os.replace(part, dest)
        return dest
    except DownloadError:
        raise
    except Exception as err:
        raise DownloadError(_reason(err)) from err
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
