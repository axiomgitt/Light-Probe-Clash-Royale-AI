"""Pure-NumPy stateful CRForge Schema-4 -> Mastermind observation encoder (public state only)."""
from __future__ import annotations

from typing import Any

import numpy as np

from .features import (
    BUFF_SLOTS,
    CARD_COL_DELTA_LVL,
    CARD_COL_LM_KING,
    CARD_COL_LM_LEFT,
    CARD_COL_LM_RIGHT,
    CARD_COL_QUEUE_DEPTH,
    CARD_COL_QUEUE_KNOWN,
    DECISION_TICKS,
    DECK_DTYPE,
    EFFECT_COL_AIM_OK,
    EFFECT_COL_AIM_X,
    EFFECT_COL_AIM_Y,
    EFFECT_COL_IS_AREA,
    EFFECT_COL_RADIUS,
    EFFECT_COL_USE_AIM_GEO,
    EFFECT_COL_VX,
    ENTITY_DTYPE,
    HAND_START,
    HEADER_DTYPE,
    HEIGHT,
    LAST_SLOT,
    MATCH_COL_HAND_REFILL,
    MATCH_COL_KING_GAP,
    MATCH_COL_SECTION_LEFT,
    MATCH_SLOT,
    MAX_NUM_DIM,
    MAX_PENDING,
    MAX_UNITS,
    METER_CHEF,
    METER_DUCHESS,
    METER_EVO_STACKS,
    METER_INFERNO,
    METER_NONE,
    PLAY_FLAG_MIRROR,
    PLAY_FLAG_POINT_SHOWN,
    PREV_DIM,
    PREV_ENE_AB_ENTITY,
    PREV_ENE_AB_FLAG,
    PREV_ENE_AB_HAS_XY,
    PREV_ENE_AB_X,
    PREV_ENE_AB_Y,
    PUBLIC_COL_DELTA_LVL,
    PUBLIC_COL_KIND_BASE,
    PUBLIC_COL_LAST_X,
    PUBLIC_COL_LAST_Y,
    PUBLIC_COL_POINT_SHOWN,
    PUBLIC_COL_WAS_MIRROR,
    PUBLIC_FLAG_LEVEL_KNOWN,
    PUBLIC_START,
    ROLE_CARD,
    ROLE_EFFECT,
    ROLE_LAST,
    ROLE_MATCH,
    ROLE_PENDING,
    ROLE_PUBLIC,
    ROLE_TOWER,
    ROLE_UNIT,
    TILES,
    TOWER_COL_DELTA_LVL,
    TOWER_COL_DESTROYED,
    TOWER_COL_DMG,
    TOWER_COL_METER_CHEF,
    TOWER_COL_METER_DUCHESS,
    TOWER_COL_METER_KNOWN,
    TOWER_COL_METER_PRIMARY,
    TOWER_COL_METER_SECONDARY,
    TOWERS_START,
    UNIT_COL_ABILITY_TICKS,
    UNIT_COL_ATTACK_MS,
    UNIT_COL_DELTA_LVL,
    UNIT_COL_DMG,
    UNIT_COL_TARGET_DX,
    UNIT_COL_VX,
    UNIT_FLAG_ABILITY_USED,
    UNIT_FLAG_METER_KIND_START,
    UNIT_FLAG_METER_KNOWN,
    UNIT_FLAG_OWNS_ABILITY,
    UNIT_FLAG_STATE_ATTACKING,
    UNIT_FLAG_STATE_CAST_ABILITY,
    UNIT_FLAG_STATE_DASH_JUMP,
    UNIT_FLAG_STATE_MOVING,
    UNIT_FLAG_TARGETING_TOWER,
    UNIT_FLAG_TIMERS_KNOWN,
    UNITS_START,
    WIDTH,
    canonical_ability_cards,
    maiden_on_foot,
    map_abilities_engine_to_model,
    mirror_costs,
    mirror_sources,
    validate_levels,
)
from .tables import StaticBundle, UNKNOWN_ID


def _clip(arr: np.ndarray, lo, hi) -> np.ndarray:
    return np.minimum(np.maximum(arr, lo), hi)


def _map_lut(arr: np.ndarray, lut: np.ndarray, sent: int) -> np.ndarray:
    if arr.dtype == np.int32 and arr.flags.c_contiguous:
        idx = np.where(arr.view(np.uint32) < sent, arr, sent)
    else:
        idx = np.where((arr >= 0) & (arr < sent), arr, sent)
    return lut[idx]


class ObservationLayout:
    """Projects stock CRForge Schema 4 onto Mastermind's internal observation layout (unit meters unknown)."""

    def __init__(self, schema4: Any) -> None:
        self._s4 = schema4
        e4 = int(schema4.entity_ints)
        if e4 < 34:
            raise ValueError(f"Expected CRForge Schema 4+ (entity_ints>=34), got entity_ints={e4}")
        ab_base = int(schema4.header["enemy_seen_evolution_need"][-1]) + 1
        if ab_base + 5 > int(schema4.header_ints):
            raise ValueError(f"Header overflow at {ab_base}")
        self.src_entity_ints = e4
        self.ab_base = ab_base
        self.header = {
            **schema4.header,
            "enemy_ability_count": (ab_base,),
            "enemy_ability_card": (ab_base + 1,),
            "enemy_ability_ticks": (ab_base + 2,),
            "enemy_ability_x": (ab_base + 3,),
            "enemy_ability_y": (ab_base + 4,),
        }
        self.entity = {
            **{k: v for k, v in schema4.entity.items() if int(v) < 34},
            "meter_kind": 34,
            "meter_primary_bps": 35,
            "meter_secondary_bps": 36,
        }
        self.entity_ints = 37
        self.header_ints = int(schema4.header_ints)
        self.max_entities = int(schema4.max_entities)
        self.seat_ints = self.header_ints + self.max_entities * self.entity_ints

    def __getattr__(self, name: str) -> Any:
        return getattr(self._s4, name)


class NativeLookupCache:
    """Reusable per-schema/vocab CRForge native lookup tables and column indices."""

    def __init__(self, schema: Any, metadata: dict[str, Any], bundle: StaticBundle):
        self.schema = schema
        self.vocab = bundle.vocab
        tables = self.vocab.build_native_tables(metadata)
        self.n2card = tables["native_to_card"]
        self.n2ent = tables["native_to_entity"]
        self.n2evo_need = tables["native_to_evo_need"]
        self.n2buff = tables["native_to_buff"]
        self.n_ent2single_card = tables["native_ent_to_single_card"]
        self.n_ent2cards = tables["native_ent_to_cards"]
        self.n_sent = tables["native_sentinel"]
        self.b_sent = tables["buff_sentinel"]
        self.n2ab_card = np.where(self.n2card > 1, self.n2card, self.n_ent2single_card).astype(np.int16)
        self.n2ab_card[self.n_sent] = 0
        self.n2ent_pad = self.n2ent.copy()
        self.n2ent_pad[self.n_sent] = UNKNOWN_ID

        native_buffs = metadata["vocabulary"]["buff_names"]
        self.n2buff_rank = np.full(len(native_buffs) + 1, 2, dtype=np.int8)
        for idx, bname in enumerate(native_buffs):
            self.n2buff_rank[idx] = self.vocab.buff_ranks.get(bname, 2)

        native_names = metadata["vocabulary"]["names"]
        self.n2is_champ = np.zeros(len(native_names) + 1, dtype=np.bool_)
        for idx, name in enumerate(native_names):
            if name in self.vocab.champion_entities:
                self.n2is_champ[idx] = True

        h = schema.header
        self._h_tick = h["tick"][0]
        self._h_elixir = h["elixir"][0]
        self._h_elixir_res = h["elixir_reserved"][0]
        self._h_ene_elixir = h["enemy_elixir"][0]
        self._h_overtime = h["overtime"][0]
        self._h_full_bar = h["full_bar_ms"][0]
        self._h_crowns_own = h["crowns"][0]
        self._h_crowns_ene = h["crowns_enemy"][0]
        self._h_hand_refill = h["hand_refill_ms"][0] if "hand_refill_ms" in h else -1
        self._h_section_left = h["section_left_ms"][0] if "section_left_ms" in h else -1
        self._h_hand = np.array(h["hand_card"], dtype=np.int32)
        self._h_hand_cost = np.array(h["hand_cost"], dtype=np.int32)
        self._h_hand_pend = np.array(h["hand_pending"], dtype=np.int32)
        self._h_next = h["next_card"][0]
        self._h_queue = np.array(h["queue"], dtype=np.int32) if "queue" in h else np.zeros(0, dtype=np.int32)
        self._h_deck = np.array(h["deck"], dtype=np.int32)
        self._h_deck_slot = np.array(h["deck_slot"], dtype=np.int32)
        self._h_deck_evo = np.array(h["deck_evolution"], dtype=np.int32)
        self._h_ab_champ = np.array(h["ability_champion"], dtype=np.int32)
        self._h_ab_unit = np.array(h["ability_unit"], dtype=np.int32)
        self._h_ab_cd = np.array(h["ability_cooldown_ms"], dtype=np.int32)
        self._h_ab_chg = np.array(h["ability_charges"], dtype=np.int32)
        self._h_ene_seen = np.array(h["enemy_seen"], dtype=np.int32)
        self._h_ene_seen_evo = np.array(h["enemy_seen_evolution"], dtype=np.int32)
        self._h_ene_seen_evo_need = np.array(h["enemy_seen_evolution_need"], dtype=np.int32)
        self._h_ene_play_card = np.array(h["enemy_play_card"], dtype=np.int32)
        self._h_ene_play_ticks = np.array(h["enemy_play_ticks"], dtype=np.int32)
        self._h_ene_play_form = np.array(h["enemy_play_form"], dtype=np.int32)
        self._h_ene_play_x = np.array(h["enemy_play_x"], dtype=np.int32)
        self._h_ene_play_y = np.array(h["enemy_play_y"], dtype=np.int32)
        self._h_ene_play_kind = np.array(h["enemy_play_kind"], dtype=np.int32)
        self._h_ene_play_flags = np.array(h["enemy_play_flags"], dtype=np.int32)
        self._h_ene_ab_cnt = h["enemy_ability_count"][0] if "enemy_ability_count" in h else -1
        self._h_ene_ab_card = h["enemy_ability_card"][0] if "enemy_ability_card" in h else -1
        self._h_ene_ab_ticks = h["enemy_ability_ticks"][0] if "enemy_ability_ticks" in h else -1
        self._h_ene_ab_x = h["enemy_ability_x"][0] if "enemy_ability_x" in h else -1
        self._h_ene_ab_y = h["enemy_ability_y"][0] if "enemy_ability_y" in h else -1
        self._h_pend_cnt = h["pending_count"][0]
        self._h_pend_card = np.array(h["pending_card"], dtype=np.int32)
        self._h_pend_x = np.array(h["pending_x"], dtype=np.int32)
        self._h_pend_y = np.array(h["pending_y"], dtype=np.int32)
        self._h_pend_ticks = np.array(h["pending_ticks"], dtype=np.int32)
        self._h_ent_cnt = h["entity_count"][0]
        self._h_tower_hp = np.array(
            [
                h["own_left_hp"][0],
                h["own_king_hp"][0],
                h["own_right_hp"][0],
                h["enemy_left_hp"][0],
                h["enemy_king_hp"][0],
                h["enemy_right_hp"][0],
            ],
            dtype=np.int32,
        )
        self._h_tower_max = np.array(
            [
                h["own_left_max_hp"][0],
                h["own_king_max_hp"][0],
                h["own_right_max_hp"][0],
                h["enemy_left_max_hp"][0],
                h["enemy_king_max_hp"][0],
                h["enemy_right_max_hp"][0],
            ],
            dtype=np.int32,
        )
        self._e = schema.entity
        self._e_buff_id_cols = np.array(
            [self._e[f"buff_{b}"] for b in range(min(BUFF_SLOTS, schema.buff_slots))],
            dtype=np.int32,
        )
        self._e_buff_ms_cols = np.array(
            [self._e[f"buff_ms_{b}"] for b in range(min(BUFF_SLOTS, schema.buff_slots))],
            dtype=np.int32,
        )
        self._f_alive = schema.flags["alive"]
        self._f_awake = schema.flags["awake"]
        self._k_char = schema.kinds["character"]
        self._k_tower = schema.kinds["tower"]
        self._buff_forever = int(schema.scales.get("buff_forever", 2147483647))


