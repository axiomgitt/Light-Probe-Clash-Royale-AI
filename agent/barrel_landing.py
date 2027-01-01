"""Enemy Goblin Barrel landing points from public observations only (memory path).

A launched spell's point is shown to the model when it lands (crforge LadderEnv). For the Goblin Barrel the
landing is the moment its goblins appear. This module decides which enemy barrel play a group of new
BarrelGoblins came from using only what the screen shows:

* the barrel plays (the card is shown when it runs) and their run ticks;
* the barrel projectiles (identified by the played card), where they are read and the snapshot each vanishes
  in. A barrel flies straight from the enemy king at SPEED, so a read projectile's launch tick is its read
  tick less its distance from the king over SPEED, and its line of flight is the line from the king through
  its furthest read point. The projectile's native birth tick and the play's private placed point are not used;
* the goblins: where they first appear on screen, and between which two snapshots (the caller passes a goblin
  once it is visible, never while it waits to deploy). A snapshot whose unit read dropped out (a unit read
  before it and again now is missing from it) is no proof the goblins were not there yet: their window opens
  after the last snapshot before it that was read whole.

The rule throughout: when the screen cannot tell which play a goblin group came from, nothing is shown.

* Goblins first seen within CLUSTER_TICKS of a cluster's first goblin and within CLUSTER_NEAR of any of its
  goblins are one landing. A goblin that fits several undecided clusters joins them into one; one that fits a
  matched or withheld cluster and another cluster makes them all withheld.
* A cluster's goblins appeared after the snapshot before the one they were first seen in. Its window runs from
  MATCH_TICKS before that to LAG after the first sighting.
* A play is possible for a cluster when a barrel run then, flying from the king at SPEED, lands at one of its
  goblins within TIMING_TOL of the window. It is ruled out only when at least two projectiles were read for it alone (an
  evolved barrel's decoy is a second one, and the screen does not say which is the real barrel) and every one
  went elsewhere (its line of flight passes every goblin by more than LATERAL plus CLUSTER_NEAR, the most
  goblins are pushed apart) or was still flying after the window. A play whose projectile was never read is
  possible: it can only make a cluster ambiguous, never match it.
* A barrel projectile no known play owns (a play not reported yet) is a possible source for goblins near its
  line of flight while it can have landed in the window. A play reported later takes it.
* An enemy Mirror that repeats a Goblin Barrel (or a card the screen never showed) is a barrel play that can
  never be matched: its barrel cannot be told from the one it repeats, so it only makes clusters ambiguous.
* A projectile belongs to the plays whose run is within LAUNCH_TOL of its launch tick. A vanished projectile
  disappeared between its last read and the first snapshot it was missing from. It is a candidate for a
  cluster when that interval meets the window and its line of flight passes the goblins (LATERAL across; from
  BEHIND before its furthest read point to as far as it could have flown before vanishing, plus AHEAD_SLACK).
* Ambiguous, so withheld: a candidate projectile with two owning plays, one read only at the king (no line of
  flight), one whose vanish interval runs past the window (it may still have been flying), or more than one
  possible play. While a projectile still flying passes the goblins, the cluster waits (up to the window's end).
* Otherwise the one possible play matches when it has a candidate projectile.
* A cluster of more than FULL goblins, one holding a contested goblin, or one whose match changes to another
  play is withheld. Clusters that match the same play are one barrel's spread when they have at most FULL
  goblins together (and the joined cluster still matches it), and are joined; otherwise all are withheld.
  Withheld goblins are used for nothing else.
* Every cluster not yet shown is matched again on every snapshot, so a new goblin, owner or projectile read
  is always taken into account. The point (the goblins' centroid, at the first goblin's tick) is shown once
  three goblins are in the cluster, or SETTLE ticks after the first.
* A landing shown with fewer than three goblins claims its missing ones near its point for SIBLING_TICKS, but
  not a goblin another unresolved play could explain: such a goblin is contested. While it is still missing
  goblins, for KEEP_TICKS after its first goblin, it is also a possible source for any cluster with a goblin
  within SOURCE_NEAR of its point (goblins are pushed, and read late).
* A projectile read again is flying again (its disappearance is cleared).
* Clock rollback (a lockstep rollback re-simulates from the new tick): the state as it was before the new tick
  is restored and every goblin first seen from then on is forgotten, to be observed again. A landing already
  shown stays shown (EnemyView keeps a shown point and clamps its tick) and keeps its goblins, so they are
  never seen as new; its play, shown in the rolled-back time, is again possible but can never be matched. A
  play keeps its observed run tick: a re-simulated command runs when it ran. A rollback past the kept states
  makes every unresolved play unmatchable (it can still make a cluster ambiguous). One state older than
  HISTORY_TICKS is kept, so sparse snapshots still leave a state before the deepest rollback.
"""
from __future__ import annotations

