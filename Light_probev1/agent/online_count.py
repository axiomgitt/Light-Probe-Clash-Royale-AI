"""How many people have Light AI open: a small signal every 10 minutes. The answer is the number shown in the window.

Sent: a random number made when Light AI opens (never written on the PC, another one next time), the version,
whether an AI is playing, and whether the player shares battles (yes or no). No name, no account, no PC id. The server keeps no IP address and forgets the signal the
night after. On by default, switched off in Setup & settings > App & updates; the number is then only
asked for. Only the installed program does this.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import urllib.error
import urllib.request
from typing import Callable

import telemetry_uploader as TU

DEFAULT_URL = "https://presence.ofthevalley.cc/v1/online"
EVERY_S = 600.0
NO_SERVER_S = 3600.0        # the server does not know this address yet


def ask(url: str, signal: dict | None = None, timeout: float = 8.0) -> tuple[int, int | None]:
    """Sends the signal, or only asks when there is none. (HTTP status, players online); 0 = no answer."""
    req = urllib.request.Request(TU.check_url(url), data=None if signal is None else json.dumps(signal).encode(),
                                 headers={"User-Agent": "LightAI-online/1"})
    if signal is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with TU._build_opener().open(req, timeout=timeout) as r:
            n = json.loads(r.read(2000)).get("online")
            return int(r.status), n if type(n) is int and 0 <= n < 10_000_000 else None
    except urllib.error.HTTPError as error:
        with error:
            return int(error.code), None
    except Exception:
        return 0, None


class OnlineSignal:
    def __init__(self, version: str, wanted: Callable[[], bool], playing: Callable[[], bool], url: str = "",
                 sharing: Callable[[], bool] = lambda: False):
        self._url = url or os.environ.get("LIGHT_ONLINE_URL") or DEFAULT_URL
        self._version, self._wanted, self._playing, self._sharing = version, wanted, playing, sharing
        self._session = secrets.token_hex(16)
        self._wake = threading.Event()
        self._missed = 0
        self.online: int | None = None          # None: not known, nothing is shown

    def once(self) -> float:
        """One signal, or only the question when the player is not counted. Returns the seconds to wait."""
        signal = {"id": self._session, "version": self._version, "playing": bool(self._playing()),
                  "sharing": bool(self._sharing())} if self._wanted() else None
        try:
            status, online = ask(self._url, signal)
        except ValueError:                      # not an https address
            return NO_SERVER_S
        self._missed = 0 if online is not None else self._missed + 1
        if online is not None or self._missed >= 2:      # one lost answer does not blank the number
            self.online = online
        return NO_SERVER_S if status == 404 else EVERY_S

    def changed(self) -> None:
        """The switch was moved: the server hears about it at once."""
        self._wake.set()

    def start(self) -> None:
        def run() -> None:
            while True:
                wait = self.once()
                self._wake.wait(wait)
                self._wake.clear()
        threading.Thread(target=run, name="online-count", daemon=True).start()
