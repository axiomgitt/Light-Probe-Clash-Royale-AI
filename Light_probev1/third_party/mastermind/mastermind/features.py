"""Mastermind actor feature schema, constants, and structured buffer dtypes."""
from __future__ import annotations

import numpy as np

WIDTH = 18
HEIGHT = 32
TILES = WIDTH * HEIGHT
DECISION_TICKS = 5
BUFF_SLOTS = 3

# Fixed structural token slot layout
MATCH_SLOT = 0
HAND_START = 1       # 1..4 (4 hand cards)
NEXT_SLOT = 5        # 5 (next card)
DECK_START = 6       # 6..13 (remaining unshown own deck)
PUBLIC_START = 14    # 14..21 (8 opponent publicly revealed cards)
LAST_SLOT = 22       # 22 (acting player's last executed command)
TOWERS_START = 23    # 23..28 (Own L, Own K, Own R, Ene L, Ene K, Ene R)
UNITS_START = 29     # 29..N-1 (variable units, effects, pending drops)

MAX_UNITS = 64
MAX_PENDING = 4
MAX_DYNAMIC = MAX_UNITS + MAX_PENDING
MAX_TOKENS = UNITS_START + MAX_DYNAMIC  # 97

# Token role IDs (misc vocab 0..8)
ROLE_PAD = 0
ROLE_MATCH = 1
ROLE_CARD = 2
ROLE_PUBLIC = 3
ROLE_LAST = 4
ROLE_TOWER = 5
ROLE_UNIT = 6
ROLE_EFFECT = 7
ROLE_PENDING = 8

# Misc vocabulary offsets
MISC_CMD_BASE = 16       # 16=none, 17=play_card, 18=ability0, 19=ability1
MISC_CAND_BASE = 24      # 24=hand_card, 25=ability0, 26=ability1
MISC_ENE_IMP = 32        # 32=no enemy play impulse, 33=enemy newly played card
MISC_ENE_KIND_BASE = 36  # 36..41 = enemy play kind (0..5)
MISC_ENE_MIRROR = 42     # 42=normal play, 43=enemy mirrored play
MISC_ENE_ABILITY = 44    # 44=absent, 45=enemy ability impulse

# Feature counts per role: (continuous_count, flag_count)
ROLE_SPECS: dict[int, tuple[int, int]] = {
    ROLE_MATCH:   (22, 6),
    ROLE_CARD:    (15, 17),
    ROLE_PUBLIC:  (14, 16),
    ROLE_LAST:    (3, 3),
    ROLE_TOWER:   (7, 8),
    ROLE_UNIT:    (22, 31),
    ROLE_EFFECT:  (9, 5),
    ROLE_PENDING: (3, 1),
}
MAX_NUM_DIM = max(c + f for c, f in ROLE_SPECS.values())  # 53

PREV_DIM = 16
PREV_ENE_AB_ENTITY = 11
PREV_ENE_AB_FLAG = 12
PREV_ENE_AB_X = 13
PREV_ENE_AB_Y = 14
PREV_ENE_AB_HAS_XY = 15

MATCH_COL_TOWER_FRAC_START = 5
MATCH_COL_SECTION_LEFT = 20
MATCH_COL_HAND_REFILL = 21
MATCH_FLAG_MULTI_LETHAL = 26
MATCH_COL_KING_GAP = 27

CARD_COL_QUEUE_DEPTH = 1
CARD_COL_LM_LEFT = 9
CARD_COL_LM_RIGHT = 10
CARD_COL_LM_KING = 11
CARD_COL_DELTA_LVL = 15
CARD_FLAG_LETHAL_NOW = 25
CARD_COL_QUEUE_KNOWN = 31

PUBLIC_COL_LAST_X = 12
PUBLIC_COL_LAST_Y = 13
PUBLIC_COL_DELTA_LVL = 14
PUBLIC_COL_POINT_SHOWN = 22
PUBLIC_COL_WAS_MIRROR = 23
PUBLIC_COL_KIND_BASE = 24
PUBLIC_FLAG_LEVEL_KNOWN = 29

TOWER_COL_DMG = 4
TOWER_COL_METER_PRIMARY = 5
TOWER_COL_METER_SECONDARY = 6
TOWER_COL_DESTROYED = 8
TOWER_COL_METER_KNOWN = 11
TOWER_COL_METER_DUCHESS = 12
TOWER_COL_METER_CHEF = 13
TOWER_COL_DELTA_LVL = 14

