"""The window: nothing may end up out of reach, and log lines must not take the look of a button."""
import re
import unittest
from pathlib import Path

import light_app as A

HTML = (Path(A.__file__).resolve().parent / "ui" / "index.html").read_text(encoding="utf-8")


class FitScreenTest(unittest.TestCase):
    AREA = (0, 0, 1366, 720)

    def test_bottom_never_goes_under_the_taskbar(self):
        g = A._fit_screen({"w": 1024, "h": 700, "x": 100, "y": 300}, self.AREA)
        self.assertEqual(g, {"w": 1024, "h": 700, "x": 100, "y": 20})

    def test_window_bigger_than_the_screen_is_reduced(self):
        g = A._fit_screen({"w": 1600, "h": 900, "x": 0, "y": 0}, self.AREA)
        self.assertEqual((g["w"], g["h"], g["y"]), (1366, 720, 0))

    def test_good_window_is_left_alone(self):
        for g in ({"w": 400, "h": 700}, {"w": 1024, "h": 640, "x": 10, "y": 5}):
            self.assertEqual(A._fit_screen(g, self.AREA), g)
        self.assertEqual(A._fit_screen({"w": 1, "h": 2}, None), {"w": 1, "h": 2})

    def test_second_screen_on_the_left(self):
        g = A._fit_screen({"w": 400, "h": 760, "x": -1500, "y": 500}, (-1920, 0, 1920, 1040))
        self.assertEqual(g, {"w": 400, "h": 760, "x": -1500, "y": 280})


class LogTest(unittest.TestCase):
    def test_log_lines_have_their_own_class_names(self):
        self.assertIn('class="l-${l.c}"', HTML)
        for c in ("ok", "win", "w", "err", "play", "sys"):
            self.assertIn(f".log .l-{c}{{", HTML)
            self.assertIsNone(re.search(rf"(?<!\.log )\.l-{c}\b[^\n]*\{{", HTML.split("</style>")[0].replace(".log .l-", ".log _")))

    def test_small_window_has_the_log_and_scrolls(self):
        self.assertIn('id="c-log-home"', HTML)
        self.assertRegex(HTML, r"\.xscroll\{[^}]*overflow:hidden auto")
        self.assertRegex(HTML, r"\.page\{[^}]*overflow:hidden auto")


    def test_log_of_the_small_window_can_be_closed_and_opened_again(self):
        self.assertIs(A.DEFAULT_CFG["c_log"], True)
        self.assertEqual(HTML.count('data-sw="c_log"'), 2)            # one closes it, the other one is always visible
        head = HTML[HTML.index('<header class="xh">'):]
        self.assertIn('data-sw="c_log"', head[:head.index("</header>")])
        self.assertIn(".compact.nolog .xlogs{display:none}", HTML)


class RefreshTest(unittest.TestCase):
    def test_the_page_asks_once_a_second_and_never_while_minimised(self):
        # 4 times a second cost the PC as much as the AI itself during a battle (measured on a 6-core laptop)
        self.assertIn("S.timer=setTimeout(loop,1000)}", HTML)
        self.assertNotRegex(HTML, r"setTimeout\(loop,\s*(S\.running|[1-9]\d{0,2}\))")
        self.assertIn("if(api&&!document.hidden){const r=await api.poll(S.lastLog)", HTML)
        self.assertIn('document.addEventListener("visibilitychange",()=>{if(!document.hidden)loop()})', HTML)


class ShareNoticeTest(unittest.TestCase):
    def test_sharing_is_on_unless_the_player_says_no_and_never_before_the_notice(self):
        # the setting itself starts off: it is the notice of the first start that switches it on, once it was read
        self.assertEqual((A.DEFAULT_CFG["telemetry"], A.DEFAULT_CFG["telemetry_prompted"]), (False, False))
        self.assertIn('const ok=await askConfirm(SHARE_Q,shareText(false,true),"OK",false,"Don\'t share",false);', HTML)
        self.assertIn('if(ok||askConfirm.away)await setCfg("telemetry",true);\n      else await setCfg("telemetry_prompted",true);'.replace("\\n", "\n"),
                      HTML.replace("\r\n", "\n"))
        self.assertIn("Light AI shares your battles, old and new, to train better AI for everyone.", HTML)
        self.assertIn("Say no here, or later in the settings.", HTML)
        self.assertIn("S.asking=!r.cfg.telemetry_prompted", HTML)           # a player who answered, yes or no, sees nothing
        # a new server is still a real question: only a yes sends anything there
        self.assertIn('if(S.shareMoved){', HTML)
        self.assertIn('const yes=await askConfirm(SHARE_Q,shareText(),"Share my battles",false,"No thanks",true);', HTML)
        import phone_server as P
        self.assertNotIn("telemetry", P.PHONE_MAY_SET)                       # never from the phone's page
        self.assertIs(P.PHONE_CFG["telemetry_prompted"], True)               # and that page shows no notice of its own


class CatalogSourceTest(unittest.TestCase):
    def test_source_shown_is_the_site_really_used(self):
        import model_catalog as MC
        for e in MC.CATALOG:
            shown = "GitHub" if e.get("release") or e.get("raw") else "Hugging Face"
            self.assertEqual("github.com" in e["url"], shown == "GitHub", e["id"])


if __name__ == "__main__":
    unittest.main()
