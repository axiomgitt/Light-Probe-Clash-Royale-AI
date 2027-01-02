"""Vue riche du mode Rootless (lecture seule) : capacites, evolutions, cibles, effets, projectiles, zones.

Meme contrat et memes emplacements memoire que `probe/cr_reader.c` (le lecteur root), lus ici depuis la RAM de MuMu.
Versions connues : celles de `TABLE_SHIFT`, en x86_64. Pour une autre version, `supported()` renvoie False et Light garde
la vue de base. Un champ illisible ou douteux vaut None, il n'est jamais devine.
"""
from __future__ import annotations

import struct
from typing import Any

# Decalage des tables de chaque version par rapport aux adresses ci-dessous (celles de 172612006), comme `kBuilds`
# dans `probe/cr_reader.c`.
TABLE_SHIFT = {172612006: 0, 172701002: 0x3EE0}
SUPPORTED = {(version, "x86_64") for version in TABLE_SHIFT}
CHARACTER_VT, KING_VT, PROJECTILE_VT, AREA_VT = 0x1CAC170, 0x1CACE08, 0x1CAC908, 0x1CABF58
EFFECT_VTS = (0x1CAC398, 0x1CAC6F0)
TARGET_COMP_VT, BUFF_COMP_VT = 0x1CB3108, 0x1CB3090
BUTTONS = ("invalid/no match", "ChampionAbsent", "Ready", "ChampionDeploying", "LimitedAvailability", "ERR_START",
           "AllChargesConsumed", "ChampionPending", "OnCooldown", "NotEnoughElixir", "ChampionCasting", "Disabled",
           "TemporarilyUnavailable", "NoYetAvailable", "ERR_MAX")
LANDING_TICKS = 20                # une carte arrive 20 ticks apres le toucher
LANDED_KEPT = 40                  # une carte adverse arrivee reste dans `commands` ce nombre de ticks
FOLLOW_LABELS = ("ground", "caster", "hit_target", "attachment_3", "attachment_4")

_AUTH = ("nativeObjectId", "dataGlobalId", "targetEntityKey", "shield.current", "shield.max", "attackSequenceStage",
         "invisibleCount", "activeEffects", "activeEffects.buffGlobalId", "activeEffects.name",
         "activeEffects.remainingMs", "activeEffects.sourceEntityKey", "projectile.dragStage")
_DERIVED = ("entityKey", "visibilityState", "activeEffects.sourceEntityValidated", "projectile",
            "projectile.projectileDataGlobalId", "projectile.sourceEntityKey", "projectile.targetEntityKey",
            "projectile.homingTargetEntityKey", "projectile.destination", "projectile.terminal",
            "projectile.nativePhase", "players.ownerRoot", "players.abilityRuntime",
            "players.abilityRuntime.buttonState", "players.abilityRuntime.cooldown", "players.abilityRuntime.charges",
            "players.evolutionRuntime", "players.evolutionRuntime.cycle")
PROVENANCE = {**{k: {"status": "authoritative"} for k in _AUTH}, **{k: {"status": "derived"} for k in _DERIVED},
              "players.evolutionRuntime.playedForm": {"status": "unavailable"}}
CAPABILITIES = {**{k: {"status": "authoritative"} for k in ("targetEntity", "shield", "attackSequenceStage", "buffs",
                                                           "invisibility")},
                **{k: {"status": "derived"} for k in ("projectile", "abilityRuntime", "evolutionRuntime")},
                "impact": {"status": "unavailable"}}


def supported(version: Any, abi: Any) -> bool:
    return (int(version or 0), str(abi or "x86_64")) in SUPPORTED


def _u32(b: bytes, off: int) -> int:
    return struct.unpack_from("<I", b, off)[0]


def _i32(b: bytes, off: int) -> int:
    return struct.unpack_from("<i", b, off)[0]


def _u64(b: bytes, off: int) -> int:
    return struct.unpack_from("<Q", b, off)[0]


def _s32(value: int) -> int:
    value = int(value) & 0xFFFFFFFF
    return value - (1 << 32) if value & 0x80000000 else value


