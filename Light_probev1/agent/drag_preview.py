"""Pre-selection securisee en main pendant les WAIT (adapte de ZilchAI `drag_preview.py`).

Ne deplace JAMAIS une carte au-dessus de l'arene (zero risque de lacher une carte par accident) :
pre-selectionne simplement la carte candidate dans la main apres `min_confirmations` WAITs
consecutifs sur le meme slot, et s'annule proprement si la decision change ou si le combat finit.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PreviewState:
    slot: int
    card_id: int
    tick: int


class DragPreview:
    """Machine a etats de pre-selection en main pour reduire la latence de pose."""

    def __init__(
        self,
        *,
        min_confirmations: int = 3,
        cooldown_ticks: int = 20,
        max_previews: int = 24,
    ) -> None:
        self.min_confirmations = max(1, int(min_confirmations))
        self.cooldown_ticks = max(0, int(cooldown_ticks))
        self.max_previews = max(1, int(max_previews))
        self.reset()

    def reset(self) -> None:
        self.held: PreviewState | None = None
        self.candidate: tuple[int, int] | None = None
        self.candidate_hits: int = 0
        self.count: int = 0
        self.cooldown_until: int = -1

    def on_wait(self, tick: int, candidate_slot: int | None, candidate_card_id: int | None) -> int | None:
        """Appele sur un WAIT. Retourne `slot` s'il faut pre-selectionner cette carte en main, sinon None."""
        if self.count >= self.max_previews or tick < self.cooldown_until:
            return None
        if candidate_slot is None or candidate_card_id is None:
            self.candidate = None
            self.candidate_hits = 0
            return None
        key = (int(candidate_slot), int(candidate_card_id))
        if self.held is not None:
            if (self.held.slot, self.held.card_id) == key:
                return None  # deja pre-selectionnee
            # Le modele penche maintenant pour une autre carte : on remet a zero
            self.cancel(tick)
        if key == self.candidate:
            self.candidate_hits += 1
        else:
            self.candidate = key
            self.candidate_hits = 1
        if self.candidate_hits >= self.min_confirmations:
            self.held = PreviewState(slot=key[0], card_id=key[1], tick=int(tick))
            self.count += 1
            return key[0]
        return None

    def on_play(self, tick: int, slot: int, card_id: int) -> bool:
        """Appele au moment d'une pose. Retourne True si la carte etait deja pre-selectionnee."""
        was_preselected = (
            self.held is not None
            and self.held.slot == int(slot)
            and self.held.card_id == int(card_id)
        )
        self.held = None
        self.candidate = None
        self.candidate_hits = 0
        self.cooldown_until = int(tick) + self.cooldown_ticks
        return was_preselected

    def cancel(self, tick: int) -> None:
        self.held = None
        self.candidate = None
        self.candidate_hits = 0
        self.cooldown_until = int(tick) + self.cooldown_ticks
