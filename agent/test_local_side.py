"""Which player is ours in Rootless mode: never the opponent, even when both hands can be read."""
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import light_bridge as B
import local_side as LS
from rootless import pc_memory as M
from rootless import rootless_probe as rp
from test_rootless import FakeMemory, _probe

ME, FOE = (3 << 32) | 77, (9 << 32) | 55


def side(account, cards=8, hand=(0, 1, 2, 3), elixir=50000):
    return {"account": account, "cards": cards, "hand": list(hand), "elixir": elixir}


HIDDEN = {"cards": 0, "hand": ()}


class DecideTest(unittest.TestCase):
    def test_the_only_readable_deck_is_ours(self):
        self.assertEqual(LS.decide([side(ME), side(FOE, **HIDDEN)], set()), (0, "visible"))
        self.assertEqual(LS.decide([side(FOE, **HIDDEN), side(ME)], set()), (1, "visible"))
        self.assertEqual(LS.decide([side(FOE, hand=()), side(ME)], {FOE}), (1, "doubt"))        # the screen confirms

    def test_both_readable_the_account_decides(self):
        both = [side(ME), side(FOE)]
        self.assertEqual(LS.decide(both, {ME}), (0, "account"))
        self.assertEqual(LS.decide(both[::-1], {ME}), (1, "account"))
        for known in (set(), {123}, {ME, FOE}):                        # never a guess
            self.assertEqual(LS.decide(both, known), (None, ""))

    def test_nothing_readable(self):
        for sides in (None, [], [side(ME, **HIDDEN), side(FOE, **HIDDEN)]):
            self.assertEqual(LS.decide(sides, {ME}), (None, ""))


class AccountFile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "local_account.json"
        p = mock.patch.object(LS, "LOCAL_ACCOUNT_FILE", self.path)
        p.start()
        self.addCleanup(p.stop)


class RememberTest(AccountFile):
    def test_accounts_are_added(self):
        LS.remember_account(ME)
        LS.remember_account(FOE)
        LS.remember_account(0)
        self.assertEqual(LS.known_accounts(), {ME, FOE})
        self.path.write_text("[1", "utf-8")
        self.assertEqual(LS.known_accounts(), set())


class ReadSidesTest(unittest.TestCase):
    def test_memory(self):
        mem = FakeMemory()
        reader = M.PCMemoryReader.__new__(M.PCMemoryReader)
        reader.proc, reader.game_version = mem, 172612006
        offs = reader._offsets()
        w, at = 0x2000000, offs["player_hand_ptr_off"]
        fields = {}
        for k, (acc, cards) in enumerate(((ME, 8), (FOE, 0))):
            ident, deck, slots, king, hand = (0x3000000 + 0x1000000 * (5 * k + i) for i in range(5))
            mem.blocks[ident] = struct.pack("<II", acc >> 32, acc & 0xFFFFFFFF)
            mem.put(deck, 0x40, _20=("Q", slots), _28=("I", 8), _2C=("I", 8))
            mem.blocks[slots] = struct.pack("<8Q", *([0x5000] * cards + [0] * (8 - cards)))
            mem.blocks[hand] = struct.pack("<4I", *((4, 5, 0xFFFFFFFF, 3) if cards else (0xFFFFFFFF,) * 4))
            block = bytearray(offs["player_read_bytes"])
            struct.pack_into("<QII", block, at, hand, 4, 4)
            struct.pack_into("<i", block, offs["player_elixir_off"], 61000 + k)
            mem.blocks[king] = bytes(block)
            fields |= {f"_{0x30 + 8 * k:X}": ("Q", ident), f"_{0x88 + 8 * k:X}": ("Q", deck), f"_{0xE0 + 8 * k:X}": ("Q", king)}
        mem.put(w, 0x200, **fields)
        self.assertEqual(reader.read_sides(w), [
            {"account": ME, "cards": 8, "hand": [4, 5, None, 3], "elixir": 61000},
            {"account": FOE, "cards": 0, "hand": [], "elixir": 61001}])


