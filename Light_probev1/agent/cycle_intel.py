"""Suivi exact du cycle adverse (permutations sur 8 cartes) et decodage de tags joueur.

Adapte des modules `cycle_tracker.py` et `opponent_intel.py` de ZilchAI, sans dependance
externe ni appel reseau obligatoire.
"""
from __future__ import annotations

import itertools

TAG_ALPHABET = "0289PYLQGRJCUV"


def tag_from_account(hi: int, lo: int) -> str:
    """Convertit un couple `(accountIdHigh, accountIdLow)` en tag Clash Royale `#XXXX`."""
    value = (int(lo) & 0xFFFFFFFF) * 256 + (int(hi) & 0xFF)
    digits = ""
    while True:
        value, digit = divmod(value, 14)
        digits = TAG_ALPHABET[digit] + digits
        if value == 0:
            break
    return "#" + digits


def account_from_tag(tag: str) -> tuple[int, int]:
    """Operation inverse : `#TAG` -> `(hi, lo)`."""
    value = 0
    for char in tag.strip().lstrip("#").upper().replace("O", "0"):
        value = value * 14 + TAG_ALPHABET.index(char)
    return (value % 256, value >> 8)


def deck_forms(deck: list[dict]) -> list[int]:
    """Deduit les slots Evolution (1) / Heros (2) a partir d'un deck decrit par `evolution_level`."""
    forms = [0] * len(deck)
    for slot, card in enumerate(deck[:3]):
        level = int(card.get("evolution_level") or 0)
        if slot in (0, 2) and level == 1:
            forms[slot] = 1
        elif slot == 1 and level == 2:
            forms[slot] = 2
    return forms


class CycleTracker:
    """Suit exactement l'ensemble des ordres possibles d'un deck de 8 cartes (40 320 etats max)."""

    def __init__(self, deck: list[int]) -> None:
        if len(deck) != 8:
            raise ValueError(f"CycleTracker requires 8 cards, got {len(deck)}")
        self.deck = [int(c) for c in deck]
        self.states: list[tuple[int, ...]] = list(itertools.permutations(range(8)))

    @staticmethod
    def step(order: tuple[int, ...], slot: int) -> tuple[int, ...] | None:
        hand, queue = list(order[:4]), list(order[4:])
        if slot not in hand:
            return None
        hand[hand.index(slot)] = queue.pop(0)
        queue.append(slot)
        return tuple(hand + queue)

    def observe(self, card_id: int) -> int:
        """Enregistre une carte jouee et filtre les permutations compatibles."""
        cid = int(card_id)
        slots = [i for i, c in enumerate(self.deck) if c == cid]
        if not slots:
            return len(self.states)
        advanced: list[tuple[int, ...]] = []
        for order in self.states:
            for slot in slots:
                if slot in order[:4]:
                    nxt = self.step(order, slot)
                    if nxt is not None:
                        advanced.append(nxt)
                    break
        if advanced:
            self.states = advanced
        return len(self.states)

    def hand_probabilities(self) -> tuple[list[tuple[int, float]], bool]:
        """Retourne `([(card_id, prob_0_1), ...], certain)` pour les 4 cartes les plus probables en main."""
        if not self.states:
            return ([], False)
        sets = {tuple(sorted(o[:4])) for o in self.states}
        if len(sets) == 1:
            slots = sorted(next(iter(sets)))
            return ([(self.deck[s], 1.0) for s in slots], True)
        counts: dict[int, int] = {}
        for o in self.states:
            for s in o[:4]:
                counts[s] = counts.get(s, 0) + 1
        total = float(len(self.states))
        likely = sorted(counts.items(), key=lambda kv: -kv[1])[:4]
        return ([(self.deck[s], n / total) for s, n in likely], False)

    def next_card_probability(self) -> tuple[int | None, float, bool]:
        """Retourne `(card_id, prob_0_1, certain)` pour la prochaine carte de la file."""
        if not self.states:
            return (None, 0.0, False)
        fronts = {o[4] for o in self.states}
        if len(fronts) == 1:
            slot = next(iter(fronts))
            return (self.deck[slot], 1.0, True)
        counts: dict[int, int] = {}
        for o in self.states:
            counts[o[4]] = counts.get(o[4], 0) + 1
        total = float(len(self.states))
        slot, n = max(counts.items(), key=lambda kv: kv[1])
        return (self.deck[slot], n / total, False)