import math

SPEED = 400            # game units per tick: GoblinBarrel ProjectileData speed (window 3 reads: 399-400)
LAUNCH_TOL = 5         # ticks between a projectile's launch (from its distance to the king) and a play's run
CLUSTER_TICKS = 3      # goblins first seen within this many ticks of a cluster's first goblin join it ...
CLUSTER_NEAR = 2500    # ... when within this many game units (per axis) of one of its goblins
MATCH_TICKS = 8        # a cluster's window opens this many ticks before its goblins can first have appeared ...
LAG = 3                # ... and closes this many ticks after they were first seen
TIMING_TOL = LAUNCH_TOL + math.ceil(CLUSTER_NEAR / SPEED)   # a play's landing by run and distance vs the window
LATERAL = 2000         # max distance of the goblins from a projectile's line of flight
BEHIND = 1500          # how far behind a projectile's furthest read point the goblins may be
AHEAD_SLACK = 2000     # beyond the furthest point the projectile could have flown to before vanishing
HEADING_MIN = 200      # a projectile read no further than this from the king has no known line of flight
SETTLE = 2             # ticks after a cluster's first goblin before it is shown with fewer than three
SIBLING_TICKS = 15     # a landing shown with fewer than three goblins claims the missing ones this long
FLIGHT_TICKS = 200     # a play is forgotten this long after its run
KEEP_TICKS = 60        # shown landings are kept this long, for sibling claims and as possible sources
SOURCE_NEAR = 3500     # a shown landing missing goblins is a possible source for goblins this near (per axis)
HISTORY_TICKS = 140    # states a rollback can restore (memory_play: rollbacks up to 120 ticks)
FULL = 3               # goblins in one barrel

WITHHOLD = 'withhold'
WAIT = 'wait'


class _Track:
    __slots__ = ('king', 'launch', 'owners', 'points', 'gone')

    def __init__(self, king, launch, owners):
        self.king = king
        self.launch = launch        # tick it left the king: first read tick less distance over SPEED
        self.owners = set(owners)   # play indexes whose run matches its launch
        self.points = []            # (tick, x, y) of every read
        self.gone = None            # tick of the first snapshot it was missing from, None while flying

    def copy(self):
        t = _Track(self.king, self.launch, self.owners)
        t.points, t.gone = list(self.points), self.gone
        return t

    def read(self, tick, x, y):
        if self.points and self.points[-1][0] == tick:
            self.points[-1] = (tick, x, y)
        else:
            self.points.append((tick, x, y))
        self.gone = None

    def vanished(self):
        """(earliest, latest) tick it can have vanished at: after its last read, by the first snapshot it was
        missing from."""
        return self.points[-1][0] + 1, self.gone

    def _far(self):
        return max(self.points, key=lambda p: (math.hypot(p[1] - self.king[0], p[2] - self.king[1]), p[0]))

    def headingless(self):
        _, x, y = self._far()
        return math.hypot(x - self.king[0], y - self.king[1]) <= HEADING_MIN

    def _geometry(self, x, y):
        """(along, across): the point relative to the line from the king through the furthest read point."""
        _, x1, y1 = self._far()
        dx, dy = x1 - self.king[0], y1 - self.king[1]
        norm = math.hypot(dx, dy)
        ux, uy = dx / norm, dy / norm
        rx, ry = x - x1, y - y1
        return rx * ux + ry * uy, abs(rx * uy - ry * ux)

    def _reach(self):
        return SPEED * max(1, self.gone - self._far()[0]) + AHEAD_SLACK

    def could_have_landed_at(self, x, y):
        if self.headingless():
            _, kx, ky = self._far()
            return math.hypot(x - kx, y - ky) <= self._reach()
        along, across = self._geometry(x, y)
        return across <= LATERAL and -BEHIND <= along <= self._reach()

    def heading_for(self, x, y, margin=0):
        if self.headingless():
            return True
        along, across = self._geometry(x, y)
        return across <= LATERAL + margin and along >= -BEHIND - margin