class SeatObservationEncoder:
    """Vectorized stateful per-seat CRForge -> Mastermind tensor encoder (public seat state only)."""

    def __init__(self, schema: Any, metadata: dict[str, Any], n_seats: int, bundle: StaticBundle) -> None:
        self.schema = schema
        self.vocab = bundle.vocab
        self.stats = bundle.card_stats
        self.entity_stats = bundle.entity_stats
        nc = NativeLookupCache(schema, metadata, bundle)
        self._nc = nc
        self.n2card = nc.n2card
        self.n2ent = nc.n2ent
        self.n2evo_need = nc.n2evo_need
        self.n2buff = nc.n2buff
        self.n_ent2cards = nc.n_ent2cards
        self.n2ab_card = nc.n2ab_card
        self.n_sent = nc.n_sent
        self.b_sent = nc.b_sent
        self.n2ent_pad = nc.n2ent_pad
        self.n2buff_rank = nc.n2buff_rank
        self.n2is_champ = nc.n2is_champ

        self.n_seats = int(n_seats)
        self.deck_arr = np.zeros(self.n_seats, dtype=DECK_DTYPE)
        self.canon_abilities = np.zeros((self.n_seats, 2), dtype=np.int16)
        self.card_to_deck_pos = np.full((self.n_seats, 256), -1, dtype=np.int8)

        self.tower_xy_known = np.zeros(self.n_seats, dtype=np.bool_)
        self.tower_x = np.zeros((self.n_seats, 6), dtype=np.int16)
        self.tower_y = np.zeros((self.n_seats, 6), dtype=np.int16)
        self.tower_ent = np.zeros((self.n_seats, 6), dtype=np.int16)
        self.tower_lvl = np.zeros((self.n_seats, 6), dtype=np.uint8)
        self.last_ability_count = np.full(self.n_seats, -1, dtype=np.int32)

        self.pub_card = np.zeros((self.n_seats, 8), dtype=np.int16)
        self.pub_stamp_tick = np.full((self.n_seats, 8), -1, dtype=np.int32)
        self.pub_counts = np.zeros((self.n_seats, 8), dtype=np.int32)
        self.pub_last_total = np.zeros((self.n_seats, 8), dtype=np.int32)
        self.pub_level = np.zeros((self.n_seats, 8), dtype=np.uint8)
        self.pub_form = np.zeros((self.n_seats, 8), dtype=np.uint8)
        self.pub_last_x = np.full((self.n_seats, 8), -1, dtype=np.int16)
        self.pub_last_y = np.full((self.n_seats, 8), -1, dtype=np.int16)
        self.pub_last_kind = np.zeros((self.n_seats, 8), dtype=np.uint8)
        self.pub_last_flags = np.zeros((self.n_seats, 8), dtype=np.uint8)

        self.last_cmd_kind = np.zeros(self.n_seats, dtype=np.uint8)
        self.last_card = np.zeros(self.n_seats, dtype=np.int16)
        self.last_played_card = np.zeros(self.n_seats, dtype=np.int16)
        self.maiden_on_foot = np.zeros(self.n_seats, dtype=bool)
        self.spendable_bps = np.zeros(self.n_seats, dtype=np.int32)
        self.last_tile = np.full(self.n_seats, -1, dtype=np.int16)
        self.last_frame = np.full(self.n_seats, -1, dtype=np.int32)

        self.prev_ent_pos: list[dict[int, tuple[float, float]]] = [{} for _ in range(self.n_seats)]
        self.last_ent_hp: list[dict[int, int]] = [{} for _ in range(self.n_seats)]
        self.prev_tick = np.full(self.n_seats, -999999, dtype=np.int32)

        for attr in (
            "_h_tick", "_h_elixir", "_h_elixir_res", "_h_ene_elixir", "_h_overtime", "_h_full_bar",
            "_h_crowns_own", "_h_crowns_ene", "_h_hand_refill", "_h_section_left", "_h_hand",
            "_h_hand_cost", "_h_hand_pend", "_h_next", "_h_queue", "_h_deck", "_h_deck_slot",
            "_h_deck_evo", "_h_ab_champ", "_h_ab_unit", "_h_ab_cd", "_h_ab_chg", "_h_ene_seen",
            "_h_ene_seen_evo", "_h_ene_seen_evo_need", "_h_ene_play_card", "_h_ene_play_ticks",
            "_h_ene_play_form", "_h_ene_play_x", "_h_ene_play_y", "_h_ene_play_kind", "_h_ene_play_flags",
            "_h_ene_ab_cnt", "_h_ene_ab_card", "_h_ene_ab_ticks", "_h_ene_ab_x", "_h_ene_ab_y",
            "_h_pend_cnt", "_h_pend_card", "_h_pend_x", "_h_pend_y", "_h_pend_ticks", "_h_ent_cnt",
            "_h_tower_hp", "_h_tower_max", "_e", "_e_buff_id_cols", "_e_buff_ms_cols", "_f_alive",
            "_f_awake", "_k_char", "_k_tower", "_buff_forever",
        ):
            setattr(self, attr, getattr(nc, attr))

    def _map_cards_vec(self, arr: np.ndarray) -> np.ndarray:
        return _map_lut(arr, self.n2card, self.n_sent)

    def _map_ab_champs_vec(self, arr: np.ndarray) -> np.ndarray:
        return _map_lut(arr, self.n2ab_card, self.n_sent)

    def _map_ents_vec(self, arr: np.ndarray) -> np.ndarray:
        return _map_lut(arr, self.n2ent_pad, self.n_sent)

    def _map_ents_or_zero_vec(self, arr: np.ndarray) -> np.ndarray:
        return _map_lut(arr, self.n2ent, self.n_sent)

    def _map_buffs_vec(self, arr: np.ndarray) -> np.ndarray:
        return _map_lut(arr, self.n2buff, self.b_sent)

    def reset_seats(self, seat_indices: list[int] | np.ndarray | None = None) -> None:
        idxs = range(self.n_seats) if seat_indices is None else [int(i) for i in seat_indices]
        for s_i in idxs:
            self.tower_xy_known[s_i] = False
            self.tower_x[s_i] = 0
            self.tower_y[s_i] = 0
            self.tower_ent[s_i] = 0
            self.tower_lvl[s_i] = 0
            self.last_ability_count[s_i] = -1
            self.pub_card[s_i] = 0
            self.pub_stamp_tick[s_i] = -1
            self.pub_counts[s_i] = 0
            self.pub_last_total[s_i] = 0
            self.pub_level[s_i] = 0
            self.pub_form[s_i] = 0
            self.pub_last_x[s_i] = -1
            self.pub_last_y[s_i] = -1
            self.pub_last_kind[s_i] = 0
            self.pub_last_flags[s_i] = 0
            self.last_cmd_kind[s_i] = 0
            self.last_card[s_i] = 0
            self.last_played_card[s_i] = 0
            self.maiden_on_foot[s_i] = False
            self.spendable_bps[s_i] = 0
            self.last_tile[s_i] = -1
            self.last_frame[s_i] = -1
            self.prev_ent_pos[s_i] = {}
            self.last_ent_hp[s_i] = {}
            self.prev_tick[s_i] = -999999

    def rebind_seat(self, seat_idx: int, deck: list[str], forms: list[int], levels: list[int]) -> None:
        s_i = int(seat_idx)
        self.reset_seats([s_i])
        cids = np.array([self.vocab.card_to_id.get(c, UNKNOWN_ID) for c in deck], dtype=np.int16)
        f_arr = np.zeros(8, dtype=np.uint8)
        for i, flg in enumerate(forms):
            if flg & self.schema.slot_hero:
                f_arr[i] = 2
            elif flg & self.schema.slot_evolution:
                f_arr[i] = 1
        l_arr = validate_levels(levels, shape=(8,))
        self.deck_arr["card"][s_i] = cids
        self.deck_arr["form"][s_i] = f_arr
        self.deck_arr["level"][s_i] = l_arr
        self.canon_abilities[s_i] = canonical_ability_cards(cids, f_arr)
        self.card_to_deck_pos[s_i, :] = -1
        for di in range(8):
            cid = int(cids[di])
            if 1 < cid < 256:
                self.card_to_deck_pos[s_i, cid] = di

    def record_action(self, seat_idx: int, model_cand: int, tile: int, frame: int, hand_cards: np.ndarray) -> None:
        if model_cand < 0:
            return
        if model_cand < 4:
            played_cid = int(hand_cards[model_cand])
            self.last_cmd_kind[seat_idx] = 1
            self.last_card[seat_idx] = played_cid
            if played_cid > 1 and played_cid != self.vocab.mirror_card_id:
                self.last_played_card[seat_idx] = played_cid
            self.last_tile[seat_idx] = int(tile)
        elif model_cand in (4, 5):
            self.last_cmd_kind[seat_idx] = 2 if model_cand == 4 else 3
            self.last_card[seat_idx] = int(self.canon_abilities[seat_idx, model_cand - 4])
            self.last_tile[seat_idx] = -1
        self.last_frame[seat_idx] = int(frame)

    def _backfill_pub_level(
        self,
        active_seats: np.ndarray,
        headers: np.ndarray,
        b_rows: np.ndarray,
        nids: np.ndarray,
        lvls: np.ndarray,
    ) -> None:
        lv_ok = (lvls >= 1) & (lvls <= 255) & (nids >= 0) & (nids < self.n_sent)
        if not lv_ok.any():
            return
        for bi_v, nid_v, lv_v in zip(b_rows[lv_ok], nids[lv_ok], lvls[lv_ok]):
            s_i = int(active_seats[bi_v])
            pl_row = self.pub_level[s_i]
            if not (pl_row == 0).any():
                continue
            cand_cards = self.n_ent2cards.get(int(nid_v))
            if not cand_cards:
                continue
            pub_row = self.pub_card[s_i]
            all_matching = [slot for slot in range(8) if int(pub_row[slot]) in cand_cards]
            if len(all_matching) == 1 and int(pl_row[all_matching[0]]) == 0:
                slot = all_matching[0]
                pl_row[slot] = int(lv_v)
                headers["pub_level"][bi_v, slot] = int(lv_v)

    def _extract_step_flat(
        self,
        active_seats: np.ndarray,
        obs_batch: np.ndarray,
        native_masks: np.ndarray,
        frame: int,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        B = len(active_seats)
        headers = np.zeros(B, dtype=HEADER_DTYPE)

        ticks = obs_batch[:, self._h_tick]
        reset = ticks < self.prev_tick[active_seats]
        if reset.any():
            self.reset_seats(active_seats[reset])

        headers["tick"] = ticks
        headers["own_bank_bps"] = obs_batch[:, self._h_elixir]
        headers["own_elixir_bps"] = np.maximum(0, obs_batch[:, self._h_elixir] - obs_batch[:, self._h_elixir_res])
        headers["enemy_elixir_bps"] = obs_batch[:, self._h_ene_elixir]
        headers["overtime"] = obs_batch[:, self._h_overtime] > 0
        fb = obs_batch[:, self._h_full_bar]
        headers["elixir_rate_x"] = np.where(fb > 0, np.rint(28000.0 / np.maximum(fb, 1)), 1)
        headers["own_crowns"] = obs_batch[:, self._h_crowns_own]
        headers["ene_crowns"] = obs_batch[:, self._h_crowns_ene]
        if self._h_hand_refill >= 0:
            headers["hand_refill_ms"] = _clip(obs_batch[:, self._h_hand_refill], 0, 32767)
        if self._h_section_left >= 0:
            headers["section_left_ms"] = _clip(obs_batch[:, self._h_section_left], -1, 2_000_000_000)
        else:
            headers["section_left_ms"][:] = -1

        headers["hand"] = self._map_cards_vec(obs_batch[:, self._h_hand])
        headers["hand_cost"] = _clip(obs_batch[:, self._h_hand_cost], 0, 255)
        headers["hand_pending"] = obs_batch[:, self._h_hand_pend] > 0
        headers["next_card"] = self._map_cards_vec(obs_batch[:, self._h_next])
        if len(self._h_queue) == 4:
            headers["queue"] = self._map_cards_vec(obs_batch[:, self._h_queue])

        if self._h_ene_ab_cnt >= 0:
            headers["ene_ab_count"] = _clip(obs_batch[:, self._h_ene_ab_cnt], 0, 65535)
            headers["ene_ab_card"] = self._map_ents_or_zero_vec(obs_batch[:, self._h_ene_ab_card])
            headers["ene_ab_ticks"] = _clip(obs_batch[:, self._h_ene_ab_ticks], -1, 30000)
            headers["ene_ab_x"] = _clip(obs_batch[:, self._h_ene_ab_x], -1, 18000)
            headers["ene_ab_y"] = _clip(obs_batch[:, self._h_ene_ab_y], -1, 32000)
        else:
            headers["ene_ab_ticks"][:] = -1
            headers["ene_ab_x"][:] = -1
            headers["ene_ab_y"][:] = -1

        headers["tower_hp"] = np.maximum(obs_batch[:, self._h_tower_hp], 0)
        headers["tower_max_hp"] = np.maximum(obs_batch[:, self._h_tower_max], 0)

        headers["pend_count"] = _clip(obs_batch[:, self._h_pend_cnt], 0, 4)
        headers["pend_card"] = self._map_cards_vec(obs_batch[:, self._h_pend_card])
        headers["pend_x"] = _clip(obs_batch[:, self._h_pend_x], -1, 18000)
        headers["pend_y"] = _clip(obs_batch[:, self._h_pend_y], -1, 32000)
        headers["pend_ticks"] = _clip(obs_batch[:, self._h_pend_ticks], 0, 255)

        lk = self.last_cmd_kind[active_seats]
        headers["last_cmd_kind"] = lk
        has_l = lk > 0
        headers["last_card"] = np.where(has_l, self.last_card[active_seats], 0)
        headers["last_played_card"] = self.last_played_card[active_seats]
        played_maiden = (
            (headers["last_card"] == self.vocab.card_to_id["MergeMaiden"])
            & (lk == 1)
            & (self.last_frame[active_seats] == frame - 1)
        )
        if played_maiden.any():
            seats = active_seats[played_maiden]
            self.maiden_on_foot[seats] = maiden_on_foot(
                self.spendable_bps[seats], headers["own_elixir_bps"][played_maiden], headers["pend_count"][played_maiden]
            )
        self.spendable_bps[active_seats] = headers["own_elixir_bps"]
        headers["last_tile"] = np.where(has_l, self.last_tile[active_seats], -1)
        headers["last_age_frames"] = np.where(has_l, _clip(frame - self.last_frame[active_seats], 0, 30000), 0)

        first_ab = self.schema.first_ability
        native_champ_model = self._map_ab_champs_vec(obs_batch[:, self._h_ab_champ])
        native_ab_masks = native_masks[:, first_ab : first_ab + 2].astype(np.bool_)
        canon_cards, ab_masks_model, m2n = map_abilities_engine_to_model(
            self.canon_abilities[active_seats],
            native_champ_model,
            native_ab_masks,
            native_unit_ids=obs_batch[:, self._h_ab_unit],
        )
        self.canon_abilities[active_seats] = canon_cards
        headers["ability_card"] = canon_cards
        headers["ability_unit_id"] = -1
        headers["ability_charges"] = -1

        ab_cd_raw = obs_batch[:, self._h_ab_cd]
        ab_chg_raw = obs_batch[:, self._h_ab_chg]
        ab_uid_raw = obs_batch[:, self._h_ab_unit]
        b_idx = np.arange(B)
        for cm in (0, 1):
            cn = m2n[:, cm]
            ok = cn >= 0
            if ok.any():
                c_safe = np.where(ok, cn, 0)
                headers["ability_cd_ms"][ok, cm] = ab_cd_raw[b_idx[ok], c_safe[ok]]
                headers["ability_charges"][ok, cm] = ab_chg_raw[b_idx[ok], c_safe[ok]]
                headers["ability_unit_id"][ok, cm] = ab_uid_raw[b_idx[ok], c_safe[ok]]

        tile_masks_4 = native_masks[:, 1 : 1 + 4 * TILES].reshape(B, 4, TILES).astype(np.bool_)
        legal_cand = np.concatenate([tile_masks_4.any(axis=2), ab_masks_model], axis=1)

        deck_nids = obs_batch[:, self._h_deck]
        deck_slots = obs_batch[:, self._h_deck_slot]
        deck_evos = obs_batch[:, self._h_deck_evo]
        deck_mcids = self._map_cards_vec(deck_nids)
        needs = _map_lut(deck_nids, self.n2evo_need, self.n_sent)
        evo_ok = ((deck_slots & self.schema.slot_evolution) != 0) & (needs > 0) & (deck_evos >= 0) & (deck_mcids > 1)
        headers["deck_evo_rem"][:] = -1
        if evo_ok.any():
            eb, ed = np.nonzero(evo_ok)
            mc = deck_mcids[eb, ed]
            dpos = self.card_to_deck_pos[active_seats[eb], mc]
            valid_p = dpos >= 0
            if valid_p.any():
                rem = _clip(needs[eb[valid_p], ed[valid_p]] - deck_evos[eb[valid_p], ed[valid_p]], 0, 8)
                headers["deck_evo_rem"][eb[valid_p], dpos[valid_p]] = rem

        pub_c = self.pub_card[active_seats]
        pub_st = self.pub_stamp_tick[active_seats]
        pub_cnt = self.pub_counts[active_seats]
        pub_lt = self.pub_last_total[active_seats]
        pub_lv = self.pub_level[active_seats]
        pub_fm = self.pub_form[active_seats]
        pub_lx = self.pub_last_x[active_seats]
        pub_ly = self.pub_last_y[active_seats]
        pub_lk = self.pub_last_kind[active_seats]
        pub_lf = self.pub_last_flags[active_seats]
        before_st = pub_st.copy()

        raw_ep_c = obs_batch[:, self._h_ene_play_card]
        ep_mc = self._map_cards_vec(raw_ep_c)
        ep_ticks = np.maximum(0, ticks[:, None] - np.maximum(0, obs_batch[:, self._h_ene_play_ticks]))
        ep_form = _clip(obs_batch[:, self._h_ene_play_form], 0, 2).astype(np.uint8)
        ep_x = _clip(obs_batch[:, self._h_ene_play_x], -1, 18000).astype(np.int16)
        ep_y = _clip(obs_batch[:, self._h_ene_play_y], -1, 32000).astype(np.int16)
        ep_kind = _clip(obs_batch[:, self._h_ene_play_kind], 0, 255).astype(np.uint8)
        ep_flags = _clip(obs_batch[:, self._h_ene_play_flags], 0, 255).astype(np.uint8)
        for j in range(ep_mc.shape[1]):
            mc = ep_mc[:, j]
            rows_v = np.flatnonzero(mc > 1)
            if not len(rows_v):
                continue
            mc_v = mc[rows_v]
            match = pub_c[rows_v] == mc_v[:, None]
            has_m = match.any(axis=1)
            free = pub_c[rows_v] == 0
            has_f = free.any(axis=1)
            ok = has_m | has_f
            if not ok.any():
                continue
            rv = rows_v[ok]
            pos = np.where(has_m[ok], match[ok].argmax(axis=1), free[ok].argmax(axis=1))
            pub_c[rv, pos] = mc_v[ok]
            old_st = pub_st[rv, pos]
            new_tk = ep_ticks[rv, j]
            is_newer = (old_st < 0) | (new_tk > old_st)
            is_same = (old_st >= 0) & (new_tk == old_st)
            if is_newer.any():
                rn, pn = rv[is_newer], pos[is_newer]
                pub_st[rn, pn] = new_tk[is_newer]
                pub_lx[rn, pn] = ep_x[rn, j]
                pub_ly[rn, pn] = ep_y[rn, j]
                pub_lk[rn, pn] = ep_kind[rn, j]
                pub_lf[rn, pn] = ep_flags[rn, j]
            if is_same.any():
                rs, ps = rv[is_same], pos[is_same]
                ex_s = ep_x[rs, j]
                ey_s = ep_y[rs, j]
                ek_s = ep_kind[rs, j]
                ef_s = ep_flags[rs, j]
                has_pt = (ex_s >= 0) & (ey_s >= 0)
                pub_lx[rs, ps] = np.where(has_pt, ex_s, pub_lx[rs, ps])
                pub_ly[rs, ps] = np.where(has_pt, ey_s, pub_ly[rs, ps])
                pub_lk[rs, ps] = np.where((pub_lk[rs, ps] == 0) & (ek_s > 0), ek_s, pub_lk[rs, ps])
                pub_lf[rs, ps] = (pub_lf[rs, ps] | ef_s).astype(np.uint8)
            pub_fm[rv, pos] = np.maximum(pub_fm[rv, pos], ep_form[rv, j])

        headers["ene_imp_x"][:] = -1
        headers["ene_imp_y"][:] = -1
        changed = ((before_st < 0) & (pub_st >= 0)) | ((before_st >= 0) & ((pub_st - before_st) > 1))
        if changed.any():
            pub_cnt = pub_cnt + changed
            tot_c = pub_cnt.sum(axis=1, keepdims=True)
            pub_lt = np.where(changed, tot_c, pub_lt)
            for bi in np.flatnonzero(changed.any(axis=1)):
                chg_cols = np.flatnonzero(changed[bi])
                newest_col = chg_cols[int(np.argmax(pub_st[bi, chg_cols]))]
                headers["ene_imp_card"][bi] = pub_c[bi, newest_col]
                headers["ene_imp_x"][bi] = pub_lx[bi, newest_col]
                headers["ene_imp_y"][bi] = pub_ly[bi, newest_col]
                headers["ene_imp_kind"][bi] = pub_lk[bi, newest_col]
                headers["ene_imp_flags"][bi] = pub_lf[bi, newest_col]

        seen_mc = self._map_cards_vec(obs_batch[:, self._h_ene_seen])
        seen_ep = obs_batch[:, self._h_ene_seen_evo]
        seen_en = obs_batch[:, self._h_ene_seen_evo_need]
        seen_ok = (seen_mc > 1) & (seen_ep >= 0) & (seen_en > 0)
        pub_evo_rem = np.full((B, 8), -1, dtype=np.int8)
        if seen_ok.any():
            match_se = (pub_c[:, :, None] == seen_mc[:, None, :]) & seen_ok[:, None, :] & (pub_c[:, :, None] > 1)
            has_se = match_se.any(axis=2)
            if has_se.any():
                b_se, p_se = np.nonzero(has_se)
                k_se = match_se[b_se, p_se].argmax(axis=1)
                rem_se = _clip(seen_en[b_se, k_se] - seen_ep[b_se, k_se], 0, 8)
                pub_evo_rem[b_se, p_se] = rem_se
                pub_fm[b_se, p_se] = np.maximum(pub_fm[b_se, p_se], 1)

        self.pub_card[active_seats] = pub_c
        self.pub_stamp_tick[active_seats] = pub_st
        self.pub_counts[active_seats] = pub_cnt
        self.pub_last_total[active_seats] = pub_lt
        self.pub_form[active_seats] = pub_fm
        self.pub_last_x[active_seats] = pub_lx
        self.pub_last_y[active_seats] = pub_ly
        self.pub_last_kind[active_seats] = pub_lk
        self.pub_last_flags[active_seats] = pub_lf

        tot_ene_plays = pub_cnt.sum(axis=1, keepdims=True)
        known_pub = pub_c > 1
        headers["pub_card"] = pub_c
        headers["pub_age_ticks"] = np.where(known_pub, _clip(ticks[:, None] - pub_st, 0, 30000), 0)
        headers["pub_plays_since"] = np.where(known_pub, _clip(tot_ene_plays - pub_lt, 0, 255), 0)
        headers["pub_play_count"] = np.where(known_pub, _clip(pub_cnt, 0, 255), 0)
        headers["pub_level"] = pub_lv
        headers["pub_form"] = pub_fm
        headers["pub_evo_rem"] = pub_evo_rem
        headers["pub_last_x"] = np.where(known_pub, pub_lx, -1)
        headers["pub_last_y"] = np.where(known_pub, pub_ly, -1)
        headers["pub_last_kind"] = np.where(known_pub, pub_lk, 0)
        headers["pub_last_flags"] = np.where(known_pub, pub_lf, 0)

        e = self._e
        e_id, e_kind, e_side, e_row = e["id"], e["kind"], e["side"], e["row"]
        e_x, e_y, e_hp, e_mhp, e_sh = e["x"], e["y"], e["hp"], e["max_hp"], e["shield"]
        e_flg, e_lvl = e["flags"], e["level"]
        e_state, e_atk, e_abt = e["state"], e["attack_ms"], e["ability_ticks"]
        e_tgt, e_tx, e_ty = e["target"], e["target_x"], e["target_y"]
        e_dep, e_load = e["deploy_ms"], e["load_ms"]
        e_spd, e_hspd = e["speed_percent"], e["hit_speed_percent"]
        e_ax, e_ay, e_tl, e_rad = e["aim_x"], e["aim_y"], e["time_left_ms"], e["radius"]
        e_mk, e_mp, e_ms = e["meter_kind"], e["meter_primary_bps"], e["meter_secondary_bps"]
        h_ints, e_ints = self.schema.header_ints, self.schema.entity_ints
        b_id_cols = self._e_buff_id_cols
        b_ms_cols = self._e_buff_ms_cols

        ent_counts = obs_batch[:, self._h_ent_cnt]
        max_n = int(ent_counts.max()) if B > 0 else 0
        if max_n == 0:
            headers["tower_x"] = self.tower_x[active_seats]
            headers["tower_y"] = self.tower_y[active_seats]
            headers["tower_entity"] = self.tower_ent[active_seats]
            headers["tower_level"] = self.tower_lvl[active_seats]
            return headers, np.zeros(0, dtype=ENTITY_DTYPE), np.zeros(0, dtype=np.int64), np.zeros(B, dtype=np.int32), legal_cand, m2n

        raw_3d = obs_batch[:, h_ints : h_ints + max_n * e_ints].reshape(B, max_n, e_ints)
        v_ent = np.arange(max_n, dtype=np.int32)[None, :] < ent_counts[:, None]
        kinds_2d = raw_3d[:, :, e_kind]
        is_tower_2d = v_ent & (kinds_2d == self._k_tower)

        unknown_mask = ~self.tower_xy_known[active_seats]
        if unknown_mask.any():
            for bi in np.flatnonzero(unknown_mask):
                s_idx = int(active_seats[bi])
                t_rows = raw_3d[bi, is_tower_2d[bi]]
                if len(t_rows) == 6:
                    order = np.lexsort((t_rows[:, e_x], t_rows[:, e_side]))
                    t_sorted = t_rows[order]
                    self.tower_x[s_idx] = t_sorted[:, e_x].astype(np.int16)
                    self.tower_y[s_idx] = t_sorted[:, e_y].astype(np.int16)
                    self.tower_ent[s_idx] = self._map_ents_vec(t_sorted[:, e_row])
                    self.tower_lvl[s_idx] = validate_levels(t_sorted[:, e_lvl], shape=(6,))
                    self.tower_xy_known[s_idx] = True

        tx_all = self.tower_x[active_seats]
        ty_all = self.tower_y[active_seats]
        headers["tower_x"] = tx_all
        headers["tower_y"] = ty_all
        headers["tower_entity"] = self.tower_ent[active_seats]
        headers["tower_level"] = self.tower_lvl[active_seats]

        tower_ids_mat = np.full((B, 6), -999999, dtype=np.int32)
        tb, tj = np.nonzero(is_tower_2d)
        if len(tb) > 0:
            t_flat = raw_3d[tb, tj]
            t_dists = np.abs(t_flat[:, e_x : e_x + 1] - tx_all[tb]) + np.abs(t_flat[:, e_y : e_y + 1] - ty_all[tb])
            best_k = t_dists.argmin(axis=1)
            best_d = t_dists[np.arange(len(tb)), best_k]
            ok_t = best_d <= 1500
            if ok_t.any():
                tb_ok, bk_ok, tr_ok = tb[ok_t], best_k[ok_t], t_flat[ok_t]
                tower_ids_mat[tb_ok, bk_ok] = tr_ok[:, e_id]
                pos_tick = ticks[tb_ok] > 0
                if pos_tick.any():
                    headers["tower_awake"][tb_ok[pos_tick], bk_ok[pos_tick]] = (
                        (tr_ok[pos_tick, e_flg] & self._f_awake) != 0
                    )
                headers["tower_meter_kind"][tb_ok, bk_ok] = _clip(tr_ok[:, e_mk], 0, 255)
                headers["tower_meter_p"][tb_ok, bk_ok] = _clip(tr_ok[:, e_mp], 0, 10000)
                headers["tower_meter_s"][tb_ok, bk_ok] = _clip(tr_ok[:, e_ms], 0, 10000)

        keep_2d = v_ent & (~is_tower_2d) & ((raw_3d[:, :, e_flg] & self._f_alive) != 0) & (raw_3d[:, :, e_row] >= 0)
        if max_n > MAX_UNITS:
            keep_2d &= np.cumsum(keep_2d, axis=1) <= MAX_UNITS

        counts = keep_2d.sum(axis=1).astype(np.int32)
        ub, uj = np.nonzero(keep_2d)
        nu_tot = len(ub)
        if nu_tot == 0:
            return headers, np.zeros(0, dtype=ENTITY_DTYPE), np.zeros(0, dtype=np.int64), counts, legal_cand, m2n

        u_rows = raw_3d[ub, uj]
        out = np.zeros(nu_tot, dtype=ENTITY_DTYPE)
        out["state"][:] = -1
        out["ability_ticks"][:] = -1
        u_kinds = u_rows[:, e_kind]
        u_sides = u_rows[:, e_side]
        u_nids = u_rows[:, e_row]

        out["id"] = u_rows[:, e_id]
        out["kind"] = u_kinds
        out["side"] = u_sides
        out["entity_id"] = self._map_ents_vec(u_nids)
        out["x"] = _clip(u_rows[:, e_x], -32768, 32767)
        out["y"] = _clip(u_rows[:, e_y], -32768, 32767)
        out["flags"] = u_rows[:, e_flg] & 0xFFFF

        ene_all = u_sides == 1
        if ene_all.any():
            self._backfill_pub_level(active_seats, headers, ub[ene_all], u_nids[ene_all], u_rows[ene_all, e_lvl])

        is_ch = u_kinds == self._k_char
        if is_ch.any():
            ch_idx = np.flatnonzero(is_ch)
            ch = u_rows[ch_idx]
            ch_b = ub[ch_idx]

            ene_ch = ch[:, e_side] == 1
            if ene_ch.any():
                champ_hits = _map_lut(ch[ene_ch, e_row], self.n2is_champ, self.n_sent)
                if champ_hits.any():
                    headers["ene_champ_alive"][ch_b[ene_ch][champ_hits]] = 1

            out["hp"][ch_idx] = np.maximum(ch[:, e_hp], -1)
            out["max_hp"][ch_idx] = np.maximum(ch[:, e_mhp], 0)
            out["shield"][ch_idx] = np.maximum(ch[:, e_sh], -1)
            out["state"][ch_idx] = _clip(ch[:, e_state], -1, 127)
            out["level"][ch_idx] = validate_levels(ch[:, e_lvl], allow_unknown=True)
            out["deploy_ms"][ch_idx] = _clip(ch[:, e_dep], 0, 32767)
            out["attack_ms"][ch_idx] = _clip(ch[:, e_atk], 0, 32767)
            out["load_ms"][ch_idx] = _clip(ch[:, e_load], 0, 32767)
            out["ability_ticks"][ch_idx] = _clip(ch[:, e_abt], -1, 30000)

            tgts = ch[:, e_tgt]
            has_t = tgts >= 0
            if has_t.any():
                th_idx = ch_idx[has_t]
                ch_ht = ch[has_t]
                out["target_dx"][th_idx] = _clip(ch_ht[:, e_tx] - ch_ht[:, e_x], -32768, 32767)
                out["target_dy"][th_idx] = _clip(ch_ht[:, e_ty] - ch_ht[:, e_y], -32768, 32767)
                out["targeting_tower"][th_idx] = (tgts[has_t, None] == tower_ids_mat[ch_b[has_t]]).any(axis=1)

            out["speed_pct"][ch_idx] = _clip(ch[:, e_spd], 0, 32767)
            out["hit_speed_pct"][ch_idx] = _clip(ch[:, e_hspd], 0, 32767)

            bids = ch[:, b_id_cols]
            bms = ch[:, b_ms_cols]
            b_valid = bids >= 0
            if b_valid.any():
                mb = self._map_buffs_vec(bids)
                mb = np.where(b_valid, mb, 0)
                n_bs = mb.shape[1]
                out["buff_ids"][ch_idx, :n_bs] = mb
                rem = np.where((bms >= self._buff_forever) | (bms < 0), 10000, np.minimum(bms, 30000))
                rem = np.where(b_valid, rem, 0)
                branks = _map_lut(bids, self.n2buff_rank, self.b_sent)
                out["stop_rem_ms"][ch_idx] = np.where(b_valid & (branks == 0), rem, 0).max(axis=1)
                out["slow_rem_ms"][ch_idx] = np.where(b_valid & (branks == 1), rem, 0).max(axis=1)
                out["timed_rem_ms"][ch_idx] = np.where(b_valid & (branks == 2), rem, 0).max(axis=1)

            out["meter_kind"][ch_idx] = _clip(ch[:, e_mk], 0, 255)
            out["meter_p"][ch_idx] = _clip(ch[:, e_mp], 0, 10000)
            out["meter_s"][ch_idx] = _clip(ch[:, e_ms], 0, 10000)

        is_eff = ~is_ch
        if is_eff.any():
            ef_idx = np.flatnonzero(is_eff)
            ef = u_rows[ef_idx]
            out["radius"][ef_idx] = _clip(ef[:, e_rad], 0, 32767)
            out["time_left_ms"][ef_idx] = _clip(ef[:, e_tl], 0, 32767)
            out["aim_x"][ef_idx] = _clip(ef[:, e_ax], -1, 32767)
            out["aim_y"][ef_idx] = _clip(ef[:, e_ay], -1, 32767)

        return headers, out, ub, counts, legal_cand, m2n

    def encode_step(
        self,
        active_seats: np.ndarray,
        obs_batch: np.ndarray,
        native_masks: np.ndarray,
        frame: int,
        *,
        pad_to: int = 1,
    ) -> dict[str, Any]:
        active_seats = np.asarray(active_seats, dtype=np.int64)
        headers, out, ub, ent_counts, legal_cand, m2n = self._extract_step_flat(
            active_seats, obs_batch, native_masks, frame
        )
        B = len(active_seats)
        nu_tot = len(out)

        ticks = headers["tick"]
        prev_ticks = self.prev_tick[active_seats]
        rolled = ticks < prev_ticks
        if rolled.any():
            for bi in np.flatnonzero(rolled):
                s_i = int(active_seats[bi])
                self.prev_ent_pos[s_i] = {}
                self.last_ent_hp[s_i] = {}
        consecutive = (ticks - prev_ticks) == DECISION_TICKS

        vx_all = np.zeros(nu_tot, dtype=np.float32)
        vy_all = np.zeros(nu_tot, dtype=np.float32)
        spd_all = np.zeros(nu_tot, dtype=np.float32)
        vk_all = np.zeros(nu_tot, dtype=np.float32)
        res_hp_all = np.full(nu_tot, -1, dtype=np.int32)

        ends = np.cumsum(ent_counts) if B > 0 else np.zeros(0, dtype=np.int64)
        starts = ends - ent_counts if B > 0 else np.zeros(0, dtype=np.int64)

        if nu_tot > 0:
            eids_arr = out["id"].tolist()
            xs_arr = (out["x"].astype(np.float64) / 1000.0).tolist()
            ys_arr = (out["y"].astype(np.float64) / 1000.0).tolist()
            kinds_arr = out["kind"].tolist()
            hps_arr = out["hp"].tolist()
            mhps_arr = out["max_hp"].tolist()
            vx_f64 = np.zeros(nu_tot, dtype=np.float64)
            vy_f64 = np.zeros(nu_tot, dtype=np.float64)

            for bi in range(B):
                s_i = int(active_seats[bi])
                st, en = int(starts[bi]), int(ends[bi])
                if st == en:
                    self.prev_ent_pos[s_i] = {}
                    continue
                consec = bool(consecutive[bi])
                prev_pos = self.prev_ent_pos[s_i]
                last_hp = self.last_ent_hp[s_i]
                cur_pos: dict[int, tuple[float, float]] = {}
                for idx in range(st, en):
                    eid = eids_arr[idx]
                    xt, yt = xs_arr[idx], ys_arr[idx]
                    if eid > 0:
                        cur_pos[eid] = (xt, yt)
                        if consec and eid in prev_pos:
                            px, py = prev_pos[eid]
                            dx = max(-2.5, min(2.5, (xt - px) * 0.5))
                            dy = max(-2.5, min(2.5, (yt - py) * 0.5))
                            vx_f64[idx] = dx
                            vy_f64[idx] = dy
                            vk_all[idx] = 1.0
                    if kinds_arr[idx] == 1:
                        hp_v = hps_arr[idx]
                        if hp_v >= 0:
                            res_hp_all[idx] = hp_v
                            if eid > 0:
                                last_hp[eid] = hp_v
                        elif eid > 0 and eid in last_hp:
                            res_hp_all[idx] = last_hp[eid]
                        elif mhps_arr[idx] > 0:
                            res_hp_all[idx] = mhps_arr[idx]
                self.prev_ent_pos[s_i] = cur_pos
            if vk_all.any():
                vx_all = vx_f64.astype(np.float32)
                vy_all = vy_f64.astype(np.float32)
                spd_all = np.hypot(vx_f64, vy_f64).astype(np.float32)
        else:
            for bi in range(B):
                self.prev_ent_pos[int(active_seats[bi])] = {}
        self.prev_tick[active_seats] = ticks

        pend_counts = np.minimum(headers["pend_count"].astype(np.int32), MAX_PENDING)
        max_dyn = int((ent_counts + pend_counts).max()) if B > 0 else 0
        N = UNITS_START + max_dyn
        if pad_to > 1:
            N = ((N + pad_to - 1) // pad_to) * pad_to

        role = np.zeros((B, N), dtype=np.uint8)
        identity = np.zeros((B, N), dtype=np.int16)
        buff_ids = np.zeros((B, N, BUFF_SLOTS), dtype=np.int16)
        nums = np.zeros((B, N, MAX_NUM_DIM), dtype=np.float32)
        prev = np.zeros((B, PREV_DIM), dtype=np.float32)
        ability_unit_slot = np.full((B, 2), -1, dtype=np.int16)

        if B == 0:
            return {
                "role": role,
                "identity": identity,
                "buff_ids": buff_ids,
                "nums": nums,
                "prev": prev,
                "ability_unit_slot": ability_unit_slot,
                "ability_card": headers["ability_card"].copy(),
                "legal_cand": legal_cand,
                "model_to_native_ab": m2n,
                "headers": headers,
            }

        vocab = self.vocab
        stats = self.stats
        b_col = np.arange(B, dtype=np.int64)[:, None]
        s_col = active_seats[:, None]

        if not self.tower_xy_known[active_seats].all():
            raise ValueError("missing initial tower levels")
        kings = self.tower_lvl[active_seats][:, [1, 4]].astype(np.float64)
        ref = kings.mean(axis=1)
        scale = 1.10 ** (ref - 11.0)
        king_gap = np.tanh((kings[:, 0] - kings[:, 1]) / 4.0)

        elapsed_s = ticks.astype(np.float64) * 0.05
        own_el = np.maximum(0.0, headers["own_elixir_bps"].astype(np.float64) / 10000.0)
        ene_el_raw = headers["enemy_elixir_bps"].astype(np.float64)
        ene_el_known = np.where(ene_el_raw >= 0.0, 1.0, 0.0)
        ene_el = np.where(ene_el_known > 0.5, np.maximum(0.0, ene_el_raw / 10000.0), 0.0)

        overtime = np.where((headers["overtime"] > 0) | (elapsed_s >= 180.0), 1.0, 0.0)
        rate_x = headers["elixir_rate_x"].astype(np.int32)
        rate_x = np.where(rate_x > 0, rate_x, np.where(elapsed_s >= 240.0, 3, np.where(elapsed_s >= 120.0, 2, 1)))
        elixir_per_sec = np.maximum(rate_x.astype(np.float64) / 2.8, 0.1)

        time_to_reg = np.maximum(0.0, 180.0 - elapsed_s) / 180.0
        time_to_ot = np.minimum(1.0, np.maximum(0.0, (300.0 - elapsed_s) / 120.0))
        own_cr = headers["own_crowns"].astype(np.int32)
        ene_cr = headers["ene_crowns"].astype(np.int32)
        eff_time_left = np.where(
            (overtime < 0.5) & (own_cr != ene_cr),
            np.maximum(0.0, 180.0 - elapsed_s) / 180.0,
            np.maximum(0.0, 300.0 - elapsed_s) / 180.0,
        )
        next_ramp = np.where(elapsed_s < 120.0, 120.0, np.where(elapsed_s < 240.0, 240.0, 300.0))
        time_to_ramp = np.maximum(0.0, next_ramp - elapsed_s) / 120.0

        t_hp = headers["tower_hp"].astype(np.float32)
        t_max = np.maximum(headers["tower_max_hp"].astype(np.float32), 1.0)
        t_frac = _clip(t_hp / t_max, 0.0, 1.0)
        t_hp64 = headers["tower_hp"].astype(np.int64)
        own_t_hp = t_hp64[:, :3]
        ene_t_hp = t_hp64[:, 3:6]
        min_own_hp = np.where((own_t_hp > 0).any(axis=1), np.where(own_t_hp > 0, own_t_hp, 2**31).min(axis=1), 0)
        min_ene_hp = np.where((ene_t_hp > 0).any(axis=1), np.where(ene_t_hp > 0, ene_t_hp, 2**31).min(axis=1), 0)
        ene_left_hp = t_hp64[:, 3]
        ene_king_hp = t_hp64[:, 4]
        ene_right_hp = t_hp64[:, 5]
        king_open = (ene_king_hp > 0) & ((headers["tower_awake"][:, 4] > 0) | (ene_left_hp <= 0) | (ene_right_hp <= 0))

        hand_cids = headers["hand"]
        next_cids = headers["next_card"][:, None]
        deck_cids = self.deck_arr["card"][active_seats]
        hn_cids = np.concatenate([hand_cids, next_cids], axis=1)
        deck_in_hn = (deck_cids[:, :, None] == hn_cids[:, None, :]).any(axis=2)
        deck_masked = np.where(deck_in_hn, 0, deck_cids).astype(np.int16)
        cids13 = np.concatenate([hand_cids, next_cids, deck_masked], axis=1)
        valid13 = cids13 > 1

        q_cards = headers["queue"]
        q_depth13 = np.zeros((B, 13), dtype=np.float64)
        q_known13 = np.ones((B, 13), dtype=np.float64)
        q_depth13[:, 4] = 0.25
        match_q = (deck_masked[:, :, None] == q_cards[:, None, :]) & (q_cards[:, None, :] > 1)
        has_q = match_q.any(axis=2)
        qi_deck = match_q.argmax(axis=2)
        q3_full = q_cards[:, 3:4] > 1
        q_depth13[:, 5:] = np.where(has_q, (qi_deck + 1).astype(np.float64) * 0.25, np.where(q3_full, 1.0, 0.0))
        q_known13[:, 5:] = np.where(has_q | q3_full, 1.0, 0.0)

        c_safe = _clip(cids13, 0, 255)
        d_pos = self.card_to_deck_pos[s_col, c_safe].astype(np.int32)
        in_deck = d_pos >= 0
        d_pos_safe = np.where(in_deck, d_pos, 0)

        lvl13 = np.where(in_deck, self.deck_arr["level"][s_col, d_pos_safe], kings[:, :1]).astype(np.int32)
        form13 = np.where(in_deck, self.deck_arr["form"][s_col, d_pos_safe], 0).astype(np.int32)
        ev_r13 = np.where(in_deck, headers["deck_evo_rem"][b_col, d_pos_safe], -1).astype(np.int32)
        own_evo_ready13 = (form13 == 1) & (ev_r13 == 0)

        last_played_card = mirror_sources(headers, vocab)
        mirror = cids13 == vocab.mirror_card_id
        is_mir = mirror & (last_played_card[:, None] > 1)
        stat_cid13 = np.where(is_mir, last_played_card[:, None], c_safe).astype(np.int32)
        stat_lvl13 = np.where(is_mir, lvl13 + 1, lvl13).astype(np.int32)

        cost13 = vocab.card_cost[c_safe].astype(np.float64)
        hc_raw = headers["hand_cost"]
        np.copyto(cost13[:, :4], hc_raw, where=hc_raw > 0)
        if mirror.any():
            price = mirror_costs(last_played_card, vocab, self.maiden_on_foot[active_seats])
            np.copyto(cost13, price[:, None], where=mirror)

        eff_d13 = np.where(
            own_evo_ready13, stats.evo_damage[stat_cid13, stat_lvl13], stats.damage[stat_cid13, stat_lvl13]
        ).astype(np.float64)
        eff_c13 = np.where(
            own_evo_ready13, stats.evo_crown_dmg[stat_cid13, stat_lvl13], stats.crown_dmg[stat_cid13, stat_lvl13]
        )
        eff_h13 = np.where(
            own_evo_ready13, stats.evo_unit_hp[stat_cid13, stat_lvl13], stats.unit_hp[stat_cid13, stat_lvl13]
        ).astype(np.float64)

        is_sp13 = vocab.card_is_spell[stat_cid13]
        is_uncond13 = vocab.card_is_uncond_aoe[stat_cid13]
        is_tw_sp13 = vocab.card_is_tower_spell[stat_cid13]
        anywh13 = vocab.card_anywhere[stat_cid13]
        tr13 = vocab.card_traits[stat_cid13]

        hand_sp_ok = valid13[:, :4] & (is_sp13[:, :4] > 0) & (eff_c13[:, :4] > 0.0)
        hand_spell_ctd_sum = np.where(hand_sp_ok, eff_c13[:, :4], 0).sum(axis=1)
        hand_uncond_ctd_sum = np.where(hand_sp_ok & is_uncond13[:, :4], eff_c13[:, :4], 0).sum(axis=1)

        ab_c = headers["ability_card"]
        ab_cd = np.maximum(0.0, headers["ability_cd_ms"].astype(np.float64)) / 30000.0
        ab_chg = np.maximum(0.0, headers["ability_charges"].astype(np.float64)) / 4.0
        m_ab0 = valid13 & (cids13 == ab_c[:, 0:1])
        m_ab1 = valid13 & (~m_ab0) & (cids13 == ab_c[:, 1:2])
        ab_slot13 = np.where(m_ab0, 0.5, np.where(m_ab1, 1.0, 0.0))
        cd13 = np.where(m_ab0, ab_cd[:, 0:1], np.where(m_ab1, ab_cd[:, 1:2], 0.0))
        chg13 = np.where(m_ab0, ab_chg[:, 0:1], np.where(m_ab1, ab_chg[:, 1:2], 0.0))
        ab_ready13 = np.where(m_ab0, legal_cand[:, 4:5], np.where(m_ab1, legal_cand[:, 5:6], False))

        ev_val13 = np.where(ev_r13 >= 0, _clip(ev_r13, 0, 8).astype(np.float64) / 8.0, 0.0)
        tw_has_dmg = is_tw_sp13 & (eff_c13 > 0.0)
        inv_scale500 = scale[:, None]
        lm_l13 = np.where(
            tw_has_dmg & (ene_left_hp[:, None] > 0.0),
            _clip((eff_c13 - ene_left_hp[:, None]) / inv_scale500 / 500.0, -1.0, 1.0),
            -1.0,
        )
        lm_r13 = np.where(
            tw_has_dmg & (ene_right_hp[:, None] > 0.0),
            _clip((eff_c13 - ene_right_hp[:, None]) / inv_scale500 / 500.0, -1.0, 1.0),
            -1.0,
        )
        lm_k13 = np.where(
            tw_has_dmg & king_open[:, None],
            _clip((eff_c13 - ene_king_hp[:, None]) / inv_scale500 / 500.0, -1.0, 1.0),
            -1.0,
        )

        role[:, HAND_START : HAND_START + 13] = np.where(valid13, ROLE_CARD, 0)
        identity[:, HAND_START : HAND_START + 13] = np.where(valid13, cids13, 0)
        cn = nums[:, HAND_START : HAND_START + 13]
        cn[:, :, 0] = cost13 / 10.0
        cn[:, :, CARD_COL_DELTA_LVL] = np.tanh((stat_lvl13 - ref[:, None]) / 4.0)
        cn[:, :, 2] = ev_val13
        cn[:, :, 3] = cd13
        cn[:, :, 4] = chg13
        cn[:, :, 5] = eff_d13 / inv_scale500 / 3000.0
        cn[:, :, 6] = eff_c13 / inv_scale500 / 3000.0
        cn[:, :, 7] = eff_h13 / inv_scale500 / 3000.0
        cn[:, :5, 8] = np.minimum(
            np.maximum(0.0, cost13[:, :5] - own_el[:, None]) / elixir_per_sec[:, None] / 10.0, 3.0
        )
        cn[:, :, CARD_COL_LM_LEFT] = lm_l13
        cn[:, :, CARD_COL_LM_RIGHT] = lm_r13
        cn[:, :, CARD_COL_LM_KING] = lm_k13
        cn[:, :, 12] = np.minimum(vocab.card_range[stat_cid13].astype(np.float64) / 12.0, 2.0)
        cn[:, :, 13] = np.minimum(vocab.card_splash[stat_cid13].astype(np.float64) / 5.0, 2.0)
        cn[:, :, 14] = np.minimum(vocab.card_summon_count[stat_cid13].astype(np.float64) / 16.0, 2.0)
        cn[:, :, CARD_COL_QUEUE_DEPTH] = q_depth13
        cn[:, :4, 16] = 1.0
        cn[:, 4, 17] = 1.0
        cn[:, :, 18] = ab_ready13
        cn[:, :4, 18] = legal_cand[:, :4] | ab_ready13[:, :4]
        cn[:, :, 19] = is_sp13
        cn[:, :, 20] = anywh13
        cn[:, :4, 21] = headers["hand_pending"] > 0
        cn[:, :, 22:25] = tr13
        cn[:, :4, 25] = is_uncond13[:, :4] & (min_ene_hp[:, None] > 0.0) & (eff_c13[:, :4] >= min_ene_hp[:, None])
        cn[:, :, 26] = own_evo_ready13
        cn[:, :, 27] = form13 == 1
        cn[:, :, 28] = form13 == 2
        cn[:, :, 29] = ab_slot13
        cn[:, :, 30] = ab_ready13
        cn[:, :, CARD_COL_QUEUE_KNOWN] = q_known13
        cn[~valid13] = 0

        pub_c = headers["pub_card"]
        pub_v = pub_c > 1
        pub_count = pub_v.sum(axis=1).astype(np.float64)
        if pub_v.any():
            pc_safe = _clip(pub_c, 0, 255)
            ps = headers["pub_plays_since"].astype(np.float64)
            plvl = headers["pub_level"].astype(np.int32)
            ekt_lvl = headers["tower_level"][:, 4:5].astype(np.int32)
            slvl = np.where(plvl > 0, plvl, ekt_lvl)
            pevo_r = headers["pub_evo_rem"].astype(np.int32)
            pevo_ready = pevo_r == 0
            ptr = vocab.card_traits[pc_safe]

            pd = np.where(pevo_ready, stats.evo_damage[pc_safe, slvl], stats.damage[pc_safe, slvl]).astype(np.float64)
            pc = np.where(pevo_ready, stats.evo_crown_dmg[pc_safe, slvl], stats.crown_dmg[pc_safe, slvl]).astype(np.float64)
            ph = np.where(pevo_ready, stats.evo_unit_hp[pc_safe, slvl], stats.unit_hp[pc_safe, slvl]).astype(np.float64)

            pl_x = headers["pub_last_x"].astype(np.int32)
            pl_y = headers["pub_last_y"].astype(np.int32)
            pl_kind = headers["pub_last_kind"].astype(np.int32)
            pl_flags = headers["pub_last_flags"].astype(np.int32)
            pl_pt_ok = ((pl_flags & PLAY_FLAG_POINT_SHOWN) != 0) & (pl_x >= 0) & (pl_y >= 0)

            role[:, PUBLIC_START : PUBLIC_START + 8] = np.where(pub_v, ROLE_PUBLIC, 0)
            identity[:, PUBLIC_START : PUBLIC_START + 8] = np.where(pub_v, pub_c, 0)
            pn = nums[:, PUBLIC_START : PUBLIC_START + 8]
            pn[:, :, 0] = np.minimum(headers["pub_age_ticks"].astype(np.float64) / 1200.0, 4.0)
            pn[:, :, 1] = np.minimum(ps / 12.0, 2.0)
            pn[:, :, 2] = np.minimum(headers["pub_play_count"].astype(np.float64) / 20.0, 2.0)
            pn[:, :, 3] = np.maximum(0.0, 4.0 - ps) / 4.0
            pn[:, :, 4] = vocab.card_cost[pc_safe].astype(np.float64) / 10.0
            pn[:, :, PUBLIC_COL_DELTA_LVL] = np.where(plvl > 0, np.tanh((plvl - ref[:, None]) / 4.0), 0)
            pn[:, :, PUBLIC_FLAG_LEVEL_KNOWN] = plvl > 0
            pn[:, :, 6] = np.where(pevo_r >= 0, _clip(pevo_r, 0, 8).astype(np.float64) / 8.0, 0.0)
            pn[:, :, 7] = pd / inv_scale500 / 3000.0
            pn[:, :, 8] = pc / inv_scale500 / 3000.0
            pn[:, :, 9] = ph / inv_scale500 / 3000.0
            pn[:, :, 10] = np.minimum(vocab.card_range[pc_safe].astype(np.float64) / 12.0, 2.0)
            pn[:, :, 11] = np.minimum(vocab.card_splash[pc_safe].astype(np.float64) / 5.0, 2.0)
            pn[:, :, 5] = np.minimum(vocab.card_summon_count[pc_safe].astype(np.float64) / 16.0, 2.0)
            pn[:, :, PUBLIC_COL_LAST_X] = np.where(pl_pt_ok, pl_x.astype(np.float64) / (WIDTH * 1000.0), 0.0)
            pn[:, :, PUBLIC_COL_LAST_Y] = np.where(pl_pt_ok, pl_y.astype(np.float64) / (HEIGHT * 1000.0), 0.0)
            pn[:, :, 15] = ps >= 4.0
            pn[:, :, 16] = headers["pub_form"].astype(np.float64) * 0.5
            pn[:, :, 17] = pevo_ready
            pn[:, :, 18] = vocab.card_is_spell[pc_safe]
            pn[:, :, 19:22] = ptr
            pn[:, :, PUBLIC_COL_POINT_SHOWN] = pl_pt_ok
            pn[:, :, PUBLIC_COL_WAS_MIRROR] = (pl_flags & PLAY_FLAG_MIRROR) != 0
            for k_i in range(5):
                pn[:, :, PUBLIC_COL_KIND_BASE + k_i] = pl_kind == (k_i + 1)
            pn[~pub_v] = 0

        role[:, MATCH_SLOT] = ROLE_MATCH
        m = nums[:, MATCH_SLOT]
        sec_left_raw = headers["section_left_ms"].astype(np.int32)
        refill_raw = headers["hand_refill_ms"].astype(np.int32)
        m[:, 0] = own_el / 10.0
        m[:, 1] = time_to_reg
        m[:, 2] = time_to_ot
        m[:, 3] = eff_time_left
        m[:, 4] = time_to_ramp
        m[:, 5:11] = t_frac
        m[:, 11] = rate_x.astype(np.float64) / 3.0
        m[:, 12] = ene_el / 10.0
        m[:, 13] = np.where(ene_el_known > 0.5, (own_el - ene_el) / 10.0, 0.0)
        m[:, 14] = (min_own_hp - min_ene_hp) / scale / 3000.0
        m[:, 15] = np.minimum(hand_spell_ctd_sum / scale / 1000.0, 3.0)
        m[:, 16] = pub_count / 8.0
        m[:, 17] = own_cr.astype(np.float64) / 3.0
        m[:, 18] = ene_cr.astype(np.float64) / 3.0
        m[:, 19] = (own_cr - ene_cr).astype(np.float64) / 3.0
        m[:, MATCH_COL_SECTION_LEFT] = np.where(
            sec_left_raw >= 0, np.minimum(2.0, np.maximum(0.0, sec_left_raw.astype(np.float64)) / 120000.0), 0.0
        )
        m[:, MATCH_COL_HAND_REFILL] = np.minimum(2.0, np.maximum(0.0, refill_raw.astype(np.float64)) / 1000.0)
        m[:, 22] = overtime
        m[:, 23] = ene_el_known
        m[:, 24] = legal_cand[:, 4]
        m[:, 25] = legal_cand[:, 5]
        m[:, 26] = (min_ene_hp > 0.0) & (hand_uncond_ctd_sum >= min_ene_hp)
        m[:, MATCH_COL_KING_GAP] = king_gap

        lkind = headers["last_cmd_kind"]
        lage = headers["last_age_frames"]
        has_last = lkind > 0
        if has_last.any():
            lb = np.flatnonzero(has_last)
            lk = lkind[lb]
            lcard = np.maximum(headers["last_card"][lb], 0)
            ltile = headers["last_tile"][lb].astype(np.int32)
            lx = np.where(ltile >= 0, ((ltile % WIDTH) + 0.5) / float(WIDTH), 0.0)
            ly = np.where(ltile >= 0, ((ltile // WIDTH) + 0.5) / float(HEIGHT), 0.0)
            role[lb, LAST_SLOT] = ROLE_LAST
            identity[lb, LAST_SLOT] = lcard
            nums[lb, LAST_SLOT, 0] = np.minimum(lage[lb].astype(np.float64) / 256.0, 4.0)
            nums[lb, LAST_SLOT, 1] = lx
            nums[lb, LAST_SLOT, 2] = ly
            nums[lb, LAST_SLOT, 3] = (lk == 2) | (lk == 3)
            nums[lb, LAST_SLOT, 4] = lk == 3
            nums[lb, LAST_SLOT, 5] = 1.0
            is_imp = lage[lb] == 1
            if is_imp.any():
                ib = lb[is_imp]
                prev[ib, 0] = lk[is_imp]
                prev[ib, 1] = lcard[is_imp]
                prev[ib, 2] = lx[is_imp]
                prev[ib, 3] = ly[is_imp]

        eimp = headers["ene_imp_card"]
        has_eimp = eimp > 1
        if has_eimp.any():
            eb = np.flatnonzero(has_eimp)
            eix = headers["ene_imp_x"][eb].astype(np.int32)
            eiy = headers["ene_imp_y"][eb].astype(np.int32)
            eik = headers["ene_imp_kind"][eb].astype(np.int32)
            eif = headers["ene_imp_flags"][eb].astype(np.int32)
            ei_pt_ok = ((eif & PLAY_FLAG_POINT_SHOWN) != 0) & (eix >= 0) & (eiy >= 0)
            prev[eb, 4] = eimp[eb]
            prev[eb, 5] = 1.0
            prev[eb, 6] = np.where(ei_pt_ok, eix.astype(np.float64) / (WIDTH * 1000.0), 0.0)
            prev[eb, 7] = np.where(ei_pt_ok, eiy.astype(np.float64) / (HEIGHT * 1000.0), 0.0)
            prev[eb, 8] = np.where((eik >= 0) & (eik <= 5), eik, 0)
            prev[eb, 9] = ei_pt_ok
            prev[eb, 10] = (eif & PLAY_FLAG_MIRROR) != 0

        old = self.last_ability_count[active_seats]
        count = headers["ene_ab_count"].astype(np.int32)
        age = headers["ene_ab_ticks"]
        fresh = ((old >= 0) & (count > old)) | ((age >= 0) & (age < DECISION_TICKS))
        cast = fresh & (headers["ene_ab_card"] > 0)
        xy = cast & (headers["ene_ab_x"] >= 0) & (headers["ene_ab_y"] >= 0)
        prev[cast, PREV_ENE_AB_ENTITY] = headers["ene_ab_card"][cast]
        prev[cast, PREV_ENE_AB_FLAG] = 1
        prev[xy, PREV_ENE_AB_X] = headers["ene_ab_x"][xy] / 18000.0
        prev[xy, PREV_ENE_AB_Y] = headers["ene_ab_y"][xy] / 32000.0
        prev[xy, PREV_ENE_AB_HAS_XY] = 1
        self.last_ability_count[active_seats] = count

        role[:, TOWERS_START : TOWERS_START + 6] = ROLE_TOWER
        identity[:, TOWERS_START : TOWERS_START + 6] = headers["tower_entity"]
        tn = nums[:, TOWERS_START : TOWERS_START + 6]
        tn[:, :, 0] = headers["tower_x"].astype(np.float64) / (WIDTH * 1000.0)
        tn[:, :, 1] = headers["tower_y"].astype(np.float64) / (HEIGHT * 1000.0)
        tn[:, :, 2] = t_frac
        tn[:, :, 3] = t_hp64 / inv_scale500 / 3000.0
        tlvl = headers["tower_level"]
        tn[:, :, TOWER_COL_DELTA_LVL] = np.tanh((tlvl - ref[:, None]) / 4.0)
        tower_dmg = self.entity_stats.tower_dmg[headers["tower_entity"], tlvl]
        tn[:, :, TOWER_COL_DMG] = tower_dmg / inv_scale500 / 3000.0
        t_mk = headers["tower_meter_kind"]
        is_duch = t_mk == METER_DUCHESS
        is_chef = t_mk == METER_CHEF
        has_tm = is_duch | is_chef
        tn[:, :, TOWER_COL_METER_PRIMARY] = np.where(has_tm, headers["tower_meter_p"].astype(np.float64) / 10000.0, 0.0)
        tn[:, :, TOWER_COL_METER_SECONDARY] = np.where(has_tm, headers["tower_meter_s"].astype(np.float64) / 10000.0, 0.0)
        tn[:, :, TOWER_COL_METER_KNOWN] = 1.0
        tn[:, :, TOWER_COL_METER_DUCHESS] = is_duch
        tn[:, :, TOWER_COL_METER_CHEF] = is_chef
        tn[:, 3:6, 7] = 1.0
        tn[:, (0, 2, 3, 5), TOWER_COL_DESTROYED] = t_hp[:, (0, 2, 3, 5)] <= 0
        tn[:, (1, 4), 9] = headers["tower_awake"][:, (1, 4)] > 0
        tn[:, (1, 4), 10] = 1.0

        if nu_tot > 0:
            within_idx = np.arange(nu_tot, dtype=np.int64) - starts[ub]
            dest_col = UNITS_START + within_idx

            is_u = out["kind"] == 1
            if is_u.any():
                ui = np.flatnonzero(is_u)
                u_b = ub[ui]
                u_c = dest_col[ui]
                eu = out[ui]
                role[u_b, u_c] = ROLE_UNIT
                identity[u_b, u_c] = eu["entity_id"]
                buff_ids[u_b, u_c] = eu["buff_ids"]

                ehp = res_hp_all[ui]
                emax_raw = eu["max_hp"].astype(np.int32)
                emax_safe = np.maximum(1, emax_raw).astype(np.float64)
                hp_frac = np.where(
                    ehp >= 0,
                    np.minimum(2.0, ehp.astype(np.float64) / emax_safe),
                    np.where(emax_raw > 0, 1.0, 0.0),
                )
                hp_norm = np.where(
                    ehp >= 0,
                    np.minimum(4.0, ehp.astype(np.float64) / scale[u_b] / 3000.0),
                    np.where(emax_raw > 0, np.minimum(4.0, emax_raw.astype(np.float64) / scale[u_b] / 3000.0), 0.0),
                )
                esh = eu["shield"].astype(np.int32)
                fl = eu["flags"].astype(np.uint32)
                eu_id = eu["id"]
                st_code = eu["state"]
                abt = eu["ability_ticks"].astype(np.int32)
                umk = eu["meter_kind"]
                has_um = (umk >= METER_INFERNO) & (umk <= METER_EVO_STACKS)

                u_mat = np.zeros((len(ui), MAX_NUM_DIM), dtype=np.float32)
                u_mat[:, 0] = eu["x"].astype(np.float64) / (WIDTH * 1000.0)
                u_mat[:, 1] = eu["y"].astype(np.float64) / (HEIGHT * 1000.0)
                u_mat[:, 2] = hp_frac
                u_mat[:, 3] = hp_norm
                lvl = eu["level"]
                u_mat[:, UNIT_COL_DELTA_LVL] = np.where(lvl > 0, np.tanh((lvl - ref[u_b]) / 4.0), 0)
                unit_dmg = self.entity_stats.unit_dmg[eu["entity_id"], lvl]
                u_mat[:, UNIT_COL_DMG] = unit_dmg / scale[u_b] / 3000.0
                u_mat[has_um, UNIT_FLAG_METER_KIND_START + umk[has_um] - METER_INFERNO] = 1
                u_mat[:, 5] = np.maximum(0.0, esh.astype(np.float64)) / scale[u_b] / 3000.0
                u_mat[:, UNIT_COL_VX] = vx_all[ui]
                u_mat[:, 7] = vy_all[ui]
                u_mat[:, 8] = spd_all[ui]
                u_mat[:, 9] = np.minimum(2.0, np.maximum(0.0, eu["deploy_ms"].astype(np.float64)) / 3000.0)
                u_mat[:, 10] = np.minimum(2.0, np.maximum(0.0, eu["load_ms"].astype(np.float64)) / 5000.0)
                u_mat[:, UNIT_COL_TARGET_DX] = _clip(eu["target_dx"].astype(np.float64) / (WIDTH * 1000.0), -1.0, 1.0)
                u_mat[:, 12] = _clip(eu["target_dy"].astype(np.float64) / (HEIGHT * 1000.0), -1.0, 1.0)
                u_mat[:, 13] = np.minimum(3.0, np.maximum(0.0, eu["speed_pct"].astype(np.float64)) / 100.0)
                u_mat[:, 14] = np.minimum(3.0, np.maximum(0.0, eu["hit_speed_pct"].astype(np.float64)) / 100.0)
                u_mat[:, 15] = np.minimum(2.0, np.maximum(0.0, eu["stop_rem_ms"].astype(np.float64)) / 5000.0)
                u_mat[:, 16] = np.minimum(2.0, np.maximum(0.0, eu["slow_rem_ms"].astype(np.float64)) / 5000.0)
                u_mat[:, 17] = np.minimum(2.0, np.maximum(0.0, eu["timed_rem_ms"].astype(np.float64)) / 10000.0)
                u_mat[:, 18] = np.where(has_um, eu["meter_p"].astype(np.float64) / 10000.0, 0.0)
                u_mat[:, 19] = np.where(has_um, eu["meter_s"].astype(np.float64) / 10000.0, 0.0)
                u_mat[:, UNIT_COL_ATTACK_MS] = np.minimum(2.0, np.maximum(0.0, eu["attack_ms"].astype(np.float64)) / 3000.0)
                u_mat[:, UNIT_COL_ABILITY_TICKS] = np.where(
                    abt >= 0, np.minimum(4.0, abt.astype(np.float64) / 200.0), 0.0
                )
                u_mat[:, 22] = eu["side"] == 1
                u_mat[:, 23] = (fl & (1 << 4)) != 0
                u_mat[:, 24] = (fl & (1 << 5)) != 0
                u_mat[:, 25] = (fl & (1 << 7)) != 0
                u_mat[:, 26] = (fl & (1 << 1)) != 0
                u_mat[:, 27] = (fl & (1 << 2)) != 0
                u_mat[:, 28] = (fl & (1 << 3)) != 0
                u_mat[:, 29] = esh >= 0
                u_mat[:, 30] = (fl & (1 << 11)) != 0
                u_mat[:, 31] = (fl & (1 << 9)) != 0
                u_mat[:, 32] = (fl & (1 << 10)) != 0
                u_mat[:, 33] = esh > 0
                u_mat[:, 34] = vk_all[ui]
                live = (eu_id > 0) & (eu["side"] == 0) & (ehp > 0)
                for slot in (0, 1):
                    match = live & (eu_id == headers["ability_unit_id"][u_b, slot])
                    ability_unit_slot[u_b[match], slot] = u_c[match]
                    u_mat[match, UNIT_FLAG_OWNS_ABILITY] = 1
                u_mat[:, UNIT_FLAG_TARGETING_TOWER] = eu["targeting_tower"] > 0
                u_mat[:, UNIT_FLAG_TIMERS_KNOWN] = 1.0
                u_mat[:, UNIT_FLAG_METER_KNOWN] = has_um | (umk == METER_NONE)
                u_mat[:, UNIT_FLAG_STATE_ATTACKING] = st_code == 2
                u_mat[:, UNIT_FLAG_STATE_MOVING] = (st_code == 1) | (st_code == 6) | (st_code == 7) | (st_code == 15)
                u_mat[:, UNIT_FLAG_STATE_DASH_JUMP] = (st_code == 3) | (st_code == 5)
                u_mat[:, UNIT_FLAG_STATE_CAST_ABILITY] = (st_code == 9) | (st_code == 10) | (st_code == 16)
                u_mat[:, UNIT_FLAG_ABILITY_USED] = abt >= 0
                nums[u_b, u_c] = u_mat

            is_ef = ~is_u
            if is_ef.any():
                ei = np.flatnonzero(is_ef)
                e_b = ub[ei]
                e_c = dest_col[ei]
                ee = out[ei]
                eff_eid = ee["entity_id"].astype(np.int32)
                role[e_b, e_c] = ROLE_EFFECT
                identity[e_b, e_c] = ee["entity_id"]
                ax = ee["aim_x"].astype(np.int32)
                ay = ee["aim_y"].astype(np.int32)
                ek = ee["kind"]
                aim_ok = (ek == 3) & (ax >= 0) & (ay >= 0)
                n_lob = len(vocab.entity_is_lobbed_proj)
                lob_safe = np.where((eff_eid >= 0) & (eff_eid < n_lob), eff_eid, 0)
                is_lob = (eff_eid >= 0) & (eff_eid < n_lob) & vocab.entity_is_lobbed_proj[lob_safe]

                e_mat = np.zeros((len(ei), 14), dtype=np.float32)
                e_mat[:, 0] = ee["x"].astype(np.float64) / (WIDTH * 1000.0)
                e_mat[:, 1] = ee["y"].astype(np.float64) / (HEIGHT * 1000.0)
                e_mat[:, EFFECT_COL_RADIUS] = np.minimum(3.0, np.maximum(0.0, ee["radius"].astype(np.float64)) / 5000.0)
                e_mat[:, 3] = np.minimum(3.0, np.maximum(0.0, ee["time_left_ms"].astype(np.float64)) / 10000.0)
                e_mat[:, EFFECT_COL_AIM_X] = np.where(aim_ok, ax.astype(np.float64) / (WIDTH * 1000.0), 0.0)
                e_mat[:, EFFECT_COL_AIM_Y] = np.where(aim_ok, ay.astype(np.float64) / (HEIGHT * 1000.0), 0.0)
                e_mat[:, EFFECT_COL_VX] = vx_all[ei]
                e_mat[:, 7] = vy_all[ei]
                e_mat[:, 8] = spd_all[ei]
                e_mat[:, 9] = ee["side"] == 1
                e_mat[:, EFFECT_COL_IS_AREA] = ek == 4
                e_mat[:, EFFECT_COL_AIM_OK] = aim_ok
                e_mat[:, 12] = vk_all[ei]
                e_mat[:, EFFECT_COL_USE_AIM_GEO] = aim_ok & is_lob
                nums[e_b, e_c, :14] = e_mat

        if (pend_counts > 0).any():
            for bi in np.flatnonzero(pend_counts > 0):
                dest = UNITS_START + int(ent_counts[bi])
                pcnt = int(pend_counts[bi])
                for p_i in range(pcnt):
                    pcid = int(headers["pend_card"][bi, p_i])
                    if pcid <= 1 or dest >= N:
                        continue
                    role[bi, dest] = ROLE_PENDING
                    identity[bi, dest] = pcid
                    nums[bi, dest, 0] = float(headers["pend_x"][bi, p_i]) / (WIDTH * 1000.0)
                    nums[bi, dest, 1] = float(headers["pend_y"][bi, p_i]) / (HEIGHT * 1000.0)
                    nums[bi, dest, 2] = min(2.0, float(headers["pend_ticks"][bi, p_i]) / 20.0)
                    nums[bi, dest, 3] = 1.0
                    dest += 1

        return {
            "role": role,
            "identity": identity,
            "buff_ids": buff_ids,
            "nums": nums,
            "prev": prev,
            "ability_unit_slot": ability_unit_slot,
            "ability_card": headers["ability_card"].copy(),
            "legal_cand": legal_cand,
            "model_to_native_ab": m2n,
            "headers": headers,
        }
