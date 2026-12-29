"""Which of the two players is the one on this PC.

The game keeps both players side by side and does not say which one is ours. What tells them apart, surest first:
1. "visible": only one deck and hand can be read. The opponent's cards are hidden from us, ours never are;
2. "account": both decks can be read (training, some friendly battles and tournaments, replays), and exactly one of the
   two accounts is one we already played with. Accounts are learned in the battles where the side is certain and stay
   on this PC (local_account.json). It may be a friend's account used here once: the screen confirms it;
3. nothing yet: light_bridge.py watches the elixir bar on the screen and the first cards played, and the battle is not
   counted if they never answer.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

LOCAL_ACCOUNT_FILE = Path(__file__).resolve().parent / "local_account.json"


def known_accounts() -> set[int]:
    try:
        return {int(a) for a in json.loads(LOCAL_ACCOUNT_FILE.read_text("utf-8")).get("account_ids", [])}
    except Exception:
        return set()


def remember_account(account_id: int) -> None:
    ids = known_accounts()
    if int(account_id) <= 0 or int(account_id) in ids:
        return
    tmp = LOCAL_ACCOUNT_FILE.with_name(LOCAL_ACCOUNT_FILE.name + ".tmp")
    try:
        tmp.write_text(json.dumps({"account_ids": sorted(ids | {int(account_id)})}), "utf-8")
        os.replace(tmp, LOCAL_ACCOUNT_FILE)
    except Exception:
        tmp.unlink(missing_ok=True)


def decide(sides: list[dict] | None, known: set[int]) -> tuple[int | None, str]:
    """(our side, "visible", "account" or "doubt"), or (None, "") when nothing proves it. `sides`: PCMemoryReader.read_sides()."""
    if not sides or len(sides) != 2:
        return None, ""
    readable = [k for k in (0, 1) if sides[k]["cards"] == 8 and len(sides[k]["hand"]) >= 3]
    if len(readable) == 1:
        k = readable[0]
        if sides[k]["account"] not in known and sides[1 - k]["account"] in known:
            return k, "doubt"             # the hidden player is the one who plays here: the screen decides
        return k, "visible"
    mine = [k for k in readable if sides[k]["account"] in known]
    if len(readable) == 2 and len(mine) == 1:
        return mine[0], "account"
    return None, ""
