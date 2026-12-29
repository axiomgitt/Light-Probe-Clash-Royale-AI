"""What the author of GolemSmash asks for the model. The app and the bridge both follow it.

- every GolemSmash: plain taps on the centre of the tile (no humanized touches, no curved drags, no idle touches);
- from v3 on: the author asked for ADB + root only. The owner of Light AI leaves the reader to the player, the window shows a note;
- one deck: a warning is shown when another one is played.
"""
from __future__ import annotations

# sha256 of the released files that came before the author's advice about root
BEFORE_ROOT_ADVICE = {
    "8553771c3d9bf231cba6f3b5c396ee3f4988f56d858e7ad414d32f3da4031514": "v1",
    "c18d6988a061694575f7752b5d85b02efb68a508649cd44c5929c9bf5526d95c": "v2",
}


def root_recommended(sha256: str | None) -> bool:
    """True for GolemSmash v3 and any later or unknown version."""
    return str(sha256 or "").lower() not in BEFORE_ROOT_ADVICE
