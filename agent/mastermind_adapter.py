"""Mastermind v1 (github.com/Mr-Badass2/mastermind-v1), a general model: any deck.

The author's code is third_party/mastermind, unchanged, under its own licence (GNU AGPL-3.0-only, see LICENSE there):
his encoder, his network, his memory of the match and his way to draw the action. This file only gives it a game.

Mastermind reads the same board format as GolemSmash (CRForge schema 4, one decision every 5 ticks, level 11), so the
frame of the reader is turned into numbers by GolemSmashSession. Not taken from GolemSmash: its small corrections made
for the Golem deck, its deck warning, its touch rules, its note about root, and its fixed level: GolemSmash only knows level
11, so its session shows every battle as if it were level 11. Mastermind learned with cards and towers of different
levels, so it gets the real ones, with the real hit points.
Hog 2.6 Specialist (github.com/riccont/crai, AGPL-3.0-only) is this network trained further for one deck: same code, other weights.
The model file is loaded with torch.load(weights_only=True): it can only hold tensors, never code.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import zipfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

import cpu_threads
import golemsmash_adapter as gs
from golemsmash_adapter import E, FIRST_ABILITY, H, HAND, HEADER, ENT, MAX_ENT, N_ACTIONS, SEAT_INTS, TILES

CODE = Path(__file__).resolve().parent.parent / "third_party" / "mastermind"
FORMAT = b"mastermind-actor-v1"
NETWORK = (b"architecture", b"mastermind_v1", b"feature_revision")       # in the settings of the network: a model trained further from
                                        # it (Hog 2.6 Specialist) has the same ones, but not the name of the format
OTHER = "<other>"           # a unit Mastermind has no name for: still shown to it, as "unknown"
HERO, EVOLUTION = 2, 1      # deck slot flags of CRForge
LAST_MOVE = ("last_cmd_kind", "last_card", "last_played_card", "last_tile", "last_frame")       # the encoder's own notes
BOT_MEMORY = ("vector", "enc", "hist", "step_count", "rngs", "ene_ab_state", "ene_ab_prev", "ene_ab_last_cast", "last_ab_submit")
# Left, King, right of each side as the player sees them, in the order Mastermind keeps them (x, y).
TOWER_XY = ((3500, 6500), (9000, 3000), (14500, 6500), (3500, 25500), (9000, 29000), (14500, 25500))


@dataclass
class MastermindLoaded(gs.GolemSmashLoaded):
    bot: Any = None
    fast: Any = None                    # the same network run by ONNX Runtime (mastermind_fast.py), None = PyTorch
    levels: dict[tuple[int, str], int] = field(default_factory=dict)       # (King level, card) -> level of our card
    is_mastermind: bool = True


def is_mastermind_checkpoint(path: str | Path) -> bool:
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read(next(n for n in z.namelist() if n.endswith("/data.pkl")))
            return FORMAT in data or all(k in data for k in NETWORK)
    except (OSError, zipfile.BadZipFile, StopIteration, KeyError):
        return False


def _author_module():
    name = "mastermind_author_bot"
    if name not in sys.modules:
        if not (CODE / "bot.py").is_file():
            raise FileNotFoundError(f"Mastermind's code is missing: {CODE}. Extract the Light AI zip again.")
        spec = importlib.util.spec_from_file_location(name, CODE / "bot.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[name]
            raise
    return sys.modules[name]


def _header() -> dict[str, tuple[int, ...]]:
    """Columns of every header field the author's encoder asks for (CRForge schema 4)."""
    out = {k: (H[k],) for k in (
        "tick", "elixir", "elixir_reserved", "crowns", "crowns_enemy", "hand_refill_ms", "next_card", "entity_count",
        "pending_count", "section_left_ms", "full_bar_ms", "overtime", "enemy_elixir")}
    for k, n in (("hand_card", 4), ("hand_cost", 4), ("hand_pending", 4), ("queue", 4), ("deck", 8), ("deck_slot", 8),
                 ("deck_evolution", 8), ("enemy_seen", 8), ("enemy_seen_evolution", 8), ("enemy_seen_evolution_need", 8)):
        out[k] = tuple(range(H[k], H[k] + n))
    for i, side in enumerate(("own", "enemy")):
        for j, slot in enumerate(("king", "left", "right")):
            base = H["towers"] + 6 * i + 2 * j
            out[f"{side}_{slot}_hp"], out[f"{side}_{slot}_max_hp"] = (base,), (base + 1,)
    for key, rows, names in (
            ("pending", 4, ("card", "x", "y", "ticks")),
            ("ability", 2, ("champion", "unit", "state", "cooldown_ms", "charges", "command_ticks")),
            ("enemy_play", 8, ("card", "cast", "form", "ticks", "x", "y", "kind", "flags", "point_ticks"))):
        for i, n in enumerate(names):
            out[f"{key}_{n}"] = tuple(H[key] + r * len(names) + i for r in range(rows))
    return out


