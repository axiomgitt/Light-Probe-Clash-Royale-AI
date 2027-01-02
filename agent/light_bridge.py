"""Pont sonde x86_64 (Supercell 160635013) -> ObservationV1 -> Light AI -> ADB.

Chaine :
    observe (JSON de la sonde, lecture seule)
      -> ObservationV1 (contrat natif complet : dataGlobalId, events, pending_actions,
         effective_elixir, decision_ready, deck adverse observe)
      -> Light_AI_final.pt via PolicySessionV4 (LSTM garde la memoire du match)
      -> ActionV1 (wait | play_card)
      -> glisser-deposer adb (carte -> case) avec verification de confirmation (< 150 ms),
         reessai unique en cas d'echec et blocage temporaire (1 s) de l'emplacement.

Garde-fous :
  1. attestation PROPRE A CETTE CIBLE : SHA-256 local == sonde chargee, build-id libg epingle,
     live-status actif sans refus ;
  2. `refusedCommands` == 0 a chaque decision ;
  3. `--observe-only` : l'IA decide, on journalise ce qu'elle AURAIT touche, aucun tap ;
  4. `--auto-ui` / `--loop-matches` : enchainement automatique avec garde gemmes stricte.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
SONDE = HERE.parent
if str(SONDE) not in sys.path:
    sys.path.insert(0, str(SONDE))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import cpu_threads  # noqa: E402  (before PyTorch: it sets how its threads wait)
import gpu_pack  # noqa: E402
gpu_pack.activate(sys.argv)  # with "--device cuda" and the graphics card pack: its PyTorch is the one imported from here on
import dml_pack  # noqa: E402
import onnx_card  # noqa: E402
onnx_card.WANTED = dml_pack.activate(sys.argv)  # with "--onnx-card" and the DirectML pack: its ONNX Runtime is the one imported from here on
import gem_guard  # noqa: E402

# ---------------------------------------------------------------- attestation epinglee
EXPECTED_LIBG_BUILD_ID = "6c2b4a7f47d8670685e0dadd1f5bcdcd50ea1f88"     # 17.456.261206
CR_LIBG_BUILD_IDS = (EXPECTED_LIBG_BUILD_ID, "dd86ecb2a2f183f3553d653320065b12192689df")    # + 17.456.270102 (`kBuilds` in cr_reader.c)
NULLS_LIBG_BUILD_ID = "179ac4bd38c205bc5041d372a79f1c2f929b1c30"      # Null's Royale 16.635 (probe/NULLS_READER.md)
EXPECTED_PROBE_SHA256 = "9a7de680a01105dd35a70c9db7981f2856babf561efe8d073c4652ea03ac29e2"
EXPECTED_PROBE_PATH = SONDE / "probe" / "out" / "cr_reader"
DEFAULT_GEOMETRY_PROFILES = HERE / "geometry_profiles.json"
GATE_STATUS_FLAGS = ("readOnly", "stepHook", "networkStepHook", "destroyHook")
MASK_DEBUG = True
TICK_MS = 50
GAMEPLAY_MS = 300_000
DECISION_TICKS = 5
COMMAND_DELAY_TICKS = 20          # the game applies a card 20 ticks (1 s) after the touch

DEFAULT_ADB = str(SONDE / "outils" / "adb" / "adb.exe")
DEFAULT_SERIAL = "127.0.0.1:16384"
# fast_tap : programme tactile (v6+ supporte virtual/stroke/drag). Absent = "input tap".
FAST_TAP_PATH = SONDE / "outils" / "fast_tap" / "fast_tap"
FAST_TAP_SHA256 = "52c45b0eee7f9dc329fec749be3a7429ac016953c312ffa1bde9d435904f8983"
FAST_TAP_ALLOWED_SHA256 = frozenset({
    FAST_TAP_SHA256,
    "18d81a8aac52cb955767d37c65a4b51669d4fb2e5935e7c69c5444b4f3bb1cc3",
})
FAST_TAP_REMOTE = "/data/local/tmp/light_fast_tap"
DEFAULT_CHECKPOINT = SONDE / "modele" / "v7_upd_300.pt"

RULESET_ID = hashlib.sha256(b"supercell.160635013.x86_64").hexdigest()


class BridgeError(RuntimeError):
    pass


# ---------------------------------------------------------------- journal rotatif
class ReadPacer:
    """Lectures a intervalle fixe, de lecture a lecture (la duree de la lecture ne s'ajoute pas)."""

    def __init__(self, step_s: float) -> None:
        self.step_s = float(step_s)
        self.next_at: float | None = None

    def wait_s(self, now: float) -> float:
        """Attente avant la prochaine lecture. En retard : lire tout de suite, sans rattrapage en rafale."""
        due = now + self.step_s if self.next_at is None else self.next_at
        start = max(now, due)
        self.next_at = start + self.step_s
        return start - now


class TickPacer(ReadPacer):
    """GolemSmash: look at the board right after a game tick has started, on ticks 0, 5, 10, ...
    A tap counts sooner from there, and the picture is fresh.
    `edge` = the earliest start of a read that still returns a given tick, minus tick * 0.05 s. It is tracked: a read that comes back one
    tick early moves it later, every other read moves it a little earlier. No reading is ever skipped: on any doubt it reads as before."""

    TICK_S = 0.05

    def __init__(self, step_s: float, every: int = 5, margin_s: float = 0.002) -> None:
        super().__init__(step_s)
        self.every, self.margin_s = int(every), float(margin_s)
        self.edge: float | None = None
        self.found = False                  # a read came back early once: the edge is known, small steps from now on
        self.target: int | None = None
        self.early_reads = 0
        self.calm = 0                       # planned reads since the last early one

    def saw(self, tick: int, started: float, took: float = 0.0) -> bool:
        """After every read. True = the read came one tick too early for the planned one: read again at once."""
        own = started - tick * self.TICK_S
        target, self.target = self.target, None
        if took > 0.03:                     # a slow read says nothing about the edge
            return target is not None and tick == target - 1
        if self.edge is None or own < self.edge or own > self.edge + 2 * self.TICK_S:
            lost = self.edge is not None and own > self.edge + 2 * self.TICK_S      # the game stood still or the clock jumped: look for the edge again
            self.edge = own
            self.found = self.found and not lost
        if target is None:
            return False
        if tick == target - 1:
            self.edge += 0.003
            self.found, self.calm = True, 0
            self.early_reads += 1
            return True
        if tick >= target:
            self.calm += 1                  # the longer nothing came early, the larger the step: follows a clock that runs a little fast
            self.edge -= min(0.002, 0.00015 * self.calm) if self.found else 0.004
        return False

    def wait_from(self, tick: int, now: float) -> float:
        """Seconds until the next read after a decision on `tick`."""
        plain = self.wait_s(now)
        if self.edge is None:
            return plain
        target = (tick + 2 + self.every - 1) // self.every * self.every
        start = self.edge + target * self.TICK_S + self.margin_s
        while start < now - 0.004:          # that moment is over: take the next tick, not the next beat
            target += 1
            start += self.TICK_S
        if start - now > 2 * self.step_s:   # never wait longer than two beats, whatever the edge says
            return plain
        self.target, self.next_at = target, max(now, start) + self.step_s
        return max(0.0, start - now)


# GolemSmash: wake up on the exact tick on which a card in hand becomes affordable.
def _compute_breakpoint_watch(
    *,
    cur_tick: int,
    effective_elixir: float,
    hand_costs: tuple[int, ...] | list[int],
    hand_slots_open: tuple[bool, ...] | list[bool],
    blocked_slots: set[int] | frozenset[int],
    elixir_per_tick: float,
    decision_ticks: int,
) -> tuple[int, tuple[int, ...]] | None:
    """Return (target_tick, slot_indices) if an unblocked closed hand card unlocks before the next decision tick."""
    if decision_ticks <= 1 or elixir_per_tick <= 0.0:
        return None
    best_dt: int | None = None
    best_slots: list[int] = []
    n_slots = min(len(hand_costs), len(hand_slots_open))
    for i in range(n_slots):
        if hand_slots_open[i] or i in blocked_slots:
            continue
        cost = int(hand_costs[i] or 0)
        if cost <= 0:
            continue
        need = float(cost) - float(effective_elixir)
        if need <= 0.0:
            continue
        dt = max(1, int(math.ceil((need / elixir_per_tick) - 1e-6)))
        if dt < decision_ticks:
            if best_dt is None or dt < best_dt:
                best_dt = dt
                best_slots = [i]
            elif dt == best_dt:
                best_slots.append(i)
    if best_dt is None:
        return None
    return (int(cur_tick) + best_dt, tuple(best_slots))


class RotatingJsonlWriter:
    """Ecrit un fichier JSONL avec rotation automatique au-dela de `max_bytes`."""

    def __init__(self, path: Path, *, max_bytes: int = 10 * 1024 * 1024, max_files: int = 5,
                 append: bool = False) -> None:
        self.path = path
        self.max_bytes = max(1024, int(max_bytes))
        self.max_files = max(1, int(max_files))
        self._fp = path.open("a" if append else "w", encoding="utf-8", buffering=1)
        self._written = path.stat().st_size if append else 0

    def write_record(self, record: dict[str, Any]) -> None:
        line = json.dumps(record) + "\n"
        encoded_len = len(line.encode("utf-8"))
        if self._written + encoded_len > self.max_bytes and self._written > 0:
            self._rotate()
        self._fp.write(line)
        self._written += encoded_len

    def _rotate(self) -> None:
        self._fp.close()
        for idx in range(self.max_files - 1, 0, -1):
            src = self.path.with_name(f"{self.path.stem}.{idx}{self.path.suffix}")
            dst = self.path.with_name(f"{self.path.stem}.{idx + 1}{self.path.suffix}")
            if src.exists():
                src.replace(dst)
        first = self.path.with_name(f"{self.path.stem}.1{self.path.suffix}")
        if self.path.exists():
            self.path.replace(first)
        self._fp = self.path.open("w", encoding="utf-8", buffering=1)
        self._written = 0

    def close(self) -> None:
        if not self._fp.closed:
            self._fp.close()

    def __enter__(self) -> "RotatingJsonlWriter":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class ReadLost(BridgeError):
    """The battle can no longer be read (game closed, crashed or frozen, or another battle started)."""

    other_battle = False


class NextRound(BridgeError):
    """A duel goes on with its next round: same battle for the game, but another deck and new towers."""


class ReadWatch:
    """Ends a match that can no longer be read, instead of retrying forever."""

    LIMIT_S = 30.0
    CUT_S, CUT_EVERY_S = 6.0, 5.0         # clock stopped for this long: maybe the Internet. Then how often to look
    NEW_BATTLE_TICKS = 200                # the battle clock never goes back: this far back is another battle

    def __init__(self, limit_s: float = LIMIT_S) -> None:
        self.limit_s = limit_s
        self.tick: int | None = None
        self.since = time.monotonic()     # last time the battle clock moved
        self.error = ""
        self.other_battle = False
        self.deck: frozenset | None = None
        self.deck_changed = 0
        self.round: int | None = None
        self.next_round = False
        self.on_cut = None                # called while the clock is stopped
        self.on_back = None               # called when it moves again after that
        self._cut_at = 0.0

    def seen(self, tick: int, deck=(), duel_round: int | None = None) -> None:
        if duel_round is not None:
            self.next_round = self.next_round or self.round not in (None, duel_round)
            self.round = duel_round if self.round is None else self.round
        cards = frozenset(deck)
        if len(cards) == 8:
            if self.deck is None:
                self.deck = cards
            self.deck_changed = self.deck_changed + 1 if cards != self.deck else 0
        if self.tick is not None and tick < self.tick - self.NEW_BATTLE_TICKS:
            self.other_battle = True
        if tick != self.tick:
            self.tick, self.since = tick, time.monotonic()
            if self._cut_at and self.on_back is not None:
                self._cut_at = 0.0
                self.on_back()
        self.error = ""

    def failed(self, error: BaseException) -> None:
        self.error = str(error)

    def check(self) -> None:
        if self.next_round:
            raise NextRound("next round of the duel")
        if self.other_battle:
            lost = ReadLost("this battle is over: another one has started")
            lost.other_battle = True
            raise lost
        if self.deck_changed >= 3:                    # three reads in a row: never on a half-written deck
            raise NextRound("next round of the duel: another deck is played")
        now = time.monotonic()
        if self.on_cut is not None and now - self.since > self.CUT_S and now - self._cut_at > self.CUT_EVERY_S:
            self._cut_at = now
            self.on_cut()
        if now - self.since > self.limit_s:
            why = self.error or "the battle clock is frozen"
            raise ReadLost(f"the battle could not be read for {self.limit_s:.0f} s ({why}). "
                           "Check that the game is still open in MuMu, then press PLAY")


# ---------------------------------------------------------------- sonde
class Probe:
    def __init__(self, host: str, port: int, timeout: float = 8.0) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.last_ok = 0.0

    def request(self, command: str, *, tries: int = 3) -> dict:
        last: Exception | None = None
        self.attempts: list[str] = []
        for _ in range(tries):
            _t_try = time.monotonic()
            try:
                with socket.create_connection((self.host, self.port), self.timeout) as sock:
                    try:
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)     # send the request at once
                    except OSError:
                        pass
                    sock.sendall(command.encode() + b"\n")
                    chunks = b""
                    while not chunks.endswith(b"\n"):
                        block = sock.recv(1 << 20)
                        if not block:
                            break
                        chunks += block
                payload = json.loads(chunks)
            except Exception as error:
                last = error
                self.attempts.append(f"{command} {(time.monotonic() - _t_try) * 1000:.0f}ms {type(error).__name__}")
                time.sleep(0.15)
                continue
            if payload.get("ok"):
                self.last_ok = time.monotonic()
                self.attempts.append(f"{command} {(time.monotonic() - _t_try) * 1000:.0f}ms ok")
                return payload
            last = BridgeError(str(payload.get("error")))
            self.attempts.append(f"{command} {(time.monotonic() - _t_try) * 1000:.0f}ms refused: {str(payload.get('error'))[:60]}")
            time.sleep(0.15)
        raise BridgeError(f"{command}: {last}")

    def observe(self) -> dict:
        return self.request("observe")

    def observe_atomic(self) -> tuple[dict, Any]:
        """Capture atomique (ordinary + rich) identique a BattleEnvV1 sur Null's Royale.
        Retourne (ordinary_raw, RichTelemetrySnapshot | None). En cas d'echec transitoire
        de `observe-atomic`, bascule proprement sur `observe()` sans interrompre le match."""
        self.atomic_attempts: list[str] = []
        try:
            from native_runner.rich_telemetry_adapter import bind_rich_telemetry
            try:
                cap = self.request("observe-atomic", tries=3)
            finally:
                self.atomic_attempts = list(getattr(self, "attempts", []))
            raw = cap.get("ordinary")
            rich = cap.get("rich")
            if isinstance(raw, dict) and isinstance(rich, dict) and raw.get("ok") and rich.get("ok"):
                # Normalise les objets et projectiles de la sonde x86_64 vers le schema v3/v2 strict v1881.
                extra_obj_keys = ("deploying", "deployRemainingMs", "deployTimeMs", "zone", "kind")
                proj_v2_keys = {
                    "projectileDataGlobalId", "sourceEntityKey", "sourceEntityValidated",
                    "targetEntityKey", "targetEntityValidated", "homingTargetEntityKey",
                    "homingTargetEntityValidated", "destinationX", "destinationY",
                    "terminal", "nativePhase", "dragStage",
                }
                # GolemSmash: the strict schema gets a copy, `last_rich` keeps the deploy times and the spell zones.
                full = rich
                rich = {**full, "objects": [dict(o) if isinstance(o, dict) else o for o in (full.get("objects") or ())]}
                for obj in rich.get("objects") or ():
                    if isinstance(obj, dict):
                        for key in extra_obj_keys:
                            obj.pop(key, None)
                        proj = obj.get("projectile")
                        if isinstance(proj, dict):
                            proj = dict(proj)
                            # Renommage NR16.635 -> v1881 : secondaryTarget* -> homingTarget*
                            if "homingTargetEntityKey" not in proj:
                                proj["homingTargetEntityKey"] = proj.get("secondaryTargetEntityKey")
                            if "homingTargetEntityValidated" not in proj:
                                proj["homingTargetEntityValidated"] = bool(
                                    proj.get("secondaryTargetEntityValidated", False)
                                )
                            obj["projectile"] = {k: v for k, v in proj.items() if k in proj_v2_keys}
                snapshot = bind_rich_telemetry(raw, rich)
                self.last_rich = full     # the rich frame as read, nothing removed
                return raw, snapshot
        except Exception as err:
            msg = f"{type(err).__name__}: {err}"
            if getattr(self, "_last_rich_err", None) != msg:
                self._last_rich_err = msg
                print(f"[rich fallback] {msg}", flush=True)
        return self.observe(), None


class Gate:
    """Attestation de la cible + surveillance des refus, verifiee a chaque decision."""

    def __init__(self, probe: Probe, probe_path: Path, libg_build_id: str, strict: bool = True) -> None:
        self.probe, self.probe_path, self.libg_build_id, self.strict = probe, probe_path, libg_build_id, strict
        self.attestation: dict = {}

    def verify_start(self) -> dict:
        if not self.probe_path.is_file():
            raise BridgeError(f"probe artifact missing: {self.probe_path}")
        local_sha = hashlib.sha256(self.probe_path.read_bytes()).hexdigest()
        payload = self.probe.request("attest", tries=1)["attestation"]
        status = self.probe.request("live-status", tries=1)

        problems = []
        if payload.get("probe_sha256") != local_sha:
            problems.append(f"sonde chargee {payload.get('probe_sha256')} != artefact local {local_sha}")
        known = CR_LIBG_BUILD_IDS if self.libg_build_id == EXPECTED_LIBG_BUILD_ID else (self.libg_build_id,)
        if payload.get("libg_build_id") not in known:
            problems.append("this version of the game is not supported yet, look for a Light AI update "
                            f"(build libg {payload.get('libg_build_id')} != {known[-1]})")
        if payload.get("hook_install_ok") is not True:
            problems.append("hook_install_ok faux")
        if status.get("mode") != "live-observer":
            problems.append(f"mode {status.get('mode')}")
        for flag in GATE_STATUS_FLAGS:
            if status.get(flag) is not True:
                problems.append(f"live-status {flag} faux")
        if int(status.get("refusedCommands", 0)) != 0:
            problems.append(f"{status.get('refusedCommands')} commandes refusees")
        if problems:
            if payload.get("probe_sha256") != "rootless-windows-host-ram":
                message = "new probe attestation: " + "; ".join(problems)
                if self.strict:
                    raise BridgeError(message)
                print("WARNING " + message, flush=True)
        if status.get("active") is not True:
            print("no battle in progress: `active` will be required once the battle starts", flush=True)
        self.attestation = payload
        return {"probe_sha256_local": local_sha, "attestation": payload}

    def verify_tick(self, status: dict, require_active: bool = True) -> None:
        if int(status.get("refusedCommands", 0)) != 0:
            raise BridgeError("probe started refusing commands: stopping")
        if not require_active or status.get("active") is True:
            return
        try:
            if bool(self.probe.observe().get("ended")):
                return
        except BridgeError:
            pass
        raise BridgeError("probe inactive (battle manager lost): stopping")


# ---------------------------------------------------------------- geometrie ecran
@dataclass(frozen=True)
class Geometry:
    """Geometrie calibree par resolution (defaut : 900x2000, arene 226..1490, main y=1825)."""

    width: int = 900
    height: int = 2000
    hand_y: int = 1825
    hand_x0: int = 280
    hand_dx: int = 169
    arena_top: int = 226
    arena_bottom: int = 1490
    arena_left: int = 40
    arena_right: int = 860
    mirror_x: bool = False
    # Bords du terrain pour les taps (Clash Royale). arena_top/arena_bottom servent a l'affichage : avec eux,
    # 69 cartes sur 80 tombaient une case trop bas. None = ancien calcul (Null's, pas encore mesure).
    tap_top: float | None = None
    tap_bottom: float | None = None
    tap_left: float | None = None
    tap_right: float | None = None
    bottom_margin: float = 0.0       # marge basse minimale en pixels (Null's en demande une plus grande)
    row_shift: float = 0.0           # rows every tap is moved on screen, up (-) or down (+), without tap_top / tap_bottom
    ui: dict[str, tuple[int, int]] = field(default_factory=lambda: {
        "play_again": (310, 1652),
        "result_ok": (590, 1652),
        "home_focus": (450, 900),
        "home_combat": (450, 1640),
        "reward_bubble": (190, 870),
        "reward_dismiss": (450, 1850),
        "ability_1": (807, 1610),   # bouton de droite (seule capacite, ou la plus ancienne)
        "ability_2": (93, 1610),    # bouton de gauche (deuxieme capacite)
    })

    @classmethod
    def from_profile(cls, profile_path: Path, resolution: str | None = None, *, mirror_x: bool = False) -> "Geometry":
        if not profile_path.is_file():
            return cls(mirror_x=mirror_x)
        data = json.loads(profile_path.read_text(encoding="utf-8"))
        profiles = data.get("profiles") or {}
        key = resolution if (resolution and resolution in profiles) else data.get("default", "900x2000")
        entry = profiles.get(key)
        if not isinstance(entry, dict):
            return cls(mirror_x=mirror_x)
        ui_raw = entry.get("ui") or {}
        ui_parsed = {k: (int(v[0]), int(v[1])) for k, v in ui_raw.items() if isinstance(v, (list, tuple)) and len(v) == 2}
        return cls(
            width=int(entry.get("width", 900)),
            height=int(entry.get("height", 2000)),
            hand_y=int(entry.get("hand_y", 1705)),
            hand_x0=int(entry.get("hand_x0", 265)),
            hand_dx=int(entry.get("hand_dx", 205)),
            arena_top=int(entry.get("arena_top", 120)),
            arena_bottom=int(entry.get("arena_bottom", 1500)),
            arena_left=int(entry.get("arena_left", 50)),
            arena_right=int(entry.get("arena_right", 850)),
            tap_top=entry.get("tap_top"),
            tap_bottom=entry.get("tap_bottom"),
            tap_left=entry.get("tap_left"),
            tap_right=entry.get("tap_right"),
            mirror_x=mirror_x,
            ui=ui_parsed or cls().ui,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width, "height": self.height,
            "hand_y": self.hand_y, "hand_x0": self.hand_x0, "hand_dx": self.hand_dx,
            "arena_top": self.arena_top, "arena_bottom": self.arena_bottom,
            "arena_left": self.arena_left, "arena_right": self.arena_right,
            "tap_top": self.tap_top, "tap_bottom": self.tap_bottom,
            "tap_left": self.tap_left, "tap_right": self.tap_right,
            "mirror_x": self.mirror_x, "bottom_margin": self.bottom_margin, "row_shift": self.row_shift,
        }

    def card_point(self, hand_index: int) -> tuple[int, int]:
        if not 0 <= hand_index <= 3:
            raise BridgeError(f"hand slot outside 0..3: {hand_index}")
        return (self.hand_x0 + self.hand_dx * hand_index, self.hand_y)

    def ability_point(self, slot: int = 1) -> tuple[int, int]:
        pt = self.ui.get(f"ability_{slot}") or self.ui.get("ability_1", (807, 1610))
        return (int(pt[0]), int(pt[1]))

    def arena_point(self, col: int, row: int, owner: int,
                    offset: tuple[float, float] | None = None) -> tuple[int, int]:
        """Screen pixel of a cell. `offset`: where the model puts the card inside its cell (-0.5..0.5, native axes):
        a building two tiles wide sits on the corner of a cell, not in its middle."""
        if not (0 <= col < 18 and 0 <= row < 32):
            raise BridgeError(f"cell outside arena: col={col} row={row}")
        # Prouve par capture + observe simultanes :
        # Camp 0 : x=14500 est a GAUCHE, x=3500 a DROITE, y=3000 en BAS -> col=17-col, row=31-row.
        # Camp 1 (rotation 180 deg) : x=3500 est a GAUCHE, x=14500 a DROITE, y=29000 en BAS -> col, row.
        ox, oy = (float(offset[0]), float(offset[1])) if offset else (0.0, 0.0)
        if owner == 0:
            col = 17 - col
            row = 31 - row
            ox, oy = -ox, -oy
        left = self.arena_left if self.tap_left is None else self.tap_left
        right = self.arena_right if self.tap_right is None else self.tap_right
        x = left + (col + 0.5 + ox) * (right - left) / 18.0
        # Derniere ligne (derriere le Roi) : en 900x2000, y=1431 passe toujours, y=1455 est toujours refuse.
        if self.tap_top is not None and self.tap_bottom is not None:
            row_height = (self.tap_bottom - self.tap_top) / 32.0
            y = min(self.tap_top + (row + 0.5 + oy) * row_height, self.tap_bottom - 0.55 * row_height)
        else:
            row_height = (self.arena_bottom - self.arena_top) / 32.0
            y = self.arena_top + (row + 0.5 + oy + self.row_shift) * row_height
            y = min(y, self.arena_bottom - max(float(self.bottom_margin), 1.5 * row_height))
        if self.mirror_x:
            x = self.width - x
        return (int(round(x)), int(round(y)))


def detect_resolution(adb: str, serial: str) -> str | None:
    try:
        proc = subprocess.run([adb, "-s", serial, "shell", "wm", "size"],
                              capture_output=True, text=True, timeout=5, check=False)
        match = re.search(r"(\d+)x(\d+)", proc.stdout or "")
        return f"{match.group(1)}x{match.group(2)}" if match else None
    except Exception:
        return None


def parse_touch_device(getevent_lp: str) -> tuple[str, int, int] | None:
    """Premier peripherique multitouch de la sortie de "getevent -lp" : (chemin, max_x, max_y)."""
    for block in re.split(r"(?m)^add device \d+: ", getevent_lp)[1:]:
        mx = re.search(r"ABS_MT_POSITION_X.*?max\s+(\d+)", block)
        my = re.search(r"ABS_MT_POSITION_Y.*?max\s+(\d+)", block)
        path = block.split(None, 1)[0] if block.split() else ""
        if mx and my and int(mx.group(1)) > 0 and int(my.group(1)) > 0 and path.startswith("/dev/input/event"):
            return path, int(mx.group(1)), int(my.group(1))
    return None


def raw_tap_command(dev: str, x: int, y: int) -> str:
    """Commande shell d'un appui puis d'un relachement (slot 0) sur le peripherique tactile."""
    down = ((3, 47, 0), (3, 57, 4242), (3, 53, int(x)), (3, 54, int(y)), (1, 330, 1), (0, 0, 0))
    up = ((3, 47, 0), (3, 57, 4294967295), (1, 330, 0), (0, 0, 0))
    send = lambda events: "; ".join(f"sendevent {dev} {t} {c} {v}" for t, c, v in events)
    return f"su 0 sh -c '{send(down)}; sleep 0.08; {send(up)}'"


class FastTap:
    """Pilote de fast_tap, qui reste ouvert dans l'emulateur et ecrit sur l'ecran tactile.
    Supporte `taph`/`placeh` (v2+) et les gestes humanises `virtual`/`stroke` (v6+)."""

    HOLD_MS, GAP_MS = 16, 8   # reglages par defaut

    def __init__(self, adb: str, serial: str, device: str) -> None:
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue[str] = queue.Queue()
        self._base = [adb, "-s", serial]
        self._flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.version: int = 2
        self.human_ready: bool = False
        local_sha = hashlib.sha256(FAST_TAP_PATH.read_bytes()).hexdigest()
        if local_sha not in FAST_TAP_ALLOWED_SHA256:
            raise RuntimeError(f"unexpected fast_tap file ({local_sha[:12]})")
        if local_sha not in self._run("shell", f"sha256sum {FAST_TAP_REMOTE}"):
            self._run("push", str(FAST_TAP_PATH), FAST_TAP_REMOTE)
            if local_sha not in self._run("shell", f"chmod 755 {FAST_TAP_REMOTE}; sha256sum {FAST_TAP_REMOTE}"):
                raise RuntimeError("could not copy fast_tap to the emulator")
        self._proc = subprocess.Popen([*self._base, "shell", f"su 0 {FAST_TAP_REMOTE} {device}"],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, creationflags=self._flags)
        threading.Thread(target=self._read, args=(self._proc.stdout,), daemon=True).start()
        if '"ready"' not in self._answer(5.0):
            self.close()
            raise RuntimeError("fast_tap did not start")
        # Interroge la version pour savoir si `virtual` / `stroke` (v6+) est disponible
        try:
            self._proc.stdin.write(b"version\n")
            self._proc.stdin.flush()
            ver_line = self._answer(2.0)
            if '"version"' in ver_line:
                self.version = int(json.loads(ver_line).get("version", 2))
        except Exception:
            self.version = 2

    def enable_human(self, width: int, height: int) -> bool:
        """Active l'ecran tactile virtuel (1:1 pixels ecran) pour les commandes `stroke` (v6+)."""
        if self.version < 6 or self._proc is None or self._proc.poll() is not None:
            return False
        if self.human_ready:
            return True
        if self.send(f"size {int(width)} {int(height)}") and self.send(f"virtual {int(width)} {int(height)}"):
            self.human_ready = True
            return True
        return False

    def _run(self, *args: str) -> str:
        r = subprocess.run([*self._base, *args], capture_output=True, text=True, timeout=15,
                           creationflags=self._flags)
        return r.stdout or ""

    def _read(self, stream) -> None:
        for line in iter(stream.readline, b""):
            self._lines.put(line.decode("utf-8", "replace"))
        self._lines.put("")     # programme termine

    def _answer(self, timeout_s: float) -> str:
        try:
            return self._lines.get(timeout=timeout_s)
        except queue.Empty:
            return ""

    def send(self, command: str) -> bool:
        """True si le geste est parti. False = rien n'a ete touche, l'appelant peut utiliser "input tap"."""
        if self._proc is None or self._proc.poll() is not None:
            self.close()
            return False
        try:
            self._proc.stdin.write((command + "\n").encode("ascii"))
            self._proc.stdin.flush()
        except (OSError, ValueError):
            self.close()
            return False
        answer = self._answer(1.0)
        if '"error"' in answer:
            self.close()
            return False
        if not answer:
            # Geste peut-etre deja fait : ne pas le rejouer, la confirmation par la sonde tranchera.
            print("[TOUCH] fast_tap stopped answering: back to ADB taps", flush=True)
            self.close()
        return True

    def tap(self, x: int, y: int) -> bool:
        return self.send(f"taph {x} {y} {self.HOLD_MS}")

    def place(self, x0: int, y0: int, x1: int, y1: int) -> bool:
        return self.send(f"placeh {x0} {y0} {x1} {y1} {self.GAP_MS} {self.HOLD_MS}")

    def stroke(self, command: str, *, at_us: int | None = None) -> bool:
        if at_us is not None and self.version >= 3:
            command = f"at {int(at_us)} {command}"
        return self.send(command)

    def drag_play(self, start: tuple[int, int], path: list[tuple[float, int, int]]) -> bool:
        """Glisser-deposer continu humanise via `d`/`m`/`u` de fast_tap v6+ (virtual 1:1)."""
        if self._proc is None or self._proc.poll() is not None or not self.human_ready or not path:
            return False
        try:
            self._proc.stdin.write(f"d 0 {int(start[0])} {int(start[1])}\n".encode("ascii"))
            self._proc.stdin.flush()
            last_ms = 0.0
            for t_ms, x, y in path:
                dt = (float(t_ms) - last_ms) / 1000.0
                if dt > 0.0:
                    time.sleep(min(dt, 0.05))
                last_ms = float(t_ms)
                self._proc.stdin.write(f"m 0 {int(x)} {int(y)}\n".encode("ascii"))
                self._proc.stdin.flush()
            time.sleep(0.008)
            self._proc.stdin.write(b"u 0\n")
            self._proc.stdin.flush()
            return self.send("version")
        except (OSError, ValueError):
            self.close()
            return False

    def close(self) -> None:
        proc, self._proc = self._proc, None
        self.human_ready = False
        if proc is None:
            return
        try:
            proc.stdin.write(b"quit\n")
            proc.stdin.close()
            proc.wait(timeout=1.0)
        except Exception:
            proc.kill()


class AdbLost(BridgeError):
    """ADB did not answer: the gesture may not have been made."""


