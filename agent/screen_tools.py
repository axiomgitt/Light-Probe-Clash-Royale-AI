"""Small MuMu screen helpers for the app's test buttons ("Test emote", "Test read"), outside a session.

    python screen_tools.py tap    --serial 127.0.0.1:16384 [--rootless] --points 86,1770 396,1606
    python screen_tools.py rating --serial 127.0.0.1:16384 [--rootless] --won 1

Points are pixels of a 900x2000 screen, scaled to MuMu's real size. Rootless uses MuMu's own touch and
screenshot (no ADB); otherwise ADB `input tap` and `screencap`. Prints one line: RESULT = {...}.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent))
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ADB = str(HERE.parent / "outils" / "adb" / "adb.exe")


class _Rootless:
    def __init__(self, serial: str) -> None:
        os.environ["LIGHT_HUMAN_TOUCH"] = "0"          # plain taps for a test
        from rootless.ipc_touch import IpcTouch
        from rootless.rootless_probe import resolve_instance
        geo = SimpleNamespace(width=900, height=2000)
        self.touch = IpcTouch(geo, instance_index=resolve_instance(serial) or 0)

    def tap(self, x: int, y: int) -> None:
        self.touch.tap(x, y)                            # IpcTouch scales 900x2000 to MuMu's size

    def shot(self):
        return self.touch.screencap_rgba()

    def close(self) -> None:
        self.touch.close()


class _Adb:
    def __init__(self, serial: str) -> None:
        self.serial = serial
        out = self._run("shell", "wm", "size").stdout.decode("utf-8", "replace")
        sizes = re.findall(r"(\d+)x(\d+)", out)
        w, h = (int(v) for v in sizes[-1]) if sizes else (900, 2000)
        self.w, self.h = min(w, h), max(w, h)

    def _run(self, *args: str):
        return subprocess.run([ADB, "-s", self.serial, *args], capture_output=True, timeout=10,
                              creationflags=CREATE_NO_WINDOW)

    def tap(self, x: int, y: int) -> None:
        self._run("shell", "input", "tap", str(round(x * self.w / 900)), str(round(y * self.h / 2000)))

    def shot(self):
        data = self._run("exec-out", "screencap").stdout
        if len(data) < 16:
            return None
        w, h = int.from_bytes(data[0:4], "little"), int.from_bytes(data[4:8], "little")
        for hdr in (16, 12):
            if len(data) - hdr >= w * h * 4:
                return w, h, data[hdr:hdr + w * h * 4]
        return None

    def close(self) -> None:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=("tap", "rating"))
    ap.add_argument("--serial", default="127.0.0.1:16384")
    ap.add_argument("--rootless", action="store_true")
    ap.add_argument("--points", nargs="*", default=[])
    ap.add_argument("--gap", type=float, default=0.4)
    ap.add_argument("--won", type=int, default=1)
    a = ap.parse_args(argv)
    res: dict = {"ok": False}
    dev = None
    try:
        dev = _Rootless(a.serial) if a.rootless else _Adb(a.serial)
        if a.what == "tap":
            for i, p in enumerate(a.points):
                x, y = (int(v) for v in p.split(","))
                if i:
                    time.sleep(a.gap)
                dev.tap(x, y)
            res = {"ok": True, "taps": len(a.points)}
        else:
            import session_rules as SR
            shot = dev.shot()
            if shot is None:
                res = {"ok": False, "error": "no screenshot from MuMu"}
            else:
                delta, seen = SR.read_result_delta(SR.rgba_to_png(*shot), bool(a.won))
                res = {"ok": delta is not None, "delta": delta, "text": seen[:160]}
    except Exception as err:
        res = {"ok": False, "error": f"{type(err).__name__}: {err}"[:300]}
    finally:
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
    print("RESULT = " + json.dumps(res), flush=True)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
