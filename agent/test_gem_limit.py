"""Tests: gems spent on challenge entries. Drawn screens only: no MuMu, no tap, no game."""
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PIL import Image, ImageDraw

import gem_guard as G
import light_bridge as B

W, H = 900, 2000
GREEN, YELLOW, BLUE, GEM = (56, 228, 72), (250, 180, 5), (77, 175, 255), (56, 180, 18)
BUTTON = (300, 1000, 600, 1110)         # the gem button; its price is drawn as one white block for each digit
PRICE_AT = (360, 1050)
FRENCH = ("Défi", "classique", "Entrer", "dans", "le", "défi")


def shot(im):
    return W, H, im.convert("RGBA").tobytes()


def picture(back=(20, 40, 90)):
    im = Image.new("RGB", (W, H), back)
    return im, ImageDraw.Draw(im)


def price_button(d, digits, box=BUTTON, color=GREEN, gem=True, at=PRICE_AT):
    d.rectangle(box, fill=color)
    for i in range(digits):
        d.rectangle((at[0] + 26 * i, at[1], at[0] + 26 * i + 17, at[1] + 34), fill="white")
    if gem:
        x, y = at[0] + 160, at[1] + 16
        d.polygon([(x - 20, y - 12), (x, y - 24), (x + 20, y - 12), (x + 20, y + 12), (x, y + 24), (x - 20, y + 12)],
                  fill=GEM, outline=(0, 0, 0))


def entry(digits=2, back=(20, 40, 90), **kw):
    im, d = picture(back)
    price_button(d, digits, **kw)
    return shot(im)


def plain(*areas):
    im, d = picture((20, 20, 20))
    for box, color in areas:
        d.rectangle(box, fill=color)
    return shot(im)


END = plain(((360, 1560, 540, 1640), BLUE))
BATTLE_PAGE = plain(((280, 1540, 620, 1710), YELLOW))
EMPTY = plain()


class Ocr:
    """Windows OCR replaced: the words of the page, and the price where the blocks are drawn."""

    def __init__(self, price="10", page=FRENCH, label="Entrer", box=BUTTON):
        self.price, self.page, self.label, self.box, self.calls = price, page, label, box, 0
        self.forms = None           # another price for each form of the button

    def __call__(self, png):
        self.calls += 1
        w, h = Image.open(io.BytesIO(png)).size
        if (w, h) == (W, H):
            return [{"t": t, "x": 100, "y": 300, "w": 90, "h": 30} for t in self.page], h
        k = w / (self.box[2] - self.box[0] + 80)
        price = self.price if self.forms is None else self.forms[[1.0, 1.5, 2.5, 2.0].index(round(k, 1))]
        x, y = PRICE_AT[0] - self.box[0] + 40, PRICE_AT[1] - self.box[1] + 40
        words = [{"t": self.label, "x": 60 * k, "y": 50 * k, "w": 100 * k, "h": 20 * k}]
        if price:
            words.append({"t": price, "x": x * k, "y": y * k, "w": (26 * len(price) - 8) * k, "h": 35 * k})
        return words, h


def fold_is_latin(text):
    return G.fold(text).isascii()


RESTART_BOX, RESTART_AT = (304, 1572, 604, 1728), (364, 1650)       # where the Battle button is


def restart_page(home=True):
    im, d = picture()
    price_button(d, 2, box=RESTART_BOX, at=RESTART_AT)
    d.rectangle((308, 1730, 319, 1741), fill=GEM)
    if home:                            # the bottom menu, with the Battle page open
        d.rectangle((280, 1840, 620, 1910), fill=(74, 107, 141))
    return shot(im)


def home_battle(gems=4):
    """The Battle page with the free yellow button, and a gem counter of `gems` digits."""
    im, d = picture()
    d.rectangle((280, 1540, 620, 1710), fill=YELLOW)
    d.rectangle((280, 1840, 620, 1910), fill=(74, 107, 141))
    for i in range(gems):
        d.rectangle((720 + 28 * i, 30, 738 + 28 * i, 60), fill="white")
    return shot(im)


class RestartOcr(Ocr):
    def __call__(self, png):
        words, h = super().__call__(png)
        k = Image.open(io.BytesIO(png)).width / (RESTART_BOX[2] - RESTART_BOX[0] + 80)
        for w in words:
            if w["t"] == self.price:
                w["x"], w["y"] = (RESTART_AT[0] - RESTART_BOX[0] + 40) * k, (RESTART_AT[1] - RESTART_BOX[1] + 40) * k
        return words, h