UNIT_COL_DMG = 4
UNIT_COL_VX = 6
UNIT_COL_TARGET_DX = 11
UNIT_COL_ATTACK_MS = 20
UNIT_COL_ABILITY_TICKS = 21
UNIT_FLAG_OWNS_ABILITY = 35
UNIT_FLAG_TARGETING_TOWER = 36
UNIT_FLAG_TIMERS_KNOWN = 37
UNIT_FLAG_METER_KNOWN = 38
UNIT_FLAG_STATE_ATTACKING = 39
UNIT_FLAG_STATE_MOVING = 40
UNIT_FLAG_STATE_DASH_JUMP = 41
UNIT_FLAG_STATE_CAST_ABILITY = 42
UNIT_FLAG_ABILITY_USED = 43
UNIT_COL_DELTA_LVL = 44
UNIT_FLAG_METER_KIND_START = 45

EFFECT_COL_RADIUS = 2
EFFECT_COL_AIM_X = 4
EFFECT_COL_AIM_Y = 5
EFFECT_COL_VX = 6
EFFECT_COL_IS_AREA = 10
EFFECT_COL_AIM_OK = 11
EFFECT_COL_USE_AIM_GEO = 13

PLAY_FLAG_CARD_SHOWN = 1
PLAY_FLAG_POINT_SHOWN = 1 << 1
PLAY_FLAG_MIRROR = 1 << 2
PLAY_FLAG_EVO_DIAMOND = 1 << 3

METER_NONE = 0
METER_DUCHESS = 1
METER_CHEF = 2
METER_INFERNO = 3
METER_EVO_STACKS = 10

HEADER_DTYPE = np.dtype([
    ("tick", np.int32),
    ("own_elixir_bps", np.int32),
    ("enemy_elixir_bps", np.int32),
    ("overtime", np.uint8),
    ("elixir_rate_x", np.uint8),
    ("own_crowns", np.uint8),
    ("ene_crowns", np.uint8),
    ("hand_refill_ms", np.int16),
    ("section_left_ms", np.int32),
    ("hand", np.int16, (4,)),
    ("hand_cost", np.uint8, (4,)),
    ("hand_pending", np.uint8, (4,)),
    ("next_card", np.int16),
    ("queue", np.int16, (4,)),
    ("deck_evo_rem", np.int8, (8,)),
    ("ability_card", np.int16, (2,)),
    ("ability_cd_ms", np.int32, (2,)),
    ("ability_charges", np.int32, (2,)),
    ("ability_unit_id", np.int32, (2,)),
    ("pub_card", np.int16, (8,)),
    ("pub_age_ticks", np.int16, (8,)),
    ("pub_plays_since", np.uint8, (8,)),
    ("pub_play_count", np.uint8, (8,)),
    ("pub_level", np.uint8, (8,)),
    ("pub_form", np.uint8, (8,)),
    ("pub_evo_rem", np.int8, (8,)),
    ("pub_last_x", np.int16, (8,)),
    ("pub_last_y", np.int16, (8,)),
    ("pub_last_kind", np.uint8, (8,)),
    ("pub_last_flags", np.uint8, (8,)),
    ("ene_champ_alive", np.uint8),
    ("ene_imp_card", np.int16),
    ("ene_imp_x", np.int16),
    ("ene_imp_y", np.int16),
    ("ene_imp_kind", np.uint8),
    ("ene_imp_flags", np.uint8),
    ("ene_ab_count", np.uint16),
    ("ene_ab_card", np.int16),
    ("ene_ab_ticks", np.int16),
    ("ene_ab_x", np.int16),
    ("ene_ab_y", np.int16),
    ("last_cmd_kind", np.uint8),
    ("last_card", np.int16),
    ("last_played_card", np.int16),
    ("last_tile", np.int16),
    ("last_age_frames", np.int16),
    ("tower_entity", np.int16, (6,)),
    ("tower_x", np.int16, (6,)),
    ("tower_y", np.int16, (6,)),
    ("tower_hp", np.int32, (6,)),
    ("tower_max_hp", np.int32, (6,)),
    ("tower_level", np.uint8, (6,)),
    ("tower_awake", np.uint8, (6,)),
    ("tower_meter_kind", np.uint8, (6,)),
    ("tower_meter_p", np.int16, (6,)),
    ("tower_meter_s", np.int16, (6,)),
    ("pend_count", np.uint8),
    ("pend_card", np.int16, (4,)),
    ("pend_x", np.int16, (4,)),
    ("pend_y", np.int16, (4,)),
    ("pend_ticks", np.uint8, (4,)),
    ("own_bank_bps", np.int32),
])

