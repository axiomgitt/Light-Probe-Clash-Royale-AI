"""What the author of GolemSmash asks for his model. The app and the bridge both read it here.

- every GolemSmash: plain taps on the centre of the tile (no humanized touches, no curved drags, no idle touches);
- from v3 on: ADB + root only, never Rootless. v1 and v2 came before that rule: they keep the user's reader;
- one deck: a warning is shown when another one is played.
"""
from __future__ import annotations

ROOT_TEXT = ("GolemSmash needs root and never plays in Rootless mode (asked by its author). Turn on root in the MuMu "
             "settings, restart MuMu, switch Rootless mode off and press PLAY again.")
# sha256 of the released files that came before the root rule
BEFORE_ROOT_RULE = {
    "8553771c3d9bf231cba6f3b5c396ee3f4988f56d858e7ad414d32f3da4031514": "v1",
    "c18d6988a061694575f7752b5d85b02efb68a508649cd44c5929c9bf5526d95c": "v2",
}


def needs_root(sha256: str | None) -> bool:
    """True for GolemSmash v3 and any later or unknown version."""
    return str(sha256 or "").lower() not in BEFORE_ROOT_RULE