class ProbeSideTest(AccountFile):
    """The reader starts on side 1, as it always did: that is what gave the opponent's cards."""

    def probe(self, *sides):
        p = _probe(mock.Mock(own=1))
        p._state_addr = "0x1"
        self.tick = 100

        def command(*_a):
            self.tick += 11                       # about half a second between two reads
            return {"rows": [{"kind": "world", "address": "0x20", "tick_candidate": self.tick}]}
        p._reader.command.side_effect = command
        p._reader.read_sides.return_value = list(sides)

        def convert(_st):
            own = p._reader.own
            deck = [{"cardId": 26000000 + 10 * own + i} for i in range(8)]
            return {"players": [{"owner": own, "deck": deck, "hand": deck[:4]}, {"owner": 1 - own}], "ended": False, "tick": 9}
        p._convert_state = convert
        p._apply_enemy_estimates = lambda out: None
        return p

    def test_we_are_side_0_and_only_our_deck_is_readable(self):
        p = self.probe(side(ME), side(FOE, **HIDDEN))
        seen = [p.observe() for _ in range(3)]
        self.assertEqual([o["players"][0]["owner"] for o in seen], [0, 0, 0])
        self.assertEqual([o["sideKnown"] for o in seen], [False, True, True])
        self.assertEqual(LS.known_accounts(), {ME})
        calls = p._reader.read_sides.call_count
        p.observe()
        self.assertEqual(p._reader.read_sides.call_count, calls)       # nothing more to read once it is proved

    def test_both_readable_with_the_same_elixir(self):
        LS.remember_account(ME)
        p = self.probe(side(ME), side(FOE))
        p.observe()
        out = p.observe()
        self.assertEqual((out["players"][0]["owner"], out["sideKnown"], out["sideHint"]), (0, False, "account"))
        self.assertEqual(B._choose_owner(out), (0, "known account"))
        self.assertTrue(B._side_unproved(out))                         # the screen confirms it all the same
        p.set_local_side(0)
        self.assertTrue(p.observe()["sideKnown"])

    def test_a_friend_whose_account_was_used_here(self):
        LS.remember_account(FOE)
        p = self.probe(side(ME), side(FOE))
        out = [p.observe() for _ in range(3)][-1]
        self.assertEqual((out["players"][0]["owner"], out["sideKnown"]), (1, False))
        p.set_local_side(0)                                            # what the elixir bar says
        out = [p.observe() for _ in range(3)][-1]
        self.assertEqual((out["players"][0]["owner"], out["sideKnown"]), (0, True))

    def test_the_end_of_a_battle_cannot_change_sides(self):
        """Our deck is emptied and theirs is shown, and the address was searched again."""
        p = self.probe(side(ME), side(FOE, **HIDDEN))
        [p.observe() for _ in range(3)]
        p._side_known, p._side_vote, p._deck_key = False, (), ()
        p._reader.read_sides.return_value = [side(ME, **HIDDEN), side(FOE)]
        for _ in range(4):
            self.assertEqual(p.observe()["players"][0]["owner"], 0)
        self.assertEqual(LS.known_accounts(), {ME})

    def test_crown_series_every_round_of_a_duel(self):
        """Three rounds, another deck each time, and the opponent's cards may be readable from the second one on. The
        player is on side 0, the one the reader does not take by default."""
        for shown in ({}, HIDDEN):
            LS.LOCAL_ACCOUNT_FILE.unlink(missing_ok=True)
            p = self.probe(side(ME), side(FOE, **HIDDEN))
            self.assertEqual([p.observe()["players"][0]["owner"] for _ in range(3)], [0, 0, 0])
            for deck in (100, 200):
                p.set_local_side(1)                                    # a wrong guess cannot undo the proof
                p._deck_key = (p._deck_key[0], frozenset(range(deck, deck + 8)))      # the deck of the round changed
                p._reader.read_sides.return_value = [side(ME, **shown), side(FOE)]
                seen = [p.observe() for _ in range(3)]
                self.assertEqual([o["players"][0]["owner"] for o in seen], [0, 0, 0])
                self.assertTrue(seen[-1]["sideKnown"])
            self.assertEqual(LS.known_accounts(), {ME})

    def test_only_the_opponent_is_readable(self):
        """Our account is known and hidden, a stranger is readable: never taken for a proof."""
        LS.remember_account(ME)
        p = self.probe(side(ME, **HIDDEN), side(FOE))
        out = [p.observe() for _ in range(4)][-1]
        self.assertFalse(out["sideKnown"])
        self.assertEqual(B._choose_owner(out)[1], B.UNSURE_SIDE)
        self.assertEqual(LS.known_accounts(), {ME})

    def test_a_proved_side_is_not_forced(self):
        p = self.probe(side(ME), side(FOE, **HIDDEN))
        [p.observe() for _ in range(3)]
        p.set_local_side(1)
        self.assertEqual((p._reader.own, LS.known_accounts()), (0, {ME}))

    def test_a_watched_battle_teaches_nothing(self):
        p = self.probe(side(ME), side(FOE))
        p.observe()
        p.set_local_side(1, remember=False)
        self.assertEqual(LS.known_accounts(), set())

    def test_unknown_account_is_said_and_the_screen_decides(self):
        p = self.probe(side(ME, elixir=70000), side(FOE, elixir=40000))
        out = [p.observe() for _ in range(3)][-1]
        self.assertFalse(out["sideKnown"])
        self.assertTrue(B._side_unproved(out))
        self.assertEqual(B._choose_owner(out), (1, B.UNSURE_SIDE))
        self.assertNotIn(str(ME), json.dumps(out))
        frame = p.side_frame()
        self.assertEqual([x["elixir"] for x in frame["players"]], [7.0, 4.0])
        # the AI believes it is side 1 and plays slot 2: the card leaves the hand of side 0
        p._reader.read_sides.return_value = [side(ME, hand=(0, 1, 6, 3), elixir=30000), side(FOE, elixir=41000)]
        p.observe()
        self.assertEqual(B._side_evidence(frame, p.side_frame(), 1, 2), -1)
        p.set_local_side(0)
        self.assertEqual(p.observe()["players"][0]["owner"], 0)
        self.assertEqual((LS.known_accounts(), p.side_frame()), ({ME}, None))
        self.assertTrue([p.observe() for _ in range(3)][-1]["sideKnown"])

    def test_a_battle_still_loading_is_not_believed_at_once(self):
        p = self.probe(side(ME, **HIDDEN), side(FOE))
        self.assertFalse(p.observe()["sideKnown"])
        p._reader.read_sides.return_value = [side(ME), side(FOE, **HIDDEN)]
        p.observe()
        self.assertEqual(LS.known_accounts(), set())
        out = [p.observe() for _ in range(2)][-1]
        self.assertEqual((out["players"][0]["owner"], out["sideKnown"], LS.known_accounts()), (0, True, {ME}))

    def test_a_failed_read_changes_nothing(self):
        p = self.probe()
        p._reader.read_sides.side_effect = OSError("page moved")
        out = p.observe()
        self.assertEqual((out["players"][0]["owner"], out["sideKnown"]), (1, False))


class ScreenTest(unittest.TestCase):
    def test_a_screen_without_the_elixir_bar_proves_nothing(self):
        class T:
            def screencap_rgba(self):
                return 90, 200, bytes(90 * 200 * 4)
        self.assertIsNone(B._screen_elixir(T()))

    def test_a_proved_side_needs_no_screen(self):
        raw = {"sideKnown": True, "players": [{"owner": 0, "hand": [{}]}, {"owner": 1, "hand": [{}]}]}
        self.assertFalse(B._side_unproved(raw))
        self.assertEqual(B._choose_owner(raw), (0, "probe order"))

    def test_no_endless_wait_after_a_battle_that_ended(self):
        probe = mock.Mock()
        probe.observe.return_value = {"ended": True, "players": [{}]}
        with self.assertRaises(B.BridgeError):
            B.wait_for_battle(probe, mock.Mock(), timeout=0.5)


if __name__ == "__main__":
    unittest.main()
