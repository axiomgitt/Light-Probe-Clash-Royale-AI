"""Sonde 100 % sans root ni ADB : lit la RAM Windows de MuMu via `PCMemoryReader` et emet le format JSON `light_bridge.py`.

Zero root Android, zero ADB, zero injection, zero binaire dans `/data/local/tmp`.
"""
from __future__ import annotations

import time
from typing import Any

from .game_build import build_offsets
from .memory_state import split_world_state
from .rich_view import RichView, supported as rich_supported
from .mumu_memory import (
    MuMuPhysicalMemory, _ordered_mumu_vm_pids, instance_of_vm_command_line, process_command_line,
)
from .pc_memory import PCMemoryReader
import local_side


def _bridge_error(msg: str) -> Exception:
    import sys
    main_mod = sys.modules.get("__main__")
    cls = getattr(main_mod, "BridgeError", None)
    if cls is None:
        mod = sys.modules.get("light_bridge")
        cls = getattr(mod, "BridgeError", None)
    return cls(msg) if cls is not None else RuntimeError(msg)


MIRROR_ID = 28000006
SEARCH_MAX_S = 75.0             # a search of the battle never runs longer (pc_memory.HOST_RAM_ATTEMPT_MAX_SECONDS)
READ_FAILS_MAX = 6              # failed reads in a row before the battle is searched again


def _s32(v: Any) -> int:
    val = int(v) & 0xFFFFFFFF
    return val - 0x100000000 if val >= 0x80000000 else val


def _infer_kind(name: str, obj_id: int, has_hp: bool, card_id: int = -1) -> str:
    """Same classes as cr_reader.c (kind_of), from what the basic view knows."""
    low = name.lower()
    if "kingtower" in low or obj_id in (5000000, 5000003):
        return "tower-king"
    if "princesstower" in low or "duchess" in low or "cannoneer" in low or obj_id in (5000001, 5000002, 5000004, 5000005):
        return "tower-princess"
    if not has_hp:
        if 28000000 <= card_id < 29000000 or 200000000 <= card_id < 210000000:
            return "spell"
        if "area" in low or "spell" in low or "poison" in low or "freeze" in low or "graveyard" in low or "tornado" in low:
            return "spell"
        return "projectile"
    return "building" if 27000000 <= card_id < 28000000 else "troop"


# Cards newer than the bundled tables (Season 90)
_NEW_CARD_COST = {26000108: 7}          # Barbarian King


def _card_cost(card_id: int) -> int:
    if int(card_id) in _NEW_CARD_COST:
        return _NEW_CARD_COST[int(card_id)]
    try:
        import unit_tables
        info = unit_tables.card_info(card_id)
        if info:
            val = info.get("elixir") if info.get("elixir") is not None else info.get("elixir_cost")
            if val is not None:
                return int(val)
    except Exception:
        pass
    return 0


def resolve_instance(serial: str | None = None) -> int | None:
    """Numero de l'instance MuMu a utiliser, pour que la lecture et les touchers visent la meme fenetre.

    Ordre : LIGHT_MUMU_INSTANCE, puis la seule instance ouverte, puis le port ADB (16384 + 32 x numero).
    """
    import os
    forced = os.environ.get("LIGHT_MUMU_INSTANCE", "").strip()
    if forced.isdigit():
        return int(forced)
    running = sorted({i for i in (instance_of_vm_command_line(process_command_line(p)) for p in _ordered_mumu_vm_pids())
                      if i is not None})
    if len(running) == 1:
        return running[0]
    try:
        port = int(str(serial or "").rsplit(":", 1)[1])
    except (IndexError, ValueError):
        port = 0
    wanted = (port - 16384) // 32 if port >= 16384 and (port - 16384) % 32 == 0 else None
    if len(running) > 1:
        if wanted in running:
            return wanted
        raise RuntimeError(f"Several MuMu instances are open ({', '.join(map(str, running))}). Keep only one open, "
                           "or set the ADB address of the one to use (16384 + 32 x instance number).")
    return None


