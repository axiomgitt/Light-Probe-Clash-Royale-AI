# GolemSmash placement helper
from __future__ import annotations
import json
from pathlib import Path
from typing import Any
DEFAULT_PIG_ANSWERS_JSON = Path(__file__).resolve().parent / 'pig_answers_table.json'

class PigAnswers:
    COST = {'MiniPekka': 4, 'Bomber': 2}

    def __init__(self, base: Any, vnames: list[str], table: dict[str, Any] | None=None, order: tuple[str, ...]=('MiniPekka', 'Bomber'), latency: int=0, start: bool=False) -> None:
        self.base = base
        self.table = table if table is not None else json.loads(DEFAULT_PIG_ANSWERS_JSON.read_text(encoding='utf-8'))
        self.order = tuple(order)
        self.lat = int(latency)
        self.start = bool(start)
        self.vid = {n: i for (i, n) in enumerate(vnames)}
        self.hog = self.vid.get('RoyalHogs', -1)
        self.done: dict[int, str] = {}
        self.last: tuple[str, str, int] | None = None
        self.moves_by_card: dict[str, int] = {}

    def reset_episode(self) -> None:
        self.base.reset_episode()
        self.done = {}
        self.last = None

    def drop(self, obs: Any) -> tuple[str, str, bool, int, int] | None:
        if self.hog < 0:
            return None
        best = None
        for r in obs[116:188].reshape(8, 9)[:min(8, int(obs[114]))]:
            if int(r[0]) == self.hog and r[6] != 0 and (r[4] >= 0) and (1 <= r[3] <= 56) and (17000 <= r[5] < 18000) and (best is None or r[3] < best[3]):
                best = r
        if best is None:
            return None
        x = int(best[4])
        right = x >= 9000
        col = (18000 - x if right else x) // 1000
        return ('evo' if int(best[2]) == 1 else 'plain', str(col), right, int(best[3]) - 1 + self.lat, int(obs[0]) - int(best[3]))

    def value(self, form: str, col: str, card: str, t: int) -> list[int] | None:
        v = self.table.get(form, {}).get(col, {}).get(card)
        if not v:
            return None
        for q in (t, t + 1, t - 1):
            if str(q) in v:
                return v[str(q)]
        return None

    def ready(self, obs: Any, mask: Any, card: str) -> int | None:
        cid = self.vid.get(card, -1)
        if cid < 0:
            return None
        for s in range(4):
            if int(obs[7 + s]) == cid and mask[1 + s * 576:1 + (s + 1) * 576].any():
                return s
        return None

    def refine_action(self, obs: Any, mask: Any, act: int, stats: Any=None) -> int:
        self.last = None
        d = self.drop(obs)
        if d is not None and int(d[1]) >= 5 and (1 <= act <= 2304):
            s0 = (act - 1) // 576
            if int(obs[7 + s0]) in (self.vid.get('MiniPekka', -2), self.vid.get('Bomber', -2)):
                return act
        if d is None or act > 2304 or int(obs[36 + (4 if d[2] else 2)]) <= 0 or (d[1] not in self.table.get(d[0], {})):
            return self.base.refine_action(obs, mask, act, stats)
        (form, col, right, t, key) = d

        def tile(v: list[int], s: int) -> int | None:
            x = 17 - v[0] if right else v[0]
            a = 1 + s * 576 + v[1] * 18 + x
            return a if mask[a] else None
        if act:
            (s, ti) = divmod(act - 1, 576)
            card = next((c for c in self.order if int(obs[7 + s]) == self.vid.get(c, -2)), None)
            same_lane = (ti % 18 >= 9) == right
            if card is None or not same_lane:
                return self.base.refine_action(obs, mask, act, stats)
            if key in self.done:
                return act
            v = self.value(form, col, card, t)
            a = tile(v, s) if v else None
            if a is not None:
                self.done[key] = card
                if a != act:
                    self.last = ('moves', card, int(v[2]))
                    self.moves_by_card[card] = self.moves_by_card.get(card, 0) + 1
                    if stats is not None and hasattr(stats, 'mp_hogs_std_overrides'):
                        if form == 'evo':
                            stats.mp_hogs_evo_overrides += 1
                        else:
                            stats.mp_hogs_std_overrides += 1
                return a
            return act
        if key in self.done or not self.start:
            return self.base.refine_action(obs, mask, act, stats)
        best = None
        for card in self.order:
            s = self.ready(obs, mask, card)
            v = self.value(form, col, card, t)
            if s is None or v is None:
                continue
            soon = min((w[2] for q in range(t, t + 23) if (w := self.value(form, col, card, q))), default=v[2])
            sc = soon + 60 * self.COST[card]
            if best is None or sc < best[0]:
                best = (sc, card, s, v, soon)
        if best is None:
            return act
        (_, card, s, v, soon) = best
        if soon <= v[2] - 150:
            self.last = ('waits', card, int(soon))
            return act
        a = tile(v, s)
        if a is None:
            return act
        self.done[key] = card
        self.last = ('starts', card, int(v[2]))
        return a
