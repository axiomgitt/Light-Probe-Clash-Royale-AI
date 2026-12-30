"""Pictures of the cards, for the decks shown in the window and on the phone.

They come from RoyaleAPI, by the card's key there (hog-rider, knight-ev1, bowler-hero): a card that comes out later has
its picture as soon as its key is known. Each one is asked for once, then kept in runs/cards and shown from this PC;
now and then it is asked for again, in case the game changed it. Without a picture, the window writes the card's name."""
from __future__ import annotations

import base64
import os
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

URL = "https://cdns3.royaleapi.com/cdn-cgi/image/w=150,h=180,format=png/static/img/cards/{}.png"
FORMS = {0: "", 1: "-ev1", 2: "-hero"}
KEYS = {28000023: "void", 28000025: "spirit-empress"}      # cards the game files call something else
KEEP_S = 30 * 86400
NONE_S, RETRY_S = 6 * 3600, 60                              # not there (yet); no internet
MAX_BYTES = 300_000
PNG = b"\x89PNG\r\n\x1a\n"


def fetch(key: str) -> bytes | None:
    """The picture, or None when RoyaleAPI has none. Raises OSError when it cannot be asked."""
    try:
        with urllib.request.urlopen(urllib.request.Request(URL.format(key), headers={"User-Agent": "LightAI"}), timeout=10) as r:
            data = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as err:
        if err.code in (403, 404):
            return None
        raise
    return data if data.startswith(PNG) and len(data) <= MAX_BYTES else None


class CardPictures:
    def __init__(self, folder: Path, get=fetch, clock=time.time) -> None:
        self.folder, self._get, self._clock = Path(folder), get, clock
        self._not_before: dict[str, float] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._pool = ThreadPoolExecutor(6, thread_name_prefix="card-picture")

    def many(self, wanted: dict[str, tuple[str, int]]) -> dict[str, str | None]:
        """{name: (key, form)} -> {name: picture for <img src>, or None}"""
        return dict(zip(wanted, self._pool.map(lambda kf: self._shown(*kf), wanted.values())))

    def _shown(self, key: str, form: int) -> str | None:
        data = self.one(key + FORMS.get(form, ""))
        if data is None and form:
            data = self.one(key)                            # its evolution or hero is not drawn yet
        return data and "data:image/png;base64," + base64.b64encode(data).decode("ascii")

    def one(self, key: str) -> bytes | None:
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", key) or len(key) > 60:
            return None
        with self._locks.setdefault(key, threading.Lock()):       # two windows asking at once: one download
            path, now = self.folder / f"{key}.png", self._clock()
            try:
                kept, age = path.read_bytes(), now - path.stat().st_mtime
            except OSError:
                kept, age = None, 0
            if (kept and age < KEEP_S) or now < self._not_before.get(key, 0):
                return kept
            try:
                data, wait = self._get(key), NONE_S
            except (OSError, ValueError):
                data, wait = None, RETRY_S
            if data is None:
                self._not_before[key] = now + wait
                return kept
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                part = path.with_suffix(".part")
                part.write_bytes(data)
                os.replace(part, path)
            except OSError:
                pass                                        # shown all the same, asked for again later
            return data