def _schema() -> SimpleNamespace:
    return SimpleNamespace(
        header=_header(), entity=dict(E), header_ints=HEADER, entity_ints=ENT, max_entities=MAX_ENT, buff_slots=3,
        first_ability=FIRST_ABILITY, slot_hero=HERO, slot_evolution=EVOLUTION, scales={},
        flags={"alive": gs.F_ALIVE, "awake": gs.F_AWAKE}, kinds={"character": gs.KIND_CHAR, "tower": gs.KIND_TOWER})


class _Vector:
    """What the author's bot expects from CRForge: one battle, our side in seat 0."""

    count = 1

    def __init__(self, metadata: dict) -> None:
        self.schema = _schema()
        self.metadata = metadata
        self.observations = np.zeros((1, 2, SEAT_INTS), dtype=np.int32)
        self.masks = np.zeros((1, 2, N_ACTIONS), dtype=np.int32)

    def card_id(self, name: str) -> int:
        return self.metadata["vocabulary"]["names"].index(name)


def load_mastermind(path: str | Path, device: str = "cpu") -> MastermindLoaded:
    author = _author_module()
    if not str(device).startswith("cuda"):
        cpu_threads.pytorch()
    bot = author.MastermindBot(checkpoint=path, device=device)
    vocab = bot.bundle.vocab
    tables = sys.modules["mastermind.tables"]
    names = list(dict.fromkeys([n for n in vocab.cards + vocab.entities if not n.startswith(("<", "tower:"))]
                               + list(tables.CRFORGE_TOWER_MAP) + list(tables.ENTITY_ALIASES))) + [OTHER]
    buffs = [n for n in vocab.buffs if not n.startswith("<")]
    metadata = {"vocabulary": {"names": names, "buff_names": buffs}}
    return MastermindLoaded(
        sess=None, metadata=metadata, names=names, buff_names=buffs, deck=[], deck_slots=[],
        checkpoint_sha256=bot.weights_sha256, device=str(bot.device), level=gs.LEVEL, bot=bot, fast=_fast(bot, metadata))


def _fast(bot: Any, metadata: dict) -> Any:
    if bot.device.type != "cpu" or os.environ.get("LIGHT_MASTERMIND_ORT") == "0":
        return None
    try:
        import mastermind_fast
        bot.bind(_Vector(metadata))
        return mastermind_fast.build(bot, bot.hist, cpu_threads.count())
    except Exception as err:            # the author's PyTorch network does the same work, only slower
        print(f"[MASTERMIND] fast mode not available, using PyTorch: {type(err).__name__}: {str(err)[:200]}", flush=True)
        return None


def _real_level(obj: Any) -> int | None:
    """Level the game shows for a unit or a tower. The readers give it counted from 0; 0 also means "not read"."""
    raw = obj.get("levelRaw") if isinstance(obj, dict) else None
    return raw + 1 if type(raw) is int and 1 <= raw <= 18 else None


