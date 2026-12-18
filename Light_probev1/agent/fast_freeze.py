"""Accelerateur de gel d'observations pour `native_runner.contracts._freeze` (issu de ZilchAI `il/speed.py`).

Remplace la boucle recursive generique par un chemin rapide pour les types primitifs, dicts,
listes et tuples, tout en deleguant les types exotiques (Enum, NamedTuple, etc.) a l'original.
"""
from __future__ import annotations

_INSTALLED = False


def install() -> bool:
    """Installe le patch `_freeze` une seule fois. Retourne True si actif."""
    global _INSTALLED
    if _INSTALLED:
        return True
    try:
        import native_runner.contracts as contracts
    except Exception:
        return False

    original = getattr(contracts, "_freeze", None)
    frozen = getattr(contracts, "FrozenMapping", None)
    if original is None or frozen is None:
        return False

    primitive = frozenset((int, float, str, bool, type(None)))

    def _freeze(value):
        kind = type(value)
        if kind in primitive or kind is frozen:
            return value
        if kind is dict:
            return frozen(value)
        if kind is tuple or kind is list:
            return tuple([item if type(item) in primitive else _freeze(item) for item in value])
        return original(value)

    contracts._freeze = _freeze
    _INSTALLED = True
    return True
