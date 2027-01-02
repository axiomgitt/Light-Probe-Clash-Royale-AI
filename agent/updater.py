"""New versions of Light AI: look on GitHub, download the Setup, start it.

The Setup comes from the releases of the project's own repository, over HTTPS, and only runs when its size and its
SHA-256 are the ones GitHub gives for it. Two files per release (outils/setup/build_setup.py makes both):
    LightAI-Setup-<version>.exe               everything, Python included
    LightAI-Update-<version>-<runtime>.exe    much smaller, for a PC that already has this Python (runtime/RUNTIME_ID)
Nothing about the player is sent: this is an anonymous read of a public page.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

import model_catalog as MC

REPO = "axiomgitt/LightAI"
# The names the repository had before (renamed on 2027-01-02, and it may carry the old name again for a while). GitHub
# sends a former name on to the current one; if it ever does not, check() asks under these names itself.
FORMER = ("axiomgitt/Light-Probe-Clash-Royale-AI",)
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
# Where a Setup may come from: the releases of a repository of the same owner. Not of this one name only: GitHub gives
# the files under the repository's name of the day, and after the rename a Light AI that took its own name alone could
# no longer install anything by itself. The release is still read from this repository, over HTTPS, and the file still
# has to have the size and the SHA-256 that GitHub gives for it.
_DOWNLOAD = re.compile(rf"https://github\.com/{re.escape(REPO.split('/')[0])}/[A-Za-z0-9][A-Za-z0-9._-]*/releases/download/[^/?#\\]+/[^/?#\\]+")
PAGE = f"https://github.com/{REPO}/releases/latest"
MAX_ANSWER = 1 << 20
MAX_SETUP = 2 * 10**9
_NAME = re.compile(r"LightAI-(Setup|Update)-(\d+\.\d+\.\d+)(?:-([0-9a-f]{8}))?\.exe")


def version_tuple(text: object) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})", str(text or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def runtime_id(root: Path) -> str:
    try:
        text = (Path(root) / "runtime" / "RUNTIME_ID").read_text("utf-8").strip()
    except (OSError, ValueError):
        return ""
    return text if re.fullmatch(r"[0-9a-f]{8}", text) and (Path(root) / "runtime" / "python.exe").is_file() else ""


_INSTALL_TITLE = re.compile(r"\s*#+\s*(how to )?install", re.I)
_INSTALL_LINE = re.compile(r"^\W*install\W|LightAI-(Setup|Update)-|unknown publisher|or older\?", re.I)


def plain_notes(body: object, limit: int = 4000) -> str:
    """What changed, without markdown. How to install is left out: the update window does it by itself."""
    lines, skip = [], False
    for ln in str(body or "").replace("\r", "").split("\n"):
        if re.match(r"\s*#+\s", ln):
            skip = bool(_INSTALL_TITLE.match(ln))
        if skip or (_INSTALL_LINE.search(ln) and not re.match(r"\s*[-*+]\s", ln)):
            continue
        ln = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", ln)
        ln = re.sub(r"^\s*#+\s*|[*_`>]{1,3}", "", ln).strip()
        if ln:
            lines.append(ln)
    text = "\n".join(lines)
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def pick(release: object, current: str, runtime: str) -> dict | None:
    """What to offer for this release, or None when it is not newer. "asset" is None when it has no usable Setup."""
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    new, old = version_tuple(release.get("tag_name")), version_tuple(current)
    if new is None or old is None or new <= old:
        return None
    version = ".".join(map(str, new))
    found: dict[str, dict] = {}
    for a in release.get("assets") or ():
        if not isinstance(a, dict):
            continue
        name, url, size = str(a.get("name") or ""), str(a.get("browser_download_url") or ""), a.get("size")
        m, sha = _NAME.fullmatch(name), re.fullmatch(r"sha256:([0-9a-f]{64})", str(a.get("digest") or "").lower())
        if not m or m[2] != version or not sha or not isinstance(size, int) or not 0 < size <= MAX_SETUP:
            continue
        if not _DOWNLOAD.fullmatch(url) or not url.endswith("/" + name) or "/../" in url:
            continue
        if m[1] == "Update" and (not runtime or m[3] != runtime):
            continue                                  # made for a PC with another Python: the full Setup is needed
        found[m[1]] = {"file": name, "url": url, "size": size, "sha256": sha[1], "bridge_tag": "setup"}
    return {"version": version, "notes": plain_notes(release.get("body")), "page": PAGE,
            "asset": found.get("Update") or found.get("Setup")}


def check(current: str, root: Path, opener: Callable[..., object] = MC._open) -> dict | None:
    """Ask GitHub for the latest release. Raises when it cannot be reached.
    A repository GitHub does not know under its name (404) is asked for again under the names it had before."""
    names = (REPO, *FORMER)
    for i, repo in enumerate(names):
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                     headers={"User-Agent": "LightAI-update-check", "Accept": "application/vnd.github+json"})
        try:
            with opener(req, timeout=15) as resp:
                if getattr(resp, "status", 200) != 200:
                    raise OSError(f"HTTP {resp.status}")
                raw = resp.read(MAX_ANSWER)
        except urllib.error.HTTPError as err:
            if err.code != 404 or i == len(names) - 1:
                raise
            continue
        return pick(json.loads(raw.decode("utf-8")), current, runtime_id(root))


def download(asset: dict, folder: Path, progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None, opener: Callable[..., object] = MC._open) -> Path:
    """Download the Setup and check its size and SHA-256. Older Setups in the folder are removed."""
    folder = Path(folder)
    if folder.is_dir():
        for old in folder.glob("LightAI-*.exe"):
            try:
                old.unlink()
            except OSError:
                pass
    return MC.download(asset, folder, lambda _p: "setup", progress, cancel, opener)


def install(setup: Path, root: Path) -> None:
    """Start the Setup on this Light AI folder. Light AI must close right after: the Setup waits for it, then reopens it."""
    # LightAI.exe hands its temporary folder down to the programs it starts. That folder is deleted when it closes, so
    # the Light AI that the Setup reopens must make its own ("Failed to load Python DLL").
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(setup), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATE=1", f"/DIR={root}"],
                     creationflags=flags, close_fds=True, env=env, cwd=str(Path(setup).parent))