class _LineReader:
    """Reads a process's lines in its own thread, so waiting for one can time out."""

    def __init__(self, stream) -> None:
        self._lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, args=(stream,), daemon=True).start()

    def _read(self, stream) -> None:
        try:
            for line in iter(stream.readline, ""):
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        self._lines.put(None)                 # the process has ended

    def wait_for(self, marker: str, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                line = self._lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise TimeoutError("ADB stopped answering") from None
            if line is None:
                raise BrokenPipeError("the ADB shell was closed")
            if marker in line:
                return


class Touch:
    ADB_TIMEOUT_S = 6.0
    ADB_MAX_FAILURES = 4                      # gestures lost in a row before the match is given up
    ALL_LOST = 3                              # cards lost, none landed: this way of touching does not work

    def __init__(self, adb: str, serial: str, geometry: Geometry, *, dry_run: bool, pause_ms: int = 120) -> None:
        self.adb, self.serial, self.geometry, self.dry_run, self.pause_ms = adb, serial, geometry, dry_run, pause_ms
        self.log: list[dict] = []
        self.last_play = 0.0
        self._shell_proc: subprocess.Popen | None = None
        self._shell_lines: _LineReader | None = None
        self._adb_failures = 0
        self._cmd_seq: int = 0
        self._human = self._init_humanizer()
        self._overlay_trails_buf: list[dict] = []
        self._hover_enabled = os.environ.get("LIGHT_HUMAN_HOVER", "1") != "0"
        self._next_hover_at = time.monotonic() + (self._human.rng.uniform(4.0, 9.0) if self._human is not None else 9999.0)
        try:
            self._human_drag_rate = max(0.0, min(1.0, float(os.environ.get("LIGHT_HUMAN_DRAG_RATE", "0") or 0)))
        except ValueError:
            self._human_drag_rate = 0.0
        # Installe l'accelerateur de gel d'observations (sans effet si deja actif)
        try:
            import fast_freeze
            fast_freeze.install()
        except Exception:
            pass
        # (peripherique, max_x, max_y) du tactile, ou None : raw_tap passe alors par "input tap"
        self._touch_dev: tuple[str, int, int] | None = self._detect_touch_device()
        self._fast: FastTap | None = self._start_fast_tap()
        self._turn_clock = self._start_turn_clock()

    def _start_turn_clock(self):
        """LIGHT_TURN_CLOCK=1 active l'horloge serveur `turn_clock_x86_64` pour caler `at <us>`."""
        if self.dry_run or os.environ.get("LIGHT_TURN_CLOCK", "0") != "1":
            return None
        try:
            import turn_clock
            return turn_clock.TurnClock(self.adb, self.serial, autostart=True)
        except Exception:
            return None

    def _init_humanizer(self):
        """LIGHT_HUMAN_TOUCH=0 desactive l'humanisateur (actif par defaut avec fast_tap v6+)."""
        if os.environ.get("LIGHT_HUMAN_TOUCH", "1") == "0":
            return None
        try:
            import human_touch
            return human_touch.HumanFinger(self.geometry.width, self.geometry.height)
        except Exception:
            return None

    def _card_size(self) -> tuple[float, float]:
        dx = abs(self.geometry.card_point(1)[0] - self.geometry.card_point(0)[0])
        cw = dx * 0.85 if dx > 0 else self.geometry.width * 0.15
        ch = self.geometry.height * 0.065
        return (cw, ch)

    def _tile_size(self) -> tuple[float, float]:
        left = self.geometry.tap_left if self.geometry.tap_left is not None else self.geometry.arena_left
        right = self.geometry.tap_right if self.geometry.tap_right is not None else self.geometry.arena_right
        top = self.geometry.tap_top if self.geometry.tap_top is not None else self.geometry.arena_top
        bottom = self.geometry.tap_bottom if self.geometry.tap_bottom is not None else self.geometry.arena_bottom
        return ((right - left) / 18.0, (bottom - top) / 32.0)

    def _start_fast_tap(self) -> FastTap | None:
        """LIGHT_FAST_TAP=0 desactive fast_tap."""
        if self.dry_run or self._touch_dev is None or os.environ.get("LIGHT_FAST_TAP") == "0":
            return None
        try:
            fast = FastTap(self.adb, self.serial, self._touch_dev[0])
        except Exception as error:
            print(f"[TOUCH] fast_tap unavailable ({error}): using ADB taps", flush=True)
            return None
        if self._human is not None and fast.enable_human(self.geometry.width, self.geometry.height):
            print(f"[TOUCH] fast_tap v{fast.version} ready (humanized strokes ON)", flush=True)
        else:
            print(f"[TOUCH] fast_tap v{fast.version} ready", flush=True)
        return fast

    def note_results(self, confirmed: int, lost: int) -> None:
        """Cards landed and lost in this battle. Null's Royale sometimes ignores the virtual touch screen of the
        humanized touches for a whole battle: when the first cards are all lost, play on the emulator's own screen."""
        if self.dry_run or self._human is None or confirmed or lost < self.ALL_LOST:
            return
        if self._fast is None or not getattr(self._fast, "human_ready", False):
            return
        print(f"[TOUCH] {lost} cards sent and none landed: humanized touches are off until the next PLAY", flush=True)
        self._human = None
        self._fast.close()                    # its virtual touch screen goes away with it
        self._fast = self._start_fast_tap()

    def _device_point(self, x: int, y: int) -> tuple[int, int]:
        _, max_x, max_y = self._touch_dev
        return round(x * max_x / self.geometry.width), round(y * max_y / self.geometry.height)

    def _detect_touch_device(self) -> tuple[str, int, int] | None:
        """Cherche l'ecran tactile de l'emulateur (le numero /dev/input/eventN change d'un PC a l'autre)."""
        if self.dry_run:
            return None
        for prefix in ("", "su 0 "):
            try:
                # stdin: ours carries the orders of the window ("stop", "set"), and "adb shell" would read them away
                out = subprocess.run([self.adb, "-s", self.serial, "shell", prefix + "getevent -lp"], stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, timeout=6,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout or ""
            except Exception:
                continue
            dev = parse_touch_device(out)
            if dev is not None:
                if (dev[1] > dev[2]) != (self.geometry.width > self.geometry.height):
                    break   # axes tournes par rapport a l'ecran : "input tap" est plus sur
                return dev
        print("[AUTO-UI] touch device not found: using plain ADB taps for the menu buttons", flush=True)
        return None

    def _ensure_shell(self) -> subprocess.Popen | None:
        if self.dry_run:
            return None
        if self._shell_proc is not None and self._shell_proc.poll() is None:
            return self._shell_proc
        self._close_shell()
        try:
            self._shell_proc = subprocess.Popen(
                [self.adb, "-s", self.serial, "shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            self._shell_lines = _LineReader(self._shell_proc.stdout)
            return self._shell_proc
        except Exception:
            self._shell_proc = None
            return None

    def close(self) -> None:
        if getattr(self, "_turn_clock", None) is not None:
            self._turn_clock.close()
        if self._fast is not None:
            self._fast.close()
        self._close_shell()

    def _close_shell(self) -> None:
        proc = self._shell_proc
        self._shell_proc = None
        if proc is not None:
            try:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.write("exit\n")
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _adb_shell(self, *args: str) -> None:
        if self.dry_run:
            return
        cmd_str = " ".join(args)
        proc = self._ensure_shell()
        if proc is not None and proc.stdin is not None and proc.stdout is not None:
            self._cmd_seq += 1
            marker = f"__LIGHT_OK_{self._cmd_seq}__"
            try:
                proc.stdin.write(f"{cmd_str}; echo {marker}\n")
                proc.stdin.flush()
                self._shell_lines.wait_for(marker, self.ADB_TIMEOUT_S)
                self._adb_failures = 0
                return
            except TimeoutError as error:
                # The gesture may have been made: never replay it, the probe will tell.
                self._close_shell()
                raise self._adb_lost(error) from error
            except Exception:
                self._close_shell()
        # Repli securise si le shell persistant a ete interrompu
        try:
            subprocess.run([self.adb, "-s", self.serial, "shell", *args], stdin=subprocess.DEVNULL,
                           check=True, timeout=self.ADB_TIMEOUT_S,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as error:
            raise self._adb_lost(error) from error
        self._adb_failures = 0

    def _adb_lost(self, error: BaseException) -> AdbLost:
        self._adb_failures += 1
        return AdbLost(f"ADB does not answer ({type(error).__name__})")

    def _lost_gesture(self, error: AdbLost) -> dict:
        """A gesture lost during a battle: go on, unless ADB is really gone."""
        print(f"[TOUCH] {error}: gesture lost ({self._adb_failures}/{self.ADB_MAX_FAILURES})", flush=True)
        if self._adb_failures >= self.ADB_MAX_FAILURES:
            raise error
        record = {"mode": "adb_failed", "failed": True, "dry_run": False}
        self.last_play = time.monotonic()
        self.log.append(record)
        return record

    def tap(self, x: int, y: int) -> None:
        if self._fast is not None:
            if getattr(self._fast, "human_ready", False) and self._human is not None:
                import human_touch
                cmd = human_touch.format_stroke_command(self._human.button((x, y)))
                if self._fast.stroke(cmd):
                    return
            elif self._fast.tap(*self._device_point(x, y)):
                return
        self._adb_shell("input", "tap", str(x), str(y))

    def raw_tap(self, x: int, y: int) -> None:
        """Tap par evenements du tactile ("input tap" est muet sur certains ecrans de menu).
        Les commandes sont envoyees directement : aucun script a installer dans l'emulateur.

        With humanized touches the battle is played on the virtual touch screen of fast_tap. After it, Null's Royale
        ignored the taps sent on the emulator's own touch screen (2026-12-27: 1 Play Again out of 11, against 188 out
        of 191 without humanized touches). So a menu is tapped with the finger that played the battle. When the same
        button has to be tapped again, the other screen is tried, then this one again."""
        now = time.monotonic()
        last_point, last_at, last_human = getattr(self, "_last_menu_tap", (None, 0.0, False))
        human = not (last_human and last_point == (int(x), int(y)) and now - last_at < 12.0)
        self._last_menu_tap = ((int(x), int(y)), now, human)
        if (human and self._human is not None and self._fast is not None
                and getattr(self._fast, "human_ready", False)):
            import human_touch
            if self._fast.stroke(human_touch.format_stroke_command(self._human.button((x, y)))):
                return
        if self._touch_dev is None:
            self.tap(int(x), int(y))
            return
        self._adb_shell(raw_tap_command(self._touch_dev[0], *self._device_point(x, y)))

    def tap_once(self, x: int, y: int) -> None:
        """raw_tap for a button that costs gems: once sent, it is never sent again another way."""
        if self.dry_run:
            return
        if self._human is not None and self._fast is not None and getattr(self._fast, "human_ready", False):
            import human_touch
            if self._fast.stroke(human_touch.format_stroke_command(self._human.button((x, y)))):
                return                          # False: nothing was touched
        command = (raw_tap_command(self._touch_dev[0], *self._device_point(x, y)) if self._touch_dev is not None
                   else f"input tap {int(x)} {int(y)}")
        try:
            subprocess.run([self.adb, "-s", self.serial, "shell", command], stdin=subprocess.DEVNULL, timeout=self.ADB_TIMEOUT_S,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as error:
            raise self._adb_lost(error) from error

    def swipe(self, x0: int, y0: int, x1: int, y1: int, duration_ms: int = 240) -> None:
        self._adb_shell("input", "swipe", str(x0), str(y0), str(x1), str(y1), str(duration_ms))

    def _emit_touch_overlay(
        self,
        mode: str,
        card: tuple[int, int] | None,
        arena: tuple[int, int] | None,
        strokes: list | None = None,
    ) -> None:
        """Ecrit les derniers gestes tactiles dans overlay_touch.json si l'option visuelle est active."""
        try:
            flag = HERE / "overlay_trails.flag"
            if not flag.exists():
                return
            pts: list[list[int]] = []
            if strokes:
                for st in strokes:
                    for p in st:
                        pts.append([int(p[1]), int(p[2]), int(p[3]), int(p[4])])
            elif card and arena:
                pts = [[int(card[0]), int(card[1]), 140, 80], [int(arena[0]), int(arena[1]), 140, 80]]
            elif arena:
                pts = [[int(arena[0]), int(arena[1]), 140, 80]]
            now = time.time()
            self._overlay_trails_buf.append({
                "t": now,
                "w": int(self.geometry.width),
                "h": int(self.geometry.height),
                "mode": mode,
                "card": list(card) if card else None,
                "arena": list(arena) if arena else None,
                "points": pts,
            })
            # Garde uniquement les gestes recents (< 4 s, max 8)
            self._overlay_trails_buf = [g for g in self._overlay_trails_buf[-8:] if now - g["t"] <= 4.0]
            out_path = HERE / "overlay_touch.json"
            tmp = out_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"t": now, "gestures": self._overlay_trails_buf}), "utf-8")
            os.replace(tmp, out_path)
        except Exception:
            pass

    def play(self, owner: int, hand_index: int, col: int, row: int, *, use_swipe: bool = True,
             offset: tuple[float, float] | None = None) -> dict:
        try:
            return self._play(owner, hand_index, col, row, use_swipe=use_swipe, offset=offset)
        except AdbLost as error:
            return self._lost_gesture(error)

    def _play(self, owner: int, hand_index: int, col: int, row: int, *, use_swipe: bool = True,
              offset: tuple[float, float] | None = None) -> dict:
        card = self.geometry.card_point(hand_index)
        arena = self.geometry.arena_point(col, row, owner, offset)
        record = {"card": card, "arena": arena, "hand_index": hand_index, "cell": (col, row),
                  "dry_run": self.dry_run, "mode": ("swipe" if use_swipe else "tap")}
        used_strokes = None
        if not self.dry_run:
            if use_swipe:
                self.swipe(card[0], card[1], arena[0], arena[1], 220)
            elif self._fast is not None and getattr(self._fast, "human_ready", False) and self._human is not None:
                import human_touch
                use_curved_drag = (
                    self._human_drag_rate > 0.0
                    and self._human.rng.random() < self._human_drag_rate
                )
                if use_curved_drag:
                    strokes = self._human.drag_stroke(
                        card, arena, self._card_size(), self._tile_size(),
                        self._human.rng.uniform(135.0, 210.0),
                    )
                    ok = self._fast.stroke(human_touch.format_stroke_command(strokes))
                    if ok:
                        record["mode"] = "fast_tap_human_drag"
                        used_strokes = strokes
                else:
                    strokes = self._human.play(card, arena, self._card_size(), self._tile_size())
                    ok = self._fast.stroke(human_touch.format_stroke_command(strokes))
                    if ok:
                        record["mode"] = "fast_tap_human"
                        used_strokes = strokes
                if not ok:
                    self._adb_shell(
                        f"input tap {card[0]} {card[1]} && sleep {self.pause_ms / 1000.0:.3f} && input tap {arena[0]} {arena[1]}"
                    )
            elif self._fast is not None and self._fast.place(*self._device_point(*card), *self._device_point(*arena)):
                record["mode"] = "fast_tap"
            else:
                # Double-tap en une seule ligne sur le shell ADB persistant (0 spawn adb.exe).
                self._adb_shell(
                    f"input tap {card[0]} {card[1]} && sleep {self.pause_ms / 1000.0:.3f} && input tap {arena[0]} {arena[1]}"
                )
            self.last_play = time.monotonic()
            self._emit_touch_overlay(record["mode"], card, arena, used_strokes)
        self.log.append(record)
        return record

    def maybe_hover(self) -> bool:
        """Touche discretement une carte en main pendant un temps mort."""
        if (
            self.dry_run
            or not self._hover_enabled
            or self._human is None
            or self._fast is None
            or not getattr(self._fast, "human_ready", False)
        ):
            return False
        now = time.monotonic()
        if now < self._next_hover_at or (now - self.last_play) < 2.2:
            return False
        self._next_hover_at = now + self._human.rng.uniform(5.0, 12.0)
        slot = self._human.rng.randint(0, 3)
        card = self.geometry.card_point(slot)
        import human_touch
        strokes = self._human.hover(card, self._card_size())
        if self._fast.stroke(human_touch.format_stroke_command(strokes)):
            self._emit_touch_overlay("fast_tap_hover", card, None, strokes)
            return True
        return False

    def activate_ability(self, source_entity: int | None = None, slot: int = 1) -> dict:
        pt = self.geometry.ability_point(slot)
        record = {"ability": pt, "slot": slot, "source_entity": source_entity,
                  "dry_run": self.dry_run, "mode": "tap"}
        if not self.dry_run:
            try:
                self.tap(pt[0], pt[1])
            except AdbLost as error:
                return self._lost_gesture(error)
            self.last_play = time.monotonic()
        self.log.append(record)
        return record


# ---------------------------------------------------------------- suivi etat combat
@dataclass
class TrackedPendingAction:
    owner: int
    hand_slot: int
    card_id: int
    cost: float
    col: int
    row: int
    requested_tick: int
    created_monotonic: float
    pre_elixir: float
    pre_object_ids: frozenset[int]
    timeout_s: float = 1.0
    shared: float = 0.0          # elixir spent meanwhile by our other plays and abilities
    overlap: bool = False        # another of our plays was on its way at the same time
    execute_tick: int | None = None                 # when the model wanted the tap (requested_tick + its own delay)
    offset: tuple[float, float] | None = None       # where inside the cell


def _same_card(object_card: int, card: int) -> bool:
    """L'objet vient de cette carte, meme en evolution (13xxxxxx) ou en heros (203xxxxxx).

    Les fins de numero ne suffisent pas : Chevalier 26000000, Canon 27000000 et Boule de feu 28000000."""
    if object_card // 1_000_000 not in (13, 203):
        return object_card == card
    from name_maps import EVOLVED_BUILDINGS
    if object_card in EVOLVED_BUILDINGS:
        return EVOLVED_BUILDINGS[object_card] == card
    return object_card % 1_000_000 == card % 1_000_000


class GamePace:
    """Does MuMu keep up? Measured on 672 cards without root: 0 or 1 lost per battle when the game runs at its speed,
    2 to 6 when it is slow in 3 % of the decisions or more (the PC is busy). The touches then arrive too late."""
    SLOW, SHARE, ENOUGH = 0.8, 0.03, 200

    def __init__(self) -> None:
        self._last: deque = deque()
        self.seen = self.slow = 0
        self._told = False

    def add(self, tick: int, now: float) -> bool:
        """One look at the game. True once per battle: the player should know."""
        self._last.append((tick, now))
        while now - self._last[0][1] > 1.2:
            self._last.popleft()
        spent = now - self._last[0][1]
        if spent > 0.6:
            self.seen += 1
            self.slow += (tick - self._last[0][0]) * TICK_MS / 1000.0 / spent < self.SLOW
        if self._told or self.seen < self.ENOUGH or self.slow < self.SHARE * self.seen:
            return False
        self._told = True
        return True


class PendingActionTracker:
    """Suit les poses en attente de confirmation, calcule effective_elixir et bloque
    temporairement (1 s) les emplacements dont le geste a echoue."""

    def __init__(self, *, block_duration_s: float = 1.0, owner: int | None = None) -> None:
        self.block_duration_s = block_duration_s
        self.owner = owner
        self.pending: list[TrackedPendingAction] = []
        self.blocked_slots: dict[int, float] = {}
        self.blocked_cells: dict[tuple[int, int], float] = {}
        self.confirmed_count: int = 0
        self.expired_count: int = 0
        self.lost: list[TrackedPendingAction] = []      # cards that never landed
        self.landed: list[dict] = []      # where our troops and buildings appeared, against the tile asked
        self.ability_blocked: dict[int, float] = {}
        self.ability_spend: list[tuple[float, float, float]] = []   # (until, cost, elixir before the tap)
        # Echecs repetes sur une meme zone : blocage de plus en plus long (3 s, 6 s, 12 s... max 30 s),
        # sinon le modele retape sans fin une case injouable (ex. derriere le Roi sur Null's Royale).
        self.cell_failures: dict[tuple[int, int], int] = {}

    def _block_failed_cell(self, col: int, row: int, t: float) -> None:
        n = self.cell_failures.get((col, row), 0) + 1
        for dc in (-1, 0, 1):
            key = (col + dc, row)
            self.cell_failures[key] = max(self.cell_failures.get(key, 0), n if dc == 0 else n - 1)
        dur = min(30.0, max(3.0, self.block_duration_s) * (2 ** (n - 1)))
        for dc in (-1, 0, 1):
            if 0 <= col + dc < 18:
                key = (col + dc, row)
                self.blocked_cells[key] = max(self.blocked_cells.get(key, 0.0), t + (dur if dc == 0 else dur / 2))

    def block_ability(self, source_entity: int, *, seconds: float = 1.5, now: float | None = None) -> None:
        """Le bouton de capacite vient d'etre touche : on ne le re-propose pas tant qu'il se resout."""
        self.ability_blocked[int(source_entity)] = (time.monotonic() if now is None else now) + seconds

    def is_ability_blocked(self, source_entity: int, *, now: float | None = None) -> bool:
        exp = self.ability_blocked.get(int(source_entity))
        if exp is None:
            return False
        if (time.monotonic() if now is None else now) >= exp:
            del self.ability_blocked[int(source_entity)]
            return False
        return True

    def register(
        self,
        *,
        owner: int,
        hand_slot: int,
        card_id: int,
        cost: float,
        col: int,
        row: int,
        tick: int,
        pre_elixir: float,
        pre_object_ids: frozenset[int],
        now: float | None = None,
        timeout_s: float = 2.2,
        execute_tick: int | None = None,
        offset: tuple[float, float] | None = None,
    ) -> TrackedPendingAction:
        entry = TrackedPendingAction(
            owner=owner, hand_slot=hand_slot, card_id=card_id, cost=float(cost),
            col=col, row=row, requested_tick=tick,
            created_monotonic=(time.monotonic() if now is None else now),
            pre_elixir=pre_elixir, pre_object_ids=pre_object_ids,
            timeout_s=timeout_s, execute_tick=execute_tick, offset=offset,
        )
        entry.shared = sum(spent for until, spent, _ in self.ability_spend if entry.created_monotonic < until)
        if self.pending:
            entry.overlap = True
            for other in self.pending:
                other.overlap = True
        self.pending.append(entry)
        return entry

    def spend_ability(self, cost: float, elixir: float, *, now: float | None = None) -> None:
        """An ability was just tapped: its elixir is taken a moment later, it must not be spent twice."""
        if cost > 0:
            t = time.monotonic() if now is None else now
            # two abilities at once need two payments: the second one starts from what the first will leave
            before = min([float(elixir)] + [e - c for until, c, e in self.ability_spend if t < until])
            self.ability_spend.append((t + 2.2, float(cost), before))
            for p in self.pending:
                p.shared += float(cost)

    def mark_failed(self, hand_slot: int, col: int, row: int, *, now: float | None = None) -> None:
        ts = (time.monotonic() if now is None else now) + self.block_duration_s
        self.blocked_slots[hand_slot] = ts
        self.blocked_cells[(col, row)] = ts

    def is_slot_blocked(self, hand_slot: int, *, now: float | None = None) -> bool:
        if any(p.hand_slot == hand_slot for p in self.pending):
            return True
        t = time.monotonic() if now is None else now
        exp = self.blocked_slots.get(hand_slot)
        if exp is None:
            return False
        if t >= exp:
            del self.blocked_slots[hand_slot]
            return False
        return True

    def is_cell_blocked(self, col: int, row: int, *, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        exp = self.blocked_cells.get((col, row))
        if exp is None:
            return False
        if t >= exp:
            del self.blocked_cells[(col, row)]
            return False
        return True

    def is_confirmed(self, entry: TrackedPendingAction, raw: dict) -> bool:
        try:
            me = _owner_of(raw, entry.owner)
        except BridgeError:
            return False
        return self._card_left(entry, me) or self._seen_on_board(entry, me, raw)

    @staticmethod
    def _card_left(entry: TrackedPendingAction, me: dict) -> bool:
        """The slot holds another card: proof of this very play."""
        hand = me.get("hand") or ()
        for h in hand:
            if int(h.get("handIndex", -1)) == entry.hand_slot:
                return int(h.get("cardId", -1)) != entry.card_id
        return len(hand) == 3                 # only this slot is empty: the next card has not arrived yet

    @staticmethod
    def _seen_on_board(entry: TrackedPendingAction, me: dict, raw: dict) -> bool:
        """Elixir spent or this card's own unit. What another play or a unit's shots bring does not count."""
        spent = entry.pre_elixir - float(me.get("elixir") or 0.0)
        if spent >= entry.shared + max(0.3, entry.cost - 1.1):
            # two plays at once and one price paid: the card still shown in its slot was not played
            if not entry.overlap or spent >= entry.shared + entry.cost - 0.3:
                return True
        for obj in raw.get("objects") or ():
            if int(obj.get("owner", -1)) == entry.owner:
                oid = int(obj.get("nativeObjectId", 0))
                if oid <= 0 or oid in entry.pre_object_ids:
                    continue
                # Les tirs (Mousquetaire, tours) et les unites d'une autre pose ne prouvent rien.
                if not _same_card(int(obj.get("cardId", -1)), int(entry.card_id)):
                    continue
                land = obj.get("landTick")
                if land is not None:          # l'objet dit quand il est arrive : apres ce toucher, ou pas
                    if int(land) > entry.requested_tick + 5:
                        return True
                elif str(obj.get("kind") or "") != "projectile" and (
                        str(obj.get("kind") or "") != "spell" or entry.card_id // 1_000_000 == 28):
                    return True               # Rootless : un tir de heros y est note "spell"
        return False

    @staticmethod
    def _on_its_way(entry: TrackedPendingAction, raw: dict) -> bool:
        """The game has taken this play and the card has not landed yet: a slow touch, not a refused one."""
        for c in raw.get("commands") or ():
            if (int(c.get("owner", -1)) == entry.owner and c.get("kind") == "play"
                    and int(c.get("tapTick") or 0) >= entry.requested_tick - 1
                    and any(_same_card(int(c.get(k) or 0), int(entry.card_id))
                            for k in ("cardId", "commandCardId", "deckCardId"))):
                return True
        return False

    def _confirmation_tests(self, raw):
        return self._card_left, lambda e, me: self._seen_on_board(e, me, raw)

    def reconcile(self, raw: dict, *, now: float | None = None) -> list[TrackedPendingAction]:
        t = time.monotonic() if now is None else now
        confirmed: list[TrackedPendingAction] = []
        # First the sure proofs, then the others, oldest first: one play's elixir must not confirm the next one.
        for proof in self._confirmation_tests(raw):
            for entry in list(self.pending):
                try:
                    if not proof(entry, _owner_of(raw, entry.owner)):
                        continue
                except BridgeError:
                    continue
                confirmed.append(entry)
                self._note_landing(entry, raw)
                self.pending = [p for p in self.pending if p is not entry]
                for other in self.pending:
                    other.shared += entry.cost
                # the price of this card is not the price of the ability tapped at the same time
                self.ability_spend = [(until, cost, before - entry.cost) for until, cost, before in self.ability_spend]
                self.confirmed_count += 1
                self.cell_failures.pop((entry.col, entry.row), None)
        still_pending: list[TrackedPendingAction] = []
        for entry in self.pending:
            age = t - entry.created_monotonic
            tick = raw.get("tick")                 # MuMu can lag: the game needs its own time to take the card
            played = (int(tick) - entry.requested_tick) / 20 if tick is not None else age
            if age < entry.timeout_s or (played < entry.timeout_s and age < entry.timeout_s + 3.0) or (age < entry.timeout_s + 2.0 and self._on_its_way(entry, raw)):
                still_pending.append(entry)
            else:
                self.expired_count += 1
                self.lost.append(entry)
                # Bloque temporairement la case en echec pour eviter de boucler sur une case non cliquable.
                self._block_failed_cell(entry.col, entry.row, t)
        self.pending = still_pending
        if self.ability_spend:
            elixir = max((float(p.get("elixir") or 0.0) for p in raw.get("players") or ()
                          if self.owner is not None and int(p.get("owner", -1)) == self.owner and p.get("elixir") is not None), default=None)
            self.ability_spend = [(until, cost, before) for until, cost, before in self.ability_spend
                                  if t < until and (elixir is None or elixir > before - cost + 0.6)]
        return confirmed

    def _note_landing(self, entry: TrackedPendingAction, raw: dict) -> None:
        """The card leaves the hand on the tick its unit appears: compare that spot with the tile asked."""
        if entry.card_id // 1_000_000 not in (26, 27):
            return                            # a spell moves: its first position says nothing
        try:
            new = [o for o in raw.get("objects") or ()
                   if int(o.get("owner", -1)) == entry.owner and str(o.get("kind") or "") not in ("projectile", "spell")
                   and int(o.get("nativeObjectId", 0)) not in entry.pre_object_ids
                   and _same_card(int(o.get("cardId", -1)), int(entry.card_id))]
            if not new:
                return
            ox, oy = entry.offset or (0.0, 0.0)
            dx = sum(float(o["x"]) for o in new) / len(new) / 1000.0 - (entry.col + 0.5 + ox)
            dy = sum(float(o["y"]) for o in new) / len(new) / 1000.0 - (entry.row + 0.5 + oy)
            self.landed.append({"card": int(entry.card_id), "cell": [entry.col, entry.row],
                                "dx": round(dx, 2), "dy": round(dy, 2)})
        except (KeyError, TypeError, ValueError):
            pass                              # a measurement must never stop a match

    @property
    def reserved_elixir(self) -> float:
        return sum(p.cost for p in self.pending) + sum(cost for _, cost, _ in self.ability_spend)

    @property
    def decision_ready(self) -> bool:
        return len(self.pending) == 0

    def to_contracts(self) -> tuple:
        from native_runner.contracts import ActionKind, ActionV1, PendingActionV1, TargetKind

        out = []
        for p in self.pending:
            out.append(PendingActionV1(
                action=ActionV1(
                    owner=p.owner,
                    kind=ActionKind.PLAY_CARD,
                    hand_slot=p.hand_slot,
                    card_id=(int(p.card_id) if int(p.card_id or 0) > 0 else None),
                    target_kind=TargetKind.GRID,
                    target_grid=(p.col, p.row),
                ),
                requested_tick=p.requested_tick,
                expected_execution_tick=(p.requested_tick if p.execute_tick is None else p.execute_tick)
                + COMMAND_DELAY_TICKS,
                status="queued",
            ))
        return tuple(out)


class GolemPendingActionTracker(PendingActionTracker):
    """Record the public evidence for each card. Other policies use the stock tracker."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.evidence = []
        self.gaps = []
        self.previous_decision = None

    @staticmethod
    def _base(card):
        from golemsmash_adapter import S90_FORM_TO_BASE
        from name_maps import EVOLVED_BUILDINGS
        card = int(card or 0)
        return S90_FORM_TO_BASE.get(card, EVOLVED_BUILDINGS.get(card, card))

    @staticmethod
    def _slot(entry, me):
        return next((int(h.get("cardId") or 0) for h in me.get("hand") or ()
                     if h.get("handIndex") == entry.hand_slot), None)

    @classmethod
    def _card_left(cls, entry, me):
        before, after = cls._base(entry.card_id), cls._base(cls._slot(entry, me))
        return (before // 1_000_000 in (26, 27, 28)
                and after // 1_000_000 in (26, 27, 28) and before != after)

    @classmethod
    def _spawn(cls, entry, raw):
        from golemsmash_adapter import _tables
        card = cls._base(entry.card_id)
        if card <= 0:
            return None
        for obj in raw.get("objects") or ():
            if obj.get("owner") != entry.owner or cls._base(obj.get("cardId")) != card:
                continue
            oid = int(obj.get("nativeObjectId") or 0)
            if oid <= 0 or oid in entry.pre_object_ids:
                continue
            kind = str(obj.get("kind") or "").lower()
            if kind in ("spell", "projectile"):
                if card // 1_000_000 != 28:
                    continue    # a troop's shot cannot prove a new deployment
            elif kind not in ("troop", "building"):
                continue
            # Card ownership is inherited by summons, death spawns and hit effects.
            # For ambiguous/unnamed objects wait for a slot change or actual debit.
            primary = _tables()["primary"].get(card)
            name = obj.get("name")
            if name == "electro_dragon_ev1":
                name = "ElectroDragon_EV1"
            if not primary or name not in primary:
                continue
            land = obj.get("landTick")
            if land is None or int(land) > entry.requested_tick + 5:
                return oid
        return None

    @staticmethod
    def _paid(entry, me):
        if entry.cost <= 0 or me.get("elixir") is None or not 0 <= float(me["elixir"]) <= 10:
            return False
        spent = entry.pre_elixir - float(me["elixir"]) - entry.shared
        tolerance = 0.3 if entry.overlap else 1.1
        return spent >= max(0.3, entry.cost - tolerance)

    @classmethod
    def _seen_on_board(cls, entry, me, raw):
        return cls._spawn(entry, raw) is not None or cls._paid(entry, me)

    @classmethod
    def _on_its_way(cls, entry, raw):
        card = cls._base(entry.card_id)
        return card > 0 and any(
            c.get("owner") == entry.owner and c.get("kind") == "play"
            and int(c.get("tapTick") or 0) >= entry.requested_tick - 1
            and any(cls._base(c.get(k)) == card for k in ("cardId", "commandCardId", "deckCardId"))
            for c in raw.get("commands") or ())

    def _record_proof(self, entry, me, raw, reason):
        self.evidence.append({
            "requested_tick": entry.requested_tick, "observed_tick": raw.get("tick"),
            "slot": entry.hand_slot, "card_id": entry.card_id, "cost": entry.cost,
            "slot_after": self._slot(entry, me), "spawn_id": self._spawn(entry, raw),
            "elixir_before": entry.pre_elixir, "elixir_after": me.get("elixir"),
            "other_spend": entry.shared, "proof": reason,
        })

    def _confirmation_tests(self, raw):
        # Match all card-specific proofs before attributing any shared balance drop.
        def test(predicate, reason):
            def check(entry, me):
                if not predicate(entry, me):
                    return False
                self._record_proof(entry, me, raw, reason)
                return True
            return check
        return (test(self._card_left, "slot"), test(lambda e, m: self._spawn(e, raw), "spawn"),
                test(self._paid, "debit"))

    def reconcile(self, raw, *, now=None):
        before = tuple(self.pending)
        confirmed = super().reconcile(raw, now=now)
        for entry in before:
            if entry not in confirmed and entry not in self.pending:
                me = next((p for p in raw.get("players") or () if p.get("owner") == entry.owner), {})
                self._record_proof(entry, me, raw, "timeout")
        return confirmed

    def note_decision(self, tick):
        if self.previous_decision is not None and tick - self.previous_decision >= 20:
            self.gaps.append([self.previous_decision, tick])
        self.previous_decision = tick

    def quality(self, result):
        reasons = []
        if not result.get("terminated") or result.get("won") is None:
            reasons.append("incomplete_outcome")
        if result.get("crowns") == [0, 0] and 0 <= result.get("final_tick", -1) < 3600:
            reasons.append("early_scoreless_end")
        return {"schema": 1, "decision_gaps_20_ticks": self.gaps, "outcome_review": reasons,
                "cards": self.evidence, "pending_at_end": [
                    {"requested_tick": e.requested_tick, "card_id": e.card_id, "slot": e.hand_slot}
                    for e in self.pending]}


class OpponentDeckTracker:
    """Remplace progressivement le deck adverse factice par les cartes reellement observees."""

    def __init__(self, opponent_owner: int, initial_deck: tuple[int, ...] | None = None) -> None:
        self.opponent_owner = opponent_owner
        self.placeholder = tuple(range(26000000, 26000008))
        self.observed: list[int] = []
        if initial_deck and len(initial_deck) == 8 and tuple(initial_deck) != self.placeholder:
            self.observed = list(initial_deck)

    def update(self, raw: dict) -> tuple[int, ...]:
        for player in raw.get("players") or ():
            if int(player.get("owner", -1)) == self.opponent_owner:
                for entry in player.get("deck") or ():
                    cid = int(entry.get("cardId", 0))
                    self._record(cid)
                for entry in player.get("hand") or ():
                    cid = int(entry.get("cardId", 0))
                    self._record(cid)
        for obj in raw.get("objects") or ():
            if int(obj.get("owner", -1)) == self.opponent_owner:
                cid = int(obj.get("cardId", -1))
                # Exclut les tours (5000000+) et les identifiants invalides (-1/0)
                if cid >= 26000000:
                    self._record(cid)
        return self.deck

    def _record(self, card_id: int) -> None:
        if card_id // 1_000_000 in (13, 203):  # une evolution ou un heros est la meme carte du deck
            try:
                from live_view import base_card
                from name_maps import _tables
                card_id = base_card(card_id, {int(c) for c in _tables()["card_name"]}) or card_id
            except Exception:
                pass
        if card_id > 0 and card_id not in self.observed and len(self.observed) < 8:
            self.observed.append(card_id)

    @property
    def deck(self) -> tuple[int, ...]:
        result = list(self.observed)
        for fallback in self.placeholder:
            if len(result) >= 8:
                break
            if fallback not in result:
                result.append(fallback)
        return tuple(result[:8])


class EventTracker:
    """Genere un anneau d'EventV1 par difference entre observations consecutives."""

    def __init__(self, *, max_events: int = 32, window_ticks: int = 40) -> None:
        self.ring: deque = deque(maxlen=max_events)
        self.window_ticks = window_ticks
        self._prev_objects: dict[int, dict] = {}
        self._prev_tick: int | None = None
        self._birth_tick: dict[int, int] = {}
        self.velocities: dict[int, tuple[float, float]] = {}
        self._prev_hand: dict[int, dict[int, int]] = {}
        self._prev_king_activated: dict[int, bool] = {}
        self._prev_tower_target: dict[int, int | None] = {}
        self._prev_entity_target: dict[int, int | None] = {}

    def birth_tick(self, entity_id: int, default_tick: int) -> int:
        return self._birth_tick.get(entity_id, default_tick)

    def update_rich(self, tick: int, towers: list, entities: list) -> tuple:
        """Genere les evenements riches (tower_activate, tower_aggro_change,
        target_acquire/change/lose) a partir des etats construits."""
        from native_runner.contracts import EventV1

        seen_towers: set[int] = set()
        for t in towers:
            tid = int(t.entity_id)
            seen_towers.add(tid)
            if t.tower_kind == "king":
                act = "activated" in t.status
                prev_act = self._prev_king_activated.get(tid)
                if prev_act is False and act:
                    self.ring.append(EventV1(
                        tick=tick,
                        event_type="tower_activate",
                        owner=t.owner,
                        entity_id=tid,
                        card_id=None,
                        position=t.position,
                        data={"kind": "tower-king"},
                    ))
                self._prev_king_activated[tid] = act
            if tid in self._prev_tower_target and self._prev_tower_target[tid] != t.visible_target:
                self.ring.append(EventV1(
                    tick=tick,
                    event_type="tower_aggro_change",
                    owner=t.owner,
                    entity_id=tid,
                    card_id=None,
                    position=t.position,
                    data={"kind": t.tower_kind, "target_entity": t.visible_target},
                ))
            self._prev_tower_target[tid] = t.visible_target

        seen_entities: set[int] = set()
        for e in entities:
            eid = int(e.entity_id)
            seen_entities.add(eid)
            if eid in self._prev_entity_target:
                prev_tgt = self._prev_entity_target[eid]
                cur_tgt = e.visible_target
                if prev_tgt != cur_tgt:
                    if prev_tgt is None and cur_tgt is not None:
                        ev_type = "target_acquire"
                    elif prev_tgt is not None and cur_tgt is None:
                        ev_type = "target_lose"
                    else:
                        ev_type = "target_change"
                    self.ring.append(EventV1(
                        tick=tick,
                        event_type=ev_type,
                        owner=e.owner,
                        entity_id=eid,
                        card_id=e.card_id,
                        position=e.position,
                        data={"kind": e.entity_kind, "target_entity": cur_tgt},
                    ))
            self._prev_entity_target[eid] = e.visible_target

        # Purge des entites disparues
        for dead in list(self._prev_entity_target):
            if dead not in seen_entities:
                del self._prev_entity_target[dead]

        cutoff = tick - self.window_ticks
        return tuple(ev for ev in self.ring if ev.tick >= cutoff)

    def update(self, raw: dict) -> tuple:
        from native_runner.contracts import EventV1

        tick = int(raw.get("tick") or 0)
        dt = (tick - self._prev_tick) if (self._prev_tick is not None and tick > self._prev_tick) else 0
        curr_objects: dict[int, dict] = {}
        new_velocities: dict[int, tuple[float, float]] = {}
        for item in raw.get("objects") or ():
            oid = int(item.get("nativeObjectId", 0))
            if oid > 0:
                curr_objects[oid] = item
                if oid not in self._birth_tick:
                    self._birth_tick[oid] = tick
                prev = self._prev_objects.get(oid)
                if prev is not None and dt > 0:
                    vx = (float(item.get("x", 0)) - float(prev.get("x", 0))) / float(dt)
                    vy = (float(item.get("y", 0)) - float(prev.get("y", 0))) / float(dt)
                    new_velocities[oid] = (vx, vy)
                elif oid in self.velocities:
                    new_velocities[oid] = self.velocities[oid]
        self.velocities = new_velocities

        if self._prev_objects:
            for oid, item in curr_objects.items():
                if oid not in self._prev_objects:
                    pos = (float(item.get("x", 0)), float(item.get("y", 0)))
                    cid = int(item.get("cardId", -1))
                    kind = str(item.get("kind") or "unknown")
                    ev_type = (
                        "projectile_spawn" if kind == "projectile"
                        else ("area_create" if kind in ("spell", "effect") else "spawn")
                    )
                    self.ring.append(EventV1(
                        tick=tick,
                        event_type=ev_type,
                        owner=(int(item["owner"]) if item.get("owner") is not None else None),
                        entity_id=oid,
                        card_id=(cid if cid > 0 else None),
                        position=pos,
                        data={"kind": kind},
                    ))
                else:
                    old = self._prev_objects[oid]
                    pos = (float(item.get("x", 0)), float(item.get("y", 0)))
                    kind = str(item.get("kind") or "unknown")
                    item_owner = int(item["owner"]) if item.get("owner") is not None else None
                    is_tower = _tower_kind(item) is not None
                    old_hp = old.get("hp")
                    cur_hp = item.get("hp")
                    if old_hp is not None and cur_hp is not None:
                        dhp = float(old_hp) - float(cur_hp)
                        if dhp > 0.0:
                            self.ring.append(EventV1(
                                tick=tick,
                                event_type=("tower_damage" if is_tower else "damage"),
                                owner=item_owner,
                                entity_id=oid,
                                card_id=None,
                                position=pos,
                                data={"kind": kind, "amount": dhp},
                            ))
                        elif dhp < 0.0 and not is_tower:
                            self.ring.append(EventV1(
                                tick=tick,
                                event_type="heal",
                                owner=item_owner,
                                entity_id=oid,
                                card_id=None,
                                position=pos,
                                data={"kind": kind, "amount": -dhp},
                            ))
                    old_sh = old.get("shield")
                    cur_sh = item.get("shield")
                    if old_sh is not None and cur_sh is not None:
                        dsh = float(old_sh) - float(cur_sh)
                        if dsh > 0.0:
                            self.ring.append(EventV1(
                                tick=tick,
                                event_type=("shield_break" if float(cur_sh) <= 0.0 else "shield_damage"),
                                owner=item_owner,
                                entity_id=oid,
                                card_id=None,
                                position=pos,
                                data={"kind": kind, "amount": dsh},
                            ))
            for oid, old in self._prev_objects.items():
                if oid not in curr_objects:
                    pos = (float(old.get("x", 0)), float(old.get("y", 0)))
                    kind = str(old.get("kind") or "unknown")
                    if _tower_kind(old) is not None:
                        ev_type = "tower_destroyed"
                    elif kind == "projectile":
                        ev_type = "projectile_expire"
                    elif kind in ("spell", "effect"):
                        ev_type = "area_expire"
                    else:
                        ev_type = "death"
                    cid = int(old.get("cardId", -1))
                    self.ring.append(EventV1(
                        tick=tick,
                        event_type=ev_type,
                        owner=(int(old["owner"]) if old.get("owner") is not None else None),
                        entity_id=oid,
                        card_id=(cid if cid > 0 else None),
                        position=pos,
                        data={"kind": kind},
                    ))

        self._prev_objects = curr_objects
        self._prev_tick = tick
        cutoff = tick - self.window_ticks
        return tuple(ev for ev in self.ring if ev.tick >= cutoff)


# ---------------------------------------------------------------- observe -> ObservationV1
KIND_TO_ENTITY = {
    "troop": "troop",
    "building": "building",
    "spell": "spell",
    "projectile": "projectile",
    "effect": "effect",
    "object": "unknown",
}


class _Tee:
    """Copie tout ce que le pont affiche dans <dossier de la serie>/bridge.log (pour le diagnostic)."""

    def __init__(self, stream, fp) -> None:
        self.stream, self.fp = stream, fp

    def write(self, data):
        try:
            self.fp.write(data)
        except Exception:
            pass
        return self.stream.write(data)

    def flush(self):
        try:
            self.fp.flush()
        except Exception:
            pass
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _tee_stdout(path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fp = path.open("a", encoding="utf-8", buffering=1)
        import sys as _sys
        if not isinstance(_sys.stdout, _Tee):
            _sys.stdout = _Tee(_sys.stdout, fp)
        if not isinstance(_sys.stderr, _Tee):      # errors too: a crash used to look like a manual stop in the log
            _sys.stderr = _Tee(_sys.stderr, fp)
    except Exception:
        pass


def _is_nulls_probe(args) -> bool:
    """Null's Royale : sonde injectee (libcrprobe.so) ou lecteur externe (nulls_reader)."""
    p = str(getattr(args, "probe", "") or "")
    return "libcrprobe" in p or "nulls_reader" in p


def _infer_kind(item: dict) -> str:
    """Meme classement que cr_reader.c (kind_of) pour une sonde qui n'envoie pas `kind` (Null's Royale).
    Sans lui, toutes les troupes etaient vues comme "unknown" par l'IA (aucune menace, jeu passif)."""
    card_id = int(item.get("cardId", -1) or -1)
    x, y = int(item.get("x", 0) or 0), int(item.get("y", 0) or 0)
    has_hp = item.get("maxHp") is not None and item.get("hp") is not None
    native_id = int(item.get("nativeObjectId", 0) or 0)
    if 27000000 <= card_id < 28000000:
        return "building"
    if 28000000 <= card_id < 29000000 or 200000000 <= card_id < 210000000:
        return "spell"
    if 26000000 <= card_id < 27000000:
        return "troop"
    if has_hp:
        if card_id == -1 and x == 9000 and y in (3000, 29000):
            return "tower-king"
        if card_id == -1 and x in (3500, 14500) and y in (6500, 25500):
            return "tower-princess"
        return "troop"
    return "projectile" if 4000000 <= native_id < 5000000 else "effect"


def _is_real_tower(item: dict) -> bool:
    """cr_reader classe tout personnage sans carte (cardId -1) avec des PV comme une tour. Les unites
    creees sans carte (cochons maudits de la Mother Witch, etc.) etaient donc prises pour des tours puis
    jetees (6 tours deja vues) : ni l'IA ni la vue ne les voyaient. Une vraie tour a un dataGlobalId 35xxxxxx ;
    sans dataGlobalId, on verifie la position."""
    # GolemSmash: tower troops of season 90 (Cannoneer, Dagger Duchess, Royal Chef) have another number.
    if int(item.get("dataGlobalId") or 0) & 0xFFFFFFFF in (1485117103, 2545895475, 3191249505):
        return True
    gid = _native_data_global_id(item)
    if gid is not None and gid // 1000000 == 35:
        return True
    x, y = int(item.get("x", 0) or 0), int(item.get("y", 0) or 0)
    on_spot = (abs(x - 9000) <= 600 and (y <= 4500 or y >= 27500)) or (
        (abs(x - 3500) <= 600 or abs(x - 14500) <= 600) and (5000 <= y <= 8000 or 24000 <= y <= 27000))
    if gid is None:
        return on_spot
    # Null's: some opponents' towers carry another id (seen: 1471932914, 3191249505) and the AI saw no
    # enemy tower for a whole battle. A cardless object with a tower's HP on a tower's spot is a tower.
    return (on_spot and int(item.get("cardId", 0) or 0) == -1 and int(item.get("objectIndex", 0) or 0) == -1
            and float(item.get("maxHp") or 0) >= 1000.0)


def _crowns_by_owner(raw: dict | None) -> None:
    """The ADB readers write the battle's crowns as [mine, theirs], everything here reads them by side.
    Each player also carries their own count: use it (the Rootless reader is already by side)."""
    won = {}
    for player in (raw or {}).get("players") or ():
        if isinstance(player, dict) and isinstance(player.get("crownsRaw"), int):
            won[player.get("owner")] = player["crownsRaw"]
    if set(won) == {0, 1}:
        raw["crownsRaw"] = [won[0], won[1]]


def _fill_missing_kinds(raw: dict | None) -> None:
    _crowns_by_owner(raw)
    for item in (raw or {}).get("objects") or ():
        if not isinstance(item, dict):
            continue
        if not item.get("kind"):
            item["kind"] = _infer_kind(item)
        if str(item.get("kind")).startswith("tower") and not _is_real_tower(item):
            item["kind"] = "troop"


def _tower_kind(item: dict) -> str | None:
    kind = item.get("kind")
    if kind == "tower-king":
        return "king"
    if kind == "tower-princess":
        return "princess_left" if int(item.get("x", 0)) < 9000 else "princess_right"
    # Fallback for Null's Royale live-observer probe (which omits "kind" on objects)
    if (int(item.get("cardId", 0)) == -1 and int(item.get("objectIndex", 0)) == -1 and item.get("maxHp")
            and _is_real_tower(item)):
        x = int(item.get("x", 0))
        y = int(item.get("y", 0))
        if abs(x - 9000) <= 600 and (y <= 4500 or y >= 27500):
            return "king"
        if (abs(x - 3500) <= 600 or abs(x - 14500) <= 600) and (5000 <= y <= 8000 or 24000 <= y <= 27000):
            return "princess_left" if x < 9000 else "princess_right"
    return None


def _native_data_global_id(item: dict) -> int | None:
    # La sonde emet `dataGlobalId` directement sur chaque objet (troupes, batiments,
    # projectiles et zones) ; on garde le repli sur les sous-blocs pour compatibilite.
    top = item.get("dataGlobalId")
    if top is not None and int(top) > 0:
        return int(top)
    for block in ("projectile", "zone"):
        payload = item.get(block)
        if isinstance(payload, dict):
            value = payload.get("projectileDataGlobalId") or payload.get("zoneDataGlobalId")
            if value:
                return int(value)
    return None


def _owner_of(raw: dict, owner: int) -> dict:
    for player in raw["players"]:
        if int(player["owner"]) == owner:
            return player
    raise BridgeError(f"side {owner} missing from observation")


def _battle_phase(elapsed_ms: int) -> str:
    if elapsed_ms >= GAMEPLAY_MS:
        return "tiebreak"
    if elapsed_ms >= 180_000:
        return "overtime"
    if elapsed_ms >= 120_000:
        return "double_elixir"
    return "normal"


def _hand_form_code(entry: dict) -> int:
    raw_fc = entry.get("formCode")
    if raw_fc is None and entry.get("cardParameter") is not None:
        raw_fc = int(entry["cardParameter"]) & 0xF
    if raw_fc is not None:
        fc = int(raw_fc)
        if fc in (0, 1, 2):
            return fc
    return 0


def _deck_slot_form(entry: dict) -> int:
    """Form of a DECK slot: 0 normal, 1 evolution, 2 hero. On Null's the low bits say 1 only while the evolution is
    charged, so every evolution read as normal at the start; the slot bits (card_packed_of in the readers) do not move."""
    form = _hand_form_code(entry)
    packed = int(entry.get("cardParameter") or 0)
    if form == 2 or packed & 0x100000:
        return 2
    return 1 if form == 1 or packed & 0x80000 else 0


def _elixir_bar_ms(elapsed_ms: int) -> int:
    """Duree d'une barre complete de 10 elixirs selon la phase (x1 / x2 / x3)."""
    if elapsed_ms >= 240_000:
        return 9_333
    if elapsed_ms >= 120_000:
        return 14_000
    return 28_000


_PLACEMENT_MASK_CACHE: dict[tuple, Any] = {}


_SEMANTIC_FALLBACKS: dict[int, int] = {
    26000103: 26000046,  # Boss Bandit -> Bandit
    26000108: 26000069,  # Barbarian King -> Skeleton King
}


def _remap_unknown_card(cid: int, bundle: Any, unknown_map: dict[int, int], used_ids: set[int]) -> int:
    """Consistently map any unknown/new card_id to an unused known card_id in bundle.card_specs."""
    if cid <= 0 or cid in bundle.card_specs:
        return cid
    if cid in unknown_map:
        return unknown_map[cid]
    pref = _SEMANTIC_FALLBACKS.get(cid)
    if pref is not None and pref in bundle.card_specs and pref not in used_ids:
        unknown_map[cid] = pref
        used_ids.add(pref)
        return pref
    if 28000000 <= cid < 29000000:
        lo, hi = 28000000, 29000000
    elif 27000000 <= cid < 28000000:
        lo, hi = 27000000, 28000000
    else:
        lo, hi = 26000000, 27000000
    rep = next((k for k in bundle.card_specs if lo <= k < hi and k not in used_ids), None)
    if rep is None:
        rep = next((k for k in bundle.card_specs if k not in used_ids), 26000000)
    unknown_map[cid] = rep
    used_ids.add(rep)
    return rep


def _sanitize_raw_cards(raw: Any, bundle: Any, unknown_map: dict[int, int]) -> None:
    """Remap unknown cardIds (26xxxxxx-28xxxxxx) anywhere in raw/rich_snapshot consistently in place."""
    if not isinstance(raw, (dict, list)):
        return
    used: set[int] = set()
    if isinstance(raw, dict):
        for pl in raw.get("players") or ():
            if not isinstance(pl, dict):
                continue
            for lst_key in ("deck", "hand", "cycle"):
                for entry in pl.get(lst_key) or ():
                    if isinstance(entry, dict):
                        c = int(entry.get("cardId") or 0)
                        if c in bundle.card_specs:
                            used.add(c)
            nxt = pl.get("next") or {}
            if isinstance(nxt, dict):
                c = int(nxt.get("cardId") or 0)
                if c in bundle.card_specs:
                    used.add(c)

    _CARD_KEYS = ("cardId", "card_id", "sourceCardId", "source_card_id")

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for k in _CARD_KEYS:
                if k in node and node[k] is not None:
                    try:
                        c = int(node[k])
                    except Exception:
                        c = 0
                    if 26000000 <= c < 29000000 and c not in bundle.card_specs:
                        node[k] = _remap_unknown_card(c, bundle, unknown_map, used)
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk(item)

    _walk(raw)


def _tile_is_legal(observation, hand_slot: int, col: int, row: int, tracker: "PendingActionTracker | None" = None) -> bool:
    """True when the placement mask given to the model allows this tile for this hand slot.

    No mask (spell without one, older contract...) -> True: never block on missing data. A tile that is only
    off because a play failed there a moment ago (PendingActionTracker) still counts as legal: that block is
    a hint for the model, not a game rule."""
    try:
        masks = observation.action_mask.placement_masks
        m = masks.get(str(int(hand_slot))) if masks is not None else None
        rows = m.get("row_major") if m is not None else None
        if not rows:
            return True
        if not (0 <= row < len(rows) and 0 <= col < len(rows[row])):
            return False
        if rows[row][col]:
            return True
        return tracker is not None and tracker.is_cell_blocked(int(col), int(row))
    except Exception:
        return True


def _tile_is_refused(observation, hand_slot: int, col: int, row: int, tracker: "PendingActionTracker | None" = None) -> bool:
    """True when the game would refuse this tap: neither the tile nor one next to it is legal.

    The game moves a tap to the free tile next to it. Measured on recorded battles: 83 of 93 plays asked one
    tile off the mask landed (GolemSmash often asks the King tower's own tile to play behind it), against
    2 of 11 asked further away."""
    if _tile_is_legal(observation, hand_slot, col, row, tracker):
        return False
    return not any(0 <= col + dc < 18 and 0 <= row + dr < 32
                   and _tile_is_legal(observation, hand_slot, col + dc, row + dr, tracker)
                   for dc in (-1, 0, 1) for dr in (-1, 0, 1))


def build_observation(
    raw: dict,
    owner: int,
    bundle,
    ruleset_id: str,
    episode_id: str = "sonde-live",
    *,
    pending_tracker: PendingActionTracker | None = None,
    event_tracker: EventTracker | None = None,
    opponent_tracker: OpponentDeckTracker | None = None,
    rich_snapshot: Any = None,
    effect_catalog: Any = None,
    ability_specs: dict | None = None,
):
    """Traduit l'observation de la sonde en ObservationV1 (tier FAIR), avec telemetrie
    riche (observe-atomic) identique a BattleEnvV1 sur Null's Royale quand disponible."""
    from native_runner.arena import card_placement_mask
    from native_runner.battle_env import BattleEnvV1
    from native_runner.contracts import (
        COMPETITIVE_TOWER_TROOP_IDS,
        ENTITY_RUNTIME_SEMANTIC_FIELDS,
        ActionMaskV1,
        EntityStateV1,
        ObservationTier,
        ObservationV1,
        OpponentBeliefV1,
        PlayerStateV1,
        SemanticEvidenceLevel,
        SemanticProvenanceV1,
        TerminalV1,
        TimeStateV1,
        TowerStateV1,
    )
    from native_runner.match_factory import PRINCESS_TOWER_TROOP_ID

    me = _owner_of(raw, owner)
    tick = int(raw["tick"])
    crowns_raw = raw.get("crownsRaw") or [0, 0]

    if pending_tracker is not None:
        pending_tracker.reconcile(raw)
    events = event_tracker.update(raw) if event_tracker is not None else ()
    opp_deck = opponent_tracker.update(raw) if opponent_tracker is not None else ()

    raw_elixir = float(me.get("elixir") or 0.0)
    reserved_elixir = pending_tracker.reserved_elixir if pending_tracker is not None else 0.0
    effective_elixir = max(0.0, raw_elixir - reserved_elixir)
    decision_ready = pending_tracker.decision_ready if pending_tracker is not None else True

    # Contexte riche (cibles, etats d'attaque, effets, visibilite, boucliers, evolutions, capacites)
    rich_by_oid: dict[int, Any] = {}
    canonical_ids: dict[Any, int] = {}
    visible_keys: frozenset = frozenset()
    project_runtime_fn = None
    project_player_runtime_fn = None
    if rich_snapshot is not None:
        try:
            from native_runner.rich_telemetry_adapter import (
                load_default_effect_catalog,
                project_player_runtime as _project_player_runtime,
                project_runtime as _project_runtime,
            )
            if effect_catalog is None:
                effect_catalog = load_default_effect_catalog()
            for r_obj in rich_snapshot.objects_by_key.values():
                oid = int(r_obj.native_object_id)
                rich_by_oid[oid] = r_obj
                canonical_ids[r_obj.entity_key] = oid
            visible_keys = frozenset(canonical_ids)
            project_runtime_fn = _project_runtime
            project_player_runtime_fn = _tolerant_player_runtime(_project_player_runtime)
        except Exception:
            rich_snapshot = None

    tower_troop: dict[int, int] = {}
    active_princess_by_owner: dict[int, int] = {0: 0, 1: 0}
    for item in raw.get("objects") or ():
        seen = int(item.get("cardId", 0))
        if seen in COMPETITIVE_TOWER_TROOP_IDS:
            tower_troop.setdefault(int(item.get("owner", 0)), seen)
        tk = _tower_kind(item)
        if tk in ("princess_left", "princess_right") and float(item.get("hp") or 0) > 0:
            t_own = int(item.get("owner", 0))
            active_princess_by_owner[t_own] = active_princess_by_owner.get(t_own, 0) + 1

    towers: list = []
    seen_tower_slots: set[tuple[int, str]] = set()
    entities: list = []
    for item in raw.get("objects") or ():
        # Coordonnees natives monde (0..18000 x 0..32000), identiques a BattleEnvV1 (PAS / 1000).
        x, y = float(item.get("x", 0)), float(item.get("y", 0))
        entity_id = int(item.get("nativeObjectId", 0))
        rich_item = rich_by_oid.get(entity_id)
        tower_kind = _tower_kind(item)
        if tower_kind is not None:
            hp = item.get("hp")
            max_hp = item.get("maxHp")
            if hp is None or not max_hp:
                continue
            t_owner = int(item.get("owner", 0))
            t_slot = (t_owner, tower_kind)
            if t_slot in seen_tower_slots or len(towers) >= 6:
                continue
            seen_tower_slots.add(t_slot)
            t_runtime_kwargs: dict[str, Any] = {}
            if rich_item is not None and project_runtime_fn is not None:
                try:
                    rt = project_runtime_fn(
                        rich_item,
                        canonical_ids=canonical_ids,
                        rich_objects=rich_snapshot.objects_by_key,
                        visible_keys=visible_keys,
                        observed_tick=tick,
                        effect_catalog=effect_catalog,
                        phase_runtime=rich_snapshot.phase_runtime,
                        phase_events=(),
                        card_spec=None,
                        evolution_active=False,
                    )
                    t_runtime_kwargs = {
                        "visible_target": rt.target_entity,
                        "shield_state": rt.shield_state,
                        "effect_states": rt.effect_states,
                        "attack_state": rt.attack_state,
                        "visibility_state": rt.visibility_state,
                        "runtime_provenance": rt.tower_provenance(tick),
                    }
                except Exception:
                    t_runtime_kwargs = {}
            king_activated = (
                tower_kind == "king"
                and (
                    float(hp) < float(max_hp)
                    or active_princess_by_owner.get(t_owner, 0) < 2
                    or t_runtime_kwargs.get("visible_target") is not None
                )
            )
            towers.append(TowerStateV1(
                entity_id=entity_id, owner=t_owner, tower_kind=tower_kind,
                position=(x, y), hitpoints=float(hp), max_hitpoints=float(max_hp),
                shield=float(item.get("shield") or 0.0),
                status=(("activated",) if king_activated else ()),
                tower_troop_id=(None if tower_kind == "king"
                                else tower_troop.get(t_owner, PRINCESS_TOWER_TROOP_ID)),
                **t_runtime_kwargs,
            ))
            continue
        entity_kind = KIND_TO_ENTITY.get(str(item.get("kind")), "unknown")
        card_id = int(item.get("cardId", -1))
        vel = event_tracker.velocities.get(entity_id) if event_tracker is not None else None
        age_ms = (
            max(0, tick - event_tracker.birth_tick(entity_id, tick)) * TICK_MS
            if event_tracker is not None else 0
        )
        e_runtime_kwargs: dict[str, Any] = {}
        data_gid = _native_data_global_id(item)
        if rich_item is not None and project_runtime_fn is not None:
            if rich_item.data_global_id and int(rich_item.data_global_id) > 0:
                data_gid = int(rich_item.data_global_id)
            try:
                rt = project_runtime_fn(
                    rich_item,
                    canonical_ids=canonical_ids,
                    rich_objects=rich_snapshot.objects_by_key,
                    visible_keys=visible_keys,
                    observed_tick=tick,
                    effect_catalog=effect_catalog,
                    phase_runtime=rich_snapshot.phase_runtime,
                    phase_events=(),
                    card_spec=bundle.card_specs.get(card_id),
                    evolution_active=False,
                )
                e_runtime_kwargs = {
                    "visible_target": rt.target_entity,
                    "shield_state": rt.shield_state,
                    "effect_states": rt.effect_states,
                    "attack_state": rt.attack_state,
                    "movement_runtime": (rt.movement_runtime.to_mapping() if rt.movement_runtime is not None else None),
                    "deployment_runtime": (rt.deployment_runtime.to_mapping() if rt.deployment_runtime is not None else None),
                    "projectile_state": rt.projectile_state,
                    "visibility_state": rt.visibility_state,
                    "resource_states": rt.resource_states,
                    "periodic_attack_modifier": rt.periodic_attack_modifier,
                    "capture_runtime": rt.capture_runtime,
                    "threshold_relocation_runtime": rt.threshold_relocation_runtime,
                    "runtime_provenance": rt.entity_provenance(tick),
                }
            except Exception:
                e_runtime_kwargs = {}
        if e_runtime_kwargs.get("deployment_runtime") is None and (
            item.get("deploying") is not None or item.get("deployRemainingMs") is not None
        ):
            raw_rem = item.get("deployRemainingMs")
            raw_cfg = item.get("deployTimeMs")
            rem_ms = max(0, int(raw_rem)) if raw_rem is not None else None
            cfg_ms = max(0, int(raw_cfg)) if raw_cfg is not None else None
            is_deploying = bool(item.get("deploying")) or (rem_ms is not None and rem_ms > 0)
            e_runtime_kwargs["deployment_runtime"] = {
                "version": "deployment-runtime.v1",
                "phase": ("deploying" if is_deploying else "active"),
                "remaining_native_ms": rem_ms,
                "remaining_wall_ms": rem_ms,
                "configured_deploy_time_ms": cfg_ms,
                "observed_step_native_ms": TICK_MS,
                "observed_tick": tick,
                "complete": True,
            }
            existing_prov = e_runtime_kwargs.get("runtime_provenance")
            if isinstance(existing_prov, SemanticProvenanceV1):
                ev_map = dict(existing_prov.field_evidence)
                src_map = dict(existing_prov.source_fields)
            else:
                ev_map = {name: SemanticEvidenceLevel.UNKNOWN for name in ENTITY_RUNTIME_SEMANTIC_FIELDS}
                src_map = {}
            ev_map["deployment_runtime"] = SemanticEvidenceLevel.NATIVE_AUTHORITATIVE
            src_map["deployment_runtime"] = ("objects[].deployRemainingMs",)
            e_runtime_kwargs["runtime_provenance"] = SemanticProvenanceV1(
                field_evidence=ev_map,
                source_fields=src_map,
                observed_tick=tick,
            )
        entities.append(EntityStateV1(
            entity_id=entity_id,
            owner=item.get("owner"),
            card_id=card_id if card_id > 0 else None,
            entity_kind=entity_kind,
            position=(x, y),
            velocity=vel,
            hitpoints=(max(0.0, float(item["hp"])) if item.get("hp") is not None else None),
            max_hitpoints=(float(item["maxHp"]) if item.get("maxHp") and item["maxHp"] > 0 else None),
            shield=(max(0.0, float(item["shield"])) if item.get("shield") is not None else None),
            age_ms=age_ms,
            native_data_global_id=data_gid,
            **e_runtime_kwargs,
        ))

    if event_tracker is not None:
        events = event_tracker.update_rich(tick, towers, entities)

    players = []
    local_slots: list[bool] = [False] * 4
    local_masks: dict = {}
    local_ability_sources: list[int] = []
    for seat in (0, 1):
        try:
            data = _owner_of(raw, seat)
        except BridgeError:
            continue
        # Indexed by the slot on screen: just after a play one slot is empty, and the others must not shift.
        hand_ids, hand_index, masks = [], [], {}
        hand_costs, slots_ok, hand_cards = [0] * 4, [False] * 4, [0] * 4
        hand_runtime: dict[str, dict] = {}
        deck_ids = tuple(int(c["cardId"]) for c in data.get("deck") or ())
        for entry in sorted(data.get("hand") or (), key=lambda h: int(h["handIndex"])):
            h_idx = int(entry["handIndex"])
            if not 0 <= h_idx < 4:
                continue
            h_cid = int(entry["cardId"])
            h_cost = int(entry.get("cost") or 0)
            h_form = _hand_form_code(entry)
            hand_ids.append(h_cid)
            hand_index.append(h_idx)
            hand_costs[h_idx], hand_cards[h_idx] = h_cost, h_cid
            hand_runtime[str(h_idx)] = {"form_code": h_form}
            spec = bundle.card_specs.get(h_cid)
            slot_blocked = pending_tracker is not None and pending_tracker.is_slot_blocked(h_idx)
            ok = (spec is not None and h_cost <= effective_elixir and not slot_blocked)
            if spec is not None:
                try:
                    enemy_towers = [t for t in towers if t.owner != seat]
                    if enemy_towers:
                        alive_enemy_lanes = {
                            "left" if t.tower_kind == "princess_left" else "right"
                            for t in enemy_towers
                            if t.tower_kind != "king" and t.hitpoints > 0
                        }
                        destroyed_enemy_lanes = tuple(sorted({"left", "right"} - alive_enemy_lanes))
                    else:
                        destroyed_enemy_lanes = ()
                    tower_sig = tuple(sorted((t.owner, t.tower_kind, int(t.hitpoints > 0)) for t in towers))
                    cache_key = (h_cid, seat, ruleset_id, destroyed_enemy_lanes, tower_sig)
                    mask = _PLACEMENT_MASK_CACHE.get(cache_key)
                    if mask is None:
                        mask = card_placement_mask(
                            spec, seat, ruleset_id=ruleset_id,
                            destroyed_enemy_princess_lanes=destroyed_enemy_lanes,
                            active_tower_footprints=BattleEnvV1._active_tower_footprints(towers),
                        )
                        if len(_PLACEMENT_MASK_CACHE) >= 256:
                            _PLACEMENT_MASK_CACHE.clear()
                        _PLACEMENT_MASK_CACHE[cache_key] = mask
                    rows = mask.rows
                    if pending_tracker is not None and pending_tracker.blocked_cells:
                        rows = tuple(
                            tuple(
                                bool(cell) and not pending_tracker.is_cell_blocked(c_idx, r_idx)
                                for c_idx, cell in enumerate(row_vals)
                            )
                            for r_idx, row_vals in enumerate(rows)
                        )
                    masks[str(h_idx)] = {
                        "card_id": h_cid, "shape": (32, 18), "row_major": rows,
                        "placement_rule": mask.rule.value, "accuracy": mask.accuracy.value,
                        "mask_id": mask.mask_id, "algorithm": mask.algorithm,
                        "collision_radius_units": mask.collision_radius_units,
                        "footprint_width_tiles": mask.footprint_width_tiles,
                        "footprint_height_tiles": mask.footprint_height_tiles,
                        "model_subcell_offset": mask.model_subcell_offset, "form": mask.form,
                        "reasons": mask.reasons, "visible_card_id": h_cid,
                        "effective_card_id": h_cid, "native_effective_card_id": h_cid,
                        "effective_cost": h_cost, "form_code": h_form, "native_form_code": h_form,
                    }
                    ok = ok and any(any(row) for row in rows)
                except Exception as error:
                    if MASK_DEBUG:
                        print(f"mask refused card {h_cid}: {type(error).__name__} {error}", flush=True)
                    ok = False
            slots_ok[h_idx] = bool(ok)
        local = seat == owner and bool(data.get("hand"))
        p_runtime_kwargs: dict[str, Any] = {}
        if local and rich_snapshot is not None and project_player_runtime_fn is not None:
            rich_player = rich_snapshot.players.get(seat)
            if rich_player is not None:
                try:
                    prt = project_player_runtime_fn(
                        rich_player,
                        ordinary_deck=deck_ids,
                        card_specs=bundle.card_specs,
                        ability_specs=(ability_specs or {}),
                        canonical_ids=canonical_ids,
                        rich_objects=rich_snapshot.objects_by_key,
                        visible_keys=visible_keys,
                        observed_tick=tick,
                    )
                    p_runtime_kwargs = {
                        "ability_runtime_states": prt.ability_runtime_states,
                        "evolution_runtime_states": prt.evolution_runtime_states,
                        "runtime_provenance": prt.provenance(tick),
                    }
                except Exception:
                    p_runtime_kwargs = {}
        elapsed_now_ms = tick * TICK_MS
        bar_ms = _elixir_bar_ms(elapsed_now_ms)
        if local and raw_elixir < 10.0:
            next_int = min(10.0, float(int(raw_elixir) + 1))
            t_next_ms = int(round((next_int - raw_elixir) * (bar_ms / 10.0)))
            t_full_ms = int(round((10.0 - raw_elixir) * (bar_ms / 10.0)))
        else:
            t_next_ms = None
            t_full_ms = 0
        players.append(PlayerStateV1(
            owner=seat,
            crowns=min(3, int((crowns_raw[seat] if seat < len(crowns_raw) else 0) or 0)),
            tower_ids=tuple(t.entity_id for t in towers if t.owner == seat),
            elixir_exact=(raw_elixir if local else None),
            elixir_visible=float(data.get("elixir") or 0.0),
            hand=(tuple(hand_ids) if local else ()),
            next_card=(int(data["nextCard"]["cardId"]) if local and data.get("nextCard") else None),
            deck=(deck_ids if local else ()),
            cycle=(tuple(int(c["cardId"]) for c in data.get("cycle") or ()) if local else ()),
            private_state_visible=local,
            metadata={
                "hand_slot_count": len(hand_ids), "hand_costs": tuple(hand_costs),
                "hand_slot_by_card": {str(card): slot for card, slot in zip(hand_ids, hand_index)},
                "hand_cards_by_slot": tuple(hand_cards),      # 0 = empty slot
                "hand_runtime_by_slot": hand_runtime,
                "native_hand_capacity": 4,
                "near_elixir_overflow": (raw_elixir >= 9.0 if local else False),
                "time_to_next_elixir_ms": (t_next_ms if local else None),
                "time_to_full_elixir_ms": (t_full_ms if local else None),
            },
            **p_runtime_kwargs,
        ))
        if local:
            local_slots, local_masks = slots_ok, masks
            for ab in p_runtime_kwargs.get("ability_runtime_states") or ():
                if (
                    getattr(ab, "available", False)
                    and getattr(ab, "source_entity", None) is not None
                    and float(getattr(ab, "elixir_cost", 0) or 0) <= effective_elixir
                    and not (pending_tracker is not None
                             and pending_tracker.is_ability_blocked(int(ab.source_entity)))
                ):
                    local_ability_sources.append(int(ab.source_entity))

    ended = bool(raw.get("ended"))
    winner = raw.get("winner")
    result = (0.0, 0.0)
    if ended:
        if winner == 0:
            result = (1.0, -1.0)
        elif winner == 1:
            result = (-1.0, 1.0)

    elapsed = tick * TICK_MS
    pending_tuple = pending_tracker.to_contracts() if pending_tracker is not None else ()
    ability_sources_tuple = tuple(sorted(set(local_ability_sources)))
    mask = ActionMaskV1(
        kinds={
            "wait": True,
            "play_card": any(local_slots),
            "activate_ability": bool(ability_sources_tuple),
        },
        hand_slots=tuple(local_slots),
        placement_masks=local_masks,
        ability_sources=ability_sources_tuple,
        reasons={
            "decision_ready": decision_ready,
            "raw_elixir": raw_elixir,
            "reserved_elixir": reserved_elixir,
            "effective_elixir": effective_elixir,
            "pending_action_count": len(pending_tuple),
        },
    )
    opponent_belief = None
    if opponent_tracker is not None and opponent_tracker.observed:
        opponent_belief = OpponentBeliefV1(
            opponent_owner=1 - owner,
            deck_probabilities={str(cid): 1.0 for cid in opponent_tracker.observed},
            updated_tick=tick,
        )
    return ObservationV1(
        tier=ObservationTier.FAIR,
        tick=tick,
        owner=owner,
        time=TimeStateV1(elapsed_ms=elapsed, remaining_ms=max(0, GAMEPLAY_MS - elapsed),
                          server_time_ms=elapsed, tick_ms=TICK_MS),
        phase=_battle_phase(elapsed),
        players=tuple(players),
        towers=tuple(towers),
        entities=tuple(entities),
        events=events,
        opponent_belief=opponent_belief,
        action_mask=mask,
        pending_actions=pending_tuple,
        terminal=TerminalV1(ended=ended, winner=(winner if isinstance(winner, int) else None),
                            result_by_owner=result, reason=("match_ended" if ended else None),
                            terminal_tick=(tick if ended else None)),
        ruleset_id=ruleset_id,
        episode_id=episode_id,
        metadata={"map_id": "standard-1v1", "source": "supercell-160635013-x86_64"},
    )


# ---------------------------------------------------------------- confirmation de pose
def execute_async_play(
    *,
    touch: Touch,
    pending_tracker: PendingActionTracker,
    raw_before: dict,
    owner: int,
    hand_slot: int,
    col: int,
    row: int,
    pending_timeout_s: float = 2.2,
    offset: tuple[float, float] | None = None,
    execute_tick: int | None = None,
    is_legal=None,
) -> dict:
    """Envoie un glisser-deposer (`input swipe`) et enregistre la pose en attente
    dans `pending_tracker` SANS bloquer la boucle de decision (0 ms d'attente).
    La confirmation est reconciliee automatiquement aux ticks suivants."""
    me_before = _owner_of(raw_before, owner)
    pre_elixir = float(me_before.get("elixir") or 0.0)
    card_id = -1
    cost = 0.0
    for h in me_before.get("hand") or ():
        if int(h.get("handIndex", -1)) == hand_slot:
            card_id = int(h.get("cardId", -1))
            cost = float(h.get("cost") or 0.0)
            break
    pre_ids = frozenset(
        int(o.get("nativeObjectId", 0))
        for o in raw_before.get("objects") or ()
        if int(o.get("owner", -1)) == owner and int(o.get("nativeObjectId", 0)) > 0
    )

    # Garde-fou de placement post-decision (Tour de l'Enfer vs Arc-X)
    guard_note = None
    try:
        import placement_guard
        col, row, guard_note = placement_guard.guard_placement(card_id, col, row, owner, raw_before, is_legal=is_legal)
    except Exception:
        pass
    if guard_note:
        offset = None                         # the tile is no longer the one the model chose

    # Double-tap (sans decalage de doigt du drag&drop Clash Royale) pour une precision exacte a la case.
    touch_record = touch.play(owner, hand_slot, col, row, use_swipe=False, **({"offset": offset} if offset else {}))
    if guard_note:
        touch_record["guard"] = guard_note
    if touch.dry_run:
        touch_record["confirmed"] = None
        touch_record["retried"] = False
        return touch_record
    if touch_record.get("failed"):
        touch_record["confirmed"] = False
        touch_record["retried"] = False
        pending_tracker.expired_count += 1
        return touch_record

    pending_tracker.register(
        owner=owner, hand_slot=hand_slot, card_id=card_id, cost=cost,
        col=col, row=row, tick=int(raw_before.get("tick") or 0),
        pre_elixir=pre_elixir, pre_object_ids=pre_ids,
        timeout_s=pending_timeout_s, execute_tick=execute_tick, offset=offset,
    )
    touch_record["confirmed"] = "pending"
    touch_record["retried"] = False
    return touch_record


def execute_and_confirm_play(
    *,
    probe: Probe,
    touch: Touch,
    pending_tracker: PendingActionTracker,
    raw_before: dict,
    owner: int,
    hand_slot: int,
    col: int,
    row: int,
    confirm_window_ms: int = 1600,
    poll_step_ms: int = 50,
) -> tuple[dict, dict | None]:
    """Envoie le double-tap, verifie en <= 1600 ms via la sonde (delai serveur 1 s + RTT
    + ADB ~1350 ms : baisse d'elixir, changement de main ou nouvelle entite alliee),
    reessaie UNE fois en swipe si non confirme, puis bloque l'emplacement 1 s."""
    me_before = _owner_of(raw_before, owner)
    pre_elixir = float(me_before.get("elixir") or 0.0)
    card_id = -1
    cost = 0.0
    for h in me_before.get("hand") or ():
        if int(h.get("handIndex", -1)) == hand_slot:
            card_id = int(h.get("cardId", -1))
            cost = float(h.get("cost") or 0.0)
            break
    pre_ids = frozenset(
        int(o.get("nativeObjectId", 0))
        for o in raw_before.get("objects") or ()
        if int(o.get("owner", -1)) == owner and int(o.get("nativeObjectId", 0)) > 0
    )

    touch_record = touch.play(owner, hand_slot, col, row)
    if touch.dry_run:
        touch_record["confirmed"] = None
        touch_record["retried"] = False
        return touch_record, None

    entry = pending_tracker.register(
        owner=owner, hand_slot=hand_slot, card_id=card_id, cost=cost,
        col=col, row=row, tick=int(raw_before.get("tick") or 0),
        pre_elixir=pre_elixir, pre_object_ids=pre_ids,
    )

    def _poll_confirm() -> tuple[bool, dict | None]:
        deadline = time.monotonic() + (confirm_window_ms / 1000.0)
        latest: dict | None = None
        while True:
            time.sleep(poll_step_ms / 1000.0)
            try:
                latest = probe.observe()
            except BridgeError:
                latest = None
            if latest is not None and pending_tracker.is_confirmed(entry, latest):
                pending_tracker.reconcile(latest)
                return True, latest
            if time.monotonic() >= deadline:
                return False, latest

    ok, latest_raw = _poll_confirm()
    retried = False
    if not ok:
        retried = True
        # Sur retry, un swipe evite de deselectionner une carte restee selectionnee au premier tap.
        touch.play(owner, hand_slot, col, row, use_swipe=True)
        ok, latest_raw = _poll_confirm()
    if not ok:
        pending_tracker.mark_failed(hand_slot, col, row)
        pending_tracker.pending = [p for p in pending_tracker.pending if p is not entry]

    touch_record["confirmed"] = ok
    touch_record["retried"] = retried
    return touch_record, latest_raw


# ---------------------------------------------------------------- automatisation UI
class MatchAutomator:
    """Enchaine ecran de resultat -> recompenses -> combat suivant avec garde gemmes."""

    def __init__(
        self,
        touch: Touch,
        geometry: Geometry,
        *,
        max_gem_restarts: int = 0,
        gem_limit: int = 0,
        probe: Probe | None = None,
        loss_limit: int = 3,
        adb: tuple[str, str] | None = None,
    ) -> None:
        self.touch = touch
        self.geometry = geometry
        self._adb = adb                 # (program, device) for the connection window when the touches do not use ADB
        self._cx_probe = None
        self._adb_told = False
        self._unreadable = 0            # looks in a row that could not read the screen
        self.mode_seen = False          # a battle was read in this session: `ladder` is known
        self.max_gem_restarts = max(0, int(max_gem_restarts))      # loss stops ignored; it never spent a gem
        self.gem_limit = max(0, int(gem_limit))     # gems this session may spend on challenge entries, 0 = none
        self.gems_spent = 0             # counted when the tap is made, even if the game did not take it
        self.stop_reason = ""           # once set, nothing is tapped any more and the session ends
        self._gem_since, self._gem_edges = None, 0      # the gem price on the screen: seen since, edge taps to close it
        self._read_free = False         # the Battle button was read, with the gem of an event reward on it
        self._extra, self._purple = 10, 0
        self._entry_paid_at: float | None = None    # an entry was paid and no battle was seen since
        self._seen: tuple[Any, float] = (None, 0.0)         # the last picture looked at, and when
        self._refused = 0               # taps in a row refused by _tap
        self._yellow_since: float | None = None      # since when every picture shows the yellow Battle button
        self._settle_s = 1.0            # how long it must stay before it is tapped, see _settled
        self._counter = None            # the player's gem counter just before the last tap on Battle
        self._away: list | None = None  # [since, readings] of a Battle button that is not on the home page
        # 0 = ne jamais s'arreter sur une serie de defaites (option "Stop apres 3 defaites" de l'app).
        self.loss_limit = max(0, int(loss_limit))
        self.probe = probe
        self.gem_restarts_used = 0
        self.consecutive_losses = 0
        self.friendly = False           # the last end screen was the one of a friendly battle
        self._ui_probe = None
        self.reconnections = 0          # taps on the button of a lost connection
        self.ladder = True              # the last battle seen counted for the Trophy Road or the ranked mode
        self._cuts_before = 0           # `reconnections` when the last battle was seen
        self._connection_note = ""      # the last thing said about the connection, said once
        self._connection_lock = threading.Lock()
        self._unknown_left = 0          # taps still allowed on screens not recognised, given by the OK of an end screen
        self._unknown_since: float | None = None

    def _get_ui_probe(self):
        if self._ui_probe is None and not getattr(self.touch, "dry_run", True) and getattr(self.touch, "adb", ""):
            try:
                import ui_probe
                self._ui_probe = ui_probe.UiProbe(self.touch.adb, self.touch.serial)
            except Exception:
                self._ui_probe = False
        return self._ui_probe if self._ui_probe else None

    def _get_connection_probe(self):
        """What reads the game's connection window. Always through ADB: in Rootless mode the touches do not use it,
        and Light never looked at this window there."""
        if self._cx_probe is None:
            up = self._get_ui_probe()
            if up is None and not getattr(self.touch, "dry_run", True) and self._adb and self._adb[0]:
                try:
                    import ui_probe
                    up = ui_probe.UiProbe(self._adb[0], self._adb[1], connect=True)
                except Exception:
                    up = None
            self._cx_probe = up or False
        return self._cx_probe or None

    def _stop(self, reason: str) -> bool:
        """Ends the session, once. Always False."""
        if not self.stop_reason:
            self.stop_reason = reason
            shot = self._seen[0]
            saved = self._save_unknown(shot) if shot is not None else ""
            print(f"AUTO STOP: {reason}" + (f" (picture kept: {saved})" if saved else ""), flush=True)
        return False

    def _look(self):
        self._seen = (self._screen(), time.monotonic())
        return self._seen[0]

    def _costs(self, x: int, y: int) -> bool:
        """The button at (x, y) has a price, or the screen cannot be seen."""
        shot, at = self._seen
        if shot is None or time.monotonic() - at > 1.0:
            shot = self._look()
        if shot is None:
            return True
        x, y = round(x * shot[0] / self.geometry.width), round(y * shot[1] / self.geometry.height)
        return gem_guard.price_near(shot, x, y) or gem_guard.on_gem_button(shot, x, y)

    def _tap(self, x: int, y: int, *, game: bool = True, read_free: bool = False) -> None:
        """A menu tap, never on a button with a price. One that ADB lost is not fatal: the screen is looked at again
        before the next one. `game=False`: a window of Android, found by its text. `read_free`: _free_battle has just
        read this button."""
        if self.stop_reason:
            return
        if game and not read_free and self._costs(x, y):
            seen = self._seen[0] is not None
            print(f"[GEMS] ({x}, {y}) not tapped: "
                  + ("a price is shown there" if seen else "no picture of the screen"), flush=True)
            self._refused += seen
            if self._refused >= 3:
                self._stop("a price is shown where a free button was expected")
            return
        self._refused = 0
        try:
            self.touch.raw_tap(x, y)
        except AdbLost as error:
            print(f"[AUTO-UI] tap lost: {error}", flush=True)
            if self.touch._adb_failures >= self.touch.ADB_MAX_FAILURES:
                raise

    CONNECTION_WAIT_S = 1800.0          # how long an Internet cut is waited for

    def wait_game_back(self, timeout_s: float = 90.0) -> str:
        """After a lost battle reading: "battle", "result" or "ok" once the game is back, "" when it stays away.
        "home": the connection came back too late, the battle is over and the game is on its home page.
        The only taps are those of recover_connection, on the button of a lost connection or a chest it recognises."""
        start = time.monotonic()
        # `before`: since the battle began. The look made while the clock was stopped may already have tapped.
        deadline, last_retry, before, home_since, state = start + timeout_s, 0.0, self._cuts_before, None, ""
        print(f"[AUTO-UI] Game not readable: waiting for it to come back ({timeout_s:.0f} s, up to "
              f"{self.CONNECTION_WAIT_S / 60:.0f} min while the connection is lost)...", flush=True)
        while True:
            if self._in_battle():
                return "battle"
            kind = self._screen_kind()
            if kind == "popup":
                return "ok"                   # it only opens over the end screen
            if kind in ("result", "ok"):
                return kind
            now = time.monotonic()
            if kind == "combat" and self.reconnections > before:
                home_since = home_since or now
                if now - home_since >= 8.0:   # the game goes back into a battle that is not over within this time
                    return "home"
            else:
                home_since = None
            if now >= deadline or self.stop_reason:
                # The button was tapped and its window is gone, on a screen that is not known: the battle is over,
                # the menus are looked at next. Nothing is tapped blindly there. Not when the screen cannot be read
                # at all any more: the emulator was closed.
                if self.reconnections > before and not state and not self._unreadable and not self.stop_reason:
                    self._unknown_left = 0        # the taps a finished battle allows on unknown screens are not for this one
                    return "home"
                return ""
            if kind != "combat" and now - last_retry >= self._retry_gap(now - start):
                state = self.recover_connection()
                last_retry = time.monotonic()
                if state in ("lost", "maintenance", "unreadable"):      # the window is there: the Internet is not back yet
                    deadline = min(start + self.CONNECTION_WAIT_S, last_retry + timeout_s)
            time.sleep(1.5)

    @staticmethod
    def _retry_gap(waited_s: float) -> float:
        """Seconds between two looks at the connection window: short at first, a battle may still be going on."""
        return 5.0 if waited_s < 60.0 else 12.0 if waited_s < 300.0 else 30.0

    def _connection_says(self, note: str) -> None:
        if note != self._connection_note:
            print(f"[AUTO-UI] {note}", flush=True)
        self._connection_note = note

    LADDER_MODES = ("Trophy Road", "Path of Legends", "Ultimate Champion")

    def battle_seen(self, battle_info: dict, raw: dict) -> None:
        """A battle is read: after a lost connection the game opens on its home page, and only for these battles is
        its Battle button the right one. A mode that is not known (Null's Royale) is taken for one of them."""
        from tick_recorder import mode_of
        refs = game_mode_of_refs((battle_info or {}).get("refs"))
        mode = mode_of((battle_info or {}).get("mode_name"), raw.get("gameMode") or refs.get("game_mode"),
                       raw.get("modeTemplate") or refs.get("mode_template"))
        self.ladder = mode is None or mode in self.LADDER_MODES
        self._cuts_before = self.reconnections
        self.mode_seen = True

    def goes_on_alone(self) -> bool:
        """After a cut that sent the game back to its home page, the Battle button there starts the right mode."""
        return self.mode_seen and self.ladder

    def battle_back(self) -> None:
        """The battle clock moves again after a cut: the game did not go back to its home page."""
        self._cuts_before = self.reconnections

    def _lost_its_mode(self) -> bool:
        """The connection was cut since the last battle, which was not a ladder one, and the game is on its home page."""
        return self.reconnections > self._cuts_before and not self.ladder and self._screen_kind() == "combat"

    def reconnect_soon(self) -> None:
        """The battle clock has stopped: looks for the window of a lost connection, without holding the reader."""
        if not self._connection_lock.locked():
            threading.Thread(target=self._reconnect, daemon=True).start()

    def _reconnect(self) -> str:
        """Taps the button of a lost connection. What was seen: "lost", "maintenance", "other_device" or ""."""
        up = self._get_connection_probe()
        if up is None or not self._connection_lock.acquire(blocking=False):
            return ""
        try:
            found = up.connection_window()
            if found is None:
                if getattr(up, "dump_failed", False) is True:      # the screen was not read at all: not the same as no window
                    if not self._adb_told:
                        self._adb_told = True
                        print("[AUTO-UI] The windows of the game could not be read through ADB: a lost connection "
                              "would not be seen (check that ADB is switched on in MuMu's settings)", flush=True)
                    self._unreadable += 1         # a few looks only: an emulator that was closed is not a cut
                    return "unreadable" if self._connection_note and self._unreadable <= 5 else ""
                self._unreadable, self._connection_note = 0, ""
                return ""
            self._unreadable = 0
            kind, (x, y) = found
            size = up.screen_size()               # the window is given in the screen's pixels, a tap in the geometry's
            if isinstance(size, tuple) and all(size) and size != (self.geometry.width, self.geometry.height):
                x, y = round(x * self.geometry.width / size[0]), round(y * self.geometry.height / size[1])
            if kind == "other_device":        # its owner plays elsewhere: taking the account back would throw them out
                self._connection_says("Your account was opened on another device: Light does not take it back. "
                                      "Tap the button in the game to play here again")
                return kind
            self._connection_says("The game servers are under maintenance: trying again from time to time"
                                  if kind == "maintenance" else f"Connection lost: tapping the button at ({x}, {y})")
            self._tap(x, y, game=False)
            self.reconnections += 1
            return kind
        finally:
            self._connection_lock.release()

    def recover_connection(self) -> str:
        """Taps the button of a lost connection or closes a chest that blocks the screen. What was done, "" if nothing."""
        state = self._reconnect()
        if not state and not getattr(self.touch, "dry_run", True):
            if not self.friendly and self._screen_kind() == "rewards":
                return "reward" if self._collect_rewards() else ""
            shot = self._look()
            if shot is not None and self._close_reward(shot):
                return "reward"
        return state

    def _in_battle(self) -> bool:
        """Vrai seulement pour un NOUVEAU combat en cours : joueurs presents, pas termine, et horloge qui avance
        (l'ecran de resultat de la partie precedente garde encore les joueurs, il ne doit pas compter)."""
        if self.probe is None:
            return False
        try:
            raw = self.probe.observe()
            if raw.get("ended") or not raw.get("players"):
                return False
            t0 = int(raw.get("tick") or 0)
            time.sleep(0.6)
            raw2 = self.probe.observe()
            on = (not raw2.get("ended")) and bool(raw2.get("players")) and int(raw2.get("tick") or 0) > t0
        except Exception:
            return False
        if on:
            self._entry_paid_at = None          # the entry that was paid is being played
        return on

    def wait_new_battle(self, timeout_s: float) -> bool:
        if self.probe is None:
            return True
        start = time.monotonic()
        deadline = start + timeout_s
        last_retry_check = start
        while time.monotonic() < deadline:
            if self._in_battle():
                return True
            now = time.monotonic()
            if now - last_retry_check >= 12.0:
                last_retry_check = now
                self.recover_connection()
            time.sleep(1.0)
        return False

    # ---- reconnaissance des boutons par la couleur (capture d'ecran ADB, lecture seule)
    def _screen(self):
        """Capture brute RGBA de l'ecran : (largeur, hauteur, octets) ou None."""
        if hasattr(self.touch, "screencap_rgba"):
            shot = self.touch.screencap_rgba()
            if shot is not None:
                return shot
        if not getattr(self.touch, "adb", ""):
            return None
        try:
            r = subprocess.run([self.touch.adb, "-s", self.touch.serial, "exec-out", "screencap"],
                               capture_output=True, timeout=8,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            data = r.stdout
            if len(data) < 16:
                return None
            w = int.from_bytes(data[0:4], "little"); h = int.from_bytes(data[4:8], "little")
            for hdr in (16, 12):
                if len(data) - hdr >= w * h * 4:
                    return w, h, memoryview(data)[hdr:hdr + w * h * 4]
        except Exception:
            pass
        return None

    @staticmethod
    def _fraction(shot, box, test) -> float:
        """Part des pixels de la zone box=(x0,y0,x1,y1) en fractions d'ecran qui passent test(r,g,b)."""
        w, h, px = shot
        x0, y0, x1, y1 = int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)
        hit = tot = 0
        for y in range(y0, y1, 6):
            row = y * w * 4
            for x in range(x0, x1, 6):
                i = row + x * 4
                tot += 1
                hit += bool(test(px[i], px[i + 1], px[i + 2]))
        return hit / max(1, tot)

    # bouton OK bleu centre (fin de combat classique / defi / Null's Royale, sans Rejouer)
    OK_BOX = (0.40, 0.785, 0.60, 0.815)
    # gros bouton jaune Combat (ecran du mode de jeu / defi / accueil)
    COMBAT_BOX = (0.38, 0.79, 0.62, 0.835)
    # ecran de fin avec deux boutons : Rejouer jaune a gauche, OK bleu a droite (combat amical, Voie des trophees)
    REPLAY_BOX = (0.25, 0.815, 0.44, 0.845)
    RIGHT_OK_BOX = (0.56, 0.815, 0.75, 0.845)

    # blue OK at the very bottom of the Trophy Road screen, opened by the game after a milestone
    TROPHY_OK_BOX = (0.42, 0.960, 0.58, 0.985)
    # red Cancel, where Battle was: the game is searching for an opponent
    CANCEL_BOX = (0.38, 0.770, 0.64, 0.830)

    # event window over the end screen ("Naughty or nice?"): both ends of its wide blue Close button. The OK
    # button of the end screen is narrower and lower, and stays hidden until this window is closed.
    POPUP_BOXES = ((0.30, 0.755, 0.36, 0.790), (0.64, 0.755, 0.70, 0.790))

    # our blue ribbon on the end screen, where a battle that counts shows its trophies (dark box, gold cup)
    TROPHY_BOX = (0.73, 0.558, 0.84, 0.582)

    def _friendly_result(self) -> bool:
        """True only when our ribbon is seen with nothing on it: no trophies won or lost."""
        shot = self._screen()
        return shot is not None and self._fraction(
            shot, self.TROPHY_BOX, lambda r, g, b: 20 < r < 60 and 80 < g < 125 and 145 < b < 205) >= 0.85

    def _tap_trophy_ok(self) -> None:
        w, h = self.geometry.width, self.geometry.height
        x, y = self.geometry.ui.get("trophy_road_ok", (w // 2, int(round(h * 0.972))))
        print(f"[AUTO-UI] Trophy Road screen: tapping OK at ({x}, {y})", flush=True)
        self._tap(x, y)

    def _close_popup(self) -> None:
        x, y = self.geometry.width // 2, int(round(self.geometry.height * 0.785))
        print(f"[AUTO-UI] Event window over the end screen: closing it at ({x}, {y})", flush=True)
        self._tap(x, y)

    def _close_reward(self, shot=None, max_taps: int = 15) -> bool:
        """Taps a reward or a chest until it is gone, each time only when it is recognised on a new picture.
        On a plain purple page, which can also be an offer, only the empty edge is tapped.
        A chest needs five taps or more. The probe is not asked in between: outside a battle, the root reader
        takes 5 to 9 s to answer, and the time allowed for the rematch ran out before the chest was open."""
        for taps in range(max_taps):
            if self.stop_reason:
                return taps > 0
            shot = shot if shot is not None else self._look()
            try:
                import lucky_chest
                scene = lucky_chest.detect_lucky_chest(*shot) if shot is not None else None
            except Exception:
                scene = None
            if scene is None:
                return taps > 0
            x, y = self.geometry.width // 2, int(self.geometry.height * 0.55)
            if scene == "purple_backdrop":
                self._purple += 1             # one tap in the middle when the edge does nothing, on an empty spot only
                if self._purple != 5 or not gem_guard.plain_spot(shot, shot[0] // 2, int(shot[1] * 0.55)):
                    x, y = self._edge()
            elif self._costs(x, y):
                x, y = self._edge()
            print(f"[AUTO-UI] Reward ({scene}) detected: tapping ({x}, {y})", flush=True)
            self._tap(x, y)
            time.sleep(0.9)
            shot = None
        return True

    def _collect_rewards(self, max_taps: int = 60, max_s: float = 150.0) -> bool:
        """The rewards of a challenge that is over, opened by the game once the next entry is paid: about nine pages with
        a Next button, then as many taps to turn the cards over. The next battle cannot be started before the last one.
        Next is only tapped when it is recognised on a new picture. The cards are turned over from the empty left edge
        and from the middle in turn, never where a price or a button is. Ends on the Battle page, or on a page that
        belongs to somebody else. True if something was tapped."""
        import lucky_chest
        print("[AUTO-UI] Rewards of the challenge: collecting them", flush=True)
        end, collected, turned, other, row = time.monotonic() + max_s, 0, 0, 0, 0
        while collected + turned < max_taps and row < 30 and time.monotonic() < end and not self.stop_reason:
            kind, shot = self._screen_kind(), self._seen[0]
            if shot is None:
                time.sleep(1.0)
                continue
            button = lucky_chest.next_button(*shot)
            # "ok" and "popup" may be the blue light behind a card: the end screen is closed before the rewards open, and
            # a tap where the Close button of an event window is closes a real one and turns a card over as well
            if kind != "rewards" and (kind not in ("?", "combat", "ok", "popup") or self._home_menu(shot) or gem_guard.gem_buttons(shot)):
                other += 1                    # twice in a row: light effects may look like a button for a moment
                if other >= 2:
                    break
                time.sleep(0.7)
                continue
            other = 0
            if button is not None and (kind == "rewards" or self._harmless_next(shot, button)):
                x, y = (round(button[0] * self.geometry.width / shot[0]), round(button[1] * self.geometry.height / shot[1]))
                collected, row = collected + 1, 0
                print(f"[AUTO-UI] Reward {collected}: tapping Next at ({x}, {y})", flush=True)
            else:
                x, y = self._edge()
                if kind == "popup":
                    x, y = self.geometry.width // 2, int(round(self.geometry.height * 0.785))
                elif turned % 2 and gem_guard.no_button(shot, shot[0] // 2, int(shot[1] * 0.55)):
                    x, y = self.geometry.width // 2, int(self.geometry.height * 0.55)
                turned, row = turned + 1, row + 1
                saved = self._save_unknown(shot) if turned <= 12 else ""       # to recognise these pages next time
                print(f"[AUTO-UI] Reward shown: tapping ({x}, {y})" + (f", picture kept: {saved}" if saved else ""), flush=True)
            self._tap(x, y)
            time.sleep(1.1)
        print(f"[AUTO-UI] Rewards collected: {collected} Next, {turned} to see them", flush=True)
        self._unknown_since = self._gem_since = self._counter = None       # won gems change the counter
        if self._entry_paid_at is not None:
            self._entry_paid_at = time.monotonic()        # the page of the new entry only opens now
        return collected + turned > 0

    def _harmless_next(self, shot, button: tuple[int, int]) -> bool:
        """The yellow button of a page without the banner of the rewards: read first, it must show no number, no price
        and no word of the shop. Not readable = not tapped."""
        x, y = button[0] / shot[0], button[1] / shot[1]
        try:
            return gem_guard.plain_button(shot, (x - 0.20, y - 0.035, x + 0.20, y + 0.035), self._ocr)
        except Exception as error:
            print(f"[GEMS] screen not read: {error}", flush=True)
            return False

    def _more_time(self, deadline: float, seconds: float) -> float:
        """Opening rewards does not use up the time of a rematch, but not for ever."""
        self._extra -= 1
        return max(deadline, time.monotonic() + seconds) if self._extra >= 0 else deadline

    def _edge(self) -> tuple[int, int]:
        """A point of the empty left edge: no page of the game has a button there."""
        return max(2, int(round(self.geometry.width * 0.008))), int(round(self.geometry.height * 0.68))

    UNKNOWN_DIR = Path(__file__).resolve().parent / "runs" / "unknown_screens"

    def _pass_unknown(self) -> bool:
        """An animation that is not recognised stays up after the OK of an end screen (event chest, new reward...).
        It is tapped on the empty left edge: any tap goes on with an animation, and no page of the game has a button
        there (home, decks, list of game modes). Each picture is kept to recognise the screen next time."""
        if self._unknown_left <= 0 or self.friendly:
            return False
        now = time.monotonic()
        if self._unknown_since is None:
            self._unknown_since = now
        if now - self._unknown_since < 4.0:
            return False
        shot = self._screen()
        if shot is None:
            return False
        self._unknown_left -= 1
        self._unknown_since = now - 2.0           # the next tap 2 s later if nothing is recognised by then
        saved = self._save_unknown(shot)
        x, y = self._edge()
        print(f"[AUTO-UI] Unknown animation after the battle: tapping ({x}, {y})"
              + (f", picture kept: {saved}" if saved else ""), flush=True)
        self._tap(x, y)
        return True

    def _save_unknown(self, shot, keep: int = 40) -> str:
        try:
            from session_rules import rgba_to_png
            self.UNKNOWN_DIR.mkdir(parents=True, exist_ok=True)
            path = self.UNKNOWN_DIR / f"{time.strftime('%Y-%m-%d_%Hh%Mm%Ss')}_{self._unknown_left}.png"
            path.write_bytes(rgba_to_png(*shot))
            for old in sorted(self.UNKNOWN_DIR.glob("*.png"))[:-keep]:
                old.unlink()
            return path.name
        except Exception:
            return ""

    # bottom menu, on both sides of the middle tab: this light blue only when the Battle page is the open one
    HOME_TAB_BOXES = ((0.345, 0.928, 0.360, 0.945), (0.640, 0.928, 0.655, 0.945))

    def _on_home(self) -> bool:
        shot = self._look()
        return shot is not None and self._home_menu(shot)

    def _home_menu(self, shot) -> bool:
        return all(
            self._fraction(shot, box, lambda r, g, b: 60 < r < 87 and 95 < g < 119 and 128 < b < 154) >= 0.7
            for box in self.HOME_TAB_BOXES)

    # the whole yellow Battle button with the lines under its name
    BATTLE_AREA = (0.30, 0.765, 0.70, 0.865)

    SETTLE_AFTER_BATTLE_S = 5.0
    GEM_COUNTER = (0.775, 0.010, 0.935, 0.034)

    def _settled(self) -> bool:
        """After the last defeat of a challenge the page comes back with the yellow Battle button, counts the defeat,
        then turns the button into "Restart 10 gems" at the same place. A tap sent in between bought a new entry that
        nobody had asked for (2026-12-29). So a battle that has just ended leaves the button the time to change."""
        return self._yellow_since is not None and time.monotonic() - self._yellow_since >= self._settle_s

    def _gem_counter(self, shot):
        """The digits of the player's gems at the top of the screen, or None."""
        ink = gem_guard._ink(gem_guard._cut(shot, self.GEM_COUNTER)) if shot is not None else None
        return ink if ink is not None and 0.02 <= ink.mean() <= 0.7 else None

    def _tap_battle(self, x: int, y: int) -> bool:
        """Battle, tapped on a picture taken for this tap. False: the button is not a free Battle button any more, or
        the gems have changed since the last tap on it, and the session is over."""
        before, self._counter = self._counter, None
        if self._screen_kind() != "combat" or not self._settled():
            return False
        if self.reconnections > self._cuts_before and not self.ladder:      # whatever path led here
            return self._stop("the connection was cut, and the Battle button of the home page would start another mode")
        now = self._gem_counter(self._seen[0])
        if before is not None and now is not None and (before ^ now).mean() > 0.005:
            return self._stop("the number of gems changed after a tap on Battle: nothing more is tapped")
        self._counter = now
        self._tap(x, y, read_free=self._read_free)
        return True

    def _free_battle(self, *, challenge: bool = False) -> bool:
        """The yellow button on the screen starts a battle and costs nothing. Known on the home page, unless a gem is
        on it; on any other page (challenge, tournament, event) it is read first, and three readings that fail end
        the session."""
        self._read_free = False
        if not self._settled():
            return False
        home = self._on_home()
        if home and not self._costs(*self._battle_point()):
            self._away = None
            return True
        now = time.monotonic()
        if self._away is None:
            self._away = [now, 0]
        if now - self._away[0] < 2.0:
            return False                      # the next page is still coming in, or a won gem flies over the button
        shot, why = self._seen[0], ""
        try:
            free = shot is not None and gem_guard.free_battle(shot, self.BATTLE_AREA, self._ocr, challenge=challenge, home=home)
        except Exception as error:
            print(f"[GEMS] screen not read: {error}", flush=True)
            free, why = False, f" (Windows text reading does not work: {error})"
        if free:                              # reading takes seconds: the same page must still be there
            kind, after = self._screen_kind(), self._seen[0]
            if kind != "combat" or not gem_guard.same_page(shot, after) or not (home or gem_guard.no_price(after, self.BATTLE_AREA)):
                return False                  # another page: read again
            self._away[1] = 0
            self._read_free = True
            return True
        self._away[1] += 1
        if self._away[1] >= 3 and not challenge:
            self._stop("a yellow button is on the screen, but it could not be read as a free Battle button" + why)
        return False

    def _battle_point(self) -> tuple[int, int]:
        return self.geometry.ui.get("home_combat", (self.geometry.width // 2, int(round(self.geometry.height * 0.811))))

    @staticmethod
    def _ocr(png: bytes):
        from session_rules import ocr_words
        return ocr_words(png)

    def _asks_gems(self, kind: str) -> bool:
        """The last picture shows a gem price instead of the next battle. Not on the home page: an offer there changes
        nothing, and _free_battle reads its button when a gem is on it."""
        shot = self._seen[0]
        if kind not in ("?", "combat") or self.friendly or shot is None or not gem_guard.gem_buttons(shot) \
                or (kind == "combat" and self._on_home()):
            self._gem_since, self._gem_edges = None, 0
            return False
        if self._gem_since is None:
            self._gem_since = time.monotonic()
        return True

    def _pay_entry(self, kind: str = "?", *, stop: bool = True) -> bool:
        """A gem price is on the screen: enters or continues the challenge if it fits in the limit of the session.
        False = the session stops (or, without `stop`, is left to the player). The price is read twice, the button
        compared again just before the tap, the gems counted before the tap is sent, and one entry never gets a
        second tap. A price that goes away by itself, or an offer that the empty edge closes, changes nothing."""
        def no(reason: str) -> bool:
            if stop:
                return self._stop(reason)
            kept = self._save_unknown(self._seen[0]) if self._seen[0] is not None else ""
            print(f"[GEMS] {reason}: nothing tapped" + (f" (picture kept: {kept})" if kept else ""), flush=True)
            return False

        def close_offer() -> bool:
            if kind != "?" or not stop or self._gem_edges >= 3:
                return False
            self._gem_edges += 1
            x, y = self._edge()
            print(f"[AUTO-UI] Gem offer on the screen: tapping the empty edge ({x}, {y})", flush=True)
            self._tap(x, y)
            time.sleep(1.5)
            return True
        if self._entry_paid_at is not None:
            if time.monotonic() - self._entry_paid_at < 12.0:
                time.sleep(1.0)               # the game is still opening the challenge
                return True
            return no("a gem price is still shown after the tap of this entry; it is never tapped twice")
        if self._gem_since is None or time.monotonic() - self._gem_since < 1.0:
            time.sleep(0.5)                   # it may be a page that goes by
            return True
        if self.gem_limit <= 0:
            return close_offer() or no("this screen asks for gems, and the gem limit is 0")
        why = ""
        for _ in range(3):
            try:
                offer, why = self._read_offer()
                if why == "no gem button":
                    return True               # the page has changed: it is looked at again
                if offer is not None and self.gems_spent + offer.price > self.gem_limit:
                    return no(f"this entry costs {offer.price} gems, {self.gems_spent} of {self.gem_limit} "
                                      "are already spent")
                if offer is not None:
                    again, why = self._read_offer()
                    shot = self._seen[0]
                    if again is not None and (again.price, again.x, again.y) != (offer.price, offer.x, offer.y):
                        again, why = None, "two readings of the gem price do not agree"
                    if again is not None:
                        if _FINISH["asked"]:
                            return no("Stop after this match is on: no gems spent")
                        if gem_guard.unchanged(shot, self._look(), again.button):
                            self._tap_paid(again)
                            return True
                        why = "the screen changed just before the tap"
            except AdbLost:
                raise
            except Exception as error:
                why = f"the screen could not be read ({type(error).__name__})"
            print(f"[GEMS] {why}: no gems spent", flush=True)
            if why not in ("this looks like a shop offer", "this is not a known challenge or tournament screen",
                           "real money on the screen") or not close_offer():
                time.sleep(1.5)
        return no(f"no gems spent: {why}")

    def _read_offer(self):
        home = self._on_home()                # takes the picture that is read
        return gem_guard.read_offer(self._seen[0], self._ocr, self.BATTLE_AREA if home else None)

    def _tap_paid(self, offer) -> None:
        shot = self._seen[0]
        x, y = round(offer.x * self.geometry.width / shot[0]), round(offer.y * self.geometry.height / shot[1])
        self.gems_spent += offer.price
        self._entry_paid_at = time.monotonic()
        self._settle_s, self._counter = 1.0, None          # the next Battle button is the one of the new entry
        self._unknown_left = max(self._unknown_left, 8)    # the rewards of the last one may open with an animation
        print(f"[GEMS] Challenge entry: tapping ({x}, {y}) for {offer.price} gems "
              f"({self.gems_spent} of {self.gem_limit} spent this session)", flush=True)
        try:
            getattr(self.touch, "tap_once", self.touch.raw_tap)(x, y)
        except AdbLost as error:
            print(f"[GEMS] tap lost: {error}. The gems stay counted", flush=True)
        self._save_unknown(shot)

    def start_first_match(self, wait_s: float = 12.0, *, paid_only: bool = False) -> bool:
        """PLAY was pressed with no battle on: start one from the home page, a challenge page or an end screen.
        The page can be any page here, the shop too: only these two are touched, once recognised. `paid_only`: the
        first battle is left to the player, only a challenge entry that the gem limit allows is taken."""
        if self._in_battle():
            return True
        deadline = time.monotonic() + wait_s
        self._away, self._extra, self._purple = None, 10, 0
        while time.monotonic() < deadline and not self.stop_reason:
            kind = self._screen_kind()
            if kind == "searching":
                return True
            if self.gem_limit and self._asks_gems(kind):
                if not self._pay_entry(kind, stop=False):
                    print("[AUTO-UI] The entry was not paid: open the battle yourself, the AI then plays", flush=True)
                    return False
                if self._entry_paid_at is not None:
                    return self.quick_rematch()
            elif paid_only:
                return False
            elif kind == "popup":
                self._close_popup()
            elif kind == "trophy_ok":
                self._tap_trophy_ok()
            elif kind == "rewards":
                self._collect_rewards()
                deadline = self._more_time(deadline, wait_s)
            elif (kind == "result" or (kind == "ok" and self._friendly_result())
                  or (kind == "combat" and self._free_battle(challenge=True))):
                print("[AUTO-UI] Starting the first battle", flush=True)
                return self.quick_rematch()
            elif kind == "?" and self._close_reward():
                deadline = self._more_time(deadline, wait_s)
            time.sleep(0.7)
        if self.stop_reason:
            return False
        print("[AUTO-UI] Home page not recognised: nothing tapped. Open it and press Battle, the AI then plays",
              flush=True)
        return False

    def quick_rematch(
        self,
        *,
        screen_s: float = 12.0,
        accept_s: float = 60.0,
        ranked_wait_s: float = 25.0,
        poll_s: float = 0.3,
    ) -> bool:
        """All battle modes (friendly, ranked, trophy road, classic, challenges):
        - Waits for the end screen (Play Again / OK / Battle), closing any reward/chest along the way.
        - Taps as soon as the button settles (~1.5 s), verifies the tap worked, retries every 2.5 s (3 taps max).
        - Closes any reward/chest that pops up before or after tapping.
        - Friendly battles: leaves ~1m45 for the friend to accept and NEVER taps the home Battle button.
        - Ranked / Trophy / Classic / Challenge battles: follows Play Again or OK -> Battle cleanly.
        """
        w, h = self.geometry.width, self.geometry.height
        px, py = self.geometry.ui.get("play_again", (int(round(w * 0.344)), int(round(h * 0.826))))
        okx, oky = self.geometry.ui.get("result_ok_center", (w // 2, int(round(h * 0.80))))
        cx, cy = self.geometry.ui.get("home_combat", (w // 2, int(round(h * 0.811))))

        was_friendly = self.friendly
        self._unknown_since = self._away = None
        self._extra, self._purple = 10, 0
        deadline = time.monotonic() + screen_s
        kind = self._screen_kind()
        while kind in ("?", "trophy_ok", "popup"):
            if self._in_battle():
                return True
            if self.stop_reason:
                return True
            if time.monotonic() >= deadline:
                return False
            if self._asks_gems(kind):
                break                         # the gem price is dealt with below
            if kind == "trophy_ok":
                self._tap_trophy_ok()
                time.sleep(2.0)
            elif kind == "popup":
                self._close_popup()
                time.sleep(1.0)
            elif self._close_reward() or (self._entry_paid_at is not None and self._pass_unknown()):
                deadline = self._more_time(deadline, screen_s)
            else:
                time.sleep(poll_s)
            kind = self._screen_kind()
        if kind == "searching":
            return True                       # a search is on: wait_new_battle takes over, nothing is tapped

        if kind == "result":
            # Detect whether this is a friendly battle (empty blue ribbon for 1.5 s) or ranked/trophy road.
            is_friendly = True
            for _ in range(3):
                if not self._friendly_result():
                    is_friendly = False
                time.sleep(0.5)
            self.friendly = is_friendly
            mode_label = "Friendly battle" if self.friendly else "Ranked / Trophy battle"
            wait_s = accept_s if self.friendly else ranked_wait_s
        else:
            # Only OK or Battle on screen: if the previous battle was friendly, never tap Battle!
            if was_friendly:
                self.friendly = True
                return True
            self.friendly = False
            mode_label = "Battle"
            time.sleep(1.0)
            wait_s = ranked_wait_s

        # The other way out of an end screen where Play Again does nothing: its OK button, a little to the right of its
        # middle, where the Cancel button of a search that has just started cannot be hit.
        lx, ly = self.geometry.ui.get("result_ok", (int(round(w * 0.656)), int(round(h * 0.826))))
        lx += int(round(w * 0.055))
        leave_taps = 0
        replay_taps = ok_taps = combat_taps = trophy_taps = popup_taps = 0
        last_tap = 0.0
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and not self.stop_reason:
            if self._in_battle():
                print(f"[AUTO-UI] Next {mode_label.lower()} started", flush=True)
                return True
            kind = self._screen_kind()
            now = time.monotonic()
            if kind != "?":
                self._unknown_since = None
            if kind != "combat":
                self._away = None
            if self._asks_gems(kind):
                paid = self.gems_spent
                if not self._pay_entry(kind):
                    break
                if self.gems_spent > paid:
                    combat_taps, last_tap = 0, time.monotonic()
                    deadline = max(deadline, last_tap + wait_s)
            elif kind == "result":
                if replay_taps < 3 and (not replay_taps or now - last_tap >= 2.5):
                    replay_taps += 1
                    print(f"[AUTO-UI] {mode_label}: tapping Play Again ({replay_taps}/3)", flush=True)
                    self._tap(px, py)
                    last_tap = now
                elif replay_taps >= 3 and leave_taps < 2 and not self.friendly and now - last_tap >= 6.0:
                    # Seen on Null's Royale (2026-12-27), see Touch.raw_tap: the taps on this button had no effect.
                    leave_taps += 1
                    shot = self._screen()
                    saved = self._save_unknown(shot) if shot is not None else ""
                    print("[AUTO-UI] Play Again does nothing: going through OK, then Battle"
                          + (f" (picture kept: {saved})" if saved else ""), flush=True)
                    self._tap(lx, ly)
                    last_tap = now
                    self._unknown_left = 8
                    deadline = max(deadline, now + wait_s)
            elif kind == "ok" and not self.friendly:
                if ok_taps < 3 and (not ok_taps or now - last_tap >= 2.5):
                    ok_taps += 1
                    print(f"[AUTO-UI] {mode_label}: tapping OK ({ok_taps}/3)", flush=True)
                    self._tap(okx, oky)
                    last_tap = now
                    if ok_taps == 1:
                        self._unknown_left = 8
            elif kind == "combat" and not self.friendly:
                if combat_taps < 3 and (now - last_tap >= (2.5 if combat_taps else 1.0)) and self._free_battle():
                    now = time.monotonic()
                    deadline = max(deadline, now + min(wait_s, 10.0))        # reading the button took some of the time
                    if self._tap_battle(cx, cy):
                        combat_taps, last_tap = combat_taps + 1, now
                        print(f"[AUTO-UI] {mode_label}: tapping Battle ({combat_taps}/3)", flush=True)
            elif kind == "searching":
                print("[AUTO-UI] Searching for an opponent...", flush=True)
                return True
            elif kind == "trophy_ok":
                if trophy_taps < 3 and now - last_tap >= 2.0:
                    trophy_taps += 1
                    self._tap_trophy_ok()
                    last_tap = now
            elif kind == "rewards":
                if self._collect_rewards():
                    combat_taps, last_tap = 0, time.monotonic()
                    deadline = self._more_time(deadline, wait_s)
            elif kind == "popup":
                if popup_taps < 3 and now - last_tap >= 1.0:
                    popup_taps += 1
                    self._close_popup()
                    last_tap = now
            elif kind == "?":
                if self._close_reward():
                    deadline = self._more_time(deadline, wait_s)
                    self._unknown_since = None
                elif not combat_taps and (leave_taps or not replay_taps) and self._pass_unknown():   # else it is loading
                    deadline = self._more_time(deadline, wait_s)
            time.sleep(poll_s)
        if self.friendly:
            print("[AUTO-UI] The friend has not accepted yet", flush=True)
        return True

    def _screen_kind(self) -> str:
        kind = self._page_kind()
        if kind != "combat":
            self._yellow_since = None
        elif self._yellow_since is None:
            self._yellow_since = time.monotonic()
        return kind

    def _page_kind(self) -> str:
        shot = self._look()
        if shot is None:
            return "?"
        blue = self._fraction(shot, self.OK_BOX, lambda r, g, b: b > 200 and r < 140 and 120 < g < 215)
        yellow = self._fraction(shot, self.COMBAT_BOX, lambda r, g, b: r > 225 and 150 < g < 215 and b < 70)
        replay = self._fraction(shot, self.REPLAY_BOX, lambda r, g, b: r > 225 and 150 < g < 215 and b < 70)
        right_ok = self._fraction(shot, self.RIGHT_OK_BOX, lambda r, g, b: b > 200 and r < 140 and 120 < g < 215)
        if self._fraction(shot, self.CANCEL_BOX, lambda r, g, b: r > 200 and g < 120 and b < 120) >= 0.5:
            return "searching"
        if replay >= 0.2 and right_ok >= 0.5:
            return "result"
        if all(self._fraction(shot, box, lambda r, g, b: b > 200 and r < 140 and 110 < g < 215) >= 0.8
               for box in self.POPUP_BOXES):
            return "popup"
        if self._collect_page(shot):
            return "rewards"
        if yellow >= 0.35:
            return "combat"
        if self._fraction(shot, self.TROPHY_OK_BOX,
                          lambda r, g, b: b > 200 and r < 140 and 120 < g < 215) >= 0.35:
            return "trophy_ok"
        if blue >= 0.35:
            return "ok"
        return "?"

    @staticmethod
    def _collect_page(shot) -> bool:
        try:
            import lucky_chest
            return lucky_chest.collect_page(*shot) is not None
        except Exception:
            return False

    def wait_search(self, max_s: float = 1800.0) -> bool:
        """The game is still searching for an opponent: wait for as long as it does (30 min at most). A slow search
        at night used to end the whole series after 4 tries. True once a battle has started."""
        start = time.monotonic()
        while time.monotonic() - start < max_s and self._screen_kind() == "searching":
            print(f"[AUTO-UI] Still searching for an opponent ({(time.monotonic() - start) / 60:.0f} min): waiting",
                  flush=True)
            if self.wait_new_battle(30.0):
                return True
        return self._in_battle()

    def _ok_then_combat(self, timeout_s: float = 30.0) -> bool:
        """Sans bouton Rejouer : toucher OK, puis Combat sur l'ecran suivant. Ne touche rien d'autre,
        pour ne jamais annuler une recherche d'adversaire deja lancee."""
        w, h = self.geometry.width, self.geometry.height
        okx, oky = self.geometry.ui.get("result_ok_center", (w // 2, int(round(h * 0.80))))
        cx, cy = self.geometry.ui.get("home_combat", (w // 2, int(round(h * 0.811))))
        self._away, self._extra, self._purple = None, 10, 0
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.stop_reason or self._in_battle():
                return True
            kind = self._screen_kind()
            if self._asks_gems(kind):
                if self._pay_entry(kind):
                    deadline = self._more_time(deadline, timeout_s)
            elif kind == "ok":
                print(f"[AUTO-UI] OK button detected: tapping at ({okx}, {oky})", flush=True)
                self._tap(okx, oky)
                time.sleep(3.0)
            elif kind == "searching":
                return True       # wait_new_battle takes over
            elif kind == "trophy_ok":
                self._tap_trophy_ok()
                time.sleep(2.0)
            elif kind == "rewards":
                if self._collect_rewards():
                    deadline = self._more_time(deadline, timeout_s)
            elif kind == "popup":
                self._close_popup()
                time.sleep(1.5)
            elif kind == "result":
                time.sleep(1.5)   # Rejouer deja touche : l'adversaire n'a pas encore accepte, ne rien toucher
            elif kind == "combat" and not self._free_battle():
                time.sleep(0.5)
            elif kind == "combat":
                if self._tap_battle(cx, cy):
                    print(f"[AUTO-UI] Battle button detected: tapping at ({cx}, {cy})", flush=True)
                    return True   # recherche d'adversaire lancee : wait_new_battle prend le relais
            elif self._close_reward() or self._pass_unknown():
                deadline = self._more_time(deadline, timeout_s)
            else:
                time.sleep(1.5)
        return False

    def dismiss_result_screen(self, *, delay_s: float = 6.0) -> None:
        print(f"[AUTO-UI] Waiting {delay_s:.1f}s for end-of-match animation...", flush=True)
        time.sleep(delay_s)

    def start_next_match(self, *, last_won: bool | None, known_end: bool = False) -> bool:
        """Starts the next battle. `known_end`: the last battle really ended, so its end screen is up.
        Otherwise the screen must be recognised first: nothing is tapped blindly."""
        if last_won is False:
            self.consecutive_losses += 1
        elif last_won is True:
            self.consecutive_losses = 0
        if last_won is not None or known_end:
            self._entry_paid_at = None            # the battle of the entry that was paid is over
        self._settle_s, self._yellow_since, self._counter = self.SETTLE_AFTER_BATTLE_S, None, None

        if self.loss_limit and self.consecutive_losses >= self.loss_limit:
            if self.gem_restarts_used >= self.max_gem_restarts:
                print(f"AUTO STOP: {self.loss_limit} losses in a row (stop option enabled)", flush=True)
                return False
            self.gem_restarts_used += 1
            self.consecutive_losses = 0

        if self._lost_its_mode():
            return self._stop("the connection was cut, and the Battle button of the home page would start another mode")

        tap_again = True
        if known_end:
            self._unknown_left = 0                # given again by the OK of this end screen
            started = time.monotonic()
            if self.quick_rematch():
                return True
            # Fallback only if no end screen appeared within screen_s (12 s): avoid blind taps if late.
            left = 6.0 - (time.monotonic() - started)
            tap_again = left > 0
            if tap_again:
                self.dismiss_result_screen(delay_s=left)
        elif self.friendly:
            # Same friend: only Play Again, never OK then Battle, which would search for a stranger.
            self.quick_rematch()
            self.friendly = True
            return True
        elif self.probe is not None and self._screen_kind() in ("result", "ok", "combat", "popup", "rewards"):
            # Retry or startup on a recognised end/lobby screen: use the same verified fast rematch path.
            self.quick_rematch()
            return True

        px, py = self.geometry.ui.get(
            "play_again",
            (int(round(self.geometry.width * 0.344)), int(round(self.geometry.height * 0.826))),
        )
        # 1. Clic unique sur Rejouer une fois l'animation finie
        if not known_end and self._screen_kind() != "result":
            if self._in_battle() or self._ok_then_combat():
                return True
            self.recover_connection()
            print("[AUTO-UI] Screen not recognised: nothing tapped", flush=True)
            return True                       # wait_new_battle watches for a battle, then this is tried again
        if tap_again:
            print(f"[AUTO-UI] Tapping Play Again once at ({px}, {py})...", flush=True)
            self._tap(px, py)
        if self.probe is None:
            return True

        time.sleep(4.0)
        if self._in_battle():
            print("[AUTO-UI] Next match detected via probe!", flush=True)
            return True

        # 1b. Pas de Rejouer (combat classique, defi, Null's Royale) : OK puis Combat
        if self._ok_then_combat():
            return True

        # 2. Recompense ou coffre : on ferme par le bord vide de l'ecran, puis on ne touche que ce qui est reconnu
        print("[AUTO-UI] Not in battle yet: clearing rewards...", flush=True)
        for _ in range(3):
            self._tap(*self._edge())
            time.sleep(1.0)
            if self._in_battle():
                return True
        if self._screen_kind() != "?":
            self._ok_then_combat()
        return True


# ---------------------------------------------------------------- boucle
def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checkpoint", default=str(DEFAULT_CHECKPOINT))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=26789)
    parser.add_argument("--adb", default=DEFAULT_ADB)
    parser.add_argument("--serial", default=DEFAULT_SERIAL)
    parser.add_argument("--probe", default=str(EXPECTED_PROBE_PATH))
    parser.add_argument("--libg-build-id", default=EXPECTED_LIBG_BUILD_ID)
    parser.add_argument("--ruleset-id", default=RULESET_ID)
    parser.add_argument("--geometry-profile", type=Path, default=DEFAULT_GEOMETRY_PROFILES)
    parser.add_argument("--resolution", default=None)
    parser.add_argument("--device", default="auto", help="auto (CUDA si dispo sinon CPU), cuda ou cpu.")
    parser.add_argument(onnx_card.FLAG, action="store_true",
                        help="ONNX models (GolemSmash, CRYPtonite, fast Mastermind) on the graphics card through DirectML, "
                             "when the DirectML pack is installed and the card is faster than the processor.")
    parser.add_argument("--deterministic", action="store_true", default=True)
    parser.add_argument("--hybrid", action="store_true",
                        help="Mode hybride recommande (gate reactif + placements quasi-deterministes + anti-fuite 10).")
    parser.add_argument("--gate-temp", type=float, default=0.8, help="Temperature du gate en mode hybride.")
    parser.add_argument("--action-temp", type=float, default=0.2, help="Temperature carte/case en mode hybride.")
    parser.add_argument("--stochastic", action="store_true", help="Active l'echantillonnage stochastique au lieu du meilleur coup.")
    parser.add_argument("--observe-only", action="store_true")
    parser.add_argument("--mirror-x", action="store_true")
    parser.add_argument("--min-play-interval-ms", type=int, default=60,
                        help="Rest between two gestures. SF-Net has always used 20 ms; 250 ms made the others skip a decision.")
    parser.add_argument("--confirm-window-ms", type=int, default=1600)
    parser.add_argument("--sync-confirm", action="store_true", help="Attente bloquante de confirmation au lieu du suivi asynchrone.")
    parser.add_argument("--no-rich", action="store_true", help="Desactive observe-atomic (telemetrie riche).")
    parser.add_argument("--no-record", action="store_true",
                        help="N'enregistre pas les combats tick par tick (recordings/replays.db).")
    parser.add_argument("--record-db", default=None, help="Base SQLite des enregistrements (defaut recordings/replays.db).")
    parser.add_argument("--telemetry-url", default="",
                        help="Opt-in remote telemetry endpoint (uploads recorded matches from replays.db).")
    parser.add_argument("--max-decisions", type=int, default=0)
    parser.add_argument("--loop-matches", type=int, default=1)
    parser.add_argument("--auto-ui", action="store_true")
    parser.add_argument("--start-battle", action="store_true",
                        help="Start the first battle too: taps Battle on the home page, in the game mode shown there.")
    parser.add_argument("--gem-limit", type=int, default=0,
                        help="Gems this session may spend to enter or continue a challenge or a tournament (0 = never).")
    parser.add_argument("--max-gem-restarts", type=int, default=0,
                        help="How many times --stop-after-losses is ignored. Spends no gem, despite its name.")
    parser.add_argument("--stop-after-losses", type=int, default=3,
                        help="Arret apres N defaites consecutives (0 = jamais, joue toutes les parties demandees).")
    parser.add_argument("--emotes", default="off", help="Emote mode: off, nice_low, nice_medium, random.")
    parser.add_argument("--emote-button", default="",
                        help="X,Y of the button that opens the emote menu, in pixels of a 900x2000 screen.")
    parser.add_argument("--rating-rules", default="",
                        help="JSON of the session stop rules on trophies / medals / league steps (session_rules.py).")
    parser.add_argument("--artifact-dir", type=Path)
    parser.add_argument("--no-strict-gate", action="store_true")
    args = parser.parse_args(argv)
    # GolemSmash has a legacy observe-only environment setting. Apply it
    # before either stock touch backend or the menu automator is created.
    if (Path(args.checkpoint).suffix.lower() == ".onnx"
            and os.environ.get("GS_OBSERVE_ONLY", "").strip().lower() in ("1", "true", "yes", "on")):
        args.observe_only = True
        args.auto_ui = args.start_battle = False
    return args


def battle_wait_look(automator, args):
    """What wait_for_battle does from time to time: looks for the window of a lost connection, on another thread (a look
    can take many seconds, and a battle that starts must be seen at once). When its button was tapped, the search
    the game was in is gone: the series goes on from the menus if the Battle button of the home page is the right one."""
    taps, told = automator.reconnections, []

    def look() -> None:
        if automator.reconnections > taps:
            if automator.goes_on_alone() and int(getattr(args, "loop_matches", 1) or 1) > 1:
                raise ReadLost("the connection was lost while a battle was awaited")
            if not told:
                told.append(True)
                print("[AUTO-UI] The connection was lost before the battle: Light does not know which mode to start "
                      "again. Start the battle in the game", flush=True)
        if args.auto_ui:                          # read each time: auto-play can be switched off meanwhile
            automator.reconnect_soon()
    return look


def wait_for_battle(probe: Probe, gate: Gate, timeout: float = 3600.0, idle=None, idle_every_s: float = 20.0) -> dict:
    """`idle`: called from time to time while no battle is read (the window of a lost connection is looked for)."""
    deadline = time.monotonic() + timeout
    idle_at = time.monotonic()
    while time.monotonic() < deadline:
        if idle is not None and time.monotonic() - idle_at >= idle_every_s:
            idle()
            idle_at = time.monotonic()
        try:
            status = probe.request("live-status", tries=1)
            gate.verify_tick(status, require_active=False)
            raw = probe.observe()
        except BridgeError:
            time.sleep(0.4)
            continue
        if raw.get("ended") or not raw.get("players"):
            time.sleep(0.4)
            continue
        if sorted(int(p["owner"]) for p in raw["players"]) == [0, 1] and any(p.get("hand") for p in raw["players"]):
            fresh, last_tick = True, int(raw.get("tick") or 0)
            for _ in range(4):
                time.sleep(0.3)
                try:
                    raw = probe.observe()
                except BridgeError:
                    fresh = False
                    break
                tick_now = int(raw.get("tick") or 0)
                if raw.get("ended") or not raw.get("players") or tick_now <= last_tick:
                    fresh = False
                    break
                last_tick = tick_now
            if not fresh:
                time.sleep(0.4)
                continue
            try:
                gate.verify_tick(probe.request("live-status", tries=1), require_active=True)
            except BridgeError as error:
                if "refusing" in str(error):
                    raise  # securite : une sonde qui refuse des commandes arrete tout
                # gestionnaire en cours de revalidation au tout debut du combat : on reessaie
                print(f"[probe] battle not confirmed yet ({error}), retrying...", flush=True)
                time.sleep(0.5)
                continue
            return raw
        time.sleep(0.4)
    raise BridgeError("no readable battle before timeout")


OVERLAY_FLAG = HERE / "overlay.flag"          # cree par l'appli (interrupteur "Show unit names")
OVERLAY_BOARD = HERE / "overlay_board.json"   # lu par board_overlay.py


_AB_MEMO: dict = {"tick": -1, "slots": {}}


# ---------------------------------------------------------------- the AI's side
# The readers put our player first, but they cannot always prove it (local_side.py): when both hands can be read, the
# elixir bar and the first cards played decide, and the battle starts again on the other side if needed.
from local_side import known_accounts as _known_accounts, remember_account as _remember_account  # noqa: E402


class SideSwitch(BridgeError):
    """The AI was playing the wrong side: play the same battle again as `owner`."""

    def __init__(self, owner: int, tick: int = 0) -> None:
        super().__init__("wrong side")
        self.owner, self.tick = owner, tick




def _both_hands_visible(raw: dict) -> bool:
    pls = raw.get("players") or ()
    return len(pls) == 2 and all(p.get("hand") for p in pls)


UNSURE_SIDE = "first player, will be checked at the first card"


def _side_unproved(raw: dict) -> bool:
    """The reader could not prove which side is ours: it must be seen on screen."""
    if raw.get("sideKnown"):
        return False
    return raw.get("sideKnown") is False or _both_hands_visible(raw)


def _choose_owner(raw: dict) -> tuple[int, str]:
    """(camp de l'IA, comment il a ete choisi)."""
    pls = raw.get("players") or ()
    if raw.get("sideKnown"):
        return int(pls[0]["owner"]), "probe order"
    # Compte connecte lu dans le profil du jeu (lecteur Null's) : fiable pour tout compte et tout deck.
    game_acc = raw.get("localAccountId")
    if isinstance(game_acc, int) and game_acc > 0:
        mine = [int(p["owner"]) for p in pls if p.get("accountId") is not None and int(p["accountId"]) == game_acc]
        if len(mine) == 1:
            return mine[0], "game account"
    if _both_hands_visible(raw):
        known = _known_accounts()
        mine = [int(p["owner"]) for p in pls if p.get("accountId") is not None and int(p["accountId"]) in known]
        if len(mine) == 1:
            return mine[0], "known account"
        return int(pls[0]["owner"]), UNSURE_SIDE
    if raw.get("sideKnown") is False:
        return int(pls[0]["owner"]), "known account" if raw.get("sideHint") == "account" else UNSURE_SIDE
    return int(pls[0]["owner"]), "probe order"


def _player(raw: dict, owner: int) -> dict:
    return next((p for p in raw.get("players") or () if int(p.get("owner", -1)) == int(owner)), {})


def _hand_card(pl: dict, slot: int) -> int | None:
    for h in pl.get("hand") or ():
        if int(h.get("handIndex", -1)) == int(slot):
            return int(h.get("cardId", 0))
    return None


def _side_evidence(before: dict, after: dict, owner: int, slot: int) -> int:
    """+1 si la pose vient bien de notre camp, -1 si elle vient de l'autre, 0 si on ne sait pas."""
    def played(o: int) -> bool:
        b, a = _player(before, o), _player(after, o)
        cb, ca = _hand_card(b, slot), _hand_card(a, slot)
        try:
            dropped = float(a.get("elixir") or 0) < float(b.get("elixir") or 0) - 0.9
        except (TypeError, ValueError):
            dropped = False
        return cb is not None and ca is not None and cb != ca and dropped
    me, other = played(owner), played(1 - owner)
    if me and not other:
        return 1
    if other and not me:
        return -1
    return 0


def _screen_elixir(touch) -> float | None:
    """Elixir affiche par la barre rose en bas de l'ecran (celle du joueur local)."""
    try:
        shot = touch.screencap_rgba() if hasattr(touch, "screencap_rgba") else None
        if shot is not None:
            w, h, px = shot
        else:
            if not getattr(touch, "adb", ""):
                return None
            r = subprocess.run([touch.adb, "-s", touch.serial, "exec-out", "screencap"], capture_output=True,
                               timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            data = r.stdout
            w = int.from_bytes(data[0:4], "little"); h = int.from_bytes(data[4:8], "little")
            hdr = next((k for k in (16, 12) if len(data) - k >= w * h * 4), None)
            if hdr is None or w <= 0 or h <= 0:
                return None
            px = memoryview(data)[hdr:hdr + w * h * 4]
        # calibre sur 900x2000 : barre a y=1960, 0 elixir a x=244, 10 elixir a x=867
        y = int(0.98 * h)
        right = None
        for x in range(int(240 / 900 * w), w):
            i = (y * w + x) * 4
            if px[i] > 180 and px[i + 2] > 150 and px[i + 1] < 120:
                right = x
        if right is None:                     # no bar: another screen, or an empty bar. It proves nothing
            return None
        return max(0.0, min(10.0, (right * 900.0 / w - 244.0) / 62.3))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Champion abilities of card forms Light's NR16.635 catalog does not know (e.g. the evolved Archer Queen):
# the strict join needs the exact ability name, cooldown, charges and champion card id, so the
# ability was silently dropped and the AI never used it. Tie it back to the champion card of the deck.
# ---------------------------------------------------------------------------
_ABILITY_LOGGED: set = set()
# Real elixir cost of abilities the catalog does not have (it borrows another champion's spec).
_REAL_ABILITY_COST = {"BarbarianKing_Ability": 3.0}


def _norm_name(text) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


def _ability_spec_for(raw, ability_specs: dict, deck: set, taken: frozenset = frozenset()):
    """The deck's ability spec this runtime ability belongs to, or None when it is ambiguous."""
    spec = ability_specs.get(raw.action_data_name)
    if spec is not None and spec.source_card_id in deck:
        return spec
    in_deck = [a for a in ability_specs.values() if a.source_card_id in deck]
    if not in_deck:
        return None
    n = _norm_name(raw.action_data_name)
    try:
        import name_maps
        card_of = lambda cid: _norm_name(name_maps.card_name(cid) or "")  # noqa: E731
    except Exception:
        card_of = lambda cid: ""  # noqa: E731
    hits = [a for a in in_deck
            if n and (n.startswith(_norm_name(a.ability_id)) or _norm_name(a.ability_id).startswith(n)
                      or (card_of(a.source_card_id) and n.startswith(card_of(a.source_card_id))))]
    if len(hits) == 1:
        return hits[0]
    if hits:
        return None
    # No name match (a card newer than the catalog, e.g. Barbarian King played as Skeleton King): a hero
    # ability goes to the deck's only hero card, a champion ability to the deck's champion (one per deck).
    hero = "hero" in n
    pool = [a for a in in_deck if ("hero" in a.ability_id.lower()) == hero and a.ability_id not in taken]
    return pool[0] if len(pool) == 1 else None


def _tolerant_player_runtime(project):
    from dataclasses import replace

    from native_runner.rich_telemetry_adapter import normalized_ability_cooldown_ms

    def run(player, *, ordinary_deck, card_specs, ability_specs, canonical_ids, rich_objects, visible_keys,
            observed_tick):
        raws = tuple(getattr(player, "ability_runtime", None) or ())
        real_cost: dict = {}
        if raws and ability_specs:
            deck = {int(c) for c in ordinary_deck}
            # 1st pass by name; a deck can hold two champions (challenges), e.g. ArcherQueen_EV1_Ability +
            # BarbarianKing_Ability: once the Queen is matched by name, the King gets the remaining champion.
            first = {}
            for raw in raws:
                sp = ability_specs.get(raw.action_data_name)
                sp = sp if sp is not None and sp.source_card_id in deck else _ability_spec_for(raw, ability_specs, deck)
                if sp is not None:
                    first[id(raw)] = sp
            taken = frozenset(sp.ability_id for sp in first.values())
            new_raws, objects, real_cost = [], None, {}
            for raw in raws:
                spec = first.get(id(raw)) or _ability_spec_for(raw, ability_specs, deck, taken)
                if spec is None:
                    if raw.action_data_name not in _ABILITY_LOGGED:
                        _ABILITY_LOGGED.add(raw.action_data_name)
                        print(f"[ABILITY] unknown ability '{raw.action_data_name}' (gid {raw.action_data_global_id}, "
                              f"cooldown {raw.configured_cooldown_ms} ms, charges {raw.max_charges}): not usable", flush=True)
                    new_raws.append(raw)
                    continue
                cd = normalized_ability_cooldown_ms(spec)
                charges = spec.charges if spec.charges is not None else 0
                keys = raw.champion_entity_keys
                obj = rich_objects.get(keys[0]) if len(keys) == 1 else None
                fixed = (raw.action_data_name != spec.ability_id or raw.configured_cooldown_ms != cd
                         or raw.max_charges != charges
                         or (obj is not None and obj.card_id != spec.source_card_id))
                if not fixed:
                    new_raws.append(raw)
                    continue
                if raw.action_data_name not in _ABILITY_LOGGED:
                    _ABILITY_LOGGED.add(raw.action_data_name)
                    print(f"[ABILITY] '{raw.action_data_name}' (cooldown {raw.configured_cooldown_ms} ms, charges "
                          f"{raw.max_charges}, champion card {getattr(obj, 'card_id', None)}) used as {spec.ability_id} "
                          f"of card {spec.source_card_id}", flush=True)
                if raw.action_data_name in _REAL_ABILITY_COST:
                    real_cost[spec.ability_id] = _REAL_ABILITY_COST[raw.action_data_name]
                new_raws.append(replace(raw, action_data_name=spec.ability_id, configured_cooldown_ms=cd,
                                        max_charges=charges))
                if obj is not None and obj.card_id != spec.source_card_id:
                    objects = dict(rich_objects) if objects is None else objects
                    objects[keys[0]] = replace(obj, card_id=spec.source_card_id)
            player = replace(player, ability_runtime=tuple(new_raws))
            if objects is not None:
                rich_objects = objects
        out = project(player, ordinary_deck=ordinary_deck, card_specs=card_specs, ability_specs=ability_specs,
                      canonical_ids=canonical_ids, rich_objects=rich_objects, visible_keys=visible_keys,
                      observed_tick=observed_tick)
        if real_cost:
            # the borrowed spec keeps the other champion's elixir cost: put back the real one
            states = []
            for st in out.ability_runtime_states:
                cost = real_cost.get(st.ability_id)
                states.append(replace(st, elixir_cost=cost) if cost is not None and st.elixir_cost != cost else st)
            out = replace(out, ability_runtime_states=tuple(states))
        return out

    return run


def _ability_buttons_visible(touch) -> tuple[bool, bool] | None:
    """(bouton gauche visible, bouton droit visible) d'apres le badge d'elixir rose de chaque bouton."""
    try:
        shot = touch.screencap_rgba() if hasattr(touch, "screencap_rgba") else None
        if shot is not None:
            w, h, px = shot
        else:
            if not getattr(touch, "adb", ""):
                return None
            r = subprocess.run([touch.adb, "-s", touch.serial, "exec-out", "screencap"], capture_output=True,
                               timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            data = r.stdout
            w = int.from_bytes(data[0:4], "little"); h = int.from_bytes(data[4:8], "little")
            hdr = next((k for k in (16, 12) if len(data) - k >= w * h * 4), None)
            if hdr is None or w <= 0 or h <= 0:
                return None
            px = memoryview(data)[hdr:hdr + w * h * 4]

        def pink(fx0, fy0, fx1, fy1) -> float:
            n = m = 0
            for y in range(int(fy0 * h), int(fy1 * h), 2):
                for x in range(int(fx0 * w), int(fx1 * w), 2):
                    i = (y * w + x) * 4
                    rr, gg, bb = px[i], px[i + 1], px[i + 2]
                    n += 1
                    if rr > 170 and bb > 140 and gg < 110:
                        m += 1
            return m / max(1, n)
        # badges calibres sur 900x2000 : gauche (20..80, 1530..1600), droite (730..790, 1530..1600)
        return (pink(20 / 900, 0.765, 80 / 900, 0.80) > 0.08, pink(730 / 900, 0.765, 790 / 900, 0.80) > 0.08)
    except Exception:
        return None


def _deck_ability_cards(raw: dict | None, owner: int, ability_specs: dict) -> list[int]:
    """Cartes a capacite du deck, dans l'ordre du deck, lues par la sonde.

    cardParameter & 0xF = forme de la carte (0 normale, 1 evolution, 2 heros). Les champions
    (capacite qui n'est pas une capacite de heros) ont toujours leur bouton.
    """
    if not isinstance(raw, dict):
        return []
    hero_ab = {}
    for aid, spec in (ability_specs or {}).items():
        cid = getattr(spec, "source_card_id", None)
        if cid is not None:
            hero_ab[int(cid)] = "hero" in str(aid).lower()
    out: list[int] = []
    for pl in raw.get("players") or ():
        if int(pl.get("owner", -1)) != int(owner):
            continue
        for e in sorted(pl.get("deck") or (), key=lambda d: int(d.get("deckSlot", 0))):
            cid = int(e.get("cardId", 0))
            if cid not in hero_ab:
                continue
            form = int(e.get("cardParameter") or 0) & 0xF
            if (hero_ab[cid] and form == 2) or not hero_ab[cid]:
                out.append(cid)
    return out


def _ability_button(obs, owner: int, source_entity, ability_specs: dict | None = None,
                    touch=None, raw: dict | None = None) -> tuple[int, list]:
    """Bouton a taper pour une capacite, d'apres l'ecran du jeu (et non l'ordre du modele).

    Observe en jeu : le heros qui vient en premier dans le deck est TOUJOURS a gauche (2), meme seul ;
    le second a droite (1) ; un deck a un seul heros l'a a droite. Deux capacites sur le terrain :
    ordre du deck. Une seule, bouton pas encore connu : on regarde l'ecran (badge d'elixir) une fois.
    Chaque carte garde ensuite son bouton jusqu'a la fin du match.
    """
    tick = int(getattr(obs, "tick", 0) or 0)
    if tick < _AB_MEMO["tick"]:            # nouveau match
        _AB_MEMO["slots"] = {}
    _AB_MEMO["tick"] = tick
    slots: dict = _AB_MEMO["slots"]
    specs = ability_specs or {}
    found: list[tuple[int, int | None]] = []   # (source, carte)
    deck: tuple = ()
    try:
        me = next(pl for pl in obs.players if int(pl.owner) == int(owner))
        deck = tuple(int(c) for c in (getattr(me, "deck", ()) or ()))
        for ab in getattr(me, "ability_runtime_states", ()) or ():
            sid = getattr(ab, "source_entity", None)
            if sid is None or any(f[0] == int(sid) for f in found):
                continue
            spec = specs.get(getattr(ab, "ability_id", None))
            card = getattr(spec, "source_card_id", None)
            if card is None:
                ent = next((e for e in getattr(obs, "entities", ()) or () if int(e.entity_id) == int(sid)), None)
                card = getattr(ent, "card_id", None)
            found.append((int(sid), int(card) if card is not None else None))
    except Exception:
        pass
    info = [f"{sid}:{card}" for sid, card in found]
    src_card = next((c for sid, c in found if source_entity is not None and sid == int(source_entity)), None)
    # 1) La sonde connait les heros du deck : 1er du deck -> gauche (2), 2e -> droite (1), seul -> droite.
    deck_ab = _deck_ability_cards(raw, owner, specs)
    if src_card is not None and src_card in deck_ab:
        info.append("deck:" + ",".join(str(c) for c in deck_ab))
        if len(deck_ab) >= 2:
            return (2 if deck_ab.index(src_card) == 0 else 1), info
        return 1, info
    if len(found) >= 2:
        def deck_pos(item):
            sid, card = item
            return (deck.index(card) if card in deck else 99, sid)
        ordered = sorted(found, key=deck_pos)
        for i, (sid, card) in enumerate(ordered[:2]):
            slots[card if card is not None else ("e", sid)] = 2 if i == 0 else 1   # 1er du deck -> gauche
    if source_entity is None:
        return 1, info
    key = src_card if src_card is not None else ("e", int(source_entity))
    if key not in slots and len(found) == 1 and touch is not None and not getattr(touch, "dry_run", False):
        vis = _ability_buttons_visible(touch)
        if vis is not None and vis[0] != vis[1]:
            slots[key] = 2 if vis[0] else 1
            info.append("screen:" + ("left" if vis[0] else "right"))
    return int(slots.get(key, 1)), info


# Cartes sorties apres la version des modeles : nom affiche dans l'overlay (le modele, lui, voit la carte proche).
NEW_CARD_NAMES = {26000108: "BarbarianKing"}
_UNNAMED_SEEN: set = set()


def _write_overlay(obs: Any, owner: int, unknown_card_map: dict | None = None, raw: dict | None = None) -> None:
    """Pour l'affichage des noms sur le terrain : unites visibles (nom, camp, position, PV).
    Lecture seule, ecrit seulement si l'interrupteur est active."""
    if not OVERLAY_FLAG.exists():
        return
    try:
        import name_maps
        # Nom interne lu par la sonde dans les donnees du jeu (ex. une evolution sortie apres nos tables) :
        # sert quand nos tables ne connaissent pas l'unite.
        game_names = {}
        for item in (raw or {}).get("objects") or ():
            if isinstance(item, dict) and item.get("name"):
                game_names[int(item.get("nativeObjectId", 0) or 0)] = str(item["name"])
        units = []
        for e in obs.entities:
            kind = str(e.entity_kind or "").lower()
            if "tower" in kind or "king" in kind or "projectile" in kind:
                continue
            if e.hitpoints is not None and e.hitpoints <= 0:
                continue
            x, y = e.position
            name = (name_maps.entity_unit_name(e) or name_maps.entity_card_name(e)
                    or game_names.get(int(e.entity_id)))  # None = cadre sans nom
            if not name:
                key = (getattr(e, "native_data_global_id", None), e.card_id)
                if key not in _UNNAMED_SEEN:
                    _UNNAMED_SEEN.add(key)
                    print(f"[NAME?] unit without name: dataGlobalId={key[0]} cardId={key[1]} "
                          f"kind={getattr(e, 'entity_kind', None)} enemy={e.owner is not None and int(e.owner) != owner}", flush=True)
            if unknown_card_map and e.card_id is not None:
                orig = next((k for k, v in unknown_card_map.items() if v == int(e.card_id)), None)
                if orig is not None:
                    name = NEW_CARD_NAMES.get(orig, name)
            units.append({"id": int(e.entity_id), "name": name,
                          "enemy": e.owner is not None and int(e.owner) != owner,
                          "x": round(float(x)), "y": round(float(y)),
                          "hp": e.hitpoints, "mhp": e.max_hitpoints})
        tmp = OVERLAY_BOARD.with_suffix(".tmp")
        tmp.write_text(json.dumps({"t": time.time(), "tick": int(obs.tick), "tick_ms": TICK_MS,
                                   "owner": owner, "units": units}), "utf-8")
        os.replace(tmp, OVERLAY_BOARD)
    except Exception:
        pass  # l'affichage ne doit jamais gener l'IA


def _defense_snapshot(obs: Any, owner: int) -> dict:
    """Pour le rapport de defense : troupes ennemies dans ma moitie (et pres de mes tours), PV de mes tours."""
    try:
        def mine(y: float) -> bool:
            return y < 16000 if owner == 0 else y > 16000
        threats, near = 0, 0
        lanes = [0, 0]
        my_towers = [t for t in obs.towers if int(t.owner) == owner]
        for e in obs.entities:
            if e.owner is None or int(e.owner) == owner:
                continue
            if str(e.entity_kind) not in ("troop", "building") and "troop" not in str(e.entity_kind):
                continue
            if e.hitpoints is not None and e.hitpoints <= 0:
                continue
            x, y = e.position
            if not mine(y):
                continue
            threats += 1
            left = x < 9000 if owner == 0 else x >= 9000  # gauche/droite vues depuis MON ecran
            lanes[0 if left else 1] += 1
            if any(abs(x - t.position[0]) < 7000 and abs(y - t.position[1]) < 7000 for t in my_towers):
                near += 1
        hp = {}
        for t in my_towers:
            t_left = t.position[0] < 9000 if owner == 0 else t.position[0] >= 9000
            key = "king" if t.tower_kind == "king" else ("left" if t_left else "right")
            hp[key] = round(float(t.hitpoints or 0.0))
        return {"threats": threats, "threats_near": near, "threat_lanes": lanes, "tower_hp": hp}
    except Exception:
        return {}


def _screen_rows_off(landed: dict, owner: int) -> float:
    """Rows between the landing and the tile asked, as seen on screen: + is lower, closer to our King."""
    return float(landed["dy"]) if owner == 1 else -float(landed["dy"])


def _check_row_shift(touch: Any, tracker: "PendingActionTracker", owner: int, state: dict, out: Path) -> None:
    """Null's Royale: its rows were never measured in Light AI. Watch where our own cards land and move the taps by
    one row when they are all off by one in the same direction. At most twice in a match."""
    if state["changes"] >= 2:
        return
    fresh = [p for p in tracker.landed[state["from"]:]
             if abs(p["dx"]) <= 1.6 and abs(p["dy"]) <= 2.5           # the Miner and tunnel cards start at the King
             and 2 <= (p["cell"][1] if owner == 1 else 31 - p["cell"][1]) <= 29]     # the back row is clamped
    if len(fresh) < 6:
        return
    rows = [round(_screen_rows_off(p, owner)) for p in fresh[-10:]]
    for off in (1, -1):
        if rows.count(off) >= 0.8 * len(rows):
            touch.geometry = dataclasses.replace(touch.geometry, row_shift=touch.geometry.row_shift - off)
            state["from"], state["changes"] = len(tracker.landed), state["changes"] + 1
            _diag(out, f"[PLACE] {rows.count(off)} of the last {len(rows)} cards landed one tile too "
                       f"{'low' if off > 0 else 'high'}: taps moved by one row (row_shift {touch.geometry.row_shift:+.0f})")
            return


def _placement_summary(tracker: "PendingActionTracker", out: Path) -> dict | None:
    """How many of our troops and buildings appeared on the tile asked (kept in result.json)."""
    landed = [p for p in tracker.landed if abs(p["dx"]) <= 4 and abs(p["dy"]) <= 4]
    if not landed:
        return None
    off = sum(1 for p in landed if abs(p["dx"]) >= 0.75 or abs(p["dy"]) >= 0.75)
    _diag(out, f"[PLACE] {len(landed)} landings, {off} a tile or more away from the tile asked")
    return {"landings": len(landed), "off_tile": off}


EMOTE_CLOSE_S = 0.25          # the emote menu slides out before a card can be tapped


def _emote_step(engine: Any, tapper: Any, touch: Any, obs: Any, raw: dict, owner: int, viz: Any,
                record: dict) -> bool:
    """Feeds the emote engine this step's match state; opens the emote menu when it picks one (the emote
    itself is tapped at the start of the next step). True when the menu was opened."""
    import emotes as _emotes
    crowns = raw.get("crownsRaw") or (0, 0)

    def hp(mine: bool) -> dict:
        out_hp = {}
        for t in obs.towers:
            if (int(t.owner) == owner) != mine:
                continue
            left = t.position[0] < 9000 if owner == 0 else t.position[0] >= 9000
            out_hp["king" if t.tower_kind == "king" else ("left" if left else "right")] = float(t.hitpoints or 0.0)
        return out_hp
    elapsed_ms = int(obs.tick) * TICK_MS
    state = _emotes.StepState(
        t_s=elapsed_ms / 1000.0, crowns_me=int(crowns[owner]), crowns_foe=int(crowns[1 - owner]),
        my_hp=hp(True), foe_hp=hp(False), threats_near=int(record.get("threats_near") or 0),
        act_prob=float(viz.get("act_prob") or 0.0) if isinstance(viz, dict) else 0.0,
        pending_plays=len(obs.pending_actions), since_play_s=time.monotonic() - float(touch.last_play or 0.0),
        in_overtime=_battle_phase(elapsed_ms) in ("overtime", "tiebreak"),
    )
    key = engine.step(state)
    if not key or not tapper.begin(key):
        return False
    record["emote"] = key
    print(f"[EMOTE] {_emotes.LABEL.get(key, key)} ({engine.last_reason}, {engine.count}/{engine.target})", flush=True)
    return True


def _diag(out: Path, message: str) -> None:
    """Affiche une ligne de diagnostic ET la garde dans <dossier de la partie>/diagnostic.log."""
    print(message, flush=True)
    try:
        with (out / "diagnostic.log").open("a", encoding="utf-8") as fp:
            fp.write(time.strftime("%H:%M:%S") + " " + message + "\n")
    except Exception:
        pass



# Mode de partie : le lecteur CR liste les donnees du jeu pointees par la bataille (commande battle-info,
# lecture seule). Le mode (Ladder, tournoi, ...) en fait partie ; on garde la liste brute dans result.json
# pour affiner, et on retient le premier nom qui ressemble a un mode.
_MODE_WORDS = ("ladder", "tournament", "challenge", "friendly", "pathof", "legend", "ranked", "trophy",
               "kingspath", "kings_path", "kingpath", "draft", "2v2", "touchdown", "event", "clanwar", "riverrace",
               "boat", "duel", "party", "classic", "grand", "training", "practice", "mode")


def _read_battle_info(probe: "Probe") -> dict:
    try:
        info = probe.request("battle-info", tries=1)
    except Exception as err:  # lecteur plus ancien ou Null's : pas de commande battle-info
        return {"error": str(err)[:120]}
    if not isinstance(info, dict) or not info.get("ok"):
        return {"error": str((info or {}).get("error", "no answer"))[:120]}
    try:
        import name_maps
        cards = set(name_maps._tables()["card_name"].values()) | set(name_maps._tables()["gid_name"].values())
    except Exception:
        cards = set()
    refs = [r for r in info.get("refs") or () if isinstance(r, dict) and r.get("name")]
    # L'arene du match est la donnee fiable ; les autres noms trouves au hasard ne disent rien du mode.
    mode = arena_of_refs(refs)
    return {"mode_name": mode, "refs": refs[:300]}


TRAINING_CAMP = "TrainingCamp"      # battle against a trainer: no emote button, the red cross that quits is in its place


def game_mode_of_refs(refs) -> dict:
    """Game mode and its template in the answer of battle-info (world+0x1B0, then +0x18 and +0x38), as the Rootless reader
    puts them in its frames. With root they are nowhere else: over 1000 battles, "Ladder", "Friendly", "Challenge_..."."""
    out = {}
    for sub, name in ((0x18, "game_mode"), (0x38, "mode_template")):
        for r in refs or ():
            if (isinstance(r, dict) and r.get("root") == "world" and r.get("off") == 0x1B0 and r.get("sub") == sub
                    and str(r.get("name") or "").isprintable() and r.get("name")):
                out[name], out[name + "_gid"] = str(r["name"]), r.get("gid")
                break
    return out


def battle_mode(arena: str | None, refs) -> str | None:
    """"Trophy Road", "Challenge", "Friendly Battle"... None when the reader does not say (Null's)."""
    from tick_recorder import mode_of
    gm = game_mode_of_refs(refs)
    return mode_of(arena, gm.get("game_mode"), gm.get("mode_template"))


def installed_version(adb, serial: str, package: str) -> str | None:
    """Version code of the game on the emulator: the readers with root do not know it."""
    try:
        text = subprocess.run([str(adb), "-s", serial, "shell", "dumpsys", "package", package], capture_output=True,
                              timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.decode("utf-8", "replace")
    except Exception:
        return None
    found = re.search(r"\bversionCode=(\d+)", text)
    return found.group(1) if found else None


def arena_of_refs(refs) -> str | None:
    for r in refs or ():
        if (isinstance(r, dict) and r.get("root") == "manager" and r.get("off") == 168
                and (str(r.get("name", "")).startswith("Arena_") or r.get("name") == TRAINING_CAMP)):
            return str(r["name"])
    return None


def model_bridge_name(loaded) -> str:
    """Name of the model's bridge kept with a recorded battle. Mastermind and CRYPtonite come before GolemSmash: their
    classes are built on GolemSmash's, so they have both marks."""
    for mark, name in (("is_sfnet", "SF-Net"), ("is_mastermind", "Mastermind"), ("is_cryptonite", "CRYPtonite"), ("is_golemsmash", "GolemSmash"),
                       ("is_buttercup", "Buttercup"), ("is_planc", "Plan C"), ("is_cr_rl", "cr-rl")):
        if getattr(loaded, mark, False):
            return name
    return "Light V4"


def run_single_match(
    args: argparse.Namespace,
    *,
    probe: Probe,
    gate: Gate,
    identity: dict,
    loaded,
    bundle,
    geometry: Geometry,
    touch: Touch,
    out: Path,
    force_owner: int | None = None,
    force_tick: int = 0,                      # when it was seen: an earlier clock is another battle
    tally: dict | None = None,                # kept by the caller: what was counted before an interruption
) -> dict:
    from native_runner.contracts import ActionKind, EpisodeConfigV1
    from native_runner.training.v4.factory import build_episode_tensorizer_v4
    from native_runner.training.v4.policy_session import PolicySessionV4

    out.mkdir(parents=True, exist_ok=True)
    touches_before = len(touch.log)           # le journal des touches sert a toute la serie
    print("waiting for a battle...", flush=True)
    # after a change of side the battle is on screen: if it just ended, the series must not wait for it
    waiting = _LIVE.get("automator")
    raw = wait_for_battle(probe, gate, timeout=3600.0 if force_owner is None else 20.0,
                          idle=battle_wait_look(waiting, args) if waiting is not None and not args.observe_only else None)
    _fill_missing_kinds(raw)
    battle_info = _read_battle_info(probe)
    if battle_info.get("mode_name"):
        print(f"[MODE] {battle_info['mode_name']}", flush=True)
    recorder = None                          # enregistrement tick par tick (lecture seule, sans donnee personnelle)
    if not getattr(args, "no_record", False):
        try:
            from tick_recorder import DEFAULT_DB, TickRecorder
            recorder = (tally or {}).get("recorder")
            if recorder is None or recorder.closed or int(raw.get("tick") or 0) < (recorder.last_tick or 0):
                recorder = TickRecorder(getattr(args, "record_db", None) or DEFAULT_DB)
            if tally is not None:
                tally["recorder"] = recorder
            recorder.add(raw)
        except Exception as rec_err:
            print(f"[RECORD] recorder unavailable: {rec_err}", flush=True)
            recorder = None

    unknown_card_map: dict[int, int] = {}
    _sanitize_raw_cards(raw, bundle, unknown_card_map)

    owner, owner_how = _choose_owner(raw)
    if raw.get("sideKnown") or int(raw.get("tick") or 0) < force_tick:
        force_owner = None
    if force_owner is not None:               # seen on screen a moment ago, surer than the accounts
        owner, owner_how = force_owner, "elixir bar or first card"
        if hasattr(probe, "set_local_side"):
            probe.set_local_side(owner, not args.observe_only)
    # Verification toujours active quand les deux mains sont visibles (Null's), meme avec un compte connu :
    # si l'adversaire est un compte deja retenu (launcher partage, ami), la barre d'elixir tranche.
    side_check = {"open": force_owner is None and _side_unproved(raw), "pending": []}

    def both_sides(frame: dict) -> dict:
        """The frame with the hands of both sides. The Rootless reader keeps the opponent's apart."""
        return (probe.side_frame() if hasattr(probe, "side_frame") else None) or frame

    def side_found(side: int) -> None:
        side_check["open"] = False
        acc = _player(first_raw, side).get("accountId")
        if acc is not None and not args.observe_only:             # a watched battle may be a stranger's
            _remember_account(int(acc))
        if hasattr(probe, "set_local_side"):
            probe.set_local_side(side, not args.observe_only)

    opponent_tracker = OpponentDeckTracker(1 - owner)
    opponent_tracker.update(raw)
    trophies_start, trophies_enemy = (_player(raw, side).get("trophies") for side in (owner, 1 - owner))   # Clash Royale only

    placeholder = tuple(range(26000000, 26000008))
    decks = [placeholder, placeholder]
    deck_forms = [(0,) * 8, (0,) * 8]
    for player in raw["players"]:
        deck_list = player.get("deck") or ()
        cards = tuple(int(c["cardId"]) for c in deck_list)
        if len(cards) == 8:
            seat = int(player["owner"])
            decks[seat] = cards
            safe_forms = []
            for c in deck_list:
                fc = _deck_slot_form(c)
                spec = bundle.card_specs.get(int(c["cardId"]))
                if spec is not None:
                    if fc == 2 and len(spec.ability_ids) != 1:
                        fc = 0
                    elif fc == 1 and spec.evolution is None:
                        fc = 0
                else:
                    fc = 0
                safe_forms.append(fc)
            deck_forms[seat] = tuple(safe_forms)
    shown_enemy = decks[1 - owner] if decks[1 - owner] != placeholder else ()      # Null's shows both decks
    decks[1 - owner] = opponent_tracker.deck

    episode = EpisodeConfigV1(
        ruleset_id=args.ruleset_id, deck0=decks[0], deck1=decks[1], seed=0,
        decision_hz=20.0 / DECISION_TICKS, event_driven_decisions=False,
        tags={"deck0_form_availability": deck_forms[0], "deck1_form_availability": deck_forms[1]},
    )
    use_hybrid = bool(getattr(args, "hybrid", False))
    use_stochastic = bool(getattr(args, "stochastic", False))
    use_sample = use_hybrid or use_stochastic
    if getattr(loaded, "is_sfnet", False):
        from sfnet_adapter import SfNetSession
        session = SfNetSession(loaded, owner=owner)
    elif getattr(loaded, "is_mastermind", False):
        from mastermind_adapter import MastermindSession
        session = MastermindSession(loaded, owner=owner)      # its author's own draw: the mode switch does not apply
        session._track_actions = session._track_actions and not (args.observe_only or touch.dry_run)
    elif getattr(loaded, "is_cryptonite", False):
        from cryptonite_adapter import CryptoniteSession
        session = CryptoniteSession(loaded, owner=owner)      # its author's own draw: the mode switch does not apply
        session._track_actions = session._track_actions and not (args.observe_only or touch.dry_run)
    elif getattr(loaded, "is_golemsmash", False):
        from golemsmash_adapter import GolemSmashSession
        # GolemSmash tire ses actions comme le bot.py de son auteur (temperature 0.25).
        session = GolemSmashSession(loaded, owner=owner, temperature=0.25, sample=True)
        # GolemSmash: plain taps on the exact centre of the tile, whatever the humanized touch settings say. No idle touches on the hand (a selected card
        # could be deselected by the next play) and no curved drags (135 to 210 ms, a tap 40 ms).
        touch._human = None
        touch._hover_enabled = False
        _raise_priority(0x00000080)      # GolemSmash: HIGH, about 20 ms of one core every 250 ms
        touch._human_drag_rate = 0.0
        session._track_actions = session._track_actions and not (args.observe_only or touch.dry_run)     # nothing is spent when nothing is tapped
        # ce que le modele recoit a chaque decision (en-tete par nom + lignes d'entites), pour verification
        # (environ 4 Mo par match : seulement si LIGHT_GS_OBS=1)
        if os.environ.get("LIGHT_GS_OBS") == "1":
            session.dump_path = Path(out) / "golemsmash_obs.jsonl"
    elif getattr(loaded, "is_buttercup", False):
        from buttercup_adapter import ButtercupSession
        session = ButtercupSession(loaded, owner=owner, sample=use_sample,
                                   gate=("sampled" if use_sample else "threshold"))  # hybride = tirage (comme avant 08h52)
    elif getattr(loaded, "is_planc", False):
        from planc_adapter import PlanCSession
        session = PlanCSession(loaded, owner=owner)      # its own timing, then its best card and tile: the mode switch does not apply
    elif getattr(loaded, "is_cr_rl", False):
        from cr_rl_adapter import CrRlSession
        temp = float(getattr(args, "action_temp", 0.2)) if use_hybrid else 1.0
        session = CrRlSession(loaded, owner=owner, sample=use_sample, temperature=temp)
    else:
        # The model's tracker learns the opponent's cards as they are played (v4_view.py). It used to be given eight
        # made-up cards, and refuses a card that is not among them.
        def enemy_is(cards: tuple) -> Any:
            both = {f"deck{owner}": episode.deck0 if owner == 0 else episode.deck1, f"deck{1 - owner}": tuple(cards)}
            return SimpleNamespace(tags=episode.tags, **both)     # EpisodeConfigV1 refuses an unknown (empty) deck
        try:
            tensorizer = build_episode_tensorizer_v4(enemy_is(shown_enemy), actor_owner=owner)
        except ValueError:                        # a deck this version does not know in full: learn it on the way
            shown_enemy = ()
            tensorizer = build_episode_tensorizer_v4(enemy_is(()), actor_owner=owner)
        tensorizer.reject_unknown_public_semantics = False
        if use_hybrid:
            loaded.model.set_ppo_gate_temperature(float(getattr(args, "gate_temp", 0.8)))
            loaded.model.set_ppo_action_temperature(float(getattr(args, "action_temp", 0.2)))
            loaded.model.set_ppo_rollout_sampling(True)
        elif use_stochastic:
            loaded.model.set_ppo_gate_temperature(1.0)
            loaded.model.set_ppo_action_temperature(1.0)
            loaded.model.set_ppo_rollout_sampling(True)
        session = PolicySessionV4(loaded.model, tensorizer, device=args.device,
                                  sample=use_sample)

    tracker_cls = GolemPendingActionTracker if getattr(loaded, "is_golemsmash", False) else PendingActionTracker
    pending_tracker = tracker_cls(block_duration_s=1.0, owner=owner)
    event_tracker = EventTracker()
    emote_engine, emote_tapper = None, None
    if battle_info.get("mode_name") == TRAINING_CAMP and str(getattr(args, "emotes", "off") or "off") != "off":
        print("[EMOTE] off for this match: Training Camp has the quit button where the emotes are", flush=True)
    elif str(getattr(args, "emotes", "off") or "off") != "off" and not args.observe_only:
        try:
            import emotes as _emotes
            button = _emotes.parse_button(getattr(args, "emote_button", "") or _emotes.DEFAULT_BUTTON)
            if button is None:
                raise ValueError(f"emote button {getattr(args, 'emote_button', '')!r} is not x,y")
            emote_engine = _emotes.EmoteEngine(str(args.emotes))
            emote_tapper = _emotes.EmoteTapper(touch, button)
            print(f"[EMOTE] mode {args.emotes}: about {emote_engine.target} emotes this match", flush=True)
        except Exception as emote_err:
            print(f"[EMOTE] off for this match: {emote_err}", flush=True)
            emote_engine, emote_tapper = None, None
    row_check = {"from": 0, "changes": 0}                # Null's: do our cards land on the tile asked?
    guard = {"illegal": 0, "in_a_row": 0, "off": False}   # illegal-tile guard (turned off if it blocks too much)

    effect_catalog = None
    ability_specs: dict = {}
    use_rich = bool(getattr(loaded, "is_golemsmash", False)) or not bool(getattr(args, "no_rich", False))      # GolemSmash always needs the rich frame
    if use_rich:
        try:
            from native_runner.card_specs import build_card_catalog
            from native_runner.rich_telemetry_adapter import load_default_effect_catalog
            effect_catalog = load_default_effect_catalog()
            ability_specs = {a.ability_id: a for a in build_card_catalog().abilities}
        except Exception:
            use_rich = False

    rich_frames = 0
    total_frames = 0

    timing: dict[str, Any] = {"obs_ms": 0.0, "obs_fail": 0, "obs_samples": [], "inf_samples": []}
    # Null's Royale : la lecture riche renvoie a chaque fois tout l'historique d'evenements de la sonde
    # (~7-8 Mo de JSON, 0,5-1 s). On la fait au plus une fois par seconde ; entre deux, lecture normale
    # (~6 Ko, ~20 ms) pour que l'IA decide aussi vite que sur Clash Royale.
    rich_every_s = 0.0
    if "nulls_reader" in str(getattr(args, "probe", "") or "") and use_rich:
        # Lecteur externe Null's : la vue riche ne contient pas l'historique d'evenements (quelques Ko),
        # on la lit donc a chaque decision, comme cr_reader sur Clash Royale.
        rich_every_s = 0.0
        print("[NULLS] reader: rich view every frame (abilities, evolutions)", flush=True)
    elif _is_nulls_probe(args) and use_rich:
        # La lecture riche sert surtout aux boutons de capacite (heros / champions). Sans carte a
        # capacite dans le deck, on s'en passe completement ; sinon une fois toutes les 3 s.
        rich_every_s = 3.0 if _deck_ability_cards(raw, owner, ability_specs) else float("inf")
        print("[NULLS] heavy probe read: " + ("every 3 s (ability card in deck)" if rich_every_s == 3.0
              else "off (no ability card in deck)"), flush=True)
    rich_clock = {"last": 0.0}
    watch = ReadWatch()
    playing = _LIVE["automator"]
    if playing is not None:
        playing.battle_seen(battle_info, raw)
        if args.auto_ui and not args.observe_only:
            watch.on_cut, watch.on_back = playing.reconnect_soon, playing.battle_back
    bad_frames: set[str] = set()

    def observe():
        nonlocal rich_frames, total_frames
        total_frames += 1
        _t_obs = time.monotonic()
        timing["read_start"] = time.perf_counter()
        try:
            seen = _observe_inner()
            watch.seen(int(seen[1].tick), () if seen[0].get("ended") else
                       [int(c.get("cardId") or 0) for c in _player(seen[0], owner).get("deck") or ()],
                       seen[0].get("duelRound"))
            return seen
        except BridgeError as read_err:
            watch.failed(read_err)
            raise
        except Exception as bad:              # a half-read frame (elixir over 10, card 0...): skip it
            read_err = BridgeError(f"unusable frame ({type(bad).__name__}: {str(bad)[:120]})")
            if str(read_err) not in bad_frames:
                bad_frames.add(str(read_err))
                _diag(out, f"[probe] {read_err}: skipped")
            watch.failed(read_err)
            raise read_err from bad
        finally:
            timing["obs_ms"] = (time.monotonic() - _t_obs) * 1000.0
            timing["read_s"] = time.perf_counter() - timing["read_start"]
            timing["obs_samples"].append(timing["obs_ms"])

    def _observe_inner():
        nonlocal rich_frames, total_frames
        rich_clock["heavy"] = False
        probe.last_rich = None
        if use_rich and (rich_every_s <= 0 or time.monotonic() - rich_clock["last"] >= rich_every_s):
            payload, snap = probe.observe_atomic()
            rich_clock["last"] = time.monotonic()  # compte a partir de la FIN de la lecture
            rich_clock["heavy"] = rich_every_s > 0
            if snap is not None:
                rich_frames += 1
        else:
            payload, snap = probe.observe(), None
        _fill_missing_kinds(payload)
        _sanitize_raw_cards(payload, bundle, unknown_card_map)
        if snap is not None:
            _sanitize_raw_cards(snap, bundle, unknown_card_map)
        if recorder is not None:
            try:
                recorder.add(payload)
            except Exception as rec_err:
                print(f"[RECORD] frame skipped: {rec_err}", flush=True)
        return payload, build_observation(
            payload, owner, bundle, args.ruleset_id,
            pending_tracker=pending_tracker,
            event_tracker=event_tracker,
            opponent_tracker=opponent_tracker,
            rich_snapshot=snap,
            effect_catalog=effect_catalog,
            ability_specs=ability_specs,
        )

    while True:                               # ReadWatch ends this if nothing can be read
        try:
            first_raw, first = observe()
            break
        except BridgeError:
            time.sleep(0.15)
            watch.check()
    local_player = next(p for p in first.players if p.owner == owner)
    start_elixir = float(local_player.elixir_exact or 0.0)
    # FirstLight V4 models: the board exactly as in their training (v4_view.py). The other models read it as it is.
    v4_view = None
    if isinstance(session, PolicySessionV4) and os.environ.get("LIGHT_V4_VIEW") != "0":     # "0": as in v1.4.0, to compare
        from v4_view import V4View
        v4_view = V4View(owner, bundle.card_specs, decks[owner], shown_enemy)
        v4_view.update(first_raw)
    session.start_episode(v4_view.apply(first) if v4_view else first, initial_elixir={
        owner: start_elixir,
        1 - owner: v4_view.enemy_start_elixir(int(first.tick), start_elixir) if v4_view else start_elixir})
    (out / "identity.json").write_text(json.dumps({
        "mode": "observe-only" if args.observe_only else "touch", "owner": owner,
        "checkpoint_sha256": loaded.checkpoint_sha256, "geometry": geometry.to_dict(),
        "decks": decks, "start_tick": first.tick, "gate": identity,
        "rich_telemetry": use_rich,
        "async_play": not bool(getattr(args, "sync_confirm", False)),
        "deterministic": not bool(getattr(session, "sample", use_sample)),
    }, indent=2), "utf-8")
    mode_tag = "observe only" if args.observe_only else ("async tap" if not getattr(args, "sync_confirm", False) else "sync confirm")
    print(f"AI side = {owner} ({mode_tag}, rich={'ON' if rich_frames else 'OFF'}; {owner_how})", flush=True)
    print(f"DECK_ACTIVE = {json.dumps(list(decks[owner]))}", flush=True)
    if getattr(loaded, "is_golemsmash", False):
        deck_note = _gs_deck_note(session, loaded, first_raw, owner)
        if deck_note:
            _diag(out, deck_note)
    elif hasattr(session, "knows_card"):
        import name_maps
        real = {v: k for k, v in unknown_card_map.items()}       # a card newer than the tables is shown as another one
        new = []
        for c in decks[owner]:
            n, shown = name_maps.card_name(real.get(c, c)), name_maps.card_name(c)
            if n and not session.knows_card(n):
                new.append(f"{n} (it takes it for {shown})" if shown and shown != n and session.knows_card(shown) else n)
        if new:
            _diag(out, f"[DECK] WARNING: this model does not know {', '.join(new)}: it plays it badly or never")
    live = None                               # affichage seulement (fenetre compacte), jamais donne au modele
    try:
        from live_view import LiveView, pretty
        live = LiveView(owner, bundle.card_specs, _elixir_bar_ms)
        live.enemy.start(first.tick, start_elixir)
    except Exception as live_err:
        _diag(out, f"[LIVE] view unavailable: {live_err}")

    # The same battle goes on after an interruption: keep its log and its counts.
    kept = dict(tally) if tally and "tick" in tally and first.tick >= tally["tick"] else {}
    if hasattr(session, "resume"):
        session.resume(kept.get("session"))         # CRYPtonite, Mastermind: their memory of the battle
    decisions, plays = kept.get("decisions", 0), kept.get("plays", 0)
    confirmed_plays, failed_plays = kept.get("confirmed", 0), kept.get("failed", 0)
    elixir_sum = kept.get("elixir_sum", 0.0)
    full_elixir_since: float | None = None
    pace = GamePace()
    last_decided_tick = -1
    first_decision_tick = 90
    ended = False
    end_streak = 0
    crowns = (0, 0)
    last_winner: int | None = None
    sync_confirm = bool(getattr(args, "sync_confirm", False))
    # SF-Net choisit lui-meme ses ticks de decision : il faut lui montrer des trames plus souvent
    target_step_s = getattr(session, "decision_ticks", DECISION_TICKS) * TICK_MS / 1000.0
    pacer = ReadPacer(target_step_s) if hasattr(session, "decision_ticks") else None
    decide_errors: dict[str, int] = {}
    inactive_since: float | None = None  # sonde inactive depuis (tolerance de revalidation)
    gs_model = bool(getattr(loaded, "is_golemsmash", False))
    tick_pacer = None
    if gs_model and pacer is not None and os.environ.get("LIGHT_GS_TICK_PACER", "1") != "0":
        # GolemSmash: decide on a fresh picture, right after ticks 0, 5, 10, ... Every read tells the pacer where the ticks are.
        tick_pacer = pacer = TickPacer(target_step_s, every=int(session.decision_ticks))
        session.lag_ticks = max(0.0, float(session.lag_ticks) - 0.5)      # cards count about half a tick sooner: walking units are moved ahead by that much less
        plain_observe = observe

        def observe():
            timing["early"] = False
            raw, seen = plain_observe()
            timing["early"] = tick_pacer.saw(int(seen.tick), timing["read_start"], timing["read_s"])
            return raw, seen
    # Mastermind and CRYPtonite read the board like GolemSmash, but they learned with one decision every 5 ticks: none in between.
    gs_wake = gs_model and not (getattr(loaded, "is_mastermind", False) or getattr(loaded, "is_cryptonite", False)) and os.environ.get("LIGHT_GS_BP_WAKE", "1") != "0"
    gs_rate, gs_prev = 1.0 / 56.0, None      # elixir per tick, last (tick, elixir)
    # GolemSmash: handle periodic checks between decisions.
    def check_live_status():
        nonlocal inactive_since
        started = time.perf_counter()
        try:
            gate.verify_tick(probe.request("live-status"))
            inactive_since = None
        except BridgeError as error:
            if "refusing" in str(error):
                raise  # securite : une sonde qui refuse des commandes arrete tout
            # sonde qui revalide sa partie (quelques secondes) : on ne coupe qu'apres 20 s
            if inactive_since is None:
                inactive_since = time.monotonic()
                _diag(out, f"[probe] inactive during battle ({error}): waiting")
            elif time.monotonic() - inactive_since > 20.0:
                raise ReadLost(str(error)) from error
        return (time.perf_counter() - started) * 1000.0

    def update_view(payload):
        nonlocal live
        if live is not None:
            try:
                live.update(payload)
            except Exception as live_err:
                _diag(out, f"[LIVE] view stopped: {live_err}")
                live = None

    checked_at = None
    with RotatingJsonlWriter(out / "decisions.jsonl", append=bool(kept)) as log:
        while not ended:
            watch.check()
            loop_t0 = frame_t = time.monotonic()   # frame_t: when the board the model decides on was read
            gs_t0 = time.perf_counter()
            # Garde-fous de coherence avant le LSTM : horloge monotone, tick >= 90, au moins un Roi present.
            has_king = any(t.tower_kind == "king" for t in first.towers)
            if v4_view is not None:
                v4_view.update(first_raw)
            # These models were trained on one decision every DECISION_TICKS game ticks. Waiting on the PC's clock
            # alone made 27-29% of the decisions one tick late: wait for the game's own tick.
            too_early = pacer is None and 0 <= last_decided_tick and first.tick < last_decided_tick + DECISION_TICKS
            if (
                first.tick < first_decision_tick
                or first.tick <= last_decided_tick
                or too_early
                or not has_king
                or first_raw.get("ended")     # the battle is over: no more plays, only wait for the result
            ):
                # lecture a chaque tick : si le tick n'a pas encore change, on relit vite pour ne pas le rater
                time.sleep(0.01 if too_early or (pacer is not None and first.tick == last_decided_tick) else 0.05)
                try:
                    first_raw, first = observe()
                except BridgeError:
                    time.sleep(0.15)
                    continue
                ended = bool(first_raw.get("ended"))
                if ended and isinstance(first_raw.get("winner"), int):
                    last_winner = int(first_raw["winner"])
                end_streak = end_streak + 1 if ended else 0
                crowns = first_raw.get("crownsRaw") or (0, 0)
                ended = end_streak >= 3 and (max(crowns) >= 3 or end_streak >= 10)
                continue
            # Verifie live-status toutes les 10 frames pour diviser par 2 les allers-retours TCP.
            live_ms = 0.0
            if decisions % 10 == 0 and (not gs_model or checked_at != decisions):
                live_ms = check_live_status()
                if gs_model:
                    checked_at = decisions
                    if live_ms >= TICK_MS:
                        # A slow startup check cost at least a tick. Read again before deciding.
                        last_decided_tick = first.tick
                        continue
            record: dict[str, Any] = {"tick": first.tick, "t": time.time(),
                                      "obs_ms": round(timing["obs_ms"], 1)}
            if live_ms >= 50:
                record["live_ms"] = round(live_ms, 1)
            if timing["obs_fail"]:
                record["obs_fail"] = timing["obs_fail"]
                timing["obs_fail"] = 0
            if args.max_decisions and decisions >= args.max_decisions:
                break
            # SF-Net choisit ses ticks : le faire attendre ici le ferait decider sur une trame deja vieille.
            # Le geste precedent est fini (touch.play attend), 20 ms entre deux gestes suffisent.
            gap_ms = 20 if pacer is not None else args.min_play_interval_ms
            wait_ms = gap_ms - (time.monotonic() - touch.last_play) * 1000
            if wait_ms > 0:
                time.sleep(wait_ms / 1000.0)
                # The frame was read before this wait: right after a play (the follow-up card of a combo) the
                # model decided on a board 50-100 ms old. Decide on the board as it is now.
                if wait_ms >= 30:
                    try:
                        first_raw, first = observe()
                        frame_t = time.monotonic()
                        record["tick"], record["reread_ms"] = first.tick, round(wait_ms)
                    except BridgeError:
                        pass
                    if first_raw.get("ended"):
                        continue             # the battle ended during the wait: no tap on the end screen
                    if v4_view is not None:
                        v4_view.update(first_raw)
            if pace.add(int(first.tick), frame_t):
                print("[SLOW] MuMu runs slowly on this PC: some cards may be lost. Close the other heavy programs.", flush=True)
            me_now = next(p for p in first.players if p.owner == owner)
            if not gs_model:
                update_view(first_raw)
            elixir_sum += float(me_now.elixir_exact or 0.0)
            eff_el = float(first.action_mask.reasons.get("effective_elixir", 0.0))
            now_mono = time.monotonic()
            if eff_el >= 9.8 and len(first.pending_actions) == 0 and any(first.action_mask.hand_slots):
                if full_elixir_since is None:
                    full_elixir_since = now_mono
            else:
                full_elixir_since = None
            force_act = (
                (not use_stochastic)
                and full_elixir_since is not None
                and (now_mono - full_elixir_since) >= 1.0
            )
            try:
                if hasattr(session, "raw"):
                    session.raw = first_raw   # GolemSmash, Plan C, cr-rl, Buttercup : trame brute (main, deck, parametres de carte)
                if hasattr(session, "rich"):
                    session.rich = getattr(probe, "last_rich", None)
                if hasattr(session, "blocked_cells"):   # GolemSmash builds its own placement mask: give it the cells closed after a failed play
                    session.blocked_cells = tuple(c for c in list(pending_tracker.blocked_cells) if pending_tracker.is_cell_blocked(*c))
                if hasattr(session, "note_lost"):       # Mastermind remembers its last move: not one that never landed
                    session.note_lost(pending_tracker.lost)
                decision = session.decide(v4_view.apply(first) if v4_view else first, force_act=force_act)
                if getattr(session, "graph_error", ""):
                    # Light Probe could not record its decision on this card: it still uses the card, the ordinary way
                    _diag(out, f"[WARN] the fast way on the graphics card is not available ({session.graph_error}) -> the card is used the ordinary way")
                    session.graph_error = ""
            except Exception as decide_err:
                msg = f"{type(decide_err).__name__}: {decide_err}"
                if _card_failed(args.device, msg):
                    # The card failed: once it has, every decision after it fails too. Skipping them would leave the
                    # AI idle for the whole battle, so the error goes up: the match loop loads the same model on the
                    # processor and the battle goes on.
                    raise
                _diag(out, f"[WARN] tick {first.tick}: decision skipped ({msg})")
                if decide_errors.get(msg, 0) < 2:
                    import traceback
                    _diag(out, traceback.format_exc(limit=6))
                decide_errors[msg] = decide_errors.get(msg, 0) + 1
                log.write_record({"tick": first.tick, "t": time.time(), "error": msg[:300]})
                last_decided_tick = first.tick
                time.sleep(target_step_s)
                continue
            last_decided_tick = first.tick
            if gs_model:
                pending_tracker.note_decision(int(first.tick))
            viz_payload = getattr(decision, "viz", None)

            def show_view():
                nonlocal live
                if isinstance(viz_payload, dict):
                    try:
                        slots_out = []
                        for s in viz_payload.get("slots", []):
                            cname = s.get("card")
                            if not cname:
                                cid = s.get("card_id")
                                spec = bundle.card_specs.get(int(cid)) if cid else None
                                cname = spec.name if spec is not None else f"Slot {int(s.get('slot', 0)) + 1}"
                            slots_out.append({
                                "slot": int(s.get("slot", 0)),
                                "card": pretty(cname) if live is not None else str(cname),
                                "prob": round(float(s.get("prob", 0.0)), 3),
                                "playable": bool(s.get("playable", False)),
                            })
                        viz_out = {
                            "act_prob": round(float(viz_payload.get("act_prob", 0.0)), 3),
                            "chosen_slot": viz_payload.get("chosen_slot"),
                            "elixir": round(float(me_now.elixir_exact or 0.0), 1),
                            "slots": slots_out,
                        }
                        if live is not None:
                            try:
                                viz_out["live"] = live.snapshot(first_raw, first, timing["obs_ms"] + decision.inference_ms)
                            except Exception as live_err:
                                _diag(out, f"[LIVE] view stopped: {live_err}")
                                live = None
                        print(f"AI_VIZ = {json.dumps(viz_out, allow_nan=False)}", flush=True)
                    except Exception:
                        pass

            if not gs_model:
                show_view()                   # other models: view first, as before
            record["actions"] = []
            played_in_step = 0
            _t_touch = time.monotonic()
            if emote_tapper is not None and emote_tapper.key is not None:
                try:
                    emote_tapper.finish()        # the emote menu opened last step: send the emote before any play
                    if any(a.kind in (ActionKind.PLAY_CARD, ActionKind.ACTIVATE_ABILITY)
                           for a in decision.decoded.actions):
                        time.sleep(EMOTE_CLOSE_S)      # the menu covers the hand until it has closed
                except Exception as emote_err:
                    emote_tapper.key = None
                    _diag(out, f"[EMOTE] not sent: {emote_err}")
            for action in decision.decoded.actions:
                entry: dict[str, Any] = {"kind": str(action.kind)}
                if action.hand_slot is not None:
                    entry["hand_slot"] = int(action.hand_slot)
                if action.target_grid is not None:
                    entry["cell"] = [int(action.target_grid[0]), int(action.target_grid[1])]
                if action.kind == ActionKind.PLAY_CARD and action.hand_slot is not None \
                        and action.target_grid is not None:
                    if played_in_step > 0:
                        # Respecte le delai inter-actions (0..200 ms) pour eviter la collision de 2 double-taps.
                        raw_delay_ms = int((getattr(action, "metadata", None) or {}).get("delay_ms") or 0)
                        time.sleep(max(0.06, min(0.25, raw_delay_ms / 1000.0)))
                    # The model times its command: execute_offset_ticks (0..8 ticks = 0..400 ms after this frame,
                    # e.g. "when the elixir is there"). Tap then, not as soon as inference returns.
                    offs = max(0, min(8, int(getattr(action, "execute_offset_ticks", 0) or 0)))
                    if offs:
                        due_s = frame_t + offs * TICK_MS / 1000.0 - time.monotonic()
                        if due_s > 0:
                            time.sleep(due_s)
                        entry["execute_offset_ms"] = offs * TICK_MS
                    col, row = action.target_grid
                    if not guard["off"]:
                        if not _tile_is_refused(first, int(action.hand_slot), int(col), int(row), pending_tracker):
                            guard["in_a_row"] = 0
                        else:
                            # The game would refuse it (e.g. a troop past the river with both enemy towers up):
                            # the card would only be dragged there and snap back. Skip the tap.
                            guard["illegal"] += 1
                            guard["in_a_row"] += 1
                            entry["blocked"] = "illegal_tile"
                            if hasattr(session, "note_given"):
                                session.note_given(action, {"failed": True})
                            record["actions"].append(entry)
                            _diag(out, f"[GUARD] not played: slot {int(action.hand_slot) + 1} -> tile "
                                       f"({int(col)}, {int(row)}) is far from any legal tile for this card now")
                            if guard["in_a_row"] >= 4:
                                # the model insists: the mask may be wrong, never keep the AI from playing
                                guard["off"] = True
                                print("[GUARD] illegal-tile guard off for this match: the model's tiles do not "
                                      "match the placement mask", flush=True)
                            continue
                    if sync_confirm:
                        t_rec, _ = execute_and_confirm_play(
                            probe=probe, touch=touch, pending_tracker=pending_tracker,
                            raw_before=first_raw, owner=owner,
                            hand_slot=int(action.hand_slot), col=int(col), row=int(row),
                            confirm_window_ms=args.confirm_window_ms,
                        )
                        if t_rec.get("confirmed") is True:
                            confirmed_plays += 1
                        elif t_rec.get("confirmed") is False:
                            failed_plays += 1
                    else:
                        t_rec = execute_async_play(
                            touch=touch, pending_tracker=pending_tracker,
                            raw_before=first_raw, owner=owner,
                            hand_slot=int(action.hand_slot), col=int(col), row=int(row),
                            offset=(getattr(action, "subcell_offset", None) if v4_view else None),
                            execute_tick=int(first.tick) + offs,
                            is_legal=lambda c, r: _tile_is_legal(first, int(action.hand_slot), c, r),
                        )
                    entry["touches"] = t_rec
                    plays += 1
                    played_in_step += 1
                    if not touch.dry_run and side_check["open"] and not t_rec.get("failed"):
                        side_check["pending"].append((time.monotonic(), both_sides(first_raw), int(action.hand_slot)))
                elif action.kind == ActionKind.ACTIVATE_ABILITY:
                    if played_in_step > 0:
                        raw_delay_ms = int((getattr(action, "metadata", None) or {}).get("delay_ms") or 0)
                        time.sleep(max(0.06, min(0.25, raw_delay_ms / 1000.0)))
                    offs = max(0, min(8, int(getattr(action, "execute_offset_ticks", 0) or 0)))
                    due_s = frame_t + offs * TICK_MS / 1000.0 - time.monotonic()
                    if offs and due_s > 0:
                        time.sleep(due_s)
                    ab_slot, ab_srcs = _ability_button(first, owner, action.source_entity, ability_specs, touch, first_raw)
                    t_rec = touch.activate_ability(source_entity=action.source_entity,
                                                   slot=max(1, min(2, ab_slot)))
                    if action.source_entity is not None and not t_rec.get("failed") and not touch.dry_run:
                        pending_tracker.block_ability(int(action.source_entity))
                        cost = next((float(ab.elixir_cost or 0) for ab in me_now.ability_runtime_states or ()
                                     if ab.source_entity is not None
                                     and int(ab.source_entity) == int(action.source_entity)), 0.0)
                        pending_tracker.spend_ability(cost, float(me_now.elixir_exact or 0.0))
                    _diag(out, f"ABILITY used: source {action.source_entity} -> button {ab_slot} "
                               f"({'right' if ab_slot == 1 else 'left'}) tapped at {t_rec.get('ability')} | abilities on board (source:card) {ab_srcs}")
                    entry["touches"] = t_rec
                    plays += 1
                    played_in_step += 1
                if "touches" in entry and hasattr(session, "note_given"):      # CRYPtonite, Mastermind: the move really given, for their memory
                    session.note_given(action, entry["touches"])
                record["actions"].append(entry)
            emote_now = False
            if emote_engine is not None and not played_in_step:
                try:
                    record.update(_defense_snapshot(first, owner))       # the emotes look at the threats near our towers
                    emote_now = _emote_step(emote_engine, emote_tapper, touch, first, first_raw, owner,
                                            viz_payload, record)
                except Exception as emote_err:
                    _diag(out, f"[EMOTE] skipped: {emote_err}")
            if played_in_step:
                record["touch_ms"] = round((time.monotonic() - _t_touch) * 1000.0, 1)
            elif not emote_now:
                touch.maybe_hover()
            if gs_model:
                update_view(first_raw)
                show_view()
                _write_overlay(first, owner, unknown_card_map, first_raw)
            if force_act:
                record["force_act"] = True
                full_elixir_since = None
            decisions += 1
            record["inference_ms"] = round(decision.inference_ms, 1)
            timing["inf_samples"].append(float(decision.inference_ms))
            record["elixir"] = round(float(me_now.elixir_exact or 0.0), 2)
            record["effective_elixir"] = round(float(first.action_mask.reasons.get("effective_elixir", 0.0)), 2)
            record["pending"] = len(first.pending_actions)
            record.update(_defense_snapshot(first, owner))
            try:
                _viz = getattr(decision, "viz", None) or {}
                if _viz.get("act_prob") is not None:
                    record["p_play"] = round(float(_viz["act_prob"]), 3)
                if _viz.get("ability_prob") is not None:
                    record["p_ability"] = round(float(_viz["ability_prob"]), 3)
                if _viz.get("ability_prob_native") is not None:
                    record["p_ability_native"] = round(float(_viz["ability_prob_native"]), 4)
                for _k in ("ab_seen", "ab_legal", "ab_sources"):
                    if _viz.get(_k) is not None:
                        record[_k] = int(_viz[_k])
            except Exception:
                pass
            step_s = time.monotonic() - loop_t0
            if step_s >= 1.0:
                _diag(out, f"[SLOW] step {step_s:.1f}s | probe read {record['obs_ms']:.0f} ms | "
                      f"live-status {live_ms:.0f} ms | decision {decision.inference_ms:.0f} ms | "
                      f"touches {record.get('touch_ms', 0):.0f} ms")
            log.write_record(record)
            if hasattr(touch, "note_results"):      # lost cards: slower touches (Rootless), or another way to touch
                if sync_confirm:
                    touch.note_results(confirmed_plays, failed_plays)
                else:
                    touch.note_results(pending_tracker.confirmed_count, pending_tracker.expired_count)
            if tally is not None:
                tally.update(
                    tick=first.tick, decisions=decisions, plays=plays, elixir_sum=elixir_sum,
                    confirmed=confirmed_plays + (0 if sync_confirm else pending_tracker.confirmed_count),
                    failed=failed_plays + (0 if sync_confirm else pending_tracker.expired_count),
                    touches=kept.get("touches", 0) + len(touch.log) - touches_before,
                    session=session.keep() if hasattr(session, "keep") else None)
            if gs_model and decisions % 10 == 0:
                # Verify before the next observation. A delayed reply cannot age that frame.
                elapsed = check_live_status()
                checked_at = decisions
                if elapsed >= TICK_MS:
                    _diag(out, f"[SLOW] live-status {elapsed:.0f} ms before next read")
            if pacer is not None:
                now_s = time.perf_counter()     # GolemSmash: time.monotonic moves in 15.6 ms steps on Windows
                rem_s = pacer.wait_s(now_s) if tick_pacer is None else tick_pacer.wait_from(int(first.tick), now_s)
            else:                             # one tick early: the loop then follows the game's own tick
                rem_s = target_step_s - (time.monotonic() - loop_t0) - TICK_MS / 1000.0
            woke = False
            if gs_wake and played_in_step == 0 and rem_s > 0.025:
                # GolemSmash: a card becomes affordable before the next decision -> look exactly then, decide, restart the beat.
                el_now = float(me_now.elixir_exact or 0.0)
                if gs_prev is not None and 0 < first.tick - gs_prev[0] <= 12 and gs_prev[1] < el_now < 9.99:
                    rate = (el_now - gs_prev[1]) / float(first.tick - gs_prev[0])
                    if 0.015 <= rate <= 0.060:
                        gs_rate = rate
                gs_prev = (first.tick, el_now)
                due = time.perf_counter() + rem_s
                watch_card = _compute_breakpoint_watch(
                    cur_tick=first.tick, effective_elixir=eff_el,
                    hand_costs=tuple((getattr(me_now, "metadata", None) or {}).get("hand_costs") or ()),
                    hand_slots_open=first.action_mask.hand_slots,
                    blocked_slots={i for i in range(4) if pending_tracker.is_slot_blocked(i)},
                    elixir_per_tick=gs_rate, decision_ticks=int(getattr(session, "decision_ticks", DECISION_TICKS)),
                )
                if watch_card is not None:
                    pre = min((max(1, watch_card[0] - first.tick) * TICK_MS - 35.0) / 1000.0 - (time.perf_counter() - gs_t0), due - time.perf_counter())
                    if pre > 0.005:
                        time.sleep(pre)
                    planned = None                 # looks in between are not the planned read
                    if tick_pacer is not None:
                        planned, tick_pacer.target = tick_pacer.target, None
                    for _ in range(6):
                        try:
                            first_raw, first = observe()
                        except BridgeError:
                            break
                        if first_raw.get("ended"):
                            woke = True
                            break
                        if first.tick > last_decided_tick and any(i < len(first.action_mask.hand_slots) and first.action_mask.hand_slots[i] for i in watch_card[1]):
                            woke = True
                            if pacer is not None:
                                pacer.next_at = time.perf_counter() + pacer.step_s
                            break
                        if time.perf_counter() >= due - 0.015:
                            break
                        time.sleep(0.01)
                    if tick_pacer is not None and not woke:
                        tick_pacer.target = planned
                rem_s = due - time.perf_counter()
            if rem_s > 0 and not woke:
                time.sleep(rem_s)
            try:
                if not woke:
                    first_raw, first = observe()
                    if tick_pacer is not None:
                        for _ in range(2):         # one tick too early: look again at once
                            if not timing.get("early") or bool(first_raw.get("ended")):
                                break
                            time.sleep(0.003)
                            tick_pacer.target = int(first.tick) + 1
                            first_raw, first = observe()
            except BridgeError as obs_err:
                last_decided_tick = max(last_decided_tick, int(first.tick))      # a picture taken earlier must not be decided on any more
                timing["obs_fail"] += 1
                _diag(out, f"[SLOW] probe read failed after {timing['obs_ms']:.0f} ms: {obs_err}")
                time.sleep(0.2)
                continue
            # Null's : la lecture riche planifiee (toutes les 3 s, deck avec heros/champion) est lente par
            # nature (7-8 Mo) ; on ne la signale que si elle depasse 1,6 s.
            slow_limit = 1600 if rich_clock.get("heavy") else 1000
            if timing["obs_ms"] >= slow_limit:
                detail = list(getattr(probe, "atomic_attempts", []) or [])
                if not use_rich or detail != getattr(probe, "attempts", []):
                    detail += list(getattr(probe, "attempts", []) or [])
                _diag(out, f"[SLOW] probe read {timing['obs_ms']:.0f} ms (tick {first.tick}): {' | '.join(detail)}")
            if not gs_model:
                _write_overlay(first, owner, unknown_card_map, first_raw)
            if _is_nulls_probe(args) and not args.observe_only:
                _check_row_shift(touch, pending_tracker, owner, row_check, out)
            if first_raw.get("sideKnown") and int(first_raw["players"][0]["owner"]) != owner and not first_raw.get("ended"):
                guess = 1 - owner                 # the reader has its proof now, and it is not the side we are playing
                _diag(out, f"[SIDE] wrong side: the reader proved that ours is side {guess}. Switching the AI to it.")
                raise SideSwitch(guess, int(first.tick))
            if first_raw.get("sideKnown"):
                side_check["open"] = False
            side_open = side_check["open"] and not first_raw.get("ended")     # too late to change sides
            if side_open and time.monotonic() - side_check.get("last_screen", 0.0) > 1.0:
                side_check["last_screen"] = time.monotonic()
                shown = _screen_elixir(touch)
                el = {int(p_["owner"]): float(p_.get("elixir") or 0.0) for p_ in both_sides(first_raw).get("players") or ()}
                if shown is not None and shown >= 0.5 and len(el) == 2 and abs(el[0] - el[1]) >= 1.5:
                    # la barre avance par elixir entier : on compare a la partie entiere
                    guess = 0 if abs(shown - int(el[0])) < abs(shown - int(el[1])) else 1
                    votes = side_check.setdefault("votes", [])
                    votes.append(guess)
                    if len(votes) >= 2 and votes[-1] == votes[-2]:
                        side_found(guess)
                        if guess == owner:
                            _diag(out, f"[SIDE] confirmed by the elixir bar: the AI is side {owner} (account remembered)")
                        else:
                            _diag(out, f"[SIDE] wrong side: the elixir bar shows {shown:.1f}, side {guess} has "
                                       f"{el[guess]:.1f}. Switching the AI to side {guess} (account remembered).")
                            raise SideSwitch(guess, int(first.tick))
            if side_open and side_check["open"] and side_check["pending"]:
                now = time.monotonic()
                keep = []
                for (t_play, raw_before, slot) in side_check["pending"]:
                    if now - t_play < 0.6:
                        keep.append((t_play, raw_before, slot))
                        continue
                    ev = _side_evidence(raw_before, both_sides(first_raw), owner, slot) if now - t_play < 4.0 else 0
                    if ev > 0:
                        side_found(owner)
                        _diag(out, f"[SIDE] confirmed: the AI is side {owner} (account remembered)")
                        break
                    if ev < 0:
                        # One sign is not enough: the opponent may just have played from the same hand slot
                        # (3 false switches seen in 150 battles). The elixir bar check needs two too.
                        side_check["strikes"] = side_check.get("strikes", 0) + 1
                        if side_check["strikes"] < 2:
                            _diag(out, f"[SIDE] doubtful: a card left side {1 - owner}'s slot {slot}, not ours. "
                                       "Waiting for a second sign before switching.")
                            continue
                        side_found(1 - owner)
                        _diag(out, f"[SIDE] wrong side: the card came from side {1 - owner}. "
                                   f"Switching the AI to side {1 - owner} (account remembered).")
                        raise SideSwitch(1 - owner, int(first.tick))
                    if now - t_play < 4.0:
                        keep.append((t_play, raw_before, slot))
                side_check["pending"] = keep
            ended = bool(first_raw.get("ended"))
            if ended and isinstance(first_raw.get("winner"), int):
                last_winner = int(first_raw["winner"])
            end_streak = end_streak + 1 if ended else 0
            crowns = first_raw.get("crownsRaw") or (0, 0)
            ended = end_streak >= 3 and (max(crowns) >= 3 or end_streak >= 10)

    session.end_episode()
    if not sync_confirm:
        confirmed_plays += pending_tracker.confirmed_count
        failed_plays += pending_tracker.expired_count
    side_unsure = side_check["open"] and owner_how == UNSURE_SIDE
    won = (last_winner == owner) if last_winner is not None and not side_unsure else None
    if side_unsure:
        _diag(out, "[SIDE] nothing proved which side was ours: this battle is not counted, not recorded and not shared")
    opponent_cards = [c for c in _player(first_raw, 1 - owner).get("deck") or () if int(c.get("cardId") or 0) > 0]
    if len(opponent_cards) < len(opponent_tracker.observed):
        opponent_cards = [{"cardId": int(c)} for c in opponent_tracker.observed]
    result = {
        "terminated": ended, "won": won, "winner": last_winner, "owner": owner,
        "checkpoint": Path(args.checkpoint).name,
        "checkpoint_sha256": loaded.checkpoint_sha256,
        "deck": list(decks[owner]),
        "deck_forms": list(deck_forms[owner]),
        "game": "nulls" if _is_nulls_probe(args) else "cr",
        "mode": battle_info.get("mode_name"),
        "battle_refs": battle_info.get("refs") or battle_info.get("error"),
        "decisions": decisions, "plays": plays,
        "confirmed_plays": confirmed_plays, "failed_plays": failed_plays,
        "avg_elixir": round(elixir_sum / max(1, decisions), 2),
        "rich_frames": rich_frames, "total_frames": total_frames,
        "opponent_cards_observed": list(opponent_tracker.observed),
        # The whole deck on Null's (both decks are visible), the cards seen so far on Clash Royale.
        "opponent_deck": [int(c["cardId"]) for c in opponent_cards],
        "opponent_deck_forms": [_deck_slot_form(c) for c in opponent_cards],
        "trophies_start": trophies_start, "trophies_enemy": trophies_enemy,
        "battle_mode": battle_mode(battle_info.get("mode_name"), battle_info.get("refs")),
        "placement": _placement_summary(pending_tracker, out),
        "emote_mode": str(getattr(args, "emotes", "off") or "off"),
        "emotes_sent": emote_engine.count if emote_engine is not None else 0,
        "illegal_tiles_skipped": guard["illegal"],
        "final_tick": first.tick, "touches": kept.get("touches", 0) + len(touch.log) - touches_before,
        "crowns": [int(crowns[owner]), int(crowns[1 - owner])],
        "crowns_order": "mine_first",
        "attestation_digest": identity["attestation"].get("attestation_digest"),
    }
    if gs_model:
        result["replay_quality"] = pending_tracker.quality(result)
    (out / "result.json").write_text(json.dumps(result, indent=2), "utf-8")
    try:
        import battle_summary
        battle_summary.write_summary(out)
    except Exception:
        pass
    if recorder is not None and not side_unsure:
        try:
            import statistics as _stats
            if args.observe_only:
                _model_bridge = None
                _sampling_mode = None
                _humanized = None
            else:
                _model_bridge = model_bridge_name(loaded)
                if getattr(loaded, "is_golemsmash", False) or getattr(loaded, "is_planc", False) or getattr(loaded, "is_sfnet", False):
                    _sampling_mode = "adapter"
                elif use_hybrid:
                    _sampling_mode = "hybrid"
                elif use_stochastic:
                    _sampling_mode = "stochastic"
                else:
                    _sampling_mode = "deterministic"
                _humanized = getattr(touch, "_human", None) is not None
            _build_info = getattr(probe, "_build", None) or {}
            _att = (identity.get("attestation") or {}) if isinstance(identity, dict) else {}
            _reader_kind = "rootless" if type(probe).__name__ == "RootlessProbe" else "adb_root"
            _arena_gid = None
            for _ref in (battle_info.get("refs") or ()):
                # by its name: with root the same place also lists other things, the first ones empty with the number 0
                if (isinstance(_ref, dict) and _ref.get("root") == "manager" and _ref.get("off") == 0xA8
                        and result["mode"] and _ref.get("name") == result["mode"]):
                    _arena_gid = _ref.get("gid")
                    break
            _gm = game_mode_of_refs(battle_info.get("refs"))
            _app_ver = os.environ.get("LIGHT_APP_VERSION") or None
            if not _app_ver:
                try:
                    _m = re.search(r'^VERSION\s*=\s*"([^"]+)"', (Path(__file__).resolve().parent / "light_app.py").read_text("utf-8"), re.M)
                    _app_ver = _m.group(1) if _m else None
                except Exception:
                    _app_ver = None
            _obs_med = round(_stats.median(timing["obs_samples"]), 2) if timing["obs_samples"] else None
            _inf_med = round(_stats.median(timing["inf_samples"]), 2) if timing["inf_samples"] else None
            match_id = recorder.finish(
                game=result["game"], arena=result["mode"], arena_gid=_arena_gid,
                recorded_side=owner, winner=last_winner,
                recorded_by="human" if args.observe_only else f"ai:{result['checkpoint']}",
                model_bridge=_model_bridge,
                game_mode=raw.get("gameMode") or _gm.get("game_mode"), mode_template=raw.get("modeTemplate") or _gm.get("mode_template"),
                game_mode_gid=raw.get("gameModeGid") or _gm.get("game_mode_gid"),
                mode_template_gid=raw.get("modeTemplateGid") or _gm.get("mode_template_gid"),
                checkpoint_sha256=None if args.observe_only else result.get("checkpoint_sha256"),
                game_version=_build_info.get("version") or _att.get("game_version"),
                abi=_build_info.get("abi") or _att.get("abi"),
                reader=_reader_kind,
                app_version=_app_ver,
                terminated=bool(result.get("terminated")),
                sampling_mode=_sampling_mode,
                confirmed_plays=None if args.observe_only else int(confirmed_plays),
                failed_plays=None if args.observe_only else int(failed_plays),
                avg_elixir=None if args.observe_only else result.get("avg_elixir"),
                inference_ms_median=None if args.observe_only else _inf_med,
                obs_ms_median=_obs_med,
                humanized_touch=_humanized,
            )
            if match_id is not None:
                print(f"[RECORD] battle saved: #{match_id} in {recorder.db_path} "
                      f"({len(recorder.ticks)} ticks, {len(recorder.plays)} taps)", flush=True)
                t_url = (getattr(args, "telemetry_url", "") or "").strip()
                if t_url:
                    def _bg_upload(db_p=recorder.db_path, mid=match_id, url=t_url):
                        try:
                            import telemetry_uploader
                            prefs = Path(__file__).resolve().parent / "launcher_prefs.json"
                            telemetry_uploader.upload_match(
                                db_p, mid, url, allowed=lambda: telemetry_uploader.still_allowed(prefs, url))
                        except Exception:
                            pass  # never slow down or interrupt gameplay; the app sends it again after the session
                    up_thread = threading.Thread(target=_bg_upload, name="telemetry-upload", daemon=True)
                    up_thread.start()
                    if int(getattr(args, "loop_matches", 1) or 1) == 1:
                        up_thread.join(timeout=3.0)
        except Exception as rec_err:
            print(f"[RECORD] save failed: {rec_err}", flush=True)
    try:
        from defense_report import write_report
        text = write_report(out)
        if text:
            _diag(out, text)
    except Exception as error:
        print(f"[DEFENSE] report failed: {error}", flush=True)
    print(json.dumps(result), flush=True)
    return result


def _load_model(checkpoint, device: str):
    """Charge le modele avec le bon adaptateur ; toute erreur devient un message clair (BridgeError)."""
    if not Path(checkpoint).is_file():
        raise BridgeError(f"model file not found: {checkpoint}")
    try:
        return _load_model_raw(checkpoint, device)
    except BridgeError:
        raise
    except Exception as error:
        text = f"{type(error).__name__}: {error}"
        low = text.lower()
        if "card_runtime_feature_dim" in low or "model config" in low or "contract" in low:
            hint = "this model was made for another version of Light AI's network. Pick another model."
        elif "weights_only" in low or "weights only" in low:
            hint = "this file contains code, not only weights: Light AI refuses to open it."
        else:
            hint = "the file may be damaged or not supported."
        raise BridgeError(f"could not load {Path(checkpoint).name}: {hint} Detail: {text[:400]}") from error


def _load_model_raw(checkpoint, device: str):
    from buttercup_adapter import is_buttercup_checkpoint, load_buttercup_checkpoint
    from cr_rl_adapter import is_cr_rl_checkpoint, load_cr_rl_checkpoint
    from cryptonite_adapter import is_cryptonite_checkpoint, load_cryptonite
    from golemsmash_adapter import is_golemsmash_checkpoint, load_golemsmash
    from mastermind_adapter import is_mastermind_checkpoint, load_mastermind
    from planc_adapter import is_planc_checkpoint, load_planc
    try:
        from sfnet_adapter import is_sfnet_checkpoint, load_sfnet
    except ImportError:
        is_sfnet_checkpoint, load_sfnet = (lambda _path: False), None
    if is_sfnet_checkpoint(checkpoint):
        try:
            loaded = load_sfnet(checkpoint, device=device)
        except FileNotFoundError as error:       # third_party/sfnet is missing
            raise BridgeError(str(error)) from error
    elif is_cryptonite_checkpoint(checkpoint):       # before GolemSmash, which takes every other .onnx file
        loaded = load_cryptonite(checkpoint, device=device)
    elif is_golemsmash_checkpoint(checkpoint):
        loaded = load_golemsmash(checkpoint, device=device)
    elif is_mastermind_checkpoint(checkpoint):
        try:
            loaded = load_mastermind(checkpoint, device=device)
        except FileNotFoundError as error:       # third_party/mastermind is missing
            raise BridgeError(str(error)) from error
    elif is_buttercup_checkpoint(checkpoint):
        cpu_threads.pytorch()
        loaded = load_buttercup_checkpoint(checkpoint, device=device)
    elif is_planc_checkpoint(checkpoint):
        cpu_threads.pytorch()
        loaded = load_planc(checkpoint, device=device)
    elif is_cr_rl_checkpoint(checkpoint):
        cpu_threads.pytorch()
        loaded = load_cr_rl_checkpoint(checkpoint, device=device)
    else:
        from native_runner.training.v4.policy_session import load_policy_v4
        cpu_threads.pytorch()
        loaded = load_policy_v4(checkpoint, device=device)
    return loaded


def _card_failed(device: object, message: str) -> bool:
    """The AI runs on the graphics card and this error comes from the card, not from the game or the model."""
    return str(device).startswith("cuda") and ("cuda" in message.lower() or gpu_pack.card_error(message))


def _warm_up_card(device: str) -> None:
    """First use of the card and of its libraries, before any battle: what fails here (no memory left on the card with
    MuMu open, a library that does not load) sends the session to the processor instead of stopping a battle."""
    import torch
    with torch.no_grad():
        picture = torch.rand(1, 8, 16, 16, device=device)
        torch.nn.functional.conv2d(picture, torch.rand(8, 8, 3, 3, device=device), padding=1)      # cuDNN
        (torch.rand(64, 64, device=device) @ torch.rand(64, 64, device=device)).sum().item()        # cuBLAS
        torch.nn.LSTM(8, 8).to(device)(torch.rand(1, 1, 8, device=device))                          # the memory of the Light and cr-rl models
        torch.cuda.synchronize()


def _rating_after_match(rating: Any, automator: "MatchAutomator", won: bool | None, res: dict | None = None) -> str | None:
    """Session stop rules: finds the +/- trophies (or medals) of the battle before Play Again is tapped,
    adds it to the session and returns the reason to stop now, if any. Prints RATING = {...} for the app."""
    import session_rules as _sr
    rc, res = rating.rc, res or {}
    if rc.ladder in _sr.MODES and res.get("battle_mode") not in (None, *_sr.MODES[rc.ladder]):
        print(f"[SESSION] {res['battle_mode']}: no {_sr.LADDERS[rc.ladder][1]} change", flush=True)
        return _sr.rating_stop_reason(rc, rating.tracker)      # the game's own count may already meet a rule
    unit = _sr.LADDERS[rc.ladder][1]
    if won is None:
        print(f"[SESSION] no winner reported: {unit} change not counted", flush=True)
        return None
    seen = ""
    if rc.ladder == "steps":
        delta = _sr.step_delta(won)
    else:
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:    # the end screen comes a few seconds after the last tick
            kind = automator._screen_kind()
            if kind in ("result", "ok"):
                break
            if kind == "popup":
                automator._close_popup()      # it hides the trophies
            time.sleep(0.5)
        if automator._friendly_result():
            print(f"[SESSION] friendly battle: no {unit} change", flush=True)
            return None
        known = _sr.trophy_change(res.get("trophies_start"), res.get("trophies_enemy"), won) \
            if rc.ladder == "trophies" and res.get("battle_mode") else None
        delta = known if won else None        # a loss is read all the same: the game takes less at a trophy gate
        for wait in () if delta is not None else (1.2, 1.5):      # the +/- number animates in: two tries
            time.sleep(wait)
            shot = automator._screen()
            if shot is None:
                seen = "no screenshot"
                continue
            try:
                delta, seen = _sr.read_result_delta(_sr.rgba_to_png(*shot), won)
            except Exception as ocr_err:
                seen = f"error: {ocr_err}"
            if delta is not None:
                break
        if known is not None and (delta is None or delta < known):
            delta = known
        if delta is None:
            rating.tracker.unread += 1
            delta = _sr.usual_change(rc, rating.tracker, won)
            print(f"[SESSION] could not read the {unit} change on the end screen, counted as {delta:+d} ({seen[:80]})", flush=True)
    reason = rating.apply(delta)
    print("RATING = " + json.dumps(rating.status(delta, seen)), flush=True)
    return reason


def _write_interrupted(out: Path, args, loaded, error: BaseException) -> None:
    """Keeps a trace of a match that could not be finished (shown as "Ended" in the history)."""
    try:
        if out.is_dir() and not (out / "result.json").exists():
            (out / "result.json").write_text(json.dumps({
                "terminated": False, "won": None, "winner": None, "error": str(error)[:400],
                "checkpoint": Path(args.checkpoint).name, "checkpoint_sha256": str(loaded.checkpoint_sha256),
                "game": "nulls" if _is_nulls_probe(args) else "cr"}, indent=2), "utf-8")
    except OSError:
        pass


def _gs_deck_note(session, loaded, raw: dict, owner: int) -> str | None:
    """GolemSmash is trained for one deck, with its evolutions and its hero. Says so when another deck is played."""
    try:
        from golemsmash_adapter import _slot_flags
        want = dict(zip(loaded.deck, loaded.deck_slots))
        cards = [d for d in _player(raw, owner).get("deck") or () if d.get("cardId")]
        have = {loaded.names[session._card_vid(int(d["cardId"]))]: d.get("cardParameter") for d in cards}
        if len(want) != 8 or len(have) != 8:
            return None
        wrong = sorted(set(have) - set(want))
        kinds = {1: "evolution", 2: "hero"}
        forms = [f"{n} without its {kinds[want[n]]}" for n in want if want[n] in kinds and isinstance(have.get(n), int) and not _slot_flags(have[n]) & want[n]]
        if not wrong and not forms:
            return None
        full = ", ".join(n + (f" ({kinds[want[n]]})" if want[n] in kinds else "") for n in want)
        return f"[DECK] WARNING: this is not the deck GolemSmash is trained for, it plays much weaker with it. Different: {', '.join(wrong + forms)}. Its deck: {full}"
    except Exception:
        return None


def run(args: argparse.Namespace) -> dict:
    import torch
    from native_runner.training.v4.factory import production_semantic_bundle

    if str(args.device).lower() == "auto":
        args.device = "cuda" if torch.cuda.is_available() else "cpu"
    elif str(args.device).lower().startswith("cuda") and not torch.cuda.is_available():
        print("[WARN] CUDA requested but PyTorch has no CUDA support -> falling back to cpu", flush=True)
        args.device = "cpu"

    # Null's Royale n'a pas de mode Rootless : il passe toujours par son lecteur.
    use_rootless = os.environ.get("LIGHT_ROOTLESS", "1") != "0" and not _is_nulls_probe(args)
    _watch_stop_requests()
    if use_rootless:
        from rootless.rootless_probe import RootlessProbe
        probe = RootlessProbe(serial=args.serial)
        gate = Gate(probe, Path(args.probe), args.libg_build_id, strict=False)
        identity = gate.verify_start()
        print(f"probe rootless ready: {identity['attestation'].get('attestation_digest')} (device={args.device})", flush=True)
    else:
        probe = Probe(args.host, args.port)
        if _is_nulls_probe(args) and args.libg_build_id == EXPECTED_LIBG_BUILD_ID:
            args.libg_build_id = NULLS_LIBG_BUILD_ID      # it was compared with Clash Royale's: a false warning
        gate = Gate(probe, Path(args.probe), args.libg_build_id, strict=not args.no_strict_gate)
        identity = gate.verify_start()
        print(f"probe attested: {identity['attestation'].get('libg_build_id')} (device={args.device})", flush=True)
        nulls = _is_nulls_probe(args)                      # kept with the recorded battles
        probe._build = {"version": installed_version(args.adb, args.serial, "nullsroyale.rel.free" if nulls else "com.supercell.clashroyale"),
                        "abi": None if nulls else "x86_64"}

    try:
        loaded = _load_model(args.checkpoint, args.device)
        if str(args.device).startswith("cuda"):
            _warm_up_card(args.device)
    except Exception as error:
        if not str(args.device).startswith("cuda"):
            raise
        # not enough memory on the card, a card PyTorch cannot use after all: the same PyTorch also runs on the processor
        print(f"[WARN] the graphics card could not be used ({type(error).__name__}: {str(error)[:300]}) -> playing on the processor", flush=True)
        args.device = "cpu"
        loaded = _load_model(args.checkpoint, args.device)
    if getattr(loaded, "is_golemsmash", False) and not (getattr(loaded, "is_mastermind", False) or getattr(loaded, "is_cryptonite", False)):
        os.environ["LIGHT_HUMAN_TOUCH"] = "0"      # GolemSmash: plain taps from the start, with root (the tap tool never enters its humanized mode) and in Rootless
    bundle = production_semantic_bundle()
    resolution = args.resolution or (None if (args.observe_only or use_rootless) else detect_resolution(args.adb, args.serial))
    geometry = Geometry.from_profile(args.geometry_profile, resolution, mirror_x=args.mirror_x)
    if use_rootless:
        from rootless.ipc_touch import IpcTouch
        touch = IpcTouch(geometry, dry_run=args.observe_only, instance_index=probe.instance_index or 0)
        _STOP_LOCKS.append(touch.gesture_lock)
        if not resolution and not args.observe_only and getattr(touch, "_ipc_size", None):
            iw, ih = touch._ipc_size
            resolution = f"{iw}x{ih}"
            geometry = Geometry.from_profile(args.geometry_profile, resolution, mirror_x=args.mirror_x)
            touch.geometry = geometry
            if touch._human is not None:
                touch._human = touch._init_humanizer()
    if resolution and resolution != f"{geometry.width}x{geometry.height}":
        print(f"WARNING screen is {resolution} but Light AI is calibrated for {geometry.width}x{geometry.height}: "
              "taps will miss. Set MuMu to 900x2000, 1080x2400 or 720x1600.", flush=True)
    if _is_nulls_probe(args):
        # Null's Royale : la derniere ligne (derriere le Roi) est plus haute a l'ecran ; a -35 px le toucher
        # tombait sur la cloture / le badge de niveau et la carte n'etait jamais posee (capture 900x2000).
        # row_shift -1: 1,161 landings were measured, all one tile nearer the own King than asked. The same
        # formula did the same on Clash Royale before it was measured (see Geometry). _check_row_shift watches it.
        # Left / right keep the measured edges: 40..860 squeezed the outer columns half a tile inwards.
        geometry = dataclasses.replace(geometry, bottom_margin=70.0 * geometry.height / 2000.0,
                                       tap_top=None, tap_bottom=None, row_shift=-1.0)
        if use_rootless:
            touch.geometry = geometry
    if not use_rootless:
        touch = Touch(args.adb, args.serial, geometry, dry_run=args.observe_only)
    ui_serial = args.serial
    if use_rootless:                          # the emulator that is played on, whatever the ADB address of the settings
        try:
            ui_serial = f"127.0.0.1:{16384 + 32 * int(getattr(probe, 'instance_index', 0) or 0)}"
        except (TypeError, ValueError):
            pass
    automator = MatchAutomator(touch, geometry, max_gem_restarts=args.max_gem_restarts,
                               gem_limit=getattr(args, "gem_limit", 0), probe=probe,
                               loss_limit=getattr(args, "stop_after_losses", 3), adb=(args.adb, ui_serial))
    import session_rules as _sr
    with _LIVE_LOCK:
        _LIVE.update(args=args, automator=automator, rating=None)
        if getattr(args, "rating_rules", ""):
            try:
                rc = _sr.RuleConfig.from_dict(json.loads(args.rating_rules))
                if rc.active:
                    _LIVE["rating"] = _sr.SessionRating(rc)
            except Exception as rules_err:
                print(f"[SESSION] stop rules off: {rules_err}", flush=True)
        waiting = _LIVE.pop("waiting", None)        # what the player changed while the model was loading
        if waiting:
            try:
                print(f"[SETTINGS] now: {', '.join(_apply_live_settings(waiting))}", flush=True)
            except Exception as error:
                print(f"[SETTINGS] not applied: {error}", flush=True)
        rating = _LIVE["rating"]
    if rating is not None and rating.rc.active:
        try:
            print(f"[SESSION] stop rules on {_sr.LADDERS[rating.rc.ladder][1]}: {json.dumps(rating.rc.to_dict())}", flush=True)
            already = rating.start_reason()
            if already and not args.observe_only and not automator._in_battle():    # never drop a battle under way
                print(f"AUTO STOP: {already}", flush=True)
                touch.close()
                return {"matches": []}
        except Exception as rules_err:
            print(f"[SESSION] stop rules off: {rules_err}", flush=True)

    results: list[dict] = []
    total_matches = max(1, int(args.loop_matches))
    base_dir = args.artifact_dir or (HERE / "runs" / time.strftime("%Y-%m-%d_%Hh%Mm%Ss"))
    _tee_stdout(Path(base_dir) / "bridge.log")
    failures = 0
    if getattr(args, "start_battle", False) and not args.observe_only:
        automator.start_first_match()
    elif args.auto_ui and not args.observe_only and total_matches > 1 and not automator._in_battle()             and automator._screen_kind() == "result":
        # Light lance pendant que l'ecran de fin (Rejouer / OK) est affiche : rien ne demarrerait sinon.
        print("[AUTO-UI] End screen at start: tapping Play Again", flush=True)
        automator.start_next_match(last_won=None)
    elif args.auto_ui and not args.observe_only and automator.gem_limit and not automator._in_battle() \
            and automator._asks_gems(automator._screen_kind()):
        # PLAY on a challenge that is over ("Restart 100 gems"): the budget given is for this, the AI used to wait for ever.
        print("[GEMS] A challenge entry is on the screen: reading its price", flush=True)
        automator.start_first_match(paid_only=True)
    if automator.stop_reason:
        touch.close()
        return {"matches": []}
    try:
        match_idx = -1
        while (match_idx := match_idx + 1) < total_matches:
            match_dir = base_dir if total_matches == 1 and match_idx == 0 else (base_dir / f"match_{match_idx + 1:02d}")
            print(f"MATCH {match_idx + 1}/{total_matches}", flush=True)
            res, force_owner, force_tick, tally, rounds, switches = None, None, 0, {}, 1, 0
            while res is None:
                cuts = automator.reconnections        # before the battle: the look made during it may tap too
                try:
                    res = run_single_match(
                        args, probe=probe, gate=gate, identity=identity,
                        loaded=loaded, bundle=bundle, geometry=geometry, touch=touch, out=match_dir,
                        force_owner=force_owner, force_tick=force_tick, tally=tally,
                    )
                    failures = 0
                except NextRound:
                    rounds += 1
                    print(f"[DUEL] round {rounds}: the AI goes on with the new deck", flush=True)
                    if hasattr(touch, "new_round"):
                        touch.new_round()
                    _write_interrupted(match_dir, args, loaded, BridgeError(f"duel, round {rounds - 1} over"))
                    match_dir = match_dir.parent / f"{match_dir.name.split('_round')[0]}_round{rounds}" \
                        if total_matches > 1 else base_dir / f"round_{rounds}"
                    tally = {}
                except SideSwitch as switch:
                    switches += 1
                    if switches > 3:
                        raise
                    force_owner, force_tick, tally = switch.owner, switch.tick, {}
                    print("[SIDE] restarting this match on the other side...", flush=True)
                except Exception as error:
                    # Une partie illisible (sonde coupee, ecran inattendu) ne doit pas arreter toute la serie.
                    failures += 1
                    if _card_failed(args.device, f"{type(error).__name__}: {error}"):
                        # the card gave up in the middle of a battle: the same model on the processor, and the battle goes on below
                        print(f"[WARN] the graphics card failed ({type(error).__name__}: {str(error)[:200]}) -> the AI goes on with the processor", flush=True)
                        args.device = "cpu"
                        loaded = _load_model(args.checkpoint, args.device)
                    print(f"MATCH {match_idx + 1} interrupted: {error}", flush=True)
                    _write_interrupted(match_dir, args, loaded, error)     # replaced if the battle comes back
                    if not isinstance(error, BridgeError):
                        import traceback
                        print(traceback.format_exc(limit=8), flush=True)
                    if "refusing" in str(error) or isinstance(error, AdbLost) or failures >= 3:
                        raise
                    if isinstance(error, ReadLost) or not isinstance(error, BridgeError):
                        # Never tap blindly when the game may be closed: wait for a battle or an end screen.
                        back = automator.wait_game_back()
                        if back == "home":
                            print("[AUTO-UI] The connection is back and that battle is over: going on from the menus", flush=True)
                        if automator.reconnections > cuts:
                            failures = 0          # the Internet was cut and came back: nothing is wrong with the reading
                        if back == "battle" and getattr(error, "other_battle", False) and total_matches > 1:
                            res = {"terminated": False, "won": None, "error": str(error), "next_started": True}
                        elif back == "battle":
                            print("[AUTO-UI] The battle is back: the AI goes on", flush=True)
                            continue
                        elif not back or not args.auto_ui or args.observe_only or total_matches == 1:
                            raise
                    elif total_matches == 1:
                        raise
                    res = res or {"terminated": False, "won": None, "error": str(error)}
            results.append(res)
            total_matches, rating = max(1, int(args.loop_matches)), _LIVE["rating"]      # the player may have changed them
            if rating is not None and rating.rc.active and res.get("terminated") and not args.observe_only:
                try:
                    rating.sync(res.get("trophies_start"))
                    reason = _rating_after_match(rating, automator, res.get("won"), res)
                except Exception as rating_err:
                    reason = None
                    print(f"[SESSION] rating not read: {rating_err}", flush=True)
                if reason:
                    print(f"AUTO STOP: {reason}", flush=True)
                    break
            if _FINISH["asked"]:
                print("[AUTO-UI] Stop after this match: no new battle", flush=True)
                break
            if res.get("next_started"):
                continue
            if match_idx + 1 < total_matches and args.auto_ui and not args.observe_only:
                if not res.get("terminated"):
                    automator.dismiss_result_screen()
                if not automator.start_next_match(last_won=res.get("won"), known_end=bool(res.get("terminated"))) \
                        or automator.stop_reason:
                    break
                # Rejouer peut ne pas prendre (popup, animation, ami qui n'a pas encore accepte) : on retente.
                started = automator.wait_new_battle(45.0)
                if not started and automator._screen_kind() == "searching":
                    started = automator.wait_search()
                # About 15 minutes for a game or a server that hangs: a battle that starts after the bot has given up
                # is played by nobody, and lost. A friend is not asked more than before.
                tries = 3 if automator.friendly is True else 12

                def unwanted() -> bool:        # auto-play switched off, or fewer battles asked, since the last one
                    return not args.auto_ui or match_idx + 1 >= max(1, int(args.loop_matches))
                for attempt in range(tries):
                    if started or _FINISH["asked"] or automator.stop_reason or unwanted():
                        break
                    print(f"[AUTO-UI] No new battle, retry {attempt + 1}/{tries}...", flush=True)
                    automator.start_next_match(last_won=None)
                    if automator.stop_reason:
                        break
                    started = automator.wait_new_battle(60.0)
                    if not started and automator._screen_kind() == "searching":
                        started = automator.wait_search()
                if not started and automator.stop_reason:
                    break
                if not started and _FINISH["asked"]:
                    print("[AUTO-UI] Stop after this match: no new battle", flush=True)
                    break
                if not started and unwanted():
                    print("[AUTO-UI] Your settings ask for no other battle: the AI stops here", flush=True)
                    break
                if not started:
                    print(f"AUTO STOP: could not start a new battle after {tries + 1} tries "
                          f"({match_idx + 1}/{total_matches} matches played)", flush=True)
                    break
        else:
            if args.auto_ui and not args.observe_only and total_matches > 1:
                print(f"[AUTO-UI] {total_matches} matches played, the number asked in the settings: the AI stops here", flush=True)
    finally:
        touch.close()

    return results[-1] if len(results) == 1 else {"matches": results}


_STOP_LOCKS: list = []          # verrous des gestes en cours (IpcTouch.gesture_lock)
_FINISH = {"asked": False}      # "Stop after this match" coche dans l'appli
_LIVE: dict = {"args": None, "automator": None, "rating": None}      # what the settings changed during a session act on
_LIVE_LOCK = threading.RLock()


def _apply_live_settings(values: dict) -> list[str]:
    """Settings the player changed while the AI plays. The gem limit counts at once, the others from the next choice."""
    import session_rules as _sr

    args, automator, done = _LIVE["args"], _LIVE["automator"], []
    if args is None or automator is None:      # still starting (the model loads): run() applies them when it is ready
        _LIVE.setdefault("waiting", {}).update(values)
        return done
    if type(values.get("gem_limit")) is int:
        automator.gem_limit = max(0, values["gem_limit"])
        done.append(f"gem limit {automator.gem_limit}")
    if isinstance(values.get("autoplay"), bool):
        args.auto_ui = values["autoplay"]
        done.append(f"auto-play {'on' if args.auto_ui else 'off'}")
    if type(values.get("matches")) is int:
        args.loop_matches = max(1, values["matches"])
        done.append(f"{args.loop_matches} matches")
    if isinstance(values.get("stop3"), bool):
        automator.loss_limit = 3 if values["stop3"] else 0
        done.append(f"stop after 3 losses {'on' if automator.loss_limit else 'off'}")
    if isinstance(values.get("record_replays"), bool):
        args.no_record = not values["record_replays"]
        done.append(f"recording {'off' if args.no_record else 'on'} from the next battle")
    if set(values) & set(_sr.CFG_KEYS):
        rc = _sr.RuleConfig.from_cfg(values)
        rating = _LIVE["rating"]
        if rating is not None:
            rating.change_rules(rc)             # even with every rule off: the total stays for when one comes back
        elif rc.active:
            _LIVE["rating"] = _sr.SessionRating(rc)
        done.append("stop rules")
    return done


def _watch_stop_requests() -> None:
    """L'appli ecrit "stop" sur l'entree standard (ou disparait) : on finit le geste en cours, puis on quitte.

    Sans cela, couper le processus au milieu d'un toucher laissait le doigt appuye dans MuMu.
    """
    if os.environ.get("LIGHT_STOP_PIPE") != "1":
        return
    import threading

    def _wait() -> None:
        try:
            for line in sys.stdin:
                word = line.strip()
                if word == "stop":
                    break
                if word in ("finish on", "finish off"):
                    _FINISH["asked"] = word == "finish on"
                if word.startswith("set "):
                    try:
                        with _LIVE_LOCK:
                            done = _apply_live_settings(json.loads(word[4:]))
                        if done:
                            print(f"[SETTINGS] now: {', '.join(done)}", flush=True)
                    except Exception as error:             # a setting that is not understood never stops the AI
                        print(f"[SETTINGS] not applied: {error}", flush=True)
            # no more input: the application was closed or crashed, the AI must not go on without a STOP button
        except Exception:
            pass
        for lock in _STOP_LOCKS:
            lock.acquire(timeout=2.0)
        os._exit(0)
    threading.Thread(target=_wait, daemon=True).start()


def _raise_priority(level: int = 0x00008000) -> bool:
    """PC charge : sans cela l'IA attend son tour et une decision peut durer plusieurs secondes."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        return bool(k32.SetPriorityClass(k32.GetCurrentProcess(), level))     # ABOVE_NORMAL
    except Exception:
        return False


def main(argv=None) -> int:
    args = parse_args(argv)
    _raise_priority()
    try:
        run(args)
    except BridgeError as error:
        print("STOP:", error, file=sys.stderr, flush=True)
        return 2
    except Exception:                         # any crash: written where the run's log keeps it
        import traceback
        print("CRASH: the bridge stopped on an error\n" + traceback.format_exc(), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
