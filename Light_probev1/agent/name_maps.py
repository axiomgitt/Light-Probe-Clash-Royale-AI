"""Shared name / unit facts for the model adapters (issues #4 and #7).

The probe reports, for every board object, the *card* that created it (`card_id`)
and the object's own data id (`native_data_global_id`). The models were trained on
*unit* names (Skeleton, not Skeletons; Bat, not Bats; FireballSpell for a Fireball
projectile ...), so the adapters must name entities from the object's own id and
fall back to the card's summoned unit only when that id is unknown.

Everything here is read from native_runner/data/competitive (read-only, local).
"""
from __future__ import annotations

import gzip
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

SONDE = Path(__file__).resolve().parent.parent
DATA = SONDE / "native_runner" / "data" / "competitive"

# Evolutions and heroes that are not numbered like their card: read as "26" + the same end, 13000098 (evolved Mortar)
# would be the Super Knight. The last ones were reported by willyy5 (GolemSmash).
EVOLVED_BUILDINGS = {
    13_000_096: 27_000_000, 13_000_099: 27_000_003, 13_000_069: 26_000_072,      # Cannon, Inferno Tower, Archer Queen
    13_000_098: 27_000_002, 13_000_102: 27_000_006, 13_000_106: 27_000_010,      # Mortar, Tesla, Furnace
    13_000_107: 27_000_012, 13_000_108: 27_000_013, 13_000_075: 26_000_085,      # Goblin Cage, Goblin Drill, Electro Giant
    13_000_081: 28_000_004, 13_000_083: 28_000_006, 13_000_085: 28_000_008,      # Goblin Barrel, Mirror, Zap
    13_000_094: 28_000_017,                                                      # Giant Snowball
    203_000_076: 26_000_102, 203_000_088: 27_000_009, 203_000_107: 28_000_015,   # heroes: Berserker, Tombstone, Barbarian Barrel
}


def _load(name: str) -> dict:
    path = DATA / name
    if not path.exists():
        return {}
    try:
        return json.loads(gzip.open(path, "rb").read())
    except Exception:
        return {}


# Cards that came to the game after these tables: a model that does not know them still has to count their price.
NEW_CARDS = {26000108: "BarbarianKing"}
NEW_CARD_COSTS = {"BarbarianKing": 7.0}
NEW_CARD_UNITS = {2306196429: "BarbarianKing"}     # its unit's own number in the game


@lru_cache(maxsize=1)
def _tables() -> dict[str, Any]:
    specs = _load("card_specs.json.gz").get("specs") or []
    cat = (_load("model_catalogs.json.gz").get("catalogs") or {}).get("entity_archetype_catalog") or {}
    proj = (_load("projectiles.json.gz").get("global_id_registry") or {}).get("projectile_entries") or {}

    card_name: dict[int, str] = {}
    card_unit: dict[str, str] = {}
    card_radius: dict[str, float] = {}
    card_kind: dict[str, str] = {}
    card_places: dict[str, set[str]] = {}
    for s in specs:
        nm = s.get("name")
        cid = s.get("card_id")
        if not nm:
            continue
        if cid is not None:
            card_name[int(cid)] = str(nm)
        a = s.get("attributes") or {}
        kind = str(s.get("kind") or "")
        card_kind[nm] = kind
        forms = [str(f) for f in (s.get("summoned_forms") or ()) if f]
        unit = (forms[0] if forms else None) or a.get("SummonCharacter") or a.get("Projectile") or a.get("AreaEffectObject")
        if not unit and kind == "building":
            unit = nm
        card_unit[nm] = str(unit) if unit else str(nm)
        placed = {str(nm), card_unit[nm]} | set(forms)
        for key in ("SummonCharacter", "Projectile", "AreaEffectObject"):
            if a.get(key):
                placed.add(str(a[key]))
        card_places[nm] = placed
        try:
            r = float(s.get("radius_tiles") or 0.0)
        except (TypeError, ValueError):
            r = 0.0
        if r > 0:
            card_radius[nm] = r * 1000.0

    for cid, nm in NEW_CARDS.items():
        if cid not in card_name:
            card_name[cid] = nm
            card_unit[nm], card_places[nm], card_kind[nm] = nm, {nm}, "troop"

    gid_name: dict[int, str] = {}
    for gid, nm in cat.get("character_global_ids") or ():
        gid_name[int(gid)] = str(nm)
    for nm, gid in proj.items():
        try:
            gid_name.setdefault(int(gid), str(nm))
        except (TypeError, ValueError):
            pass

    airborne: dict[str, bool] = {}
    radius_by_key: dict[str, float] = {}
    for md in cat.get("archetype_metadata") or ():
        key = str(md.get("archetype_key") or "")
        if md.get("is_airborne_known"):
            airborne[key] = bool(md.get("is_airborne"))
        if md.get("projectile_radius_known") and md.get("projectile_radius_tiles"):
            radius_by_key[key] = float(md["projectile_radius_tiles"]) * 1000.0

    return dict(card_name=card_name, card_unit=card_unit, card_places=card_places, card_radius=card_radius, card_kind=card_kind,
                gid_name=gid_name, airborne=airborne, radius_by_key=radius_by_key)


