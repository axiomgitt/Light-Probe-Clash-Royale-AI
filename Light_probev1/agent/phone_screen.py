"""MuMu's screen for the phone page: a small program of its own, started by phone_server.py only while someone watches.

It uses MuMu's own link (rootless/mumu_ipc.py): no root, no ADB, and it works with MuMu covered or minimised.
On its own so that a problem in MuMu's library never closes Light AI, and at a lower priority than the AI.

Standard input, one JSON per line:   {"c": "watch", "q": "normal"}         keep sending pictures for WATCH_S seconds
                                     {"c": "touch", "e": [["down", x, y, ms], ["move", ...], ["up", ...]]}
x and y go from 0 to 1 (left to right, top to bottom); ms = time since the event before.
Standard output: a kind (1 byte: J picture, E error text), a length (4 bytes), the content.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import queue
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

FPS = 72                 # for the 60 of the game: asking a little faster misses none, and repeated pictures are not sent
AI_FPS = 30              # while the AI plays: each picture is a full copy of the screen made by MuMu, and the AI goes first
MOVES_WAITING = 300      # more moves than this waiting to be replayed: the next ones are skipped (never a down or an up)
WATCH_S = 3.0
HELD_S = 1.5             # a finger with no news for this long is lifted: the phone may have lost the network
TAP_S = 0.03             # shortest press the game sees for sure
QUALITY = {"fast": (3, 50, 30), "normal": (2, 62, FPS), "sharp": (1, 60, 30)}      # size divided by, JPEG quality, captures/s


def clamp(v) -> float:
    v = float(v)
    return min(1.0, max(0.0, v)) if v == v else 0.0


class Finger:
    """Replays the touches of the phone on MuMu, in order, and never leaves the finger down."""

    def __init__(self, client, clock=time.monotonic, sleep=time.sleep) -> None:
        self.client, self.clock, self.sleep = client, clock, sleep
        self.is_down, self.down_at, self.last = False, 0.0, 0.0
        self.size = None

    def _xy(self, x, y) -> tuple[int, int]:
        w, h = self.size
        return min(w - 1, int(clamp(x) * w)), min(h - 1, int(clamp(y) * h))

    def event(self, kind: str, x: float, y: float, ms: float = 0) -> None:
        if kind in ("up", "cancel"):           # "cancel": the AI started. Here the finger is already on the game, so it is lifted
            return self.lift()
        if kind == "move" and not self.is_down:
            return
        if kind not in ("down", "move"):
            return
        if kind == "down":
            self.lift()
            self.size = self.client.display_size()
        elif ms > 0:
            left = min(float(ms), 40.0) / 1000 - (self.clock() - self.last)      # the time already spent counts: no falling behind
            if left > 0:
                self.sleep(left)
        self.client.touch_down(*self._xy(x, y))            # MuMu: a second "down" at another place is a move
        self.last = self.clock()
        if kind == "down":
            self.is_down, self.down_at = True, self.last

    def lift(self) -> None:
        if not self.is_down:
            return
        left = TAP_S - (self.clock() - self.down_at)
        if left > 0:
            self.sleep(left)
        self.is_down = False
        self.client.touch_up()

    def check(self) -> None:
        if self.is_down and self.clock() - self.last > HELD_S:
            self.lift()


def rate(quality: str, ai: bool) -> int:
    """Pictures taken a second."""
    return min(QUALITY[quality][2], AI_FPS) if ai else QUALITY[quality][2]


def take_orders(events, touches) -> None:
    """The touches of one order from the phone go to the line of the ones waiting. "cancel" (the AI started) empties the
    line first: what was waiting is never played into the AI's battle."""
    for kind, x, y, ms in events:
        kind = str(kind)
        if kind == "cancel":
            try:
                while True:
                    touches.get_nowait()
            except queue.Empty:
                pass
        elif not worth_replaying(kind, touches.qsize()):
            continue
        touches.put((kind, clamp(x), clamp(y), clamp(float(ms) / 1000) * 1000))


def worth_replaying(kind: str, waiting: int) -> bool:
    """Far behind, places of a slide are skipped; a finger going down or lifting is never lost."""
    return kind != "move" or waiting <= MOVES_WAITING


def shrink(rgba, div: int):
    """MuMu's buffer (RGBA, bottom row first) -> a small upright copy. Four bytes at a time and two points averaged: 60 a second need it."""
    import numpy as np
    v = rgba.view(np.uint32)[:, :, 0]
    if div == 1:
        return v[::-1].copy()
    h, w = v.shape[0] // div, v.shape[1] // div
    a, b = v[::-1][::div, ::div][:h, :w], v[::-1][1::div, 1::div][:h, :w]
    x = a ^ b
    x &= np.uint32(0xFEFEFEFE)
    x >>= np.uint32(1)
    x += a & b
    return x


