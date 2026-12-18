"""Profils de builds Clash Royale (offsets manager_rva, sha256, vtables x86_64 et arm64).

Recupere depuis ZilchAI `mac_profile.py` : inclut les builds `160635001`..`160635013`
ainsi que la mise a jour **`172612006`** (prete pour la prochaine version de Clash Royale).
"""
from __future__ import annotations

from typing import Any

ROOT_CONTEXT_OFFSET = 40

BUILDS: dict[int, dict[str, Any]] = {
    160635001: {
        "sha256": "efe6f02c186a16b69b93cd9ae8daa230b823e41891c9a666db1732c4ddcb4fb9",
        "manager_rva": 28819984,
        "shift": 0,
    },
    160635009: {
        "sha256": "11ead3917a9ce05ba62e5c913e845108e041219165ba30b1ac641dfdd41d2016",
        "manager_rva": 28814800,
        "shift": -5120,
    },
    160635010: {
        "sha256": "c4e6f272429933784f42a7537ce44f8f58cd813d879679bc216ec226a05486cd",
        "manager_rva": 28814704,
        "shift": -5216,
        "x86_64": {
            "sha256": "03669ed7d50c81627262ed846f3d45e85a5a02c480219979a64d48c7fb3a2a77",
            "manager_rva": 29624480,
            "vtables": (28426672, 28427032, 28402336, 28246088, 28247240),
        },
    },
    160635013: {
        "sha256": "29520171817babf1d5394932c8d4248515c86afd5285b8b146924c8724550c6d",
        "manager_rva": 28814944,
        "shift": -4976,
        "x86_64": {
            "sha256": "1a664d54774b7c137a3ddd4c4e1ace4bc0213a254cfa85847f54d17201ac1f3a",
            "manager_rva": 29624736,
            "vtables": (28426928, 28427288, 28402592, 28246344, 28247496),
        },
    },
    172612006: {
        "sha256": "ca7de24a4ccddd46565d6c6faa5e2273d4a133e083d96227e5266db9511db5c9",
        "manager_rva": 30521888,
        "shift": 0,
        "vtables": (29269088, 29269448, 29239984, 29062816, 29064112),
        "x86_64": {
            "sha256": "c5f2c9a30af6bf9b023d9c3dff9fdbc344c6864f47e0a951b17b7a3f3caacd0e",
            "manager_rva": 31333496,
            "vtables": (30093576, 30093936, 30064472, 29887304, 29888600),
        },
        "tools": {
            "live_sampler_tbi": "live_sampler_tbi_17456",
            "queue_probe": "queue_probe_17456",
            "popup_probe": "popup_probe_17456",
            "ui_snapshot": "ui_snapshot_17456",
        },
    },
}


def get_profile(version_code: int, abi: str = "x86_64") -> dict[str, Any] | None:
    """Retourne les offsets (`manager_rva`, `sha256`, `vtables`) pour un build et une ABI."""
    entry = BUILDS.get(int(version_code))
    if not entry:
        return None
    if abi == "x86_64" and "x86_64" in entry:
        return {**entry["x86_64"], "version_code": int(version_code), "abi": "x86_64",
                "tools": entry.get("tools", {})}
    return {
        "sha256": entry["sha256"],
        "manager_rva": entry["manager_rva"],
        "vtables": entry.get("vtables"),
        "version_code": int(version_code),
        "abi": "arm64-v8a",
        "tools": entry.get("tools", {}),
    }
