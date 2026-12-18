"""Normalisation 2v2 -> 1v1 pour les modeles entraines en 1v1 (issu de ZilchAI `two_v_two.py`).

Fusionne les deux tours du Roi par equipe, conserve la main du joueur local, agrege l'elixir
et les capacites adverses, et remappe les proprietaires d'entites sur `0` / `1`.
"""
from __future__ import annotations

import copy
from typing import Any

TOWER_IDS = range(5000000, 5000010)
KING_SPOT = {0: (9000, 3000), 1: (9000, 29000)}
KING_ID = {0: 5000000, 1: 5000003}


def is_two_v_two(frame: dict | None) -> bool:
    return bool(frame) and int(frame.get("player_count") or len(frame.get("players") or ())) == 4


def team_of(side: int) -> int:
    return int(side) & 1


def side_of(side: Any, me: int) -> int | None:
    """Remappe un siege 0..3 sur l'equipe 0/1 (ou None pour le coequipier)."""
    if side is None or int(side) < 0:
        return side
    s, m = int(side), int(me)
    if s == m:
        return m & 1
    if (s & 1) == (m & 1):
        return None
    return 1 - (m & 1)


def _merge_counts(rows: list[dict]) -> list[list[int]]:
    out: list[list[int]] = []
    index: dict[int, int] = {}
    for row in rows:
        for card, count in row.get("card_counts") or ():
            if card in index:
                out[index[card]][1] += count
            else:
                index[card] = len(out)
                out.append([card, count])
    return out


def _merge_opponents(rows: list[dict], target_side: int) -> dict:
    rows = sorted(rows, key=lambda r: int(r.get("owner", r.get("side", 0))))
    merged = copy.deepcopy(rows[0])
    if "owner" in merged:
        merged["owner"] = target_side
    if "side" in merged:
        merged["side"] = target_side
    if "elixirRaw" in merged or any("elixirRaw" in r for r in rows):
        merged["elixirRaw"] = max(int(r.get("elixirRaw") or 0) for r in rows)
    if "elixir" in merged or any("elixir" in r for r in rows):
        merged["elixir"] = max(float(r.get("elixir") or 0.0) for r in rows)
    if any("card_counts" in r for r in rows):
        merged["card_counts"] = _merge_counts(rows)
    return merged


def normalize_frame_to_1v1(frame: dict, local_seat: int) -> dict:
    """Convertit une frame 4 joueurs en frame 2 joueurs compatible avec les adaptateurs 1v1."""
    if not is_two_v_two(frame):
        return frame
    out = copy.deepcopy(frame)
    my_team = team_of(local_seat)
    opp_team = 1 - my_team

    players = out.get("players") or []
    me_row = next((p for p in players if int(p.get("owner", p.get("side", -1))) == local_seat), None)
    opp_rows = [p for p in players if team_of(int(p.get("owner", p.get("side", 0)))) == opp_team]
    if me_row is None or not opp_rows:
        return frame

    me_copy = copy.deepcopy(me_row)
    if "owner" in me_copy:
        me_copy["owner"] = my_team
    if "side" in me_copy:
        me_copy["side"] = my_team

    opp_merged = _merge_opponents(opp_rows, opp_team)
    ordered = [me_copy, opp_merged] if my_team == 0 else [opp_merged, me_copy]
    out["players"] = ordered
    out["player_count"] = 2

    # Remappe les proprietaires des objets (0..3 -> 0..1) et fusionne les tours du Roi doubles
    objs_key = "objects" if "objects" in out else "entities"
    if objs_key in out and isinstance(out[objs_key], list):
        kings: dict[int, list[dict]] = {0: [], 1: []}
        kept: list[dict] = []
        for obj in out[objs_key]:
            owner_key = "owner" if "owner" in obj else "side"
            raw_owner = obj.get(owner_key)
            if raw_owner is not None and int(raw_owner) >= 0:
                obj[owner_key] = team_of(int(raw_owner))
            if obj.get("kind") == "tower-king" or int(obj.get("cardId", obj.get("card_id", -1))) == 5000000:
                kings[team_of(int(raw_owner or 0))].append(obj)
            else:
                kept.append(obj)
        for team, parts in kings.items():
            if not parts:
                continue
            king = copy.deepcopy(min(parts, key=lambda e: int(e.get("hp", 0))))
            king["x"], king["y"] = KING_SPOT[team]
            king["hp"] = min(int(e.get("hp", 0)) for e in parts)
            kept.append(king)
        out[objs_key] = kept

    return out