class ReadOfferTest(unittest.TestCase):
    def refused(self, screen, ocr, reason):
        offer, why = G.read_offer(screen, ocr)
        self.assertIsNone(offer)
        self.assertIn(reason, why)

    def test_entry_price_french_and_english(self):
        offer, why = G.read_offer(entry(), Ocr())
        self.assertEqual((offer.price, why), (10, ""))
        self.assertTrue(440 <= offer.x <= 460 and 1045 <= offer.y <= 1065, offer)
        self.assertEqual(G.read_offer(entry(3), Ocr("100", ("Grand", "Challenge"), "Enter"))[0].price, 100)
        self.assertEqual(G.read_offer(entry(3), Ocr("1OO", ("Tournament",), "Continue"))[0].price, 100)

    def test_a_lost_digit_is_never_a_cheaper_price(self):
        self.refused(entry(3), Ocr("10"), "could not be read")
        self.refused(entry(3), Ocr("00"), "could not be read")

    def test_unreadable_or_doubtful_price(self):
        self.refused(entry(), Ocr(""), "could not be read")
        for forms in (("10", "10", "70", "10"), ("10", "", "", ""), ("10", "10", "x10", "10")):
            ocr = Ocr()
            ocr.forms = forms
            self.refused(entry(), ocr, "could not be read")

    def test_only_gems(self):
        self.refused(entry(gem=False), Ocr(), "no gem button")                       # gold, tickets, money
        self.refused(entry(), Ocr(page=FRENCH + ("4,99", "€")), "real money")
        self.refused(entry(), Ocr(page=FRENCH + ("$4.99",)), "real money")
        self.refused(entry(), Ocr(page=FRENCH + ("Offae", "spéciale")), "shop")      # as Windows OCR reads "Offre"

    def test_only_a_challenge_that_is_entered(self):
        self.refused(entry(), Ocr(page=("Coffre", "magique")), "not a known challenge")
        self.refused(entry(), Ocr(label="Ouvrir"), "does not say enter")

    def test_two_prices_are_not_chosen_from(self):
        im, d = picture()
        price_button(d, 2)
        price_button(d, 3, box=(300, 1300, 600, 1410), at=(360, 1350))
        self.refused(shot(im), Ocr(), "several gem prices")

    def test_the_border_of_a_button_is_not_a_second_price(self):
        im, d = picture()
        price_button(d, 2)
        d.rectangle((304, 1112, 315, 1123), fill=GEM)                                # seen on a real screen
        self.assertEqual(G.read_offer(shot(im), Ocr())[0].price, 10)
        self.assertEqual(len(G.gem_buttons(shot(im))), 1)
        d.rectangle((380, 1380, 430, 1430), fill=GREEN)                              # away from the button: a doubt
        d.rectangle((400, 1400, 415, 1415), fill=GEM)
        self.refused(shot(im), Ocr(), "several gem prices")

    def test_restart_of_a_challenge_on_the_battle_page(self):
        area = B.MatchAutomator.BATTLE_AREA
        page = ("Pass", "Royale", "Offre", "Combattre")                              # the page never says "challenge"
        for label in ("Redémarrer", "RedéMaaaea", "Neustart", "再起動", "إعادة البدء", "x2?"):     # the place is enough
            offer, why = G.read_offer(restart_page(), RestartOcr(page=page, label=label), area)
            self.assertEqual((offer and offer.price, why), (10, ""), label)
        for screen, ocr, place, reason in (
                (restart_page(), RestartOcr(page=page[:2], label="Restart"), None, "not a known challenge"),
                (restart_page(), RestartOcr(page=page, label="Acheter"), area, "shop"),
                (restart_page(), RestartOcr(page=page + ("4,99", "€"), label="Restart"), area, "real money"),
                (restart_page(), RestartOcr(price="1", page=page, label="Restart"), area, "could not be read"),
                (entry(), Ocr(page=page[:2], label="Restart"), area, "not a known challenge")):
            offer, why = G.read_offer(screen, ocr, place)
            self.assertIsNone(offer)
            self.assertIn(reason, why)

    def test_every_language_of_the_game(self):
        """Classic Challenge | Continue | Battle | Offer, as the game's own text file writes them."""
        for line in """
                Classic Challenge|Continue|Battle|Offer
                Défi classique|Continuer|Combat|Offre
                Klassische Herausforderung|Weiter|Kämpfen|Angebot
                Desafío clásico|Continuar|Batalla|Oferta
                Sfida classica|Continua|Battaglia|Offerta
                Klassieke uitdaging|Doorgaan|Vechten|Aanbieding
                Klassisk utfordring|Fortsett|Kamp|Tilbud
                Büyük Mücadele|Devam et|Savaş|Teklif
                クラシックチャレンジ|続ける|バトル開始|オファー
                클래식 도전|계속하기|전투|특별 상품
                Классическое испытание|Продолжить|В бой|Акция
                التحدي التقليدي|المتابعة|معركة|عرض
                Desafio clássico|Continuar|Batalha|Oferta
                经典挑战|继续|对战|特惠
                經典挑戰|繼續|對戰|特惠
                چالش کلاسیک|ادامه|نبرد|پیشنهاد
                Tantangan Klasik|Lanjutkan|Tempur|Penawaran
                Cabaran Klasik|Teruskan|Tempur|Tawaran
                ความท้าทายคลาสสิก|ไปต่อ|ต่อสู้|ข้อเสนอ
                Klassinen haaste|Jatka|Taistele|Tarjous
                Thử thách Cổ điển|Tiếp tục|Chiến đấu|Ưu đãi""".strip().splitlines():
            challenge, go, battle, offer = line.strip().split("|")
            cut = (lambda t: t.split()) if fold_is_latin(challenge) else (lambda t: list(t.replace(" ", "")))   # as OCR does
            with self.subTest(challenge):
                self.assertEqual(G.read_offer(entry(), Ocr(page=tuple(cut(challenge)), label=go))[0].price, 10)
                self.refused(entry(), Ocr(page=tuple(cut(challenge) + cut(offer)), label=go), "shop")
                self.refused(entry(), Ocr(page=("Pass", "Royale"), label=go), "not a known challenge")
                self.assertTrue(G._any(cut(battle), G.BATTLE))
                self.assertFalse(G._any(cut(offer), G.BATTLE + G.ENTER))

    def test_the_gem_counter_is_not_a_price(self):
        self.assertEqual(G.gem_buttons(entry(box=(300, 20, 600, 120), at=(360, 60))), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows OCR")
    def test_with_windows_ocr(self):
        import session_rules
        from PIL import ImageFont
        try:
            font = {n: ImageFont.truetype("arialbd.ttf", n) for n in (34, 40, 70)}
        except OSError:
            self.skipTest("no Arial")
        im, d = picture()
        price_button(d, 0)
        style = {"fill": "white", "stroke_width": 3, "stroke_fill": "black"}
        d.text((180, 400), "Classic Challenge", font=font[70], **style)
        d.text((390, 1006), "Enter", font=font[34], **style)
        d.text((400, 1050), "100", font=font[40], **style)
        try:
            offer, why = G.read_offer(shot(im), session_rules.ocr_words)
        except RuntimeError as error:
            self.skipTest(f"Windows OCR not available: {error}")
        self.assertEqual((offer and offer.price, why), (100, ""))


EDGE = (7, 1360)                        # the empty left edge


class Screens(unittest.TestCase):
    """A game made of drawn screens: OK leads to `after_ok`, a paid tap to `after_paid`."""

    def make(self, limit, **kw):
        self.now, self.taps, self.battle, self.show = 0.0, [], False, lambda: END
        self.ocr = Ocr(**kw)
        touch = mock.Mock(adb="", dry_run=True, spec=["adb", "dry_run", "raw_tap", "tap_once", "_adb_failures",
                                                      "ADB_MAX_FAILURES"])
        touch.raw_tap.side_effect = self.on_tap
        touch.tap_once.side_effect = self.on_paid
        self.auto = B.MatchAutomator(touch, B.Geometry.from_profile(B.DEFAULT_GEOMETRY_PROFILES, "900x2000"),
                                     gem_limit=limit, probe=mock.Mock())
        self.auto.probe.observe.side_effect = self.observe
        self.auto._screen = lambda: self.show()
        self.auto._save_unknown = lambda shot, keep=40: ""
        self.auto._ocr = lambda png: self.ocr(png)
        self.paid, self.after_ok = [], lambda: self.screen(entry())
        self.after_paid = self.start_battle
        return self.auto

    def setUp(self):
        for patch in (mock.patch.object(B.time, "monotonic", lambda: self.now),
                      mock.patch.object(B.time, "sleep", self.sleep),
                      mock.patch.dict(B._FINISH, {"asked": False}),
                      mock.patch("lucky_chest.detect_lucky_chest", lambda *shot: None)):
            patch.start()
            self.addCleanup(patch.stop)

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep()

    def on_sleep(self):
        pass

    def observe(self):
        self.ticks = getattr(self, "ticks", 0) + 10
        return {"players": [1, 2] if self.battle else [], "ended": False, "tick": self.ticks}

    def screen(self, value):
        self.show = lambda: value

    def start_battle(self):
        self.battle, self.show = True, lambda: EMPTY

    def end_battle(self):
        self.battle, self.show = False, lambda: END

    def on_tap(self, x, y):
        self.taps.append((x, y))
        if (x, y) == (450, 1600):
            self.after_ok()
        elif (x, y) == (450, 1622):
            self.start_battle()

    def on_paid(self, x, y):
        self.paid.append((x, y, self.auto.gems_spent))
        self.after_paid()

    def buttons(self):
        """The taps that were not on the empty edge."""
        return [t for t in self.taps if t != EDGE]

    def next(self, **kw):
        return self.auto.start_next_match(**{"last_won": False, "known_end": True, **kw})


class GemLimitTest(Screens):
    def test_limit_zero_never_pays(self):
        auto = self.make(0)
        self.next()
        self.assertEqual((self.paid, self.taps, auto.gems_spent), ([], [(450, 1600)] + 3 * [EDGE], 0))
        self.assertIn("gem limit is 0", auto.stop_reason)
        self.next(last_won=None, known_end=False)               # stopped: nothing more is ever tapped
        self.assertEqual(self.taps, [(450, 1600)] + 3 * [EDGE])

    def test_an_offer_that_goes_away_does_not_stop_the_series(self):
        """The shop, a card page or an offer between two battles: closed by the edge, or gone by itself."""
        for limit in (0, 1000):
            for by_itself in (False, True):
                auto = self.make(limit, page=("Coffre",))
                opened = []

                def offer():
                    opened.append(self.now)
                    self.show = lambda: BATTLE_PAGE if by_itself and self.now - opened[0] > 0.8 else entry()
                self.after_ok = offer
                real = self.on_tap

                def tap(x, y):
                    real(x, y)
                    if (x, y) == EDGE:
                        self.screen(BATTLE_PAGE)
                auto.touch.raw_tap.side_effect = tap
                ocr = self.ocr

                def read(png):                                   # the Battle page, once the offer is closed
                    if self.show() is BATTLE_PAGE:
                        return [{"t": "Combat", "x": 60, "y": 50, "w": 100, "h": 20}], 100
                    return ocr(png)
                self.ocr = read
                self.assertTrue(self.next())
                self.assertEqual((self.battle, self.paid, self.buttons(), auto.stop_reason),
                                 (True, [], [(450, 1600), (450, 1622)], ""), (limit, by_itself))

    def test_entry_within_the_limit(self):
        auto = self.make(10)
        self.assertTrue(self.next())
        self.assertTrue(self.battle)
        self.assertEqual([p[2] for p in self.paid], [10])       # counted before the tap is sent
        self.assertEqual((auto.gems_spent, auto.stop_reason), (10, ""))

    def test_the_limit_holds_over_the_whole_session(self):
        auto = self.make(25)
        for won, known in ((False, True), (None, False)):       # a finished battle, then one that was interrupted
            self.end_battle()
            auto.start_next_match(last_won=won, known_end=known)
            self.assertTrue(self.battle)
        self.end_battle()
        self.next()
        self.assertEqual((len(self.paid), auto.gems_spent), (2, 20))
        self.assertIn("costs 10 gems, 20 of 25", auto.stop_reason)

    def test_a_lost_challenge_is_restarted_from_the_battle_page(self):
        for limit, paid in ((15, 1), (10, 1), (9, 0), (0, 0)):
            auto = self.make(limit)
            self.ocr = RestartOcr(page=("Pass", "Royale"), label="Redémarrer")
            self.after_ok = lambda: self.screen(restart_page())
            self.next()
            self.assertEqual((self.battle, bool(auto.stop_reason)), (bool(paid), not paid), limit)
            self.assertEqual((len(self.paid), auto.gems_spent), (paid, 10 * paid), limit)
        auto = self.make(15)                                                         # the same button on another page
        self.ocr = RestartOcr(page=("Pass", "Royale"), label="Redémarrer")
        self.after_ok = lambda: self.screen(restart_page(home=False))
        self.next()
        self.assertEqual((self.paid, auto.gems_spent, self.battle), ([], 0, False))
        self.assertTrue(auto.stop_reason)

    def after_last_defeat(self, limit, yellow_s, spent=0, gems=(4, 4)):
        """OK, then the page of the challenge: Battle in yellow for `yellow_s` seconds, then Restart 10 gems. A tap on
        that place always buys, as it did in the game on 2026-12-29: 10 gems, then Battle for the new entry."""
        auto = self.make(limit)
        auto.gems_spent, self.bought = spent, 0
        self.ocr = RestartOcr(page=("Pass", "Royale"), label="Redémarrer")
        yellow, restart, fresh = home_battle(gems[0]), restart_page(), home_battle(gems[1])

        def page():
            if self.bought:
                return fresh
            return yellow if self.now - self.back < yellow_s else restart

        def tap(x, y):
            self.taps.append((x, y))
            if self.show is not page and (x, y) == (450, 1600):
                self.back, self.show = self.now, page
            elif 1560 < y < 1730 and 300 < x < 600:
                if self.bought or yellow_s > 100:
                    self.start_battle()
                else:
                    self.bought += 1
        auto.touch.raw_tap.side_effect = tap
        auto.touch.tap_once.side_effect = lambda x, y: (self.paid.append((x, y)), setattr(self, "bought", self.bought + 1))
        self.next(last_won=False)
        return auto

    def test_battle_that_becomes_restart_is_never_tapped(self):
        for seconds in (0, 1, 2, 3, 4, 4.9):
            for limit, spent in ((15, 10), (0, 0)):
                with self.subTest(seconds=seconds, limit=limit):
                    auto = self.after_last_defeat(limit, seconds, spent)
                    self.assertEqual((self.bought, self.paid, auto.gems_spent, self.battle), (0, [], spent, False))
                    self.assertTrue(auto.stop_reason)
        auto = self.after_last_defeat(15, 3)                         # within the limit: bought once, and counted
        self.assertEqual((self.bought, len(self.paid), auto.gems_spent, self.battle), (1, 1, 10, True))
        auto = self.after_last_defeat(15, 1000, 10)                  # not the last defeat: the next battle is free
        self.assertEqual((self.bought, auto.gems_spent, self.battle, auto.stop_reason), (0, 10, True, ""))

    def test_gems_that_change_after_a_battle_tap_end_the_session(self):
        auto = self.after_last_defeat(15, 7, 10, gems=(4, 3))        # slower than all that was seen: one tap too many
        self.assertEqual((self.bought, self.battle), (1, False))
        self.assertIn("number of gems changed", auto.stop_reason)

    def test_the_button_is_looked_at_again_for_the_tap(self):
        auto = self.make(0)
        auto._settle_s, pages = 0.0, [home_battle(), restart_page()]
        self.show = lambda: pages[0]
        self.assertEqual(auto._screen_kind(), "combat")
        self.assertTrue(auto._free_battle())
        pages.pop(0)                                                 # it changes just before the tap
        self.assertFalse(auto._tap_battle(450, 1622))
        self.assertEqual(self.taps, [])

    def test_too_expensive(self):
        auto = self.make(99, price="100")
        self.after_ok = lambda: self.screen(entry(3))
        self.next()
        self.assertEqual(self.paid, [])
        self.assertIn("costs 100 gems", auto.stop_reason)

    def test_one_entry_never_gets_a_second_tap(self):
        auto = self.make(1000)
        self.after_paid = lambda: None                          # the button stays: a lost tap, or a confirmation
        self.next()
        for _ in range(3):
            self.next(last_won=None, known_end=False)
        self.assertEqual((len(self.paid), auto.gems_spent), (1, 10))
        self.assertIn("never tapped twice", auto.stop_reason)

    def test_a_tap_lost_by_adb_stays_counted(self):
        auto = self.make(1000)
        self.after_paid = mock.Mock(side_effect=B.AdbLost("gone"))
        self.next()
        self.assertEqual((len(self.paid), auto.gems_spent), (1, 10))
        self.assertTrue(auto.stop_reason)

    def test_doubt_stops_the_session(self):
        for kw, reason in (({"price": ""}, "could not be read"), ({"page": ("Coffre",)}, "not a known challenge"),
                           ({"page": FRENCH + ("9,99", "€")}, "real money")):
            auto = self.make(1000, **kw)
            self.next()
            self.assertEqual((self.paid, auto.gems_spent, self.buttons()), ([], 0, [(450, 1600)]))
            self.assertIn(reason, auto.stop_reason)

    def test_ocr_that_fails_stops_the_session(self):
        auto = self.make(1000)
        self.ocr = mock.Mock(side_effect=RuntimeError("no OCR"))
        self.next()
        self.assertEqual(self.paid, [])
        self.assertIn("could not be read", auto.stop_reason)

    def test_the_price_is_read_again_before_the_tap(self):
        auto = self.make(1000)
        real = self.ocr

        def ocr(png):
            if real.calls == 5:                                 # the first reading is done: another price now
                real.price = "50"
            return real(png)
        self.ocr = ocr
        self.next()
        self.assertEqual([p[2] for p in self.paid], [50])       # only once two readings agree, at the new price
        self.assertEqual(auto.gems_spent, 50)

    def test_a_button_that_changes_during_the_reading_is_not_tapped(self):
        auto = self.make(1000)
        real = self.ocr

        def ocr(png):
            words = real(png)
            if real.calls % 10 == 0:                            # just after the second reading
                self.screen(entry(3))
                self.on_sleep = lambda: self.screen(entry())
            return words
        self.ocr = ocr
        self.next()
        self.assertEqual(self.paid, [])
        self.assertIn("changed just before the tap", auto.stop_reason)

    def test_stop_after_this_match_spends_nothing(self):
        auto = self.make(1000)
        B._FINISH["asked"] = True
        self.next()
        self.assertEqual(self.paid, [])
        self.assertIn("Stop after this match", auto.stop_reason)

    def test_free_battle_inside_a_challenge(self):
        auto = self.make(0, price="", label="Combat")
        self.after_ok = lambda: self.screen(BATTLE_PAGE)
        self.assertTrue(self.next(last_won=True))
        self.assertTrue(self.battle)
        self.assertEqual((self.taps, self.paid, auto.stop_reason), ([(450, 1600), (450, 1622)], [], ""))

    def test_yellow_battle_button_with_a_price_is_not_free(self):
        im, d = picture()
        price_button(d, 2, box=(280, 1540, 620, 1710), at=(360, 1640), color=YELLOW)
        auto = self.make(0, label="Combat")
        self.after_ok = lambda: self.screen(shot(im))
        self.next()
        self.assertEqual((self.taps, self.paid), ([(450, 1600)], []))
        self.assertIn("gem limit is 0", auto.stop_reason)

    def test_yellow_button_that_is_not_read_as_battle(self):
        for kw in ({"label": "Acheter"}, {"label": "Combat", "price": "10"}):
            auto = self.make(0, **{"price": "", **kw})
            self.ocr.box = (270, 1530, 630, 1730)
            self.after_ok = lambda: self.screen(BATTLE_PAGE)
            self.next()
            self.assertEqual(self.taps, [(450, 1600)])
            self.assertIn("could not be read as a free Battle", auto.stop_reason)

    def test_play_on_a_challenge_that_is_over(self):
        """PLAY with a budget and "Start the first battle too" off: the entry is paid, nothing else is tapped."""
        auto = self.make(2000)
        self.screen(entry())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertTrue(auto.start_first_match(paid_only=True), out.getvalue())
        self.assertEqual((len(self.paid), self.buttons()), (1, []))
        auto = self.make(5)                                # too expensive
        self.screen(entry())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(auto.start_first_match(paid_only=True))
        self.assertEqual((self.paid, self.buttons(), auto.stop_reason), ([], [], ""))
        auto = self.make(2000)                             # no price: the first battle stays with the player
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(auto.start_first_match(paid_only=True))
        self.assertEqual((self.paid, self.taps), ([], []))

    def test_first_battle_from_a_challenge_page(self):
        self.make(0, price="", label="Combat")
        self.screen(BATTLE_PAGE)
        self.assertTrue(self.auto.start_first_match())
        self.assertTrue(self.battle)
        self.make(0)
        self.screen(entry())
        self.assertFalse(self.auto.start_first_match())
        self.assertEqual((self.taps, self.paid), ([], []))
        self.make(10, page=("Coffre",))                          # PLAY with the shop open: left to the player
        self.screen(entry())
        self.assertFalse(self.auto.start_first_match())
        self.assertEqual((self.taps, self.paid, self.auto.stop_reason), ([], [], ""))
        self.make(10)
        self.screen(entry())
        self.assertTrue(self.auto.start_first_match())
        self.assertEqual((self.taps, len(self.paid), self.battle), ([], 1, True))

    def test_a_button_whose_text_changes_is_still_free(self):
        """The lines under "Battle" come and go by themselves, and reading them takes seconds."""
        im, d = picture((20, 20, 20))
        d.rectangle((280, 1540, 620, 1710), fill=YELLOW)
        d.rectangle((330, 1650, 570, 1690), fill="white")
        other = shot(im)
        auto = self.make(0, price="", label="Combat")
        ocr = self.ocr

        def read(png):
            self.now += 1.25
            return ocr(png)
        self.ocr = read
        self.after_ok = lambda: setattr(self, "show", lambda: other if int(self.now / 2) % 2 else BATTLE_PAGE)
        self.assertTrue(self.next())
        self.assertEqual((self.battle, auto.stop_reason), (True, ""))

    def test_without_windows_ocr_the_reason_is_given(self):
        auto = self.make(0)
        self.ocr = mock.Mock(side_effect=RuntimeError("no OCR language"))
        self.after_ok = lambda: self.screen(BATTLE_PAGE)
        self.next()
        self.assertIn("no OCR language", auto.stop_reason)

    def test_a_gem_on_the_home_battle_button(self):
        """An event may show its gem reward there. Read as Battle with no number of its own: free."""
        im, d = picture((20, 20, 20))
        d.rectangle((280, 1540, 620, 1710), fill=YELLOW)
        d.rectangle((400, 1600, 430, 1640), fill=GEM)
        for words, played in ((("Combat", "0/650"), True), (("Combat", "10"), False), (("Acheter",), False)):
            auto = self.make(0)
            auto._on_home = lambda: auto._look() is not None and self.show() not in (END, EMPTY)
            self.ocr = lambda png: ([{"t": t, "x": 60, "y": 50, "w": 100, "h": 20} for t in words], 100)
            self.after_ok = lambda: self.screen(shot(im))
            self.next()
            self.assertEqual((self.battle, self.paid, bool(auto.stop_reason)), (played, [], not played), words)

    def test_a_gem_that_flies_over_the_home_button(self):
        im, d = picture((20, 20, 20))
        d.rectangle((280, 1540, 620, 1710), fill=YELLOW)
        d.rectangle((400, 1600, 430, 1640), fill=GEM)
        auto, gem = self.make(0), shot(im)
        auto._on_home = lambda: auto._look() is not None and self.show() not in (END, EMPTY)
        self.after_ok = lambda t=[]: setattr(self, "show", lambda end=self.now + 1.4: gem if self.now < end else BATTLE_PAGE)
        self.next()
        self.assertEqual((self.battle, self.ocr.calls, auto.stop_reason), (True, 0, ""))

    def test_friendly_battle_never_pays(self):
        auto = self.make(1000)
        auto.friendly = True
        self.screen(entry())
        auto.quick_rematch()
        auto._ok_then_combat()
        self.assertEqual((self.paid, self.taps), ([], []))


class NoAccidentTest(Screens):
    """No menu tap lands on a price, whatever the caller thinks is there."""

    def test_a_green_or_gem_button_is_refused_anywhere(self):
        for color, gem in ((GREEN, True), (GREEN, False), (YELLOW, True), (BLUE, True)):
            auto = self.make(1000)
            self.screen(entry(color=color, gem=gem))
            for _ in range(3):
                auto._tap(450, 1055)
            self.assertEqual(self.taps, [])
            self.assertTrue(auto.stop_reason)

    def test_normal_buttons_are_tapped(self):
        for color in (YELLOW, BLUE):
            auto = self.make(0)
            self.screen(entry(color=color, gem=False))
            auto._tap(450, 1055)
            self.assertEqual(self.taps, [(450, 1055)])

    def test_nothing_is_tapped_without_a_picture(self):
        auto = self.make(0)
        self.screen(None)
        for _ in range(5):
            auto._tap(310, 1652)
        self.assertEqual((self.taps, auto.stop_reason), ([], ""))

    def test_a_purple_offer_is_only_tapped_on_the_edge(self):
        auto = self.make(0)
        self.screen(entry(back=(90, 30, 150)))
        with mock.patch("lucky_chest.detect_lucky_chest", lambda *shot: "purple_backdrop"):
            auto._close_reward()
        self.assertEqual((set(self.taps), len(self.taps)), ({EDGE}, 15))

    def test_a_purple_page_gets_one_tap_in_the_middle_and_ends(self):
        for button, middle in ((None, 1), (BLUE, 0), (YELLOW, 0), (GREEN, 0)):
            im, d = picture((90, 30, 150))
            if button:
                d.rectangle(BUTTON, fill=button)
            auto = self.make(0)
            self.screen(shot(im))
            with mock.patch("lucky_chest.detect_lucky_chest", lambda *shot: "purple_backdrop"):
                auto.quick_rematch()                             # a page that nothing closes: given up after a while
            self.assertEqual(self.taps.count((450, 1100)), middle)
            self.assertLess(self.now, 300)

    def test_a_small_gem_far_from_the_tap_is_seen(self):
        im, d = picture()
        d.rectangle((150, 1000, 750, 1110), fill=YELLOW)
        d.rectangle((700, 1040, 728, 1068), fill=GEM)
        auto = self.make(0)
        self.screen(shot(im))
        auto._tap(450, 1055)
        self.assertEqual(self.taps, [])

    def test_max_gem_restarts_only_moves_the_loss_stop(self):
        auto = self.make(0)
        auto.max_gem_restarts, auto.consecutive_losses = 1, 2
        self.after_ok = self.start_battle
        self.assertTrue(self.next())
        self.assertEqual((auto.gem_restarts_used, auto.consecutive_losses, auto.gems_spent), (1, 0, 0))


class SeriesTest(unittest.TestCase):
    def test_the_series_ends_cleanly_when_no_gem_may_be_spent(self):
        auto = mock.Mock(stop_reason="", reconnections=0)
        auto._in_battle.return_value = auto.wait_new_battle.return_value = False
        auto._screen_kind.return_value = "?"

        def stop(**kw):
            auto.stop_reason = "limit"
            return True
        auto.start_next_match.side_effect = stop
        done = {"terminated": True, "won": False}
        with mock.patch.object(B, "Probe"), mock.patch.object(B, "Gate") as gate, mock.patch.object(B, "_load_model"), \
                mock.patch.object(B, "Touch") as touch, mock.patch.object(B, "detect_resolution", return_value=None), \
                mock.patch.object(B, "MatchAutomator", return_value=auto) as made, mock.patch.object(B, "_tee_stdout"), \
                mock.patch.dict("os.environ", {"LIGHT_ROOTLESS": "0"}), \
                mock.patch.object(B, "run_single_match", return_value=done) as match:
            gate.return_value.verify_start.return_value = {"attestation": {}}
            args = B.parse_args(["--loop-matches", "9", "--auto-ui", "--gem-limit", "40"])
            args.artifact_dir = Path("unused")
            self.assertEqual(B.run(args), done)
        self.assertEqual((match.call_count, auto.start_next_match.call_count), (1, 1))      # no retries
        self.assertEqual(made.call_args.kwargs["gem_limit"], 40)
        touch.return_value.close.assert_called_once()


    def test_play_looks_at_the_price_only_with_a_budget(self):
        for extra, asks, calls in ((["--gem-limit", "2000"], True, [mock.call(paid_only=True)]),
                                   (["--gem-limit", "2000"], False, []), ([], True, []),
                                   (["--gem-limit", "2000", "--start-battle"], True, [mock.call()])):
            auto = mock.Mock(stop_reason="end", gem_limit=2000 if "--gem-limit" in extra else 0)
            auto._in_battle.return_value, auto._asks_gems.return_value, auto._screen_kind.return_value = False, asks, "?"
            with mock.patch.object(B, "Probe"), mock.patch.object(B, "Gate") as gate, mock.patch.object(B, "_load_model"), \
                    mock.patch.object(B, "Touch"), mock.patch.object(B, "detect_resolution", return_value=None), \
                    mock.patch.object(B, "MatchAutomator", return_value=auto), mock.patch.object(B, "_tee_stdout"), \
                    mock.patch.dict("os.environ", {"LIGHT_ROOTLESS": "0"}), contextlib.redirect_stdout(io.StringIO()):
                gate.return_value.verify_start.return_value = {"attestation": {}}
                args = B.parse_args(["--loop-matches", "9", "--auto-ui", *extra])
                args.artifact_dir = Path("unused")
                B.run(args)
            self.assertEqual(auto.start_first_match.call_args_list, calls, extra)


class SettingsTest(unittest.TestCase):
    def test_off_by_default(self):
        self.assertEqual(B.parse_args([]).gem_limit, 0)
        self.assertEqual(B.parse_args(["--gem-limit", "50"]).gem_limit, 50)
        self.assertEqual(B.MatchAutomator(mock.Mock(), B.Geometry(), gem_limit=-5).gem_limit, 0)

    @staticmethod
    def gem_args(A, **cfg):
        """What PLAY gives to the bridge about gems (the bridge itself is not started)."""
        app, seen = object.__new__(A.Api), []
        app._cfg = {**A.DEFAULT_CFG, "rootless": True, **cfg}
        app._selected, app._cancel_start, app._log = None, False, lambda *a: None

        def popen(cmd, **kw):
            seen.extend(cmd)
            raise RuntimeError("not started")
        with mock.patch.object(A.subprocess, "Popen", popen):
            try:
                app._run_session({"bridge": A.L.BRIDGE_LIGHT_V4, "name": "b.pt", "path": "b.pt", "mb": 1.0}, 1)
            except Exception:
                pass
        assert "--loop-matches" in seen, seen
        return seen[seen.index("--gem-limit"):][:2] if "--gem-limit" in seen else []

    @unittest.skipUnless(sys.platform == "win32", "Windows application")
    def test_app_setting(self):
        import light_app as A
        self.assertEqual(A.DEFAULT_CFG["gem_limit"], 0)
        app = object.__new__(A.Api)
        app._cfg = dict(A.DEFAULT_CFG)
        app._gs_wants_root = app._gs_plain_taps = lambda: False
        app._save_prefs = lambda **kw: True
        for given, kept in ((50, 50), (-3, 0), (10 ** 9, 9999), ("20", 9999), (None, 9999), (0, 0)):
            app.set_cfg("gem_limit", given)
            self.assertEqual(app._cfg["gem_limit"], kept)
        self.assertEqual(self.gem_args(A, gem_limit=50), ["--gem-limit", "50"])
        self.assertEqual(self.gem_args(A, gem_limit=0), [])
        self.assertEqual(self.gem_args(A, gem_limit=50, auto=False), [])
        html = (Path(A.__file__).parent / "ui" / "index.html").read_text("utf-8")
        self.assertIn('data-num="gem_limit"', html)


class TapOnceTest(unittest.TestCase):
    def test_a_paid_tap_is_sent_one_way_only(self):
        t = B.Touch.__new__(B.Touch)
        t.dry_run, t._human, t._fast, t._touch_dev, t.adb, t.serial = False, None, None, None, "adb", "x"
        t._adb_failures = 0
        with mock.patch.object(B.subprocess, "run", side_effect=B.subprocess.TimeoutExpired("adb", 1)) as run:
            with self.assertRaises(B.AdbLost):
                t.tap_once(450, 1055)
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