def card_name(card_id: Any) -> str | None:
    try:
        cid = int(card_id)
    except (TypeError, ValueError):
        return None
    nm = _tables()["card_name"].get(cid)
    if nm:
        return nm
    try:
        import unit_tables
        info = unit_tables.card_info(cid)
        return info.get("name") or info.get("display_name")
    except Exception:
        return None


def card_unit(card: str | None) -> str | None:
    """Unit a card puts on the board (Skeletons -> Skeleton, Fireball -> FireballSpell)."""
    if not card:
        return None
    return _tables()["card_unit"].get(card, card)


def entity_unit_name(entity: Any) -> str | None:
    """Unit/character name of a board entity: own data id first, then the card's summoned unit."""
    t = _tables()
    gid = getattr(entity, "native_data_global_id", None)
    if gid:
        try:
            nm = t["gid_name"].get(int(gid))
        except (TypeError, ValueError):
            nm = None
        if nm:
            return nm
        try:
            import unit_tables
            nm = unit_tables.global_id_name(gid)
            if nm:
                return nm
        except Exception:
            pass
    return card_unit(card_name(getattr(entity, "card_id", None)))


def entity_card_name(entity: Any) -> str | None:
    """Card that created a board entity (for opponent play tracking), the evolved and hero forms included."""
    from live_view import base_card

    card_id = getattr(entity, "card_id", None)
    base = base_card(card_id, _tables()["card_name"])
    return card_name(card_id if base is None else base)


def new_card(entity: Any) -> str | None:
    """The card newer than the tables this unit comes from: the bridge gives it the number of an older card, that the
    models know (Skeleton King for Barbarian King). Right to show it on the board, wrong to count its price."""
    return NEW_CARD_UNITS.get(getattr(entity, "native_data_global_id", None))


def is_airborne(unit: str | None, gid: Any = None) -> bool:
    if not unit:
        return False
    a = _tables()["airborne"]
    v = a.get(f"form:{unit}")
    if v is None and gid:
        v = a.get(f"projectile:{gid}") or a.get(f"area:{gid}")
    return bool(v)


def effect_radius(unit: str | None, card: str | None, gid: Any = None) -> float:
    """Area radius in world units (1 tile = 1000) for spells/areas, else 0."""
    t = _tables()
    if gid:
        for pre in ("area", "projectile"):
            r = t["radius_by_key"].get(f"{pre}:{gid}")
            if r:
                return r
    if card and t["card_kind"].get(card) == "spell":
        return t["card_radius"].get(card, 0.0)
    return 0.0


# Put down by a unit that dies or by an ability, with the name and the card id of their card: not a new play of it.
# (Balloon and Giant Skeleton bombs, Mighty Miner's bomb, Rage Barbarian's bottle, hero Ice Wizard's cubes, Phoenix egg...)
_SPAWNED = re.compile(r"(?:_Bomb|(?<!^)Bomb|Bottle(?:Evo)?|FloatingCube|IceCube|EvoGhost|Egg|NoRespawn|KingSkeleton"
                      r"|_Summon_(?:Left|Right)|_Skeleton(?:_Interval)?|_Spectral|Turret|DummyBuilding)$")
_SPAWNED_PAIRS = {("SkeletonBalloon", "Skeleton")}


_FORM_SUFFIX = re.compile(r"(?:_EV1(?:_\d+)?(?:_TEMPNAME)?|Hero|_hero)$")


@lru_cache(maxsize=1)
def _own_units() -> dict[str, frozenset[str]]:
    """Card -> the exact units it puts down, every form included (the table of the GolemSmash adapter)."""
    from golemsmash_adapter import _tables as gs_tables

    t = gs_tables()
    return {t["name"][cid]: frozenset(units) for cid, units in t["primary"].items() if cid in t["name"]}


def is_card_own_object(card: str | None, unit: str | None, kind: str | None = None) -> bool:
    """True when `unit` is an object the card itself puts down (a play), not a spawn/death unit/troop projectile.

    With `kind` (what the object is), a troop's shots and effects never count, whatever their name."""
    if not card:
        return False
    if kind:
        placed_kind = "troop" in kind or "build" in kind
        if placed_kind == (_tables()["card_kind"].get(card) == "spell"):
            return False
        if unit and unit.endswith("ReRolling"):    # the hero Barbarian Barrel rolls again: its ability
            return False
        exact = _own_units().get(card) if placed_kind else None
        if exact and unit:                         # not the pieces of a Golem nor the goblins of a drill
            if unit.endswith("_Spectral"):
                return False
            unit = {"electro_dragon_ev1": "ElectroDragon_EV1"}.get(unit, unit)
            return unit in exact or _FORM_SUFFIX.sub("", unit) in exact
    if not unit:
        return True
    if unit != card and (_SPAWNED.search(unit) or (card, unit) in _SPAWNED_PAIRS):
        return False
    for placed in _tables()["card_places"].get(card, {card}):
        if unit == placed or unit.startswith(placed) or placed.startswith(unit):
            return True
    return False
