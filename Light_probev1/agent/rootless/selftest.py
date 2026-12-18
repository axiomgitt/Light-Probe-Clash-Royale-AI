"""Test du mode Rootless lance par l'appli (boutons "Test connection" et "Check MuMu").

Lit la memoire et ouvre la connexion tactile, sans envoyer aucun toucher. Affiche une ligne JSON.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def check(serial: str | None) -> dict:
    from rootless.ipc_touch import discover_mumu_dir
    from rootless.mumu_ipc import MuMuIpcClient
    from rootless.rootless_probe import RootlessProbe

    out = {"reader": False, "touch": False, "message": ""}
    try:
        probe = RootlessProbe(serial=serial)
    except Exception as err:
        return {**out, "message": str(err)}
    out.update(reader=True, instance=probe.instance_index, game=probe._build.get("version"))
    probe.close()

    root = discover_mumu_dir()
    if root is None:
        return {**out, "message": "MuMu Player 12 was not found. Set the LIGHT_MUMU_DIR variable (see README)."}
    client = MuMuIpcClient(root, index=probe.instance_index or 0)
    try:
        client.connect()
        width, height = client.display_size()
    except Exception as err:
        return {**out, "message": f"MuMu touch control is not available: {err}"}
    finally:
        client.close()
    out.update(touch=True, screen=f"{width}x{height}")
    if abs(max(width, height) / max(1, min(width, height)) - 20 / 9) > 0.03:
        out["message"] = f"Screen is {width}x{height}: set MuMu to 900x2000, 1080x2400 or 720x1600 or taps will miss."
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", default=None)
    print("SELFTEST = " + json.dumps(check(parser.parse_args().serial)), flush=True)
