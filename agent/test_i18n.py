"""Languages of the window: every fixed text of the page has its translation, and the files can be read."""
import json
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import light_app as A

UI = Path(A.__file__).resolve().parent / "ui"
HTML = (UI / "index.html").read_text("utf-8")
# the same in every language: names, addresses, keys, credits
SAME = re.compile(r"""(?x) Light(\ AI)? | AI | MuMu | Clash(\ Royale)?(\ \(Ctrl\+1\))? | Null's(\ Royale)?(\ \(Ctrl\+2\))? | Rootless(\ \(RAM\))? | ROYALE | RoyaleAPI
    | Ctrl\+\d.* | F5 | C | N | CUDA | CPU | Auto | auto\ ·\ Hybrid | English | Español | 中文 | English,\ Español,\ 中文 | ADB\ [\d.:]+ | Probe\ port\ \d+
    | recordings/replays\.db | XXXX-XXXX | Normal | 0m\ 00s | ACT\ .* | Light\ AI\ / | ·\ Credits:.* | IDLE\ ·.* | 0W\ ·\ 0L | \d\ played
    | Best:?\ 0W | model\ saved\ for.* | [\d,.x:]+ | .\ Prepare\ probe.*""")


def language(code: str) -> dict:
    raw = (UI / "lang" / f"{code}.js").read_text("utf-8")
    return json.loads(raw[raw.index("= {") + 2:].rstrip().rstrip(";"))


class Texts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found, self.skip = set(), 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("script", "style")
        for k, v in attrs:
            if k in ("title", "aria-label", "placeholder"):
                self.found.add((v or "").strip())

    def handle_endtag(self, tag):
        self.skip -= tag in ("script", "style")

    def handle_data(self, data):
        if not self.skip:
            self.found.add(data.strip())


