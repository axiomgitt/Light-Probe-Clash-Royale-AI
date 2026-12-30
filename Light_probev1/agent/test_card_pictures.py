"""Pictures of the cards: asked for once, kept on this PC, never a reason for a deck not to show."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

import card_pictures as CP
import light_app as A

PIC = CP.PNG + b"picture"


class PicturesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now, self.asked, self.site = [1e9], [], {"knight": PIC, "knight-ev1": PIC + b" evo"}
        self.dir = Path(tmp.name) / "cards"
        self.pics = self.again()

    def again(self):
        def get(key):
            self.asked.append(key)
            if isinstance(self.site, Exception):
                raise self.site
            return self.site.get(key)
        return CP.CardPictures(self.dir, get, lambda: self.now[0])

    def test_asked_for_once_even_after_a_restart(self):
        self.assertEqual(self.pics.one("knight"), PIC)
        os.utime(self.dir / "knight.png", (self.now[0],) * 2)
        self.assertEqual((self.pics.one("knight"), self.again().one("knight")), (PIC, PIC))
        self.assertEqual(self.asked, ["knight"])

    def test_a_picture_that_was_deleted_or_could_not_be_kept(self):
        self.pics.one("knight")
        (self.dir / "knight.png").unlink()
        self.assertEqual(self.pics.one("knight"), PIC)
        self.pics.folder = self.dir / "knight.png"           # a file: nothing can be written in it
        self.assertEqual((self.pics.one("knight-ev1"), self.pics.one("knight-ev1")), (PIC + b" evo",) * 2)

    def test_two_windows_at_once(self):
        ts = [threading.Thread(target=self.pics.one, args=("knight",)) for _ in range(8)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(self.asked, ["knight"])

    def test_a_card_that_comes_out_later(self):
        self.assertIsNone(self.pics.one("new-card"))
        self.assertIsNone(self.pics.one("new-card"))
        self.assertEqual(len(self.asked), 1)
        self.site["new-card"] = PIC
        self.now[0] += CP.NONE_S + 1
        self.assertEqual(self.pics.one("new-card"), PIC)

    def test_a_picture_the_game_changed(self):
        self.pics.one("knight")
        os.utime(self.dir / "knight.png", (self.now[0],) * 2)
        self.site["knight"] = PIC + b" new"
        self.now[0] += CP.KEEP_S + 1
        self.assertEqual(self.pics.one("knight"), PIC + b" new")

    def test_no_internet(self):
        self.pics.one("knight")
        os.utime(self.dir / "knight.png", (self.now[0],) * 2)
        self.site = OSError("no internet")
        self.now[0] += CP.KEEP_S + 1
        self.assertEqual(self.pics.one("knight"), PIC)       # the old one goes on
        self.assertIsNone(self.pics.one("archers"))
        self.site = {"archers": PIC}
        self.now[0] += CP.RETRY_S + 1
        self.assertEqual(self.pics.one("archers"), PIC)

    def test_forms(self):
        r = self.pics.many({"a": ("knight", 1), "b": ("knight", 2), "c": ("nobody", 1)})
        self.assertNotEqual(r["a"], r["b"])
        self.assertTrue(r["b"].startswith("data:image/png;base64,"))      # no hero picture: the card's own
        self.assertIsNone(r["c"])

    def test_only_card_keys_make_a_link_or_a_file(self):
        for bad in ("../knight", "knight/..", "a b", "", "K", "knight.png", "-a", "x" * 61, "knight\n"):
            self.assertIsNone(self.pics.one(bad))
        self.assertEqual(self.asked, [])


class AppTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old = A.CARD_KEYS_PATH
        self.addCleanup(lambda: setattr(A, "CARD_KEYS_PATH", old))
        A.CARD_KEYS_PATH = lambda: Path(tmp.name) / "keys.json"
        self.app, self.asked = object.__new__(A.Api), []
        self.app._pics = CP.CardPictures(Path(tmp.name) / "cards", lambda k: self.asked.append(k) or PIC)

    def test_keys(self):
        r = self.app.card_pictures(["26000000:0", "26000036:1", "26000034:2", "28000025:0", "99:0", "x", "26000000:7", None])
        self.assertEqual(sorted(self.asked), ["battle-ram-ev1", "bowler-hero", "knight", "spirit-empress"])
        self.assertEqual(sorted(r), ["26000000:0", "26000034:2", "26000036:1", "28000025:0"])

    def test_a_card_light_does_not_know_yet(self):
        self.assertEqual(self.app.card_pictures(["26000999:0"]), {})
        A._learn_card_keys([("brand-new", 26000999)])        # seen in a deck of RoyaleAPI
        self.assertTrue(self.app.card_pictures(["26000999:0"])["26000999:0"])
        self.assertEqual(self.asked, ["brand-new"])
        self.assertEqual(json.loads(A.CARD_KEYS_PATH().read_text("utf-8")), {"brand-new": 26000999})


if __name__ == "__main__":
    unittest.main()
