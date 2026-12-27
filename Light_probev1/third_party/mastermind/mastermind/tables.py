"""Self-contained static vocabularies and card/entity combat stat tables for Mastermind."""
from __future__ import annotations

from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np

CARD_VOCAB_SIZE = 256
ENTITY_VOCAB_SIZE = 768
BUFF_VOCAB_SIZE = 320
MISC_VOCAB_SIZE = 64

PAD_ID = 0
UNKNOWN_ID = 1
LEVEL_WIDTH = int(np.iinfo(np.uint8).max) + 2  # 257

CRFORGE_TOWER_MAP = {
    "KingTower": "tower:king",
    "ChefTowerKing": "tower:chef_king",
    "PrincessTower": "tower:princess",
    "Cannoneer": "tower:cannoneer",
    "DaggerDuchess": "tower:duchess",
    "ChefTower": "tower:chef_side",
}

ENTITY_ALIASES = {
    "ThreeMusketeer_Rework_Character_1": "ThreeMusketeer_Rework",
    "ThreeMusketeer_Rework_Character_2": "ThreeMusketeer_Rework",
    "ThreeMusketeer_Rework_Character_3": "ThreeMusketeer_Rework",
}

DEFAULT_TABLES_PATH = Path(__file__).resolve().parent / "data" / "tables.json.gz"


def _stat_at(values: list[int], level: int, max_lvl: int) -> int:
    if level <= max_lvl:
        return int(values[level])
    return round(int(values[max_lvl]) * 1.10 ** (level - max_lvl))


def _dense_stats(rows: dict[int, dict[str, Any]], size: int, key: str, max_lvl: int) -> np.ndarray:
    result = np.zeros((size, LEVEL_WIDTH), dtype=np.int64)
    for idx, row in rows.items():
        values = row[key]
        result[idx, : len(values)] = values
        if values[-1]:
            result[idx, len(values) :] = [_stat_at(values, lv, max_lvl) for lv in range(len(values), LEVEL_WIDTH)]
    result.flags.writeable = False
    return result


@dataclass(frozen=True)
class MastermindVocab:
    cards: list[str]
    entities: list[str]
    buffs: list[str]
    card_to_id: dict[str, int]
    entity_to_id: dict[str, int]
    buff_to_id: dict[str, int]
    mirror_card_id: int
    card_cost: np.ndarray
    card_is_spell: np.ndarray
    card_is_uncond_aoe: np.ndarray
    card_is_tower_spell: np.ndarray
    card_anywhere: np.ndarray
    card_traits: np.ndarray
    card_evo_need: np.ndarray
    card_range: np.ndarray
    card_splash: np.ndarray
    card_summon_count: np.ndarray
    entity_is_lobbed_proj: np.ndarray
    entity_to_card_ids: dict[int, tuple[int, ...]]
    buff_ranks: dict[str, int]
    champion_entities: frozenset[str]

    def entity_id_for_name(self, raw_name: str) -> int:
        if not raw_name:
            return UNKNOWN_ID
        if raw_name in CRFORGE_TOWER_MAP:
            return self.entity_to_id[CRFORGE_TOWER_MAP[raw_name]]
        canonical = ENTITY_ALIASES.get(raw_name, raw_name)
        return self.entity_to_id.get(canonical, UNKNOWN_ID)

    def build_native_tables(self, env_metadata: dict[str, Any]) -> dict[str, Any]:
        native_names = env_metadata["vocabulary"]["names"]
        n = len(native_names)
        native_to_card = np.zeros(n + 1, dtype=np.int16)
        native_to_entity = np.zeros(n + 1, dtype=np.int16)
        native_to_evo_need = np.zeros(n + 1, dtype=np.int16)
        native_ent_to_single_card = np.zeros(n + 1, dtype=np.int16)
        native_ent_to_cards: dict[int, tuple[int, ...]] = {}

        for idx, name in enumerate(native_names):
            cid = self.card_to_id.get(name, UNKNOWN_ID)
            eid = self.entity_id_for_name(name)
            native_to_card[idx] = cid
            native_to_entity[idx] = eid
            if cid > 1:
                native_to_evo_need[idx] = self.card_evo_need[cid]
            cands = self.entity_to_card_ids.get(eid)
            if cands:
                native_ent_to_cards[idx] = cands
                if len(cands) == 1:
                    native_ent_to_single_card[idx] = cands[0]
            elif cid > 1:
                native_ent_to_cards[idx] = (cid,)
                native_ent_to_single_card[idx] = cid

        native_buffs = env_metadata["vocabulary"]["buff_names"]
        nb = len(native_buffs)
        native_to_buff = np.zeros(nb + 1, dtype=np.int16)
        for idx, bname in enumerate(native_buffs):
            native_to_buff[idx] = self.buff_to_id.get(bname, UNKNOWN_ID)

        return {
            "native_to_card": native_to_card,
            "native_to_entity": native_to_entity,
            "native_to_evo_need": native_to_evo_need,
            "native_to_buff": native_to_buff,
            "native_ent_to_single_card": native_ent_to_single_card,
            "native_ent_to_cards": native_ent_to_cards,
            "native_sentinel": n,
            "buff_sentinel": nb,
        }


@dataclass(frozen=True)
class CardStats:
    max_lvl: int
    damage: np.ndarray
    crown_dmg: np.ndarray
    unit_hp: np.ndarray
    evo_damage: np.ndarray
    evo_crown_dmg: np.ndarray
    evo_unit_hp: np.ndarray


@dataclass(frozen=True)
class EntityStats:
    max_lvl: int
    unit_dmg: np.ndarray
    tower_dmg: np.ndarray


@dataclass(frozen=True)
class StaticBundle:
    vocab: MastermindVocab
    card_stats: CardStats
    entity_stats: EntityStats