class RichView:
    """Complete l'observation ordinaire et construit la vue riche du meme instant."""

    def __init__(self, reader: Any) -> None:
        self.proc = reader.proc
        self.base = int(self.proc.libg_base)
        self.shift = TABLE_SHIFT.get(int(getattr(reader, "game_version", 0) or 0), 0)
        self._static: dict[tuple[str, int], Any] = {}     # fiches de cartes : elles ne changent pas pendant un match
        self._enemy_plays: dict[tuple[int, int], dict] = {}     # cartes adverses vues dans la file
        self._seen_tick = 0
        self.tick_base = 0          # game ticks before the current round of a duel

    # ------------------------------------------------------------------ aides de lecture
    def _read(self, addr: int, size: int) -> bytes | None:
        if addr < 0x10000:
            return None
        data = self.proc.read_va(addr, size)
        return data if data is not None and len(data) == size else None

    def _vt(self, block: bytes) -> int:
        return _u64(block, 0) - self.base - self.shift

    def _name(self, addr: int, limit: int = 128) -> str | None:
        """Chaine du jeu : longueur en +4, texte en +8 (direct si moins de 8 octets, sinon pointeur)."""
        head = self._read(addr, 0x10)
        if head is None:
            return None
        length = _i32(head, 4)
        if not 0 < length <= limit:
            return None
        raw = head[8:8 + length] if length < 8 else self._read(_u64(head, 8), length)
        try:
            return raw.decode("utf-8") if raw else None
        except UnicodeDecodeError:
            return None

    def _cached(self, kind: str, addr: int, build: Any) -> Any:
        key = (kind, addr)
        if key not in self._static:
            value = build(addr)
            if value is None:
                return None                # lecture ratee : on reessaiera
            self._static[key] = value
        return self._static[key]

    # ------------------------------------------------------------------ references entre objets
    def _index(self, rows: list[dict]) -> None:
        self.by_ptr = {}
        self.owner_of = {}
        for r in rows:
            oid, owner = int(r["words"][0]), int(r["words"][37])
            self.by_ptr[int(r["address"], 16)] = (owner, oid)
            self.owner_of[oid] = owner

    def _ref(self, pointer: int) -> tuple[list[int] | None, bool]:
        """(cle de l'entite, reference sure). Un pointeur nul est sur : il n'y a simplement pas de cible."""
        if pointer == 0:
            return None, True
        hit = self.by_ptr.get(pointer)
        return ([hit[0], -2, hit[1]], True) if hit else (None, False)

    def _ref_id(self, oid: int) -> tuple[list[int] | None, bool]:
        if oid == 0:
            return None, True
        return ([self.owner_of[oid], -2, oid], True) if oid in self.owner_of else (None, False)

    # ------------------------------------------------------------------ unites
    def _components(self, addr: int, block: bytes) -> dict[str, Any]:
        out = {"target": (None, False), "stage": None, "invisible": None, "effects": None, "attack": None}
        cap, count = _i32(block, 0x20), _i32(block, 0x24)
        if not 0 < count <= cap <= 16:
            return out
        raw = self._read(_u64(block, 0x18), count * 8)
        if raw is None:
            return out
        ptrs = struct.unpack(f"<{count}Q", raw)
        c0 = self._read(ptrs[0], 0x2C) if ptrs[0] else None
        if c0 and _u64(c0, 8) == addr and self._vt(c0) == TARGET_COMP_VT:
            out["target"] = self._ref(_u64(c0, 0x10))
            stage = _i32(c0, 0x20)
            out["stage"] = stage if 0 <= stage <= 16 else None
            ran, load = _i32(c0, 0x24), _i32(c0, 0x28)        # it hits when `ran` passes a multiple of its hit speed
            out["attack"] = (ran, load) if ran >= 0 and 0 <= load <= 60000 else None
        c3 = self._read(ptrs[3], 0x38) if count > 3 and ptrs[3] else None
        if c3 and _u64(c3, 8) == addr and self._vt(c3) == BUFF_COMP_VT:
            ecap, n, inv = _i32(c3, 0x20), _i32(c3, 0x24), _i32(c3, 0x34)
            if 0 <= n <= ecap <= 64 and 0 <= inv <= n:
                entries = self._read(_u64(c3, 0x18), n * 8) if n else b""
                if entries is not None:
                    out["invisible"] = inv
                    if n <= 16:
                        out["effects"] = self._effects(struct.unpack(f"<{n}Q", entries))
        return out

    def _effects(self, entries: tuple[int, ...]) -> list[dict] | None:
        out = []
        for ptr in entries:
            e = self._read(ptr, 0x70)
            if e is None:
                return None
            remaining = _i32(e, 8)
            asset = self._cached("buff", _u64(e, 0x18), self._buff_asset)
            if remaining < -1 or not asset:
                return None
            key, ok = self._ref(_u64(e, 0x38))
            out.append({"buffGlobalId": asset[0], "name": asset[1], "remainingMs": remaining,
                        "sourceEntityKey": key, "sourceEntityValidated": ok})
        return out

    def _buff_asset(self, addr: int) -> tuple[int, str] | None:
        b = self._read(addr, 0x48)
        if b is None:
            return None
        g40, g44 = _u32(b, 0x40), _u32(b, 0x44)
        gid = g40 if g40 // 1000000 == 9 else g44 if g44 // 1000000 == 9 else (g40 or g44)
        name = self._name(addr + 0x28, 48)
        return (gid, name) if gid and name else None

    def _projectile_data(self, addr: int) -> dict | None:
        b = self._read(addr, 0x214)
        if b is None:
            return None
        return {"gid": _u32(b, 0x44) or _u32(b, 0x40), "guided": b[0x194] != 0, "homing": _i32(b, 0x20C),
                "homing_min": _i32(b, 0x210), "drag": _i32(b, 0x1B0) > 0}

    def _projectile(self, block: bytes, x: int, y: int) -> tuple[dict, dict] | None:
        data = self._cached("projectile", _u64(block, 0x48), self._projectile_data)
        if not data or not data["gid"]:
            return None
        source = self._ref_id(_u32(block, 0x120))
        if source[0] is None:
            source = self._ref(_u64(block, 0x140))
        target = self._ref(_u64(block, 0x130))
        dx, dy = _i32(block, 0x148), _i32(block, 0x14C)
        terminal, stage = block[0x194], block[0x189]
        if terminal > 1 or (data["drag"] and stage > 1):
            return None
        plain = {"guided": data["guided"], "sourceEntityKey": source[0], "sourceEntityValidated": source[1],
                 "targetEntityKey": target[0], "targetEntityValidated": target[1],
                 "secondaryTargetEntityKey": None, "secondaryTargetEntityValidated": False,
                 "homingTimeMs": data["homing"] if data["homing"] > 0 else None,
                 "homingMinDistance": data["homing_min"] if data["homing_min"] > 0 else None,
                 "destinationX": dx, "destinationY": dy, "deltaX": dx - x, "deltaY": dy - y,
                 "terminal": bool(terminal)}
        rich = {"projectileDataGlobalId": data["gid"], "sourceEntityKey": source[0], "sourceEntityValidated": source[1],
                "targetEntityKey": target[0], "targetEntityValidated": target[1],
                "homingTargetEntityKey": None, "homingTargetEntityValidated": False,
                "destinationX": dx, "destinationY": dy, "terminal": bool(terminal),
                "nativePhase": "terminal_or_finished_processing" if terminal else "in_flight",
                "dragStage": ("drag_back_active" if stage else "outbound") if data["drag"] else None}
        return plain, rich

    def _zone_data(self, addr: int) -> dict | None:
        b = self._read(addr, 0x1F0)
        if b is None:
            return None
        return {"gid": _u32(b, 0x44), "mode": _i32(b, 0x1A4), "radius": _i32(b, 0x154), "hit_speed": _i32(b, 0x104),
                "damage": _u64(b, 0x1E4) != 0}

    def _zone(self, block: bytes) -> dict | None:
        data = self._cached("zone", _u64(block, 0x48), self._zone_data)
        if (not data or data["gid"] // 1000000 != 22 or not 0 <= data["mode"] <= 4 or not 0 <= data["radius"] <= 20000):
            return None
        follow = self._ref(_u64(block, 0x14C))
        left = _i32(block, 0x128)
        return {"followMode": FOLLOW_LABELS[data["mode"]], "followModeRaw": data["mode"],
                "followTargetEntityKey": follow[0], "followTargetValidated": follow[1],
                "damages": "none" if not data["damage"] else "one_shot" if data["hit_speed"] < 50 else "periodic",
                "radius": data["radius"] or None, "lifetimeMs": left, "terminal": left < 0}

    @staticmethod
    def _kind(vt: int, card: int, x: int, y: int, oid: int, has_hp: bool) -> str:
        tower = "tower-king" if x == 9000 and y in (3000, 29000) else "tower-princess"
        spell = 28000000 <= card < 29000000 or 200000000 <= card < 210000000
        building = 27000000 <= card < 28000000
        if vt == KING_VT:
            return "tower-king"
        if vt == CHARACTER_VT:
            return "building" if building else tower if card == -1 and has_hp else "troop"
        if vt == PROJECTILE_VT:
            return "spell" if spell else "projectile"
        if vt == AREA_VT:
            return "spell"
        if vt in EFFECT_VTS:
            return "effect"
        if building or spell:
            return "building" if building else "spell"
        if 26000000 <= card < 27000000:
            return "troop"
        return tower if has_hp else "projectile" if 4000000 <= oid < 5000000 else "effect"

    def _object(self, slot: int, row: dict, obj: dict) -> dict:
        """Complete `obj` (vue ordinaire) et renvoie l'objet riche correspondant."""
        addr = int(row["address"], 16)
        vt = int(row["vtable_offset"], 16) - self.shift
        # `words` commence a +8 dans l'objet : on remet un en-tete pour garder les memes decalages que cr_reader.c
        block = struct.pack("<Q", self.base + self.shift + vt) + struct.pack(f"<{len(row['words'])}I",
                                                               *(w & 0xFFFFFFFF for w in row["words"]))
        oid, owner, x, y = obj["nativeObjectId"], obj["owner"], obj["x"], obj["y"]
        card, has_hp = obj["cardId"], "hp" in obj
        gid = int(obj.get("dataGlobalId") or 0)
        if not gid:
            words = row.get("data_words") or ()
            gid = int(words[14]) if len(words) > 14 else 0          # +0x40, comme cr_reader.c
        obj.update(slot=slot, targetX=_i32(block, 0xA8), targetY=_i32(block, 0xAC), objectIndex=_i32(block, 0xB8),
                   secondaryIndex=_i32(block, 0xBC), dataGlobalId=gid, kind=self._kind(vt, card, x, y, oid, has_hp),
                   z=_i32(block, 0xB0), previousZ=_i32(block, 0xB4), landTick=self._round_tick(_i32(block, 0xCC)),
                   projectile=None, zone=None, deploying=False, deployRemainingMs=None, deployTimeMs=None)
        if oid // 1000000 == 5:
            obj.update(headingX=_i32(block, 0x120), headingY=_i32(block, 0x124))
        rich_projectile = None
        comps = {"target": (None, False), "stage": None, "invisible": None, "effects": None, "attack": None}
        if vt == PROJECTILE_VT:
            pair = self._projectile(block, x, y)
            if pair:
                obj["projectile"], rich_projectile = pair
        elif vt == AREA_VT:
            obj["zone"] = self._zone(block)
        else:
            comps = self._components(addr, block)
            if comps["attack"]:
                obj["attackMs"], obj["loadMs"] = comps["attack"]
            left = _i32(block, 0x188)
            if vt == CHARACTER_VT and 0 <= left <= 60000:
                total = self._cached("deploy", _u64(block, 0x48) + 0x4A4, lambda a: self._read(a, 4))
                total = _i32(total, 0) if total else 0
                obj["deploying"] = left > 0
                obj["deployRemainingMs"] = left if left > 0 else None
                obj["deployTimeMs"] = total if 0 < total <= 60000 else None
        inv = comps["invisible"]
        return {"slot": slot, "nativeObjectId": oid, "entityKey": [owner, -2, oid], "owner": owner, "cardId": card,
                "dataGlobalId": gid, "x": x, "y": y, "targetX": obj["targetX"], "targetY": obj["targetY"],
                "targetEntityKey": comps["target"][0], "targetEntityValidated": comps["target"][1],
                "objectIndex": obj["objectIndex"], "secondaryIndex": obj["secondaryIndex"],
                "hp": obj.get("hp"), "maxHp": obj.get("maxHp"),
                "shield": ({"status": "authoritative", "current": obj["shield"], "max": obj["maxShield"]}
                           if has_hp and 0 <= obj["shield"] <= obj["maxShield"] else None),
                "attackSequenceStage": comps["stage"], "invisibleCount": inv,
                "visibilityState": None if inv is None else "invisible" if inv > 0 else "visible",
                "projectile": rich_projectile, "entityResourceRuntime": None, "periodicAttackModifierRuntime": None,
                "captureRuntime": None, "thresholdRelocationRuntime": None, "activeEffects": comps["effects"],
                "components": {}}

    # ------------------------------------------------------------------ joueur local
    def _abilities(self, player: int, owner: int, rows: dict[int, dict]) -> list[dict] | None:
        ptrs = self._read(player + 0x410, 16)
        if ptrs is None:
            return None
        out = []
        for slot, ctrl_ptr in enumerate(struct.unpack("<2Q", ptrs), start=1):
            if ctrl_ptr == 0:
                continue
            c = self._read(ctrl_ptr, 0xB0)
            if c is None or _u64(c, 0x20) != player:
                return None
            char, button = _u64(c, 0x90), _i32(c, 0x98)
            if char == 0 or button == 0:
                continue                                   # pas de heros ni de champion dans cet emplacement
            names = self._cached("ability", char, self._ability_data)
            action = self._read(_u64(c, 0x18) + 0x40, 4) if _u64(c, 0x18) else None
            vec = self._read(_u64(c, 0xA0), 0x10)
            left, total, charges = _i32(c, 0x78), _i32(c, 0x7C), _i32(c, 0x80)
            if (not names or action is None or _i32(action, 0) <= 0 or vec is None
                    or not 0 < button < len(BUTTONS) or not 0 <= left <= total):
                return None
            n = _i32(vec, 0x0C)
            members = self._read(_u64(vec, 0), n * 8) if 0 < n <= 64 else b"" if n == 0 else None
            if members is None:
                return None
            keys, cards = [], []
            for ptr in struct.unpack(f"<{n}Q", members):
                key, _ok = self._ref(ptr)
                row = rows.get(ptr)
                if key is None or row is None or key[0] != owner:
                    return None
                keys.append(key)
                cards.append(int(row["words"][50]))
            selected = names[0] if names[0] > 0 else (cards[0] if n == 1 else 0)
            if not 0 < selected < 2 ** 31:
                return None
            out.append({"controllerSlot": slot, "actionDataGlobalId": _i32(action, 0), "actionDataName": names[1],
                        "selectedCharacterDataGlobalId": selected, "remainingCooldownMs": left,
                        "configuredCooldownMs": total, "remainingChargesRaw": charges if charges >= 0 else -1,
                        "maxCharges": max(charges, 1) if charges >= 0 else 0, "buttonState": button,
                        "buttonStateLabel": BUTTONS[button], "available": button in (2, 4), "championEntityKeys": keys})
        return out

    def _ability_data(self, char: int) -> tuple[int, str] | None:
        gid, ptr = self._read(char + 0x44, 4), self._read(char + 0x720, 8)
        name = self._name(_u64(ptr, 0) + 0x28) if gid and ptr and _u64(ptr, 0) else None
        return (_i32(gid, 0), name) if name else None

    @staticmethod
    def _evolutions(counts: Any, deck: list) -> list[dict] | None:
        """Evolutions des cartes placees en emplacement d'evolution.

        `counts` est le compteur du cycle, qui revient a 0 apres la pose evoluee. Celui de player + 0x350 compte
        toutes les poses, heros et cartes normales compris, sans retour a 0 : il ne sert pas ici.
        """
        if counts is None or len(counts) != 8 or len(deck) != 8:
            return None
        out = []
        for slot, (progress, card) in enumerate(zip(counts, deck)):
            cid, words = int((card or {}).get("card_id") or 0), (card or {}).get("slot_words") or ()
            if cid <= 0:
                return None
            form, need = int(card.get("evolution_card_id") or 0), int(card.get("evolution_cycles_required") or 0)
            in_evolution_slot = len(words) > 1 and int(words[1]) & 15 == 1
            entry = {"deckSlot": slot, "cardId": cid, "baseSpellGlobalId": cid, "evolvable": False,
                     "evolutionFormGlobalId": None, "progress": 0, "cycleRequired": None, "cycleRemaining": None,
                     "ready": None}
            if in_evolution_slot and form > 0 and need > 0:
                if not 0 <= progress <= need:
                    return None
                entry.update(evolvable=True, evolutionFormGlobalId=form, progress=progress, cycleRequired=need,
                             cycleRemaining=need - progress, ready=progress >= need)
            out.append(entry)
        return out

    # ------------------------------------------------------------------ les deux joueurs, comme le lecteur root
    def _account_keys(self, world: int) -> list[bytes | None]:
        """Cle de chaque camp (8 octets), pour savoir a qui est une commande ou une fiche. Jamais transmise."""
        idents = self._read(world + 0x30, 16)
        return [self._read(p, 8) for p in struct.unpack("<2Q", idents)] if idents else [None, None]

    def _commands(self, manager: int, keys: list, own: int, tick: int, deck: list) -> list[dict]:
        """Cartes et capacites des deux camps entre le toucher et leur arrivee (20 ticks), comme `cr_reader`."""
        head = self._read(manager + 0x38, 8)
        vec = self._read(_u64(head, 0), 0x18) if head else None
        if vec is None or None in keys or keys[0] == keys[1] or not 0 < _i32(vec, 0x14) <= 64:
            return []
        count = _i32(vec, 0x14)
        raw = self._read(_u64(vec, 8), count * 8)
        out = []
        for ptr in struct.unpack(f"<{count}Q", raw) if raw else ():
            c = self._read(ptr, 0x54)
            if c is None or not self.proc.is_game_ptr(_u64(c, 0)) or c[0x14:0x1C] not in keys:
                continue
            owner = keys.index(c[0x14:0x1C])
            tap, source = _i32(c, 0x10), _u32(c, 0x28)
            if abs(tap - tick) > 60:
                continue
            if source // 1000000 == 5:
                out.append({"kind": "ability", "owner": owner, "tapTick": tap, "sourceObjectId": source})
                continue
            x, y, number, param = _i32(c, 0x2C), _i32(c, 0x30), _i32(c, 0x50), _u32(c, 0x48)
            card = self._read(_u64(c, 0x38) + 0x44, 4) if _u64(c, 0x38) else None
            if card is None or not (0 <= x <= 18000 and 0 <= y <= 32000 and 1 <= number <= 1000):
                continue
            slot = ((param >> 22) & 15) - 1
            in_deck = deck[slot] if owner == own and 0 <= slot < len(deck) else None      # le deck adverse n'est pas lisible
            out.append({"kind": "play", "owner": owner, "tapTick": tap, "cardId": _i32(card, 0),
                        "deckCardId": int((in_deck or {}).get("card_id") or 0), "deckSlot": slot,
                        "cardParameter": param, "x": x, "y": y, "playNumber": number})
        return out

    def _round_tick(self, tick: int) -> int:
        return tick - self.tick_base if tick > 0 else tick

    def _keep_landed(self, commands: list[dict], own: int, tick: int) -> list[dict]:
        """Le jeu retire une carte de sa file en la posant. Celles de l'adversaire restent LANDED_KEPT ticks de plus :
        un sort instantane (Zap) n'apparait jamais sur le plateau, et une lecture tous les 5 ticks le manquerait."""
        if tick < self._seen_tick:                  # nouveau match
            self._enemy_plays = {}
        self._seen_tick = tick
        now = set()
        for c in commands:
            if c["kind"] == "play" and c["owner"] != own:
                key = (c["tapTick"], c["playNumber"])
                now.add(key)
                self._enemy_plays[key] = c
        kept = []
        for key, c in list(self._enemy_plays.items()):
            if tick > key[0] + LANDING_TICKS + LANDED_KEPT:
                del self._enemy_plays[key]
            elif key not in now and tick >= key[0] + LANDING_TICKS:      # plus tot : commande annulee, pas jouee
                kept.append(c)
        return commands + kept

    def _timers(self, player: int, owner: int) -> list[dict]:
        """Boutons de capacite d'un joueur (meme lecture que `emit_ability_timers` de cr_reader.c)."""
        ptrs = self._read(player + 0x410, 16)
        out = []
        for ctrl in struct.unpack("<2Q", ptrs) if ptrs else ():
            c = self._read(ctrl, 0xB0)
            if c is None or _u64(c, 0x20) != player:
                continue
            vec = self._read(_u64(c, 0xA0), 0x10)
            n = _i32(vec, 0x0C) if vec else -1
            members = self._read(_u64(vec, 0), n * 8) if 0 < n <= 16 else b"" if n == 0 else None
            if members is None:
                continue
            refs = [self._ref(p)[0] for p in struct.unpack(f"<{n}Q", members)]
            out.append({"owner": owner, "buttonState": _i32(c, 0x98), "remainingCooldownMs": _i32(c, 0x78),
                        "remainingCharges": _i32(c, 0x80), "objectIds": [r[2] for r in refs if r and r[0] == owner]})
        return out

    def _player_ratings(self, manager: int, keys: list) -> tuple[list[int | None], list[int | None]]:
        """Trophies (+0x88) and UC medals (+0x1D0) for both players from manager+0xD8/0xE0."""
        trophies: list[int | None] = [None, None]
        medals: list[int | None] = [None, None]
        ptrs = self._read(manager + 0xD8, 16)
        for ptr in struct.unpack("<2Q", ptrs) if ptrs else ():
            if ptr & 7:
                continue
            info = self._read(ptr, 0x1D8)
            if info is None:
                info = self._read(ptr, 0x98)
            if info is not None and info[0x18:0x20] in keys:
                seat = keys.index(info[0x18:0x20])
                tval = _i32(info, 0x88)
                trophies[seat] = tval if 0 <= tval <= 100000 else None
                if len(info) >= 0x1D4:
                    mval = _i32(info, 0x1D0)
                    medals[seat] = mval if 0 < mval <= 100000 else None
        return trophies, medals

    def _trophies(self, manager: int, keys: list) -> list[int | None]:
        """Trophees des deux joueurs au debut du combat ; None si la fiche n'est pas surement la sienne."""
        return self._player_ratings(manager, keys)[0]

    def _logic_data_ref(self, ptr: int) -> tuple[str | None, int | None]:
        """Read (name, gid) of a LogicData object whose vtable is inside libg."""
        data = self._read(ptr, 0x48) if ptr and not (ptr & 7) else None
        if data is None or not self.proc.is_game_ptr(_u64(data, 0)):
            return None, None
        return self._name(ptr + 0x28), _u32(data, 0x44)

    def game_mode_info(self, manager: int) -> dict[str, Any]:
        """Exact game mode (world+0x1B0->+0x18, LogicGameModeData) and template (world+0x1B0->+0x38)."""
        key = ("game_mode", manager)
        if key in self._static:
            return self._static[key]
        out: dict[str, Any] = {"game_mode": None, "game_mode_gid": None,
                               "mode_template": None, "mode_template_gid": None}
        head = self._read(manager + 0xA8, 8)
        world_addr = _u64(head, 0) if head else 0
        holder_raw = self._read(world_addr + 0x1B0, 8) if world_addr and not (world_addr & 7) else None
        holder_addr = _u64(holder_raw, 0) if holder_raw else 0
        holder = self._read(holder_addr, 0x48) if holder_addr and not (holder_addr & 7) else None
        if holder is not None:
            gm_name, gm_gid = self._logic_data_ref(_u64(holder, 0x18))
            tpl_name, tpl_gid = self._logic_data_ref(_u64(holder, 0x38))
            out = {"game_mode": gm_name, "game_mode_gid": gm_gid,
                   "mode_template": tpl_name, "mode_template_gid": tpl_gid}
        if out["game_mode"] is not None or out["mode_template"] is not None:
            self._static[key] = out
        return out

    def arena_info(self, manager: int) -> dict[str, Any]:
        """Arena reference from world pointers (matches arenas.csv gid 54xxxxxx or Arena*/TrainingCamp name)."""
        key = ("arena", manager)
        if key in self._static:
            return self._static[key]
        out: dict[str, Any] = {"arena": None, "arena_gid": None, "sub": None}
        head = self._read(manager + 0xA8, 8)
        world = self._read(_u64(head, 0), 0x200) if head else None
        for sub, ptr in enumerate(struct.unpack("<64Q", world) if world else ()):
            data = self._read(ptr, 0x48) if not ptr & 7 else None
            if data is None or not self.proc.is_game_ptr(_u64(data, 0)):
                continue
            gid = _u32(data, 0x44)
            name = self._name(ptr + 0x28)
            is_arena = (gid // 1_000_000 == 54) or (bool(name) and (name.startswith("Arena") or name == "TrainingCamp"))
            if is_arena and (name or gid):
                out = {"arena": name or f"gid:{gid}", "arena_gid": gid, "sub": sub * 8}
                self._static[key] = out
                break
        return out

    def arena(self, manager: int) -> list[dict]:
        """Arene et mode de jeu du combat, au format de la commande `battle-info` de cr_reader."""
        # Asked once at the start of each battle: the game can give a new battle the same address as the last one.
        self._static.pop(("arena", manager), None)
        self._static.pop(("game_mode", manager), None)
        refs: list[dict] = []
        ar = self.arena_info(manager)
        if ar.get("arena"):
            refs.append({"root": "manager", "off": 0xA8, "sub": ar["sub"], "name": ar["arena"], "gid": ar["arena_gid"]})
        gm = self.game_mode_info(manager)
        if gm.get("game_mode"):
            refs.append({"root": "world", "off": 0x1B0, "sub": 0x18, "name": gm["game_mode"], "gid": gm["game_mode_gid"]})
        if gm.get("mode_template"):
            refs.append({"root": "world", "off": 0x1B0, "sub": 0x38, "name": gm["mode_template"], "gid": gm["mode_template_gid"]})
        return refs

    def extras(self, raw_state: dict, ordinary: dict) -> None:
        """Ce que le lecteur root met dans la vue ordinaire et que la lecture de base n'a pas."""
        rows = [r for r in raw_state.get("rows") or () if isinstance(r, dict)]
        world = next((r for r in rows if r.get("kind") == "world"), None)
        state = next((r for r in rows if r.get("kind") == "state"), None)
        if not world or not state or not world.get("address") or not state.get("address"):
            return
        units = [r for r in rows if r.get("candidate")]
        self._index(units)
        words = {int(r["words"][0]): r["words"] for r in units}
        for o in ordinary["objects"]:               # tick et numero de pose : sans eux, une carte serait comptee deux fois
            w = words.get(o["nativeObjectId"]) or ()
            if len(w) > 49:
                o["secondaryIndex"], o["landTick"] = _s32(w[45]), self._round_tick(_s32(w[49]))
        own, tick, manager = int(world["own"]), int(ordinary["tick"]), int(state["address"], 16)
        keys = self._account_keys(int(world["address"], 16))
        tick += self.tick_base                      # the commands in memory carry the clock of the game
        commands = self._keep_landed(self._commands(manager, keys, own, tick, world.get("deck") or []), own, tick)
        ordinary["commands"] = [{**c, "tapTick": self._round_tick(c["tapTick"])} for c in commands]
        timers = []
        for owner, field in ((own, "player_address"), (1 - own, "opp_player_address")):
            if world.get(field):
                timers += self._timers(int(world[field], 16), owner)
        ordinary["abilityTimers"] = timers
        trophies, medals = self._player_ratings(manager, keys) if None not in keys else ([None, None], [None, None])
        for p in ordinary["players"]:
            seat = int(p["owner"])
            p["trophies"] = trophies[seat]
            if medals[seat] is not None:
                p["medals"] = medals[seat]
        ar = self.arena_info(manager)
        if ar.get("arena"):
            ordinary["arena"] = ar["arena"]
            ordinary["arenaGid"] = ar["arena_gid"]
        gm = self.game_mode_info(manager)
        if gm.get("game_mode"):
            ordinary["gameMode"] = gm["game_mode"]
            ordinary["gameModeGid"] = gm["game_mode_gid"]
        if gm.get("mode_template"):
            ordinary["modeTemplate"] = gm["mode_template"]
            ordinary["modeTemplateGid"] = gm["mode_template_gid"]

    # ------------------------------------------------------------------ assemblage
    def build(self, raw_state: dict, ordinary: dict) -> dict:
        """Complete `ordinary` sur place et renvoie la vue riche du meme tick."""
        rows = [r for r in raw_state.get("rows") or () if isinstance(r, dict) and r.get("candidate")]
        world = next(r for r in raw_state["rows"] if r.get("kind") == "world")
        self._index(rows)
        by_oid = {int(r["words"][0]): r for r in rows}
        by_ptr = {int(r["address"], 16): r for r in rows}
        objects = list({o["nativeObjectId"]: o for o in ordinary["objects"]}.values())
        ordinary["objects"] = objects
        rich_objects = [self._object(i, by_oid[o["nativeObjectId"]], o) for i, o in enumerate(objects)]
        ordinary.update(generation=1, stateEpoch=1, count=len(objects), returned=len(objects), truncated=False)

        own, player = int(world["own"]), int(world["player_address"], 16)
        abilities = self._abilities(player, own, by_ptr)
        empty = {"ownerRootValidated": False, "ownerEntityKey": None, "abilityRuntime": None, "evolutionRuntime": None}
        # L'adversaire reste vide : ses capacites et ses evolutions ne sont pas visibles a l'ecran.
        players = [{"owner": k, **empty} for k in (0, 1)]
        players[own] = {"owner": own, "ownerRootValidated": True, "ownerEntityKey": None, "abilityRuntime": abilities,
                        "evolutionRuntime": self._evolutions(world.get("evolution_progress"), world.get("deck") or [])}
        for entry in players[own]["evolutionRuntime"] or ():
            ordinary["players"][0].setdefault("evolutionProgress", [0] * 8)
            if len(ordinary["players"][0]["evolutionProgress"]) == 8:
                ordinary["players"][0]["evolutionProgress"][entry["deckSlot"]] = entry["progress"]
        tick = int(ordinary["tick"])
        events = {"ok": True, "schema": "native-combat-events.v1", "generation": 1, "stateEpoch": 1,
                  "observationTick": tick, "capacity": 1024, "hookSetAttested": False, "hookSetInstalled": False,
                  "capability": {"status": "unavailable", "source": "out-of-process", "validation": "no-step-hook",
                                 "confidence": "high", "failClosed": True},
                  "epochFirstSequence": 1, "oldestRetainedSequence": 1, "nextSequence": 1, "overflowCount": 0,
                  "sequenceGapBeforeOldest": False, "rejectedCaptureCount": 0, "complete": True, "events": []}
        return {"ok": True, "schema": "native-rich-telemetry.v3", "generation": 1, "stateEpoch": 1, "tick": tick,
                "statusEnum": ["authoritative", "derived", "pending", "unavailable"], "provenance": PROVENANCE,
                "capabilities": CAPABILITIES, "combatEvents": events, "players": players, "objects": rich_objects,
                "count": len(rich_objects), "returned": len(rich_objects), "truncated": False}