class _Cluster:
    __slots__ = ('t0', 'a_lo', 'goblins', 'index', 'withheld', 'why', 'contested')

    def __init__(self, oid, tick, x, y, a_lo, contested=None):
        self.t0 = tick
        self.a_lo = a_lo         # earliest tick its goblins can have appeared (the snapshot before, plus one)
        self.goblins = {oid: (tick, x, y, a_lo)}
        self.index = None        # the play it matches, None while undecided
        self.withheld = None     # tick it was withheld (ambiguous); then used for nothing
        self.why = None          # the rule that withheld it (for logs)
        self.contested = contested  # tick a goblin of it was also wanted by a short landing's claim

    def copy(self):
        c = _Cluster.__new__(_Cluster)
        for name in self.__slots__:
            setattr(c, name, getattr(self, name))
        c.goblins = dict(self.goblins)
        return c

    def refresh(self):
        self.t0 = min(g[0] for g in self.goblins.values())
        self.a_lo = min(g[3] for g in self.goblins.values())

    def centroid(self):
        pts = list(self.goblins.values())
        return round(sum(p[1] for p in pts) / len(pts)), round(sum(p[2] for p in pts) / len(pts))

    def accepts(self, tick, x, y):
        return 0 <= tick - self.t0 <= CLUSTER_TICKS and any(
            abs(x - g[1]) <= CLUSTER_NEAR and abs(y - g[2]) <= CLUSTER_NEAR for g in self.goblins.values())

    def key(self):
        return self.t0, min(self.goblins)

    def absorb(self, other):
        self.goblins.update(other.goblins)
        self.refresh()
        if other.withheld is not None and (self.withheld is None or other.withheld < self.withheld):
            self.withheld, self.why = other.withheld, other.why
        if other.contested is not None and (self.contested is None or other.contested < self.contested):
            self.contested = other.contested
        if other.index != self.index:
            self.index = None