_BUNDLE_CACHE: dict[str, StaticBundle] = {}


def load_static_bundle_with_sha(path: str | Path = DEFAULT_TABLES_PATH) -> tuple[StaticBundle, str]:
    p = Path(path)
    raw_bytes = p.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    cached = _BUNDLE_CACHE.get(digest)
    if cached is not None:
        return cached, digest
    if p.suffix == ".gz" or raw_bytes[:2] == b"\x1f\x8b":
        blob = json.loads(gzip.decompress(raw_bytes).decode("utf-8"))
    else:
        blob = json.loads(raw_bytes.decode("utf-8"))
    bundle = _parse_static_bundle(blob)
    _BUNDLE_CACHE[digest] = bundle
    return bundle, digest


def load_static_bundle(path: str | Path = DEFAULT_TABLES_PATH) -> StaticBundle:
    bundle, _digest = load_static_bundle_with_sha(path)
    return bundle


def _parse_static_bundle(blob: dict[str, Any]) -> StaticBundle:

    vdata = blob["vocab"]
    cards = list(vdata["cards"])
    entities = list(vdata["entities"])
    buffs = list(vdata["buffs"])
    card_to_id = {n: i for i, n in enumerate(cards)}
    entity_to_id = {n: i for i, n in enumerate(entities)}
    buff_to_id = {n: i for i, n in enumerate(buffs)}

    cost = np.zeros(CARD_VOCAB_SIZE, dtype=np.float32)
    is_spell = np.zeros(CARD_VOCAB_SIZE, dtype=np.bool_)
    is_uncond = np.zeros(CARD_VOCAB_SIZE, dtype=np.bool_)
    is_tower_sp = np.zeros(CARD_VOCAB_SIZE, dtype=np.bool_)
    anywhere = np.zeros(CARD_VOCAB_SIZE, dtype=np.bool_)
    traits = np.zeros((CARD_VOCAB_SIZE, 3), dtype=np.float32)
    evo_need = np.zeros(CARD_VOCAB_SIZE, dtype=np.int16)
    c_range = np.zeros(CARD_VOCAB_SIZE, dtype=np.float32)
    c_splash = np.zeros(CARD_VOCAB_SIZE, dtype=np.float32)
    c_summon = np.zeros(CARD_VOCAB_SIZE, dtype=np.float32)

    for _cname, meta in vdata["card_meta"].items():
        cid = int(meta["id"])
        cost[cid] = float(meta["cost"])
        is_spell[cid] = bool(meta["is_spell"])
        is_uncond[cid] = bool(meta["is_unconditional_aoe_spell"])
        is_tower_sp[cid] = bool(meta.get("is_tower_reaching_spell", meta["is_unconditional_aoe_spell"]))
        anywhere[cid] = bool(meta["can_deploy_anywhere"])
        traits[cid] = (float(meta["attacks_air"]), float(meta["targets_buildings_only"]), 1.0)
        evo_need[cid] = int(meta["evo_need"])
        c_range[cid] = float(meta.get("range_tiles", 0.0))
        c_splash[cid] = float(meta.get("splash_tiles", 0.0))
        c_summon[cid] = float(meta.get("summon_count", 0.0))

    lobbed = np.zeros(ENTITY_VOCAB_SIZE, dtype=np.bool_)
    for ename in vdata.get("lobbed_projectiles", ()):
        eid = entity_to_id.get(ename, 0)
        if 1 < eid < ENTITY_VOCAB_SIZE:
            lobbed[eid] = True

    e2c: dict[int, tuple[int, ...]] = {}
    for ename, cnames in vdata.get("entity_to_cards", {}).items():
        eid = entity_to_id.get(ename, 0)
        if eid > 1:
            cids = tuple(sorted({card_to_id[c] for c in cnames if c in card_to_id and card_to_id[c] > 1}))
            if cids:
                e2c[eid] = cids

    vocab = MastermindVocab(
        cards=cards,
        entities=entities,
        buffs=buffs,
        card_to_id=card_to_id,
        entity_to_id=entity_to_id,
        buff_to_id=buff_to_id,
        mirror_card_id=card_to_id.get("Mirror", 0),
        card_cost=cost,
        card_is_spell=is_spell,
        card_is_uncond_aoe=is_uncond,
        card_is_tower_spell=is_tower_sp,
        card_anywhere=anywhere,
        card_traits=traits,
        card_evo_need=evo_need,
        card_range=c_range,
        card_splash=c_splash,
        card_summon_count=c_summon,
        entity_is_lobbed_proj=lobbed,
        entity_to_card_ids=e2c,
        buff_ranks={str(k): int(v) for k, v in blob["buff_ranks"].items()},
        champion_entities=frozenset(blob["champion_entities"]),
    )

    cs_blob = blob["card_stats"]
    cs_max = int(cs_blob["max_lvl"])
    cs_rows = {card_to_id[k]: v for k, v in cs_blob["stats"].items()}
    card_stats = CardStats(
        cs_max,
        *(
            _dense_stats(cs_rows, CARD_VOCAB_SIZE, key, cs_max)
            for key in ("damage", "crown_dmg", "unit_hp", "evo_damage", "evo_crown_dmg", "evo_unit_hp")
        ),
    )

    es_blob = blob["entity_stats"]
    es_max = int(es_blob["max_lvl"])
    es_rows = dict(enumerate(es_blob["stats"]))
    entity_stats = EntityStats(
        es_max,
        *(_dense_stats(es_rows, ENTITY_VOCAB_SIZE, key, es_max) for key in ("unit_dmg", "tower_dmg")),
    )
    return StaticBundle(vocab=vocab, card_stats=card_stats, entity_stats=entity_stats)