def friendly_error(err: BaseException) -> str:
    """Message clair pour le joueur a la place de l'erreur technique."""
    text = str(err) or type(err).__name__
    low = text.lower()
    if "open failed (5)" in low:
        return ("Windows refused access to MuMu's memory. MuMu probably runs as administrator: restart MuMu normally, "
                "or start Light AI as administrator too.")
    if "mumu player is not running" in low or "several mumu instances" in low or "mumu instance" in low:
        return text
    if "no guest ram block" in low:
        return ("MuMu is open but its memory could not be read. Wait for Android to finish starting, then try again. "
                f"Detail: {text}")
    if "vtable layout does not match" in low or "verification is in progress" in low:
        return ("This Clash Royale version is not supported by Rootless mode yet (see README, Supported versions). "
                f"Detail: {text}")
    if "clash royale" in low or "cr3" in low or "pml4" in low:
        return f"Clash Royale was not found in MuMu. Open the game, wait for the main screen, then try again. Detail: {text}"
    return f"Rootless reader error: {text}"


SIDE_PROOF_TICKS = 20         # one second of battle


class DuelPause(Exception):
    """Between two rounds of a duel: nothing to play."""


def duel_clock(duel: dict | None, tick: int) -> dict[str, Any]:
    """The models count from the start of a battle, but the game clock goes on through a duel: `base` is taken off so
    that every round starts at 0. Without it, they believed rounds 2 and 3 were over and stopped playing."""
    start, wait = (int(duel["start"]), int(duel["wait"])) if duel else (-1, 0)
    if start < 0 or start > tick or not 0 <= wait <= 2000:
        return {"round": None, "base": 0, "pause": False}
    return {"round": start, "base": start + wait, "pause": wait == 0 or tick - start <= wait}


