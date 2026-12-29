"""CRYPtonite (huggingface.co/crip-torium/CRYPtonite), a general model: any deck. Weights by crip-torium, CC BY-NC 4.0,
used unchanged and never shipped with Light AI.

It reads the same board and the same legal moves as GolemSmash v3 (CRForge schema 4, cards and towers of level 16, one
decision every 5 ticks), so GolemSmashSession builds both, and the hit points of a battle of another level are brought to
level 16 as for v3. Not taken from GolemSmash: its small corrections made for the Golem deck and its touch rules.

What is new: the model remembers the battle. Every decision gives it back its memory and the move really given at the
decision before, 0 for none. The bridge tells what became of a move (note_given): one that was blocked, that failed or
that was only watched counts as none. The memory is a list of the cards both sides played, with the game's own ticks: a
late or missed picture does not shift it, and nothing is lost before tick 90, when the first card can be played.
When the reading of the game stops for a moment, the bridge starts a new session for the same battle: it gets the memory back.

It is also told when each unit hits next (attack_ms, load_ms), read in the game by both Clash Royale readers.
Null's Royale has no such reading: the model sees 0 there.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

import numpy as np

import golemsmash_adapter as gs
from golemsmash_adapter import COLS, FIRST_ABILITY, N_ACTIONS, SEAT_INTS, TILES
from model_catalog import onnx_name

NAME = "CRYPtonite"         # how `crforge.name` starts in the model file
NEVER_A_BAR, HIDDEN_BARS = 1, (3, 4)       # bar_rule of CRForge: never; damaged, damaged_rolling


@dataclass
class CryptoniteLoaded(gs.GolemSmashLoaded):
    memory_ints: int = 0
    temperature: float = 0.1
    is_cryptonite: bool = True


def is_cryptonite_checkpoint(path: str | Path) -> bool:
    return onnx_name(path).startswith(NAME)


def load_cryptonite(path: str | Path, device: str = "cpu") -> CryptoniteLoaded:
    """One thread, as for GolemSmash: 2 save about 20 ms of 75 but cost half as much work again, and the game needs the rest."""
    base = gs.load_golemsmash(path, device=device)
    meta = base.sess.get_modelmeta().custom_metadata_map
    size = int(meta.get("model.memory_ints") or 0)
    shapes = {i.name: list(i.shape[1:]) for i in base.sess.get_inputs()}
    if size <= 0 or shapes != {"observations": [SEAT_INTS], "masks": [N_ACTIONS], "memory": [size], "last_action": []}:
        raise ValueError(f"this version of {NAME} is not supported: it asks for {shapes}")
    return CryptoniteLoaded(**{f.name: getattr(base, f.name) for f in fields(base)}, memory_ints=size,
                            temperature=float(meta.get("model.temperature") or 0.1))


class _Network:
    """Stands where GolemSmash has its ONNX session, and keeps what the model asks to be given back."""

    def __init__(self, sess: Any, memory_ints: int) -> None:
        self.sess, self.memory_ints = sess, memory_ints
        self.forget()

    def forget(self) -> None:
        self.memory = np.zeros((1, self.memory_ints), np.int32)
        self.last_action = 0

    def run(self, _names: Any, feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        first, tiles, self.memory = self.sess.run(["first_logp", "tile_logp", "memory_out"], {
            **feeds, "memory": self.memory, "last_action": np.array([self.last_action], np.int64)})
        self.last_action = 0            # until note_given says that the new move was really given
        return [first, tiles]


class CryptoniteSession(gs.GolemSmashSession):
    def __init__(self, loaded: CryptoniteLoaded, owner: int) -> None:
        self._net = _Network(loaded.sess, loaded.memory_ints)
        super().__init__(replace(loaded, sess=self._net), owner=owner, temperature=loaded.temperature, sample=True,
                         spell_tile_mode="sample", auto_hp_scale=True)
        self._micro_v2 = self._micro_v2_base = self._micro_v2_stats = None     # made for the Golem deck
        self.enable_micro_v2 = False
        self.dont_freeze_steps = 0
        self.decision_ticks = gs.DECISION_TICKS        # one decision every 5 ticks, as it learned
        # Which enemy health bars the game hides until the unit is hit: the model file has the full list.
        rule = dict(zip(loaded.names, loaded.metadata["fields"]["rows"]["bar_rule"]["values"]))
        self.T = {**self.T, "hide_bar": {n for n, r in rule.items() if r in HIDDEN_BARS},
                  "no_bar": {n for n, r in rule.items() if r == NEVER_A_BAR}}

    def _reset(self) -> None:
        super()._reset()
        self._net.forget()
        self._card_before: str | None = None

    def _entity_row(self, ent: Any, what: str, obs: Any, *args: Any) -> np.ndarray | None:
        row = super()._entity_row(ent, what, obs, *args)
        if row is not None and what in ("tower", "char") and row[gs.E["row"]] >= 0 and row[gs.E["flags"]] & gs.F_ALIVE:
            seen = self._raw_objects().get(int(getattr(ent, "entity_id", 0) or 0)) or {}
            row[gs.E["attack_ms"]], row[gs.E["load_ms"]] = seen.get("attackMs") or 0, seen.get("loadMs") or 0
        return row

    def keep(self) -> tuple:
        """What a new session needs to go on with the same battle."""
        return self.owner, self._net.memory, self._net.last_action, self._last_played_card_name, self._card_before

    def resume(self, kept: tuple | None) -> None:
        if kept and kept[0] == self.owner:
            _, self._net.memory, self._net.last_action, self._last_played_card_name, self._card_before = kept

    def note_given(self, action: Any, record: dict) -> None:
        """Called by the bridge after the touches of a move. `record` tells what they did."""
        if record.get("confirmed") is not True and (
                record.get("failed") or record.get("dry_run") or record.get("confirmed") is False):
            return
        if action.hand_slot is None:
            self._net.last_action = FIRST_ABILITY + int(action.metadata["ability_slot"]) - 1
            return
        col, row = record.get("cell") or action.target_grid        # placement_guard may have moved it
        col, row = (17 - int(col), int(row)) if self.owner == 0 else (int(col), 31 - int(row))
        self._net.last_action = 1 + int(action.hand_slot) * TILES + row * COLS + col

    def decide(self, obs: Any, force_act: bool = False) -> Any:
        if not self._net.last_action:   # the move of the decision before was not given: its card and its elixir are free
            self._guard_cards = [g for g in self._guard_cards if g["tick"] != self.last_tick]
            self._guard_abilities = {k: a for k, a in self._guard_abilities.items() if a["tick"] != self.last_tick}
            self._pending_abilities = {k: a for k, a in self._pending_abilities.items() if a["sent_tick"] != self.last_tick}
            self._last_played_card_name = self._card_before        # what a Mirror would copy
        self._card_before = self._last_played_card_name
        return super().decide(obs, force_act=force_act)