ENTITY_DTYPE = np.dtype([
    ("id", np.int32),
    ("kind", np.uint8),
    ("side", np.uint8),
    ("entity_id", np.int16),
    ("x", np.int16),
    ("y", np.int16),
    ("hp", np.int32),
    ("max_hp", np.int32),
    ("shield", np.int32),
    ("state", np.int8),
    ("flags", np.uint16),
    ("level", np.uint8),
    ("deploy_ms", np.int16),
    ("attack_ms", np.int16),
    ("load_ms", np.int16),
    ("target_dx", np.int16),
    ("target_dy", np.int16),
    ("targeting_tower", np.uint8),
    ("speed_pct", np.int16),
    ("hit_speed_pct", np.int16),
    ("buff_ids", np.int16, (BUFF_SLOTS,)),
    ("stop_rem_ms", np.int16),
    ("slow_rem_ms", np.int16),
    ("timed_rem_ms", np.int16),
    ("ability_ticks", np.int16),
    ("meter_kind", np.uint8),
    ("meter_p", np.int16),
    ("meter_s", np.int16),
    ("radius", np.int16),
    ("time_left_ms", np.int16),
    ("aim_x", np.int16),
    ("aim_y", np.int16),
])

DECK_DTYPE = np.dtype([
    ("card", np.int16, (8,)),
    ("form", np.uint8, (8,)),
    ("level", np.uint8, (8,)),
])


def validate_levels(levels, *, shape=None, allow_unknown: bool = False) -> np.ndarray:
    values = np.asarray(levels)
    if shape is not None and values.shape != shape:
        raise ValueError(f"expected level shape {shape}, got {values.shape}")
    if values.dtype.kind not in "iu" or (values < (0 if allow_unknown else 1)).any() or (values > 255).any():
        raise ValueError(f"levels outside uint8 range: {levels}")
    return values.astype(np.uint8, copy=False)


def canonical_ability_cards(deck_cards: np.ndarray, deck_forms: np.ndarray) -> np.ndarray:
    heroes = sorted(int(c) for c, f in zip(deck_cards, deck_forms) if int(f) == 2 and int(c) > 1)
    out = np.zeros(2, dtype=np.int16)
    for i, cid in enumerate(heroes[:2]):
        out[i] = cid
    return out


def map_abilities_engine_to_model(
    canon_cards: np.ndarray,
    native_champ_model_ids: np.ndarray,
    native_masks: np.ndarray,
    native_unit_ids: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    bsz = native_champ_model_ids.shape[0]
    n_native = native_champ_model_ids.shape[1]
    out_cards = np.zeros((bsz, 2), dtype=np.int16)
    model_masks = np.zeros((bsz, 2), dtype=np.bool_)
    m2n = np.full((bsz, 2), -1, dtype=np.int8)
    for i in range(bsz):
        present = {int(c) for c in canon_cards[i] if int(c) > 1}
        for c in native_champ_model_ids[i]:
            if int(c) > 1:
                present.add(int(c))
        ordered = sorted(present)[:2]
        for slot_m, cid in enumerate(ordered):
            out_cards[i, slot_m] = cid
            best_n = -1
            best_key = None
            for slot_n in range(n_native):
                if int(native_champ_model_ids[i, slot_n]) != cid:
                    continue
                is_legal = bool(native_masks[i, slot_n])
                is_alive = bool(native_unit_ids is not None and int(native_unit_ids[i, slot_n]) > 0)
                key = (is_legal, is_alive, -slot_n)
                if best_key is None or key > best_key:
                    best_key = key
                    best_n = slot_n
            if best_n >= 0:
                m2n[i, slot_m] = best_n
                model_masks[i, slot_m] = bool(native_masks[i, best_n])
    return out_cards, model_masks, m2n


def mirror_sources(headers: np.ndarray, vocab) -> np.ndarray:
    last = headers["last_played_card"]
    last = np.where(last > 1, last, np.where(headers["last_cmd_kind"] == 1, headers["last_card"], 0))
    return np.where((last > 1) & (last != vocab.mirror_card_id), last, 0)


def maiden_on_foot(before, after, pending_count):
    return (before < 60000) & ((pending_count != 1) | (before - after <= 30000))


def mirror_costs(source, vocab, on_foot):
    maiden = vocab.card_to_id["MergeMaiden"]
    repeated = np.where((source == maiden) & on_foot, vocab.card_to_id["MergeMaiden_Normal"], source)
    price = np.where(repeated > 1, vocab.card_cost[repeated], 0)
    return np.minimum(10, vocab.card_cost[vocab.mirror_card_id] + price)