def picture(small, quality: str) -> bytes:
    from PIL import Image
    im = Image.frombuffer("RGBX", (small.shape[1], small.shape[0]), small, "raw", "RGBX", 0, 1)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=QUALITY[quality][1])
    return out.getvalue()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", default="127.0.0.1:16384")
    a = ap.parse_args(argv)
    # MuMu's library writes to the standard output by itself: keep the real one for the pictures only
    out = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    if os.name == "nt":
        import msvcrt
        msvcrt.setmode(out.fileno(), os.O_BINARY)

    def send(kind: bytes, data: bytes) -> None:
        data = kind + struct.pack(">I", len(data)) + data
        while data:
            data = data[out.write(data):]

    from rootless.ipc_touch import discover_mumu_dir
    from rootless.mumu_ipc import MuMuIpcClient
    from rootless.rootless_probe import resolve_instance
    client = None

    def connect():
        nonlocal client
        if client is not None:
            client.close()
        client = MuMuIpcClient.try_connect(discover_mumu_dir(), resolve_instance(a.serial) or 0)
        if client is None:
            raise RuntimeError("MuMu is not open")
        return client

    try:
        connect()
    except Exception as err:
        send(b"E", str(err)[:300].encode("utf-8"))
        return 1

    lost = ""
    touches: queue.Queue = queue.Queue()
    state = {"until": time.monotonic() + WATCH_S, "q": "normal", "end": False, "ai": False}

    def read_orders() -> None:
        for line in sys.stdin.buffer:
            try:
                o = json.loads(line)
                if o.get("c") == "watch":
                    state["q"] = o.get("q") if o.get("q") in QUALITY else "normal"
                    state["ai"] = bool(o.get("ai"))
                    state["until"] = time.monotonic() + WATCH_S
                elif o.get("c") == "touch":
                    take_orders(o["e"], touches)
            except Exception:
                continue
        state["end"] = True                   # Light AI closed: stop

    def do_touches() -> None:
        finger = Finger(client)
        while not state["end"]:
            try:
                finger.client = client
                try:
                    finger.event(*touches.get(timeout=0.2))
                except queue.Empty:
                    finger.check()
            except Exception:
                try:
                    finger.client.touch_up()   # whatever went wrong, the finger is not left on the game
                except Exception:
                    pass
                finger.is_down = False
        try:
            finger.lift()
        except Exception:
            pass

    threading.Thread(target=read_orders, daemon=True).start()
    hand = threading.Thread(target=do_touches, daemon=True)
    hand.start()
    import numpy as np
    # one picture is packed and sent while the next one is taken: three buffers, one in each hand and one waiting
    free: list = []
    ready = threading.Condition()
    slot: list = []

    def do_send() -> None:
        while True:
            with ready:
                ready.wait_for(lambda: slot or state["end"], 1.0)
                if not slot:
                    if state["end"]:
                        return
                    continue
                frame, quality = slot.pop()
            try:
                send(b"J", picture(shrink(frame, QUALITY[quality][0]), quality))
            except OSError:
                state["end"] = True            # nobody reads us any more
            except Exception as err:           # a picture that cannot be made: say why and stop, never go silent
                state["end"] = True
                try:
                    send(b"E", f"The picture of the game could not be made: {err}"[:300].encode("utf-8"))
                except OSError:
                    pass
            free.append(frame)

    packer = threading.Thread(target=do_send, daemon=True)
    packer.start()
    last, last_sent, last_q, errors, due, size = None, 0.0, "", 0, 0.0, None
    while not state["end"]:
        t0 = time.monotonic()
        if t0 > state["until"]:
            time.sleep(0.05)
            continue
        q = state["q"]
        try:
            if size is None:
                size = client.display_size()
            frame = free.pop() if free else np.zeros((size[1], size[0], 4), np.uint8)
            if frame.shape[:2] != (size[1], size[0]):
                continue                       # MuMu was turned: a buffer of the old size
            if not client.capture_into(frame):
                size = None
                raise RuntimeError("MuMu gives no picture")
            errors = 0
            sample = frame[::12, ::12].tobytes()
            if sample != last or q != last_q or t0 - last_sent > 1.0:      # nothing moved: nothing to send
                with ready:
                    free.extend(f for f, _q in slot)
                    slot[:] = [(frame, q)]     # a slow PC skips pictures, it does not fall behind
                    ready.notify()
                last, last_sent, last_q = sample, t0, q
            else:
                free.append(frame)
        except Exception as err:
            errors += 1
            if errors >= 3:
                time.sleep(1.0)
                try:
                    connect()
                except Exception:
                    lost = str(err)
                    break                      # started again when someone watches
        due = max(due + 1 / rate(q, state["ai"]), t0)
        time.sleep(max(0.001, due - time.monotonic()))
    state["end"] = True
    with ready:
        ready.notify()
    hand.join(1.0)
    packer.join(1.0)
    if lost:
        try:
            send(b"E", lost[:300].encode("utf-8"))
        except OSError:
            pass
    if client is not None:
        client.close()
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)           # not the usual way out: the thread that reads the orders is still waiting, and Python would crash on it