class BarrelLandings:
    def __init__(self, king):
        """``king``: the enemy king tower's position, game units (every barrel is launched from it)."""
        self.king = (int(king[0]), int(king[1]))
        self.plays = {}      # play index -> run tick (unresolved plays)
        self.poisoned = set()  # unresolved plays that can never be matched (a Mirror's barrel; a rollback past the
                               # kept states)
        self.tracks = {}     # projectile id -> _Track
        self.orphans = {}    # projectile id -> _Track: barrel projectiles no known play owns
        self.clusters = []
        self.landings = []   # shown: dict(index, tick, t0, x, y, goblins{oid: tick}, missing, taken{oid: tick})
        self._history = []   # (tick, tracks, clusters, goblin ids first seen, orphans, unit ids read) after each
                             # snapshot, for rollback
        self._last = None    # tick of the latest snapshot
        self._trimmed = False  # some kept states were dropped (older than HISTORY_TICKS)
        self._why = None     # why the last verdict was WITHHOLD
        self.kings = set()   # ids of the king towers: alive all game, so a read without both dropped units

    def add(self, index, run, matchable=True):
        """An enemy Goblin Barrel play ran at ``run``. A projectile already read whose launch fits it is shared.
        ``matchable`` False: a possible source that is never matched (an enemy Mirror's barrel)."""
        self.plays[index] = int(run)
        if not matchable:
            self.poisoned.add(index)
        for tr in self.tracks.values():
            if abs(int(run) - tr.launch) <= LAUNCH_TOL:
                tr.owners.add(index)
        for pid in sorted(self.orphans):
            if abs(int(run) - self.orphans[pid].launch) <= LAUNCH_TOL:
                tr = self.tracks[pid] = self.orphans.pop(pid)
                tr.owners = {index}

    def update(self, tick, projectiles, goblins, read=None, kings=()):
        """One snapshot: the enemy's barrel projectiles, the BarrelGoblins first visible in it, (``read``) the
        ids of every unit read in it, both sides, hidden or not, and (``kings``) the king towers among them.
        Returns the landings to show: (play index, tick, x, y)."""
        self.kings |= set(kings)
        a_lo = self._window_start(tick, read) if goblins else None
        present = set()
        for p in sorted(projectiles, key=lambda p: p['object_id']):
            pid = p['object_id']
            tr = self.tracks.get(pid) or self.orphans.get(pid)
            if tr is None:
                launch = tick - math.hypot(p['x'] - self.king[0], p['y'] - self.king[1]) / SPEED
                owners = [i for i, run in self.plays.items() if abs(run - launch) <= LAUNCH_TOL]
                tr = _Track(self.king, launch, owners)
                (self.tracks if owners else self.orphans)[pid] = tr
            tr.read(tick, p['x'], p['y'])
            present.add(pid)
        for book in (self.tracks, self.orphans):
            for pid, tr in book.items():
                if pid not in present and tr.gone is None:
                    tr.gone = tick
        for u in sorted(goblins, key=lambda u: u['object_id']):
            self._goblin(tick, a_lo, u['object_id'], u['x'], u['y'])
        self._decide(tick)
        shown = self._show(tick)
        self._expire(tick)
        self._last = tick
        self._history.append((tick, {pid: tr.copy() for pid, tr in self.tracks.items()},
                              [c.copy() for c in self.clusters], {u['object_id'] for u in goblins},
                              {pid: tr.copy() for pid, tr in self.orphans.items()},
                              None if read is None else frozenset(read)))
        old = sum(1 for h in self._history if tick - h[0] > HISTORY_TICKS)
        if old > 1:                                  # keep the newest state older than HISTORY_TICKS
            self._history = self._history[old - 1:]
            self._trimmed = True
        return shown

    def _window_start(self, tick, read):
        """The earliest tick goblins first seen now can have appeared: after the latest earlier snapshot that was
        read whole. A snapshot whose unit read dropped out (a unit read before it and read now is missing from
        it) does not show the goblins were absent."""
        if self._last is None or self._last >= tick:
            return tick
        if read is None:
            return self._last + 1
        read = set(read)
        h = self._history
        before = [set()]                             # before[j]: every unit read in the snapshots before h[j]
        for e in h:
            before.append(before[-1] | (e[5] or set()))
        after = [set(read)]                          # after[j]: every unit read after h[j], now included
        for e in reversed(h[1:]):
            after.append(after[-1] | (e[5] or set()))
        after.reverse()
        j = len(h) - 1
        # h[j] is whole when it read both kings (alive all game) and every unit read both before and after it (it
        # was alive at it); an empty or partial read is not proof the goblins were absent. The current read can
        # be partial too: the kings still catch a dropped read the later reads cannot.
        while j >= 1 and h[j][5] is not None and (self.kings - h[j][5] or (before[j] & after[j]) - h[j][5]):
            j -= 1
        return h[j][0] + 1 if h else self._last + 1

    def resync(self, tick):
        """Clock rolled back to ``tick``: it is simulated again from there. Restores the state from before it and
        returns the goblin ids to forget, so they count as new when seen again."""
        kept = [h for h in self._history if h[0] < tick]
        later = [h for h in self._history if h[0] >= tick]
        owned = set()
        for L in self.landings:
            owned |= L['goblins'].keys() | L['taken'].keys()
            if L['tick'] >= tick and FLIGHT_TICKS >= tick - L['run']:
                # Shown in the rolled-back time: it stays shown, but until its goblins are seen again it can
                # still be the source of what is seen, so it is a play that can no longer be matched.
                self.plays[L['index']] = L['run']
                self.poisoned.add(L['index'])
            L['tick'] = min(L['tick'], tick)
        forget = set().union(*(h[3] for h in later)) - owned
        self._history = kept
        if kept:
            self.tracks = {pid: tr.copy() for pid, tr in kept[-1][1].items()}
            self.clusters = [c.copy() for c in kept[-1][2]]
            self.orphans = {pid: tr.copy() for pid, tr in kept[-1][4].items()}
            self._last = kept[-1][0]
        else:
            self.tracks, self.orphans, self.clusters, self._last = {}, {}, [], None
            if self._trimmed:
                # The state to restore was dropped: what was seen cannot be told apart from what will be seen.
                self.poisoned |= self.plays.keys()
        for i, run in sorted(self.plays.items()):  # plays reported since keep their projectiles
            self.add(i, run)
        for c in list(self.clusters):
            for oid in owned & c.goblins.keys():
                del c.goblins[oid]
            if not c.goblins:
                self.clusters.remove(c)
                continue
            c.refresh()
            if c.index is not None and c.index not in self.plays:
                c.index = None
        return forget

    def _unresolved_owners(self, tr):
        return tr.owners & self.plays.keys()

    def _assess(self, tick, pts, a_lo, t0, landings=True):
        """(possible sources, plays with a candidate projectile, waiting, why ambiguous or None) for goblins at
        ``pts`` that appeared from a_lo to t0. A source is a play, or a shown landing still missing goblins near
        one of them (``landings``)."""
        lo_win, hi_win = a_lo - MATCH_TICKS, t0 + LAG
        x, y = round(sum(p[0] for p in pts) / len(pts)), round(sum(p[1] for p in pts) / len(pts))
        flights = [math.hypot(px - self.king[0], py - self.king[1]) / SPEED for px, py in pts]
        possible, matched, waiting, why = set(), set(), False, None
        if landings:
            for L in self.landings:
                if L['missing'] > 0 and 0 <= t0 - L['t0'] <= KEEP_TICKS and any(
                        abs(px - L['x']) <= SOURCE_NEAR and abs(py - L['y']) <= SOURCE_NEAR for px, py in pts):
                    possible.add(('landing', L['index']))
        tracks_of = {}        # play -> the projectiles read for it alone
        for pid in sorted(self.tracks):
            tr = self.tracks[pid]
            owners = self._unresolved_owners(tr)
            if len(owners) == 1:
                tracks_of.setdefault(next(iter(owners)), []).append(tr)
        for i, run in sorted(self.plays.items()):
            if not any(lo_win - TIMING_TOL <= run + 1 + f <= hi_win + TIMING_TOL for f in flights):
                continue
            trs = tracks_of.get(i, [])
            if len(trs) >= 2 and all(tr.points[-1][0] > hi_win or not any(
                    tr.heading_for(px, py, margin=CLUSTER_NEAR) for px, py in pts) for tr in trs):
                continue        # both its barrels went well clear of the goblins (allowing for their spread)
                                # or were still flying after the window
            possible.add(i)
        for pid in sorted(self.orphans):
            tr = self.orphans[pid]
            near = any(tr.heading_for(px, py, margin=CLUSTER_NEAR) for px, py in pts)
            if tr.gone is None:
                if near and tr.points[-1][0] <= hi_win:
                    possible.add(('orphan', pid))
            elif near and tr.vanished()[1] >= lo_win and tr.vanished()[0] <= hi_win:
                possible.add(('orphan', pid))
        for pid in sorted(self.tracks):
            tr = self.tracks[pid]
            owners = self._unresolved_owners(tr)
            if not owners:
                continue
            if tr.gone is None:
                if tick <= hi_win and tr.heading_for(x, y):
                    waiting = True
                    possible |= owners
                continue
            lo, hi = tr.vanished()
            if hi < lo_win or lo > hi_win or not tr.could_have_landed_at(x, y):
                continue
            possible |= owners
            matched |= owners
            for bad, reason in ((hi > hi_win, 'read-gap'), (tr.headingless(), 'king-only'),
                                (len(owners) > 1, 'shared-projectile')):
                if bad and why is None:
                    why = reason
        if why is None and len(possible) > 1 and not waiting:
            why = 'several-plays'
        return possible, matched, waiting, why

    def _explainable(self, tick, a_lo, x, y, mine):
        """Could a play other than ``mine`` (the landing claiming it), not yet shown, have dropped a goblin here?"""
        return bool(self._assess(tick, [(x, y)], a_lo, tick, landings=False)[0] - {mine})

    def _goblin(self, tick, a_lo, oid, x, y):
        contested = None
        for L in self.landings:
            if (L['missing'] > 0 and 0 <= tick - L['tick'] <= SIBLING_TICKS
                    and abs(x - L['x']) <= CLUSTER_NEAR and abs(y - L['y']) <= CLUSTER_NEAR):
                if self._explainable(tick, a_lo, x, y, L['index']):
                    contested = tick           # goes to a cluster that will be withheld
                    break
                L['missing'] -= 1
                L['taken'][oid] = tick
                return
        fits = sorted((c for c in self.clusters if c.accepts(tick, x, y)), key=_Cluster.key)
        if not fits:
            self.clusters.append(_Cluster(oid, tick, x, y, a_lo, contested))
            return
        c = fits[0]
        bridge = len(fits) > 1 and any(f.index is not None or f.withheld is not None for f in fits)
        for other in fits[1:]:
            c.absorb(other)
            self.clusters.remove(other)
        c.goblins[oid] = (tick, x, y, a_lo)
        c.refresh()
        if contested is not None and c.contested is None:
            c.contested = contested
        if bridge:
            self._withhold(c, tick, 'bridge')   # the screen cannot tell which goblins are whose

    def _verdict(self, tick, c):
        """WAIT, None (no candidate yet), WITHHOLD, or the matching play."""
        possible, matched, waiting, why = self._assess(tick, [g[1:3] for g in c.goblins.values()], c.a_lo, c.t0)
        if why is not None:
            self._why = why
            return WITHHOLD
        if waiting:
            return WAIT
        if not matched:
            return None
        i = next(iter(matched))
        if i in self.poisoned:
            self._why = 'unmatchable'
            return WITHHOLD
        return i

    def _withhold(self, c, tick, why):
        c.withheld, c.why, c.index = tick, why, None

    def _decide(self, tick):
        matched = {}
        for c in sorted(self.clusters, key=_Cluster.key):
            if c.withheld is not None:
                continue
            if c.contested is not None:
                v, self._why = WITHHOLD, 'contested'
            elif len(c.goblins) > FULL:
                v, self._why = WITHHOLD, 'over-full'
            else:
                v = self._verdict(tick, c)
                if c.index is not None and v not in (c.index, WAIT, None, WITHHOLD):
                    v, self._why = WITHHOLD, 'match-changed'
            if v == WITHHOLD:
                self._withhold(c, tick, self._why)
            elif v in (WAIT, None):
                c.index = None
            else:
                matched.setdefault(v, []).append(c)
        for i, group in matched.items():
            group.sort(key=_Cluster.key)
            keep = group[0]
            if sum(len(c.goblins) for c in group) <= FULL:
                for c in group[1:]:
                    keep.absorb(c)
                    self.clusters.remove(c)
                if len(group) == 1 or self._verdict(tick, keep) == i:
                    keep.index = i
                    continue
                group, why = [keep], 'joined-mismatch'
            else:
                why = 'group-over-full'
            for c in group:
                self._withhold(c, tick, why)    # the screen cannot tell which goblins are this play's

    def _show(self, tick):
        shown = []
        for c in sorted(self.clusters, key=_Cluster.key):
            if c.index is None:
                continue
            if len(c.goblins) < FULL and tick - c.t0 < SETTLE:
                continue
            x, y = c.centroid()
            shown.append((c.index, c.t0, x, y))
            self.landings.append(dict(index=c.index, run=self.plays[c.index], tick=tick, t0=c.t0, x=x, y=y,
                                      goblins={oid: g[0] for oid, g in c.goblins.items()},
                                      missing=max(0, FULL - len(c.goblins)), taken={}))
            del self.plays[c.index]
            self.clusters.remove(c)
        return shown

    def _expire(self, tick):
        for i in [i for i, run in self.plays.items() if tick - run > FLIGHT_TICKS]:
            del self.plays[i]
        self.poisoned &= self.plays.keys()
        for pid in [pid for pid, tr in self.tracks.items() if not self._unresolved_owners(tr)]:
            del self.tracks[pid]
        for pid in [pid for pid, tr in self.orphans.items() if tick - tr.launch > FLIGHT_TICKS]:
            del self.orphans[pid]
        for c in self.clusters:
            if c.index is not None and c.index not in self.plays:
                c.index = None
        self.clusters = [c for c in self.clusters if tick - c.t0 <= MATCH_TICKS + CLUSTER_TICKS + TIMING_TOL]
        self.landings = [L for L in self.landings if 0 <= tick - L['tick'] <= max(SIBLING_TICKS, KEEP_TICKS)]