class RootlessProbe:
    """Drop-in sans root pour `light_bridge.Probe`, lisant directement la RAM Windows de MuMu."""

    def __init__(self, *, instance_index: int | None = None, serial: str | None = None) -> None:
        self._serial = serial
        self.instance_index = instance_index
        self._phys: MuMuPhysicalMemory | None = None
        self._reader: PCMemoryReader | None = None
        self._build: dict[str, Any] = {}
        self._state_addr: str | None = None
        self._ended_frames: int = 0
        self._last_ended_frame: dict[str, Any] | None = None
        self._last_discover_at: float = 0.0
        self._generation: int = 1
        self.last_rich: dict[str, Any] | None = None
        self._rich: RichView | None = None
        self._raw_frame: tuple[dict, dict] = ({}, {})
        self.last_ok: float = 0.0
        self.attempts: list[str] = []
        self.atomic_attempts: list[str] = []
        self._read_fails = 0
        self._last_note = ""
        self._last_note_at: float = 0.0
        self._enemy_view: Any = None
        self._enemy_gen: int = -1
        self._deck_key: tuple = ()
        self._side_known = False              # our side is proved for the battle being read (local_side.py)
        self._side_vote: tuple = ()           # (side, tick) of the proof waiting to be believed
        self._side_hint = ""
        self._my_account = 0                  # our account, once it was proved
        self._sides: list[dict] | None = None
        try:
            self._attach()
        except Exception as err:
            self.close()
            raise _bridge_error(friendly_error(err)) from err

    def _note(self, text: str, every: float = 30.0) -> None:
        """Ecrit un message dans le journal, sans le repeter a chaque essai."""
        now = time.monotonic()
        if text != self._last_note or now - self._last_note_at >= every:
            self._last_note, self._last_note_at = text, now
            print(f"[PROBE-ROOTLESS] {text}", flush=True)

    def _attach(self) -> None:
        if self._reader is not None:
            return
        index = self.instance_index if self.instance_index is not None else resolve_instance(self._serial)
        self._phys = MuMuPhysicalMemory(index=index)
        try:
            reader = PCMemoryReader(phys=self._phys)
            self._build = reader.verify_build() or {}
        except BaseException:
            self.close()                      # sinon le handle Windows reste ouvert a chaque essai rate
            raise
        self._reader = reader
        version, abi = self._build.get("version"), self._build.get("abi")
        self._rich = RichView(reader) if rich_supported(version, abi) else None
        if index is None:
            index = instance_of_vm_command_line(process_command_line(self._phys.host_pid))
        self.instance_index = index
        print(
            f"[PROBE-ROOTLESS] attached to Windows RAM (pid={self._build.get('host_pid')}, "
            f"build={self._build.get('version')}, abi={self._build.get('abi')})",
            flush=True,
        )

    def _ensure_state_addr(self) -> str | None:
        if self._state_addr is not None:
            return self._state_addr
        now = time.monotonic()
        if now - self._last_discover_at < 1.2:
            return None
        self._last_discover_at = now
        try:
            self._attach()
            assert self._reader is not None
            # with a deadline, a slow PC may take longer than the fixed 12 s as long as the search moves on
            disc = self._reader.discover(deadline=time.monotonic() + SEARCH_MAX_S)
            addr = disc.get("address") if isinstance(disc, dict) else None
            if addr:
                # Verifie que ce n'est pas un vieux combat deja termine (sans jamais bannir l'adresse
                # a vie, car Android reutilise souvent la meme adresse memoire pour le match suivant !)
                raw_check = self._reader.command("state", str(addr))
                chk = self._convert_state(raw_check)
                if not chk.get("ended"):
                    self._state_addr = str(addr)
                    self._side_known, self._side_vote = False, ()
                    self._ended_frames = 0
                    self._last_ended_frame = None
                    self._generation += 1
        except Exception as err:
            self._state_addr = None
            if self._reader is None:
                self._note(friendly_error(err))
                return None
            # Si MuMu ou le jeu a redemarre, detache l'ancien lecteur pour se re-attacher au prochain essai.
            # Sinon (menu, pas encore de combat) on garde le meme lecteur.
            try:
                alive = bool(self._reader.proc.verify_alive())
            except Exception:
                alive = False
            if not alive:
                self._note("MuMu or Clash Royale was restarted: reconnecting...")
                self.close()
            elif "exactly two current kings" in str(err):
                self._note("no battle found yet: start a battle in MuMu", every=60.0)
            else:
                self._note(f"battle search failed: {err}")
        return self._state_addr

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "readOnly": True,
            "stepHook": False,
            "networkStepHook": False,
            "destroyHook": False,
            "refusedCommands": 0,
            "mode": "windows-pc-host-ram",
        }

    def live_status(self) -> dict[str, Any]:
        addr = self._ensure_state_addr()
        return {
            "ok": True,
            "active": addr is not None,
            "mode": "live-observer",
            "readOnly": True,
            "stepHook": True,
            "networkStepHook": True,
            "destroyHook": True,
            "generation": self._generation,
            "manager": addr,
            "refusedCommands": 0,
        }

    def attest(self) -> dict[str, Any]:
        self._attach()
        att = {
            "readOnly": True,
            "mode": "windows-pc-host-ram",
            "hook_install_ok": True,
            "libg_build_id": self._build.get("build_id") or "",
            "probe_sha256": "rootless-windows-host-ram",
            "attestation_digest": f"rootless:{self._build.get('version')}:{self._build.get('host_pid')}",
            "refusedCommands": 0,
            "hookSetInstalled": False,
            "hookSetAttested": True,
        }
        return {"ok": True, "attestation": att, **att}

    def battle_info(self) -> dict[str, Any]:
        refs = []
        if self._rich is not None and self._state_addr is not None:
            try:
                refs = self._rich.arena(int(self._state_addr, 16))
            except Exception as err:
                self._note(f"arena not read: {type(err).__name__}: {err}")
        return {"ok": True, "mode": "rootless", "names": [], "refs": refs}

    def request(self, command: str, tries: int = 3) -> dict[str, Any]:
        """Compatible avec l'interface `Probe.request(command, tries=...)` de `light_bridge.py`."""
        self.attempts = []
        cmd = str(command).strip().lower()
        if cmd == "attest":
            return self.attest()
        if cmd in ("live-status", "status"):
            return self.live_status()
        if cmd == "battle-info":
            return self.battle_info()
        if cmd in ("observe", "observe-atomic"):
            last_err = "no battle manager"
            for _ in range(max(1, int(tries))):
                try:
                    res = self.observe()
                    self.last_ok = time.monotonic()
                    return ({"ok": True, "ordinary": res, "rich": self._rich_frame(res)}
                            if cmd == "observe-atomic" else res)
                except Exception as err:
                    last_err = str(err)
                    time.sleep(0.1)
            raise _bridge_error(f"{command}: {last_err}")
        return {"ok": True}

    def _convert_state(self, raw_st: dict[str, Any]) -> dict[str, Any]:
        version = int(self._build.get("version") or 160635013)
        abi = str(self._build.get("abi") or "x86_64")
        offs = build_offsets(version, abi)
        rows = raw_st.get("rows") or ()
        st = next((r for r in rows if isinstance(r, dict) and r.get("kind") == "state"), {})
        w = next((r for r in rows if isinstance(r, dict) and r.get("kind") == "world"), {})
        tick = int(st.get("tick") or 0)
        own = int(w.get("own") if w.get("own") in (0, 1) else (self._reader.own if self._reader else 0))
        finalized = bool(w.get("finalized_candidate") == 1)
        result_raw = int(w.get("result_candidate") or 0)
        ended = finalized or result_raw != 0
        duel = duel_clock(w.get("duel"), tick)
        tick -= duel["base"]

        elixir_raw = int(w.get("elixir_raw_candidate") or 0)
        elixir = round(elixir_raw / 10000.0, 3)

        deck_raw = w.get("deck") or []
        hand_slots = w.get("hand_slots") or []
        queue_slots = w.get("queue_slots") or []

        deck_out = []
        for idx, c in enumerate(deck_raw):
            if not isinstance(c, dict):
                continue
            cid = int(c.get("card_id") or 0)
            sw = c.get("slot_words") or [0, 0]
            form, cost = int(sw[1]) if len(sw) > 1 else 0, _card_cost(cid)
            level, game_cost = c.get("level_raw"), c.get("cost_raw")
            param = form
            if self._rich is not None and isinstance(level, int) and isinstance(game_cost, int) and 0 <= game_cost <= 15:
                # comme card_packed_of de cr_reader.c : cout, emplacement, niveau, forme
                param = game_cost << 28 | (idx + 1) << 22 | (level & 0x1F) << 11 | (1 if form & 1 else form & 2)
                if game_cost > 0 and cid != MIRROR_ID:
                    cost = game_cost                  # le cout du jeu, juste meme apres un equilibrage
            deck_out.append({
                "deckSlot": idx,
                "cardId": cid,
                "commandCardId": cid,
                "cost": cost,
                "form": form,
                "cardParameter": param,
            })

        hand_out = []
        for h_idx, d_idx in enumerate(hand_slots[:4]):
            if isinstance(d_idx, int) and 0 <= d_idx < len(deck_out):
                entry = deck_out[d_idx]
                hand_out.append({
                    "handIndex": h_idx,
                    "deckSlot": d_idx,
                    "cardId": entry["cardId"],
                    "commandCardId": entry["cardId"],
                    "cost": entry["cost"],
                    "cardParameter": entry["cardParameter"],
                })

        next_card = None
        if queue_slots and isinstance(queue_slots[0], int) and 0 <= queue_slots[0] < len(deck_out):
            next_card = {"cardId": deck_out[queue_slots[0]]["cardId"], "deckSlot": queue_slots[0]}

        cycle_out = [
            {"cardId": deck_out[d_idx]["cardId"], "deckSlot": d_idx}
            for d_idx in queue_slots
            if isinstance(d_idx, int) and 0 <= d_idx < len(deck_out)
        ]

        me_player = {
            "owner": own,
            "isLocal": True,
            "elixir": elixir,
            "elixirRaw": elixir_raw,
            "hand": hand_out,
            "nextCard": next_card,
            "deck": deck_out,
            "cycle": cycle_out,
            "evolutionProgress": [int(x) for x in (w.get("evolution_progress") or ())[:8]],
        }
        opp_elx_raw = w.get("opp_elixir_raw_candidate")
        if isinstance(opp_elx_raw, int) and 0 <= opp_elx_raw <= 100000:
            opp_elixir_val = round(opp_elx_raw / 10000.0, 3)
            opp_elixir_raw_val: int | None = opp_elx_raw
        else:
            opp_elixir_val = 0.0
            opp_elixir_raw_val = None
        opp_player = {
            "owner": 1 - own,
            "isLocal": False,
            "elixir": opp_elixir_val,
            "elixirRaw": opp_elixir_raw_val,
            "hand": [],
            "nextCard": None,
            "deck": [],
            "cycle": [],
        }
        # players[0] is our side: _settle_side() proves it, light_bridge checks it on screen when it cannot
        players = [me_player, opp_player]

        owner_w = offs["entity_owner_word"]
        x_w = offs["entity_x_word"]
        y_w = offs["entity_y_word"]
        card_w = offs["entity_card_word"]
        level_w = offs["entity_level_word"]
        state_w = offs["entity_state_word"]
        f0_w = offs["entity_flags0_word"]
        f1_w = offs["entity_flags1_word"]

        objects: list[dict[str, Any]] = []
        addr_to_oid: dict[str, int] = {}
        for r in raw_st.get("rows") or ():
            if not isinstance(r, dict) or not r.get("candidate"):
                continue
            words = r.get("words") or []
            if len(words) <= max(owner_w, x_w, y_w, card_w):
                continue
            oid = int(words[0])
            ent_owner = int(words[owner_w])
            if ent_owner not in (0, 1):
                continue
            if r.get("address"):
                addr_to_oid[str(r["address"]).lower()] = oid
            x = _s32(words[x_w])
            y = _s32(words[y_w])
            cid = _s32(words[card_w])
            name = str(r.get("data_name_candidate") or "")
            has_hp = "hp" in r
            dwords = r.get("data_words") or []
            gid = int(dwords[15]) if len(dwords) > 15 else 0
            tags_val = None
            if len(words) > max(f0_w, f1_w):
                tags_val = (int(words[f0_w]) & 0xFFFFFFFF) | ((int(words[f1_w]) & 0xFFFFFFFF) << 32)
            obj: dict[str, Any] = {
                "nativeObjectId": oid,
                "owner": ent_owner,
                "kind": _infer_kind(name, oid, has_hp, cid),
                "name": name,
                "cardId": cid,
                "dataGlobalId": gid,
                "x": x,
                "y": y,
                "levelRaw": _s32(words[level_w]) if len(words) > level_w else 0,
                "stateRaw": _s32(words[state_w]) if len(words) > state_w else 0,
            }
            if tags_val is not None:
                obj["tags"] = tags_val
            if has_hp:
                obj["hp"] = int(r.get("hp") or 0)
                obj["maxHp"] = int(r.get("max_hp") or 0)
                obj["shield"] = int(r.get("shield") or 0)
                obj["maxShield"] = int(r.get("max_shield") or 0)
            objects.append(obj)

        # Estime les couronnes et le gagnant a partir des tours princesses/roi
        alive_towers = {0: 0, 1: 0}
        for o in objects:
            if o["kind"].startswith("tower") and int(o.get("hp", 0)) > 0:
                alive_towers[o["owner"]] += 1
        crowns = [max(0, 3 - alive_towers[1]), max(0, 3 - alive_towers[0])]
        # Roi tombe = 3 couronnes, meme s'il reste des tours de princesse.
        kings = {o["owner"] for o in objects if o["kind"] == "tower-king" and int(o.get("hp", 0)) > 0}
        if ended and len(kings) == 1:
            crowns[next(iter(kings))] = 3
        winner: int | None = None
        if ended:
            if crowns[0] > crowns[1]:
                winner = 0
            elif crowns[1] > crowns[0]:
                winner = 1
            elif finalized:
                # equal crowns: the game's own result, as cr_reader reads it (anything but 0 or 1 is a draw)
                winner = result_raw if result_raw in (0, 1) else None

        # Timers de capacites (heros/champions) lus directement en RAM Windows (memes offsets que cr_reader.c :
        # buttonState=+0x98 [w38], remainingCooldownMs=+0x78 [w30], remainingCharges=+0x80 [w32]).
        ability_timers: list[dict[str, Any]] = []
        for t_owner, prefix in ((own, "champion"), (1 - own, "opp_champion")):
            for slot in (0, 1):
                ch = w.get(f"{prefix}_{slot}")
                if not isinstance(ch, dict):
                    continue
                cw = ch.get("words") or []
                if len(cw) <= 38:
                    continue
                obj_ids = [
                    addr_to_oid[str(m).lower()]
                    for m in (ch.get("members") or ())
                    if str(m).lower() in addr_to_oid
                ]
                ability_timers.append({
                    "owner": t_owner,
                    "buttonState": _s32(cw[38]),
                    "remainingCooldownMs": _s32(cw[30]),
                    "remainingCharges": _s32(cw[32]),
                    "objectIds": obj_ids,
                })

        return {
            **({"duelRound": duel["round"], "duelPause": duel["pause"]} if duel["round"] is not None else {}),
            "ok": True,
            "tick": tick,
            "ended": ended,
            "finalized": finalized,
            "winner": winner,
            "crownsRaw": crowns,
            "players": players,
            "objects": objects,
            "abilityTimers": ability_timers,
            "commands": [],
        }

    @staticmethod
    def _elixir_bar_ms(ms: int) -> float:
        # 1x (0..120s): 28000 ms for 10 elixir; 2x (120..240s): 14000 ms; 3x (240s+): 9333 ms
        if ms >= 240_000:
            return 28000.0 / 3.0
        if ms >= 120_000:
            return 14000.0
        return 28000.0

    def _apply_enemy_estimates(self, out: dict[str, Any]) -> None:
        """Estime en mode 100 % sans-root (uniquement depuis le plateau public) :
        1. Elixir adverse calcule d'apres les cartes/pouvoirs poses.
        2. Recharge du pouvoir du heros/champion adverse depuis son utilisation observee.
        3. Prochaines cartes que l'adversaire peut avoir en main d'apres son cycle.
        """
        try:
            import live_view
            import unit_tables
        except Exception:
            return
        players = out.get("players") or []
        if len(players) < 2:
            return
        me, opp = players[0], players[1]
        opp_owner = int(opp.get("owner", 1 - int(me.get("owner", 0))))
        tick = int(out.get("tick") or 0)
        if (
            self._enemy_view is None
            or self._enemy_gen != self._generation
            or self._enemy_view.side != opp_owner
            or (self._enemy_view.tick is not None and tick + 20 < self._enemy_view.tick)
        ):
            costs = {
                int(cid): float(c.get("elixir") or 0.0)
                for cid, c in (unit_tables._tables().get("cards") or {}).items()
                if isinstance(c, dict)
            }
            ev = live_view.EnemyView(opp_owner, costs, self._elixir_bar_ms)
            ev.start(tick, float(me.get("elixir") or 5.0))
            self._enemy_view = ev
            self._enemy_gen = self._generation
        ev = self._enemy_view
        ev.update(out)

        # 1. Elixir adverse : garde la valeur exacte lue en RAM si presente, sinon estimation publique
        if opp.get("elixirRaw") is None:
            opp["elixir"] = round(ev.elixir, 3)
            opp["elixirRaw"] = int(round(ev.elixir * 10000.0))

        # 2. Prochaines cartes possibles en main d'apres le cycle
        order = list(ev.order)
        deck_out = [
            {"deckSlot": idx, "cardId": cid, "cost": int(ev.costs.get(cid) or 0), "form": 0, "cardParameter": 0}
            for idx, cid in enumerate(order)
        ]
        slot_of = {cid: idx for idx, cid in enumerate(order)}
        hand_cids = [c for c in order if ev.after.get(c, 0) >= 4]
        next_cids = [c for c in order if ev.after.get(c, 0) < 4]
        if ev._cycle_tracker is not None:
            probs, _ = ev._cycle_tracker.hand_probabilities()
            if probs:
                hand_cids = [c for c, _ in probs[:4]]
            nxt_cid, _, _ = ev._cycle_tracker.next_card_probability()
            if nxt_cid is not None:
                next_cids = [nxt_cid] + [c for c in next_cids if c != nxt_cid]
        opp["deck"] = deck_out
        opp["hand"] = [
            {
                "handIndex": h_idx,
                "deckSlot": slot_of[cid],
                "cardId": cid,
                "cost": int(ev.costs.get(cid) or 0),
                "cardParameter": 0,
            }
            for h_idx, cid in enumerate(hand_cids[:4])
            if cid in slot_of
        ]
        opp["cycle"] = [
            {"cardId": cid, "deckSlot": slot_of[cid]}
            for cid in next_cids
            if cid in slot_of
        ]
        opp["nextCard"] = opp["cycle"][0] if opp["cycle"] else None

        # 3. Recharge des pouvoirs adverses : garde les timers exacts lus en RAM, complete seulement les manquants
        timers = list(out.get("abilityTimers") or ())
        ram_uids = {int(u) for t in timers if int(t.get("owner", -1)) == opp_owner for u in (t.get("objectIds") or ())}
        for ab in ev.ability_states():
            if int(ab["id"]) in ram_uids:
                continue
            timers.append({
                "owner": opp_owner,
                "objectIds": [int(ab["id"])],
                "remainingCooldownMs": int(ab["cooldown_ms"]),
                "remainingCharges": (-1 if ab["charges_left"] is None else int(ab["charges_left"])),
                "estimated": True,
            })
        if timers:
            out["abilityTimers"] = timers

    def set_local_side(self, side: int, remember: bool = True) -> None:
        """The bridge saw on screen which side is ours. A side already proved here is surer."""
        if self._reader is None or side not in (0, 1) or self._side_known:
            return
        self._reader.own, self._side_known, self._deck_key = int(side), True, ()
        if self._sides and remember:
            self._my_account = self._sides[side]["account"]
            local_side.remember_account(self._my_account)

    def side_frame(self) -> dict[str, Any] | None:
        """Hand and elixir of both sides while ours is not proved, only to find out who played a card. Never given to
        the models: an opponent's hand is not something a player can see."""
        if self._side_known or not self._sides:
            return None
        return {"players": [{"owner": k, "elixir": s["elixir"] / 10000.0,
                             "hand": [{"handIndex": i, "cardId": c} for i, c in enumerate(s["hand"]) if c is not None]}
                            for k, s in enumerate(self._sides)]}

    def _settle_side(self, raw_st: dict[str, Any]) -> bool:
        """Looks for a proof of our side. True when the state must be read again, from the other side."""
        world = next((r for r in raw_st.get("rows") or () if isinstance(r, dict) and r.get("kind") == "world"), {})
        try:
            self._sides = self._reader.read_sides(int(str(world["address"]), 16))
        except Exception:
            self._sides = None
        tick = int(world.get("tick_candidate") or 0)
        mine = [k for k, s in enumerate(self._sides or ()) if self._my_account and s["account"] == self._my_account]
        side, how = local_side.decide(self._sides, local_side.known_accounts())
        if len(mine) == 1:                        # proved in an earlier read: still true when our deck is gone at the end
            side, how, self._side_known = mine[0], "visible", True
        self._side_hint = how
        if how != "visible":
            self._side_vote = ()
        elif not self._side_known:
            if self._side_vote[:1] != (side,) or tick < self._side_vote[1]:
                self._side_vote = (side, tick)
            elif tick - self._side_vote[1] >= SIDE_PROOF_TICKS:        # not at once: the battle may still be loading
                self._side_known, self._my_account = True, self._sides[side]["account"]
                local_side.remember_account(self._my_account)
        if side is None:
            return False
        changed, self._reader.own = side != self._reader.own, side
        if changed:
            self._deck_key = ()                   # another player's deck, not another battle
        return changed

    def observe(self) -> dict[str, Any]:
        addr = self._ensure_state_addr()
        if addr is None or self._reader is None:
            raise _bridge_error("no battle manager")
        try:
            raw_st = self._reader.command("state", addr)
            out = self._convert_state(raw_st)
            if out.get("duelPause") and not out.get("ended"):
                self._read_fails = 0
                raise DuelPause("duel: the deck of the next round is being chosen")
            if not self._side_known and not out.get("ended") and self._settle_side(raw_st):
                raw_st = self._reader.command("state", addr)
                out = self._convert_state(raw_st)
            me = out["players"][0]
            if not out.get("ended") and len(me.get("deck") or ()) != 8:
                raise _bridge_error("own deck not ready yet")
            deck_key = (addr, frozenset(int(c["cardId"]) for c in me.get("deck") or ()))
            if not out.get("ended") and deck_key != self._deck_key:
                if self._deck_key and self._deck_key[0] == addr:
                    self._generation += 1         # next round of a duel: what the enemy showed before is over
                    out["generation"] = self._generation
                    self._side_known, self._side_vote = False, ()     # proved again, in case it is another battle
                self._deck_key = deck_key
            out["sideKnown"], out["sideHint"] = self._side_known, self._side_hint
            self._read_fails = 0
            if self._rich is not None and not out.get("ended"):
                self._rich.tick_base = self._duel_base(raw_st, out)
                try:
                    self._rich.extras(raw_st, out)
                except Exception as err:          # la vue de base reste bonne sans eux
                    self._note(f"extra fields skipped: {type(err).__name__}: {err}")
            self._apply_enemy_estimates(out)
            self._raw_frame = (out, raw_st)
            if out.get("ended"):
                self._ended_frames += 1
                self._last_ended_frame = out
                # Laisse light_bridge accumuler end_streak >= 10 avant de detacher l'adresse !
                if self._ended_frames >= 12:
                    self._state_addr = None
                    self._ended_frames = 0
                    self._last_ended_frame = None
            else:
                self._ended_frames = 0
                self._last_ended_frame = None
            return out
        except DuelPause as err:
            raise _bridge_error(str(err)) from None
        except Exception as err:
            # Si le jeu a detruit le battle manager pendant le compte end_streak, renvoie la
            # derniere trame de fin pour que light_bridge termine proprement le match et lance le suivant.
            if self._last_ended_frame is not None and self._ended_frames < 12:
                self._ended_frames += 1
                cached = self._last_ended_frame
                if self._ended_frames >= 12:
                    self._state_addr = None
                    self._ended_frames = 0
                    self._last_ended_frame = None
                return cached
            # One failed read is often a page being moved: keep the address, a new search costs seconds in battle.
            self._read_fails += 1
            if self._read_fails < READ_FAILS_MAX:
                raise _bridge_error(f"observe: {err}") from None
            self._read_fails = 0
            self._state_addr = None
            self._ended_frames = 0
            self._last_ended_frame = None
            raise _bridge_error(f"observe: {err}") from None

    @staticmethod
    def _duel_base(raw_st: dict[str, Any], out: dict[str, Any]) -> int:
        """Game ticks before the current round of a duel (0 in any other battle)."""
        if out.get("duelRound") is None:
            return 0
        state = next((r for r in raw_st.get("rows") or () if isinstance(r, dict) and r.get("kind") == "state"), {})
        return int(state.get("tick") or 0) - int(out.get("tick") or 0)

    def _rich_frame(self, out: dict[str, Any]) -> dict[str, Any] | None:
        """Vue riche de cette observation, ou None si elle n'est pas lisible (Light continue avec la vue de base)."""
        frame, raw_st = self._raw_frame
        if self._rich is None or frame is not out or out.get("ended"):
            return None
        try:
            return self._rich.build(raw_st, out)
        except Exception as err:
            self._note(f"rich view skipped: {type(err).__name__}: {err}")
            return None

    def observe_atomic(self) -> tuple[dict[str, Any], Any]:
        from native_runner.rich_telemetry_adapter import bind_rich_telemetry
        self.last_rich = None
        self.atomic_attempts = []
        res = self.request("observe-atomic")
        raw, rich = res["ordinary"], res["rich"]
        if rich is None:
            return raw, None
        try:
            snapshot = bind_rich_telemetry(raw, rich)
        except Exception as err:
            self._note(f"rich view refused: {type(err).__name__}: {err}")
            return raw, None
        self.last_rich = rich
        return raw, snapshot

    def close(self) -> None:
        r, self._reader = self._reader, None
        if r is not None:
            try:
                r.close()
            except Exception:
                pass
        phys, self._phys = self._phys, None   # le lecteur ne ferme pas la memoire qu'on lui a pretee
        if phys is not None:
            try:
                phys.close()
            except Exception:
                pass
