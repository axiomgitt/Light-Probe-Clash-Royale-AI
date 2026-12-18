"""Tables de decodage d'unites, effets, tags 64 bits, variables et cartes (build 160635xxx).

Lit les tables statiques dans `agent/data/` (recuperees de ZilchAI) pour decoder les champs
emis par `probe/cr_reader.c` (`tags`, `stateRaw`, `dataGlobalId`, `buffGlobalId`, `cardId`).
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / "data"

STATE_NAMES: dict[int, str] = {
    0: "idle",
    1: "moving",
    2: "attacking",
    3: "dashing",
    4: "deploying",
    5: "river_jump",
    6: "underground",
    7: "ability_underground",
    10: "ability_cast",
    11: "waiting_to_appear",
    12: "pulled",
    13: "reeling_to_building",
    14: "hooking",
    16: "deflecting",
}


def _load_json(filename: str) -> Any:
    path = DATA_DIR / filename
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


@lru_cache(maxsize=1)
def _tables() -> dict[str, Any]:
    ust = _load_json("unit_state_tables.json") or {}
    tags_doc = _load_json("game_tags-160635001.json") or {}
    vars_doc = _load_json("variables-160635001.json") or {}
    catalog_doc = _load_json("live_card_catalog.json") or {}
    rarity_doc = _load_json("card_rarity.json") or {}

    characters = {int(k): v for k, v in (ust.get("characters") or {}).items()}
    effects = {int(k): v for k, v in (ust.get("effects") or {}).items()}
    names = {int(k): str(v) for k, v in (ust.get("names") or {}).items()}
    ability_buffs = {str(x) for x in (ust.get("abilityBuffs") or ())}
    tag_names = list(tags_doc.get("tags") or ())
    variable_names = {
        int(k): str(v.get("name", f"#{k}"))
        for k, v in (vars_doc.get("variables") or {}).items()
        if isinstance(v, dict)
    }
    cards = {
        int(c["card_id"]): c
        for c in (catalog_doc.get("cards") or ())
        if isinstance(c, dict) and "card_id" in c
    }
    rarities = {int(k): str(v) for k, v in rarity_doc.items() if str(k).isdigit()}

    return {
        "characters": characters,
        "effects": effects,
        "names": names,
        "ability_buffs": ability_buffs,
        "tag_names": tag_names,
        "variable_names": variable_names,
        "cards": cards,
        "rarities": rarities,
    }


def decode_tags(mask: int | tuple[int, int] | list[int] | None) -> list[str]:
    """Decode le bitmask 64 bits `tags` (+0xd8) en liste de noms de tags Clash Royale."""
    if mask is None:
        return []
    if isinstance(mask, (tuple, list)):
        if len(mask) != 2:
            return []
        word = (int(mask[0]) & 0xFFFFFFFF) | ((int(mask[1]) & 0xFFFFFFFF) << 32)
    else:
        word = int(mask) & 0xFFFFFFFFFFFFFFFF
    tag_names = _tables()["tag_names"]
    return [
        tag_names[bit] if bit < len(tag_names) else f"#{bit}"
        for bit in range(64)
        if (word >> bit) & 1
    ]


def state_name(state_raw: int | None) -> str | None:
    if state_raw is None:
        return None
    try:
        return STATE_NAMES.get(int(state_raw))
    except (TypeError, ValueError):
        return None


def character_info(data_global_id: int | None) -> dict[str, Any]:
    if data_global_id is None:
        return {}
    try:
        gid = int(data_global_id) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return {}
    return dict(_tables()["characters"].get(gid) or {})


def effect_info(effect_global_id: int | None) -> dict[str, Any]:
    if effect_global_id is None:
        return {}
    try:
        gid = int(effect_global_id) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return {}
    return dict(_tables()["effects"].get(gid) or {})


def is_ability_buff(effect: int | str | None) -> bool:
    if effect is None:
        return False
    ab = _tables()["ability_buffs"]
    if isinstance(effect, str):
        return effect in ab
    try:
        info = effect_info(int(effect))
        return str(info.get("name") or "") in ab
    except (TypeError, ValueError):
        return False


def global_id_name(data_global_id: int | None) -> str | None:
    if data_global_id is None:
        return None
    try:
        gid = int(data_global_id) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return None
    t = _tables()
    ch = t["characters"].get(gid)
    if ch and ch.get("name"):
        return str(ch["name"])
    eff = t["effects"].get(gid)
    if eff and eff.get("name"):
        return str(eff["name"])
    return t["names"].get(gid)


def variable_name(var_id: int) -> str:
    return _tables()["variable_names"].get(int(var_id), f"#{var_id}")


def card_info(card_id: int | None) -> dict[str, Any]:
    if card_id is None:
        return {}
    try:
        cid = int(card_id)
    except (TypeError, ValueError):
        return {}
    return dict(_tables()["cards"].get(cid) or {})


def card_rarity(card_id: int | None) -> str | None:
    if card_id is None:
        return None
    try:
        return _tables()["rarities"].get(int(card_id))
    except (TypeError, ValueError):
        return None


def enrich_object(obj: dict[str, Any]) -> dict[str, Any]:
    """Retourne une copie enrichie d'un objet `cr_reader` (noms, tags decodes, etat, leavesOnDeath)."""
    out = dict(obj)
    gid = obj.get("dataGlobalId")
    if gid is not None:
        ch = character_info(gid)
        if ch:
            out.setdefault("tableName", ch.get("name"))
            if ch.get("leavesOnDeath"):
                out["leavesOnDeath"] = list(ch["leavesOnDeath"])
            if ch.get("hitSpeedMs") is not None:
                out.setdefault("hitSpeedMs", ch["hitSpeedMs"])
        else:
            nm = global_id_name(gid)
            if nm:
                out.setdefault("tableName", nm)
    if "tags" in obj and obj["tags"] is not None:
        out["tagNames"] = decode_tags(obj["tags"])
    if "stateRaw" in obj and obj["stateRaw"] is not None:
        out["stateName"] = state_name(obj["stateRaw"])
    return out