class LanguageTest(unittest.TestCase):
    def setUp(self):
        p = Texts()
        for html in (HTML, (UI / "phone_login.html").read_text("utf-8"), "<body>" + (UI / "phone.html").read_text("utf-8")):
            p.feed(html[html.index("<body"):])
        self.fixed = {" ".join(t.split()) for t in p.found if re.search(r"[A-Za-z]{2}", t)}

    def test_every_language_has_its_file_and_its_button(self):
        for code in A.LANGS:
            self.assertIn('data-segk="lang"', HTML)
            self.assertRegex(HTML, rf'<button data-v="{code}">')
            if code != "en":
                self.assertIn(f'<script src="lang/{code}.js"></script>', HTML)
                self.assertTrue(language(code)["text"])

    def test_fixed_texts_are_all_translated(self):
        for code in A.LANGS[1:]:
            lang = language(code)
            rules = [re.compile(r) for r, _ in lang["rules"]]
            left = [t for t in self.fixed if t not in lang["text"] and not SAME.fullmatch(t) and not any(r.search(t) for r in rules)]
            self.assertEqual(sorted(left), [], code)

    def test_rules_only_use_parts_they_have(self):
        for code in A.LANGS[1:]:
            for rule, to in language(code)["rules"]:
                have = re.compile(rule).groups
                used = [int(a or b) for a, b in re.findall(r"\$(\d)|\{(\d)\}", to)]
                self.assertLessEqual(max(used, default=0), have, rule)
                self.assertTrue(rule.startswith("^") and rule.endswith("$"), rule)

    def test_setup_check_texts_are_translated(self):
        import setup_check as SC
        items = SC.model_items(None) + SC.rootless_items(lambda: None) + SC.rootless_items(
            lambda: {"reader": True, "touch": True, "screen": "900x1600", "game": "172701002"})
        items += SC.adb_items("127.0.0.1:16384", "cr", False, lambda *a: None)
        items += SC.adb_items("127.0.0.1:16384", "cr", True, lambda *a: None)
        with mock.patch.object(SC.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout='CHECK={"torch": "2.5.1+cpu", "onnx": "1.32.0"}\n')):
            old = next(i for i in SC.python_items(Path(sys.executable), None) if i["name"] == "PyTorch")
        self.assertFalse(old["ok"])
        self.assertEqual([SC.safe_torch(v) for v in ("2.5.1", "2.9.1+cpu", "2.10.0", "2.16.0+cpu", "3.0", "", "?")], [False, False, True, True, True, False, False])
        items.append(old)
        for code in A.LANGS[1:]:
            lang = language(code)
            rules = [re.compile(r) for r, _ in lang["rules"]]
            self.assertTrue(any(r.search(old["detail"]) for r in rules), old["detail"])
            for i in items:
                for t in (i["name"], i["fix"]):
                    self.assertTrue(not t or t in lang["text"] or t in ("Root", "PyTorch") or any(r.search(t) for r in rules), t)

    def test_every_language_translates_what_the_first_one_does(self):
        # the page's own texts are checked above; toasts, questions and the lines of Python are only found this way
        first = language(A.LANGS[1])
        for code in A.LANGS[2:]:
            lang = language(code)
            self.assertEqual([t for t in first["text"] if t not in lang["text"]], [], code)
            self.assertEqual(sorted(r for r, _ in lang["rules"]), sorted(r for r, _ in first["rules"]), code)

    def test_chinese_is_written_in_chinese(self):
        lang = language("zh")
        for en, zh in [*lang["text"].items(), *lang["rules"]]:
            if re.search(r"[A-Za-z]", re.sub(r"\{\d\}|\$\d|MuMu|Rootless|AI", "", zh)):      # more than names and found parts
                self.assertRegex(zh, r"[\u4e00-\u9fff]", en)
            self.assertNotRegex(zh, r"[áéíóúñ¿¡]", en)

    def test_chinese_sentences_come_out_whole(self):
        lang = language("zh")

        def shown(s):                   # what tr() of ui/i18n.js does
            if s in lang["text"]:
                return lang["text"][s]
            for rule, to in lang["rules"]:
                m = re.search(rule, s)
                if m:
                    return re.sub(r"\$(\d)|\{(\d)\}", lambda p: m[int(p[1])] or "" if p[1] else shown(m[int(p[2])] or ""), to)
            return s

        for en, zh in (("3W 2L 1D · 6 games", "3胜 2负 1平 · 6 场"), ("✓ Trained deck: Any deck", "✓ 训练卡组：任意卡组"),
                       ("Probe CR attested · MuMu open", "CR 探针：已验证 · MuMu 已打开"), ("cuda · Hybrid", "cuda · 混合"),
                       ("Check setup: 2 problems, 1 warning.", "环境检查：2 个问题，1 个警告。"),
                       ("Hog 2.6 installed", "Hog 2.6 已安装"), ("Hog 2.6 could not be installed", "无法安装 Hog 2.6"),
                       ("[GEMS] The bot may spend up to 100 gems on challenge entries this session.", "[宝石] 本次会话中，机器人最多可花费 100 颗宝石用于挑战入场。"),
                       ("A sentence nobody wrote", "A sentence nobody wrote")):
            self.assertEqual(shown(en), zh)
        where = A.telemetry_uploader.host_of(A.DEFAULT_TELEMETRY_URL)        # the sentence names the server the battles really go to
        en = next(t for t in lang["text"] if t.startswith("Stop at any time in the settings."))
        self.assertIn(where, en)
        self.assertIn(where, shown(en))
        self.assertIn("无法撤回", shown(en))


class SettingTest(unittest.TestCase):
    def test_english_is_the_default_and_unknown_languages_are_refused(self):
        self.assertEqual(A.DEFAULT_CFG["lang"], "en")
        api = A.Api.__new__(A.Api)
        api._cfg = dict(A.DEFAULT_CFG)
        api._save_prefs = lambda changed=None: True
        api._running = lambda: False
        self.assertEqual(api.set_cfg("lang", "es"), {"ok": True, "value": "es"})
        self.assertEqual(api.set_cfg("lang", "xx"), {"ok": False, "value": "es"})
        self.assertEqual(api.set_cfg("lang", "zh"), {"ok": True, "value": "zh"})
        self.assertEqual(api.set_cfg("lang", "zh-CN"), {"ok": False, "value": "zh"})


if __name__ == "__main__":
    unittest.main()