class _Brain:
    """Stands where GolemSmash has its ONNX session: takes the numbers, asks the author's bot, keeps its action."""

    def __init__(self, bot: Any, metadata: dict, fast: Any = None) -> None:
        self.bot = bot
        self.vector = _Vector(metadata)
        self.action = 0
        self._seen: dict[str, np.ndarray] = {}
        self._before: tuple | None = None  # what the encoder knew of the move before the last one
        bot.bind(self.vector)              # a new memory of the match for every session
        if fast is not None:
            from mastermind_fast import FastHistory
            bot.hist = FastHistory(bot.hist, *fast)
            encode = bot.enc.encode_step   # the empty lines the author adds to help a graphics card only cost time here
            bot.enc.encode_step = lambda seats, obs, masks, frame, pad_to=1: encode(seats, obs, masks, frame, pad_to=1)
        step = bot.hist.step

        def keep(enc, seat_idx):           # the same numbers, shown in the app (chance to play, chance of each card)
            ctx = step(enc, seat_idx=seat_idx)
            self._seen = {k: ctx[k][0].float().cpu().numpy().astype(np.float64) for k in ("gate_logits", "cand_logits")}
            return ctx
        bot.hist.step = keep

    def begin(self, deck: list[str], slots: list[int], levels: list[int] | None = None) -> None:
        self.bot.begin(0, 0, SimpleNamespace(deck=deck, slots=slots, card_level=gs.LEVEL, rng=None))
        self.bot.enc.deck_arr["level"][0] = levels or [gs.LEVEL] * 8

    def _towers_known(self, o: np.ndarray) -> None:
        """The author's encoder learns where the six towers stand from the first picture. When Light joins after one
        has fallen it would never know: every tower would stay at (0, 0)."""
        enc = self.bot.enc
        n = int(o[H["entity_count"]])
        rows = o[HEADER:HEADER + n * ENT].reshape(n, ENT)
        rows = rows[rows[:, E["kind"]] == gs.KIND_TOWER]
        if enc.tower_xy_known[0] or not len(rows) or len(rows) == 6:
            return
        names = self.vector.metadata["vocabulary"]["names"]
        for i, (x, y) in enumerate(TOWER_XY):
            near = [r for r in rows if abs(int(r[E["x"]]) - x) + abs(int(r[E["y"]]) - y) <= 1500]
            native = int(near[0][E["row"]]) if near else names.index("KingTower" if i % 3 == 1 else "PrincessTower")
            enc.tower_x[0, i], enc.tower_y[0, i] = x, y
            enc.tower_ent[0, i] = enc._map_ents_vec(np.array([native], dtype=np.int32))[0]
            side = [r for r in near or rows if int(r[E["side"]]) == i // 3] or rows
            enc.tower_lvl[0, i] = max(1, int(side[0][E["level"]]))
        enc.tower_xy_known[0] = True

    def _moves(self, o: np.ndarray) -> None:
        """The author's encoder gets the speed of a unit from its last two places, and only when they are exactly 5 ticks
        apart. Light sometimes sees the board after 4, 6 or 10 ticks, and it shows walking units a little ahead (where
        they will be when the card lands). dx, dy is the real move brought to 5 ticks: the last place is set from it."""
        enc = self.bot.enc
        last, tick = enc.prev_ent_pos[0], int(o[H["tick"]])
        if not last or not 0 < tick - int(enc.prev_tick[0]) <= 15:
            return
        n = int(o[H["entity_count"]])
        for r in o[HEADER:HEADER + n * ENT].reshape(n, ENT)[:, [E["id"], E["x"], E["y"], E["dx"], E["dy"]]].tolist():
            if r[0] in last:
                last[r[0]] = ((r[1] - r[3]) / 1000.0, (r[2] - r[4]) / 1000.0)
        enc.prev_tick[0] = tick - gs.DECISION_TICKS

    def run(self, _names: Any, feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        before = {k: getattr(self.bot.enc, k).copy() for k in LAST_MOVE}, dict(self.bot.last_ab_submit)
        self.vector.observations[0, 0] = feeds["observations"][0]
        self.vector.masks[0, 0] = feeds["masks"][0]
        self._towers_known(self.vector.observations[0, 0])
        self._moves(self.vector.observations[0, 0])
        self._seen, self.action = {}, 0
        self.action = int(self.bot.act(np.zeros(1, dtype=np.int64), np.zeros(1, dtype=np.int64))[0])
        if self.action:
            self._before = before
        first = np.full(1 + HAND + 2, -np.inf)
        gate, cand = self._seen["gate_logits"], self._seen["cand_logits"]
        first[0] = gate[0] - np.logaddexp(gate[0], gate[1])
        first[1:] = np.where(np.isfinite(cand), cand, -1e9)
        return [first[None], np.zeros((1, HAND, TILES))]


    def forget_move(self) -> None:
        """The author's encoder notes a move as soon as it is chosen. This one was not played: back to the one before."""
        notes, self.bot.last_ab_submit = self._before
        for k, v in notes.items():
            getattr(self.bot.enc, k)[:] = v


class MastermindSession(gs.GolemSmashSession):
    def __init__(self, loaded: MastermindLoaded, owner: int) -> None:
        self._begun = False
        self._king = gs.LEVEL
        self._levels_seen: dict[str, int] = {}
        self._move: tuple | None = None    # the last move chosen: its tick, and the card played before it
        self._brain = _Brain(loaded.bot, loaded.metadata, loaded.fast)
        super().__init__(replace(loaded, sess=self._brain), owner=owner, temperature=loaded.bot.cand_temp, sample=True,
                         auto_hp_scale=False)
        self._micro_v2 = self._micro_v2_base = self._micro_v2_stats = None     # made for the Golem deck
        self.enable_micro_v2 = False
        self.dont_freeze_steps = 0
        self.decision_ticks = gs.DECISION_TICKS        # its memory counts in steps of 5 ticks
        self._other = self.vocab[OTHER]

    def _reset(self) -> None:
        super()._reset()
        self._begun, self._move = False, None

    def _begin(self) -> None:
        deck = sorted(self._raw_player().get("deck") or (), key=lambda d: int(d.get("deckSlot", 0)))[:8]
        names = [self._card_name(d.get("cardId")) or "" for d in deck]
        slots = [gs._slot_flags(int(d.get("cardParameter") or 0)) for d in deck]
        self._begun = len(deck) == 8 and all(names)    # else the next picture may have it: start again then
        self._king = self._king_level()
        self._levels_seen = {}
        # The game does not tell the level of a card before it is played: the level seen in the battles before, else the
        # middle of the cards already seen, else the level of our King tower.
        known = [self.L.levels.get((self._king, n)) for n in names]
        middle = sorted(x for x in known if x)
        middle = middle[len(middle) // 2] if len(middle) >= 3 else self._king
        self._brain.begin(names + [""] * (8 - len(names)), slots + [0] * (8 - len(slots)),
                          [x or middle for x in known] + [middle] * (8 - len(names)))

    def _king_level(self) -> int:
        kings = [o for o in self._raw_objects().values() if o.get("kind") == "tower-king"]
        kings.sort(key=lambda o: o.get("owner") != self.owner)
        for o in kings:
            level = _real_level(o) or gs._infer_king_level(int(o.get("maxHp") or 0))
            if level:
                return level
        return gs.LEVEL

    def _own_level(self, row: int, level: int) -> None:
        """One of our units is on the field: now the level of its card is known."""
        enc = self._brain.bot.enc
        cards = [c for c in enc.n_ent2cards.get(row, ()) if enc.card_to_deck_pos[0, c] >= 0]
        if len(cards) != 1:
            return
        name = enc.vocab.cards[cards[0]]
        level = min(level, self._levels_seen.get(name, level))         # a Mirror plays the card one level higher
        self._levels_seen[name] = self.L.levels[(self._king, name)] = level
        enc.deck_arr["level"][0, enc.card_to_deck_pos[0, cards[0]]] = level

    def _entity_row(self, *args: Any, **kwargs: Any) -> np.ndarray | None:
        r = super()._entity_row(*args, **kwargs)
        if r is not None and r[E["kind"]] == gs.KIND_CHAR and r[E["row"]] < 0 and r[E["level"]] > 0:
            r[E["row"]] = self._other                  # level -1 = an enemy still under the ground, hidden on purpose
        if r is not None and r[E["level"]] > 0:
            if r[E["kind"]] in (gs.KIND_CHAR, gs.KIND_TOWER):
                obj = self._objects.get(int(getattr(args[0], "entity_id", 0) or 0))
                level = _real_level(obj)
                if level and r[E["side"]] == 0 and r[E["kind"]] == gs.KIND_CHAR:
                    self._own_level(int(r[E["row"]]), level)
                r[E["level"]] = level or self._king
            else:
                r[E["level"]] = 0                      # not readable on a spell or a projectile: "unknown"
        return r

    def _sample(self, flp: np.ndarray, tlp: np.ndarray, m: np.ndarray, hand_ids: list[Any] | None = None) -> int:
        return self._brain.action                      # already drawn by the author's code

    def decide(self, obs: Any, force_act: bool = False) -> Any:
        self._objects = self._raw_objects()
        if not self._begun:
            self._begin()
        card = self._last_played_card_name
        out = super().decide(obs, force_act=force_act)
        if self._brain.action:
            self._move = int(obs.tick), card
        return out

    def _forget_move(self) -> None:
        self._last_played_card_name, self._move = self._move[1], None
        self._brain.forget_move()

    def note_given(self, _action: Any, record: dict) -> None:
        """Called by the bridge with what became of a move: blocked, or its touch failed."""
        if self._move and record.get("confirmed") is not True and (
                record.get("failed") or record.get("dry_run") or record.get("confirmed") is False):
            self._forget_move()

    def note_lost(self, lost: list) -> None:
        """The cards that never landed: the game tells it about 2 seconds after the touch."""
        if self._move and any(p.requested_tick == self._move[0] for p in lost):
            self._forget_move()

    def keep(self) -> tuple:
        """What a new session needs to go on with the same battle."""
        return (self.owner, {k: getattr(self._brain.bot, k) for k in BOT_MEMORY},
                {k: getattr(self, k) for k in ("_brain", "L", "_begun", "_king", "_levels_seen", "_move", "_last_played_card_name")})

    def resume(self, kept: tuple | None) -> None:
        if kept and kept[0] == self.owner:
            vars(self._brain.bot).update(kept[1])
            vars(self).update(kept[2])
