"""The DirectML option (dml_pack.py, onnx_card.py). No Internet and no graphics card: a small made-up wheel comes from a
server on this PC, and the card is played by the tests. What a real card does with the real file is not proven here."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

import dml_pack as DP
import gpu_pack as GP
import light_app as A
import light_launcher as L
import onnx_card as OC
import phone_server as P
from test_gpu_pack import NOISE, Server, wait, wheel
from test_phone import PhoneCase
from test_v163_launcher import Base as WindowCase, Proc

AGENT = Path(DP.__file__).resolve().parent
CARDS = "Made-up Radeon"
NAME = "onnxruntime_directml-1.24.4-cp312-cp312-win_amd64.whl"
ORT = ("WHERE = 'pack'\n__version__ = '1.24.4'\n"
       "def get_available_providers():\n    return ['DmlExecutionProvider', 'CPUExecutionProvider']\n")
WHEEL = {
    "onnxruntime/__init__.py": ORT,
    "onnxruntime/capi/DirectML.dll": b"MZ" + NOISE,
    "onnxruntime/capi/onnxruntime.lib": b"x" * 500,            # not needed to run
    "onnxruntime_directml-1.24.4.dist-info/METADATA": "Name: onnxruntime-directml\nVersion: 1.24.4\n",
}


class Case(unittest.TestCase):
    """A made-up Light AI folder, and the pack served from this PC."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Light AI"
        self.root.mkdir()
        self.python = self.root / "python.exe"
        self.data = wheel(WHEEL)
        self.srv = Server({NAME: self.data})
        self.addCleanup(self.srv.close)
        self.free = 10**12
        for obj, name, value in ((DP, "FILE", self.file()), (GP, "HOSTS", (self.srv.host,)), (GP, "SCHEME", "http"),
                                 (GP, "_free", lambda _folder: self.free)):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.tested = []

    def file(self, **other):
        return {"name": "onnxruntime-directml", "size": len(self.data), "sha256": hashlib.sha256(self.data).hexdigest(),
                "url": f"http://{self.srv.host}/{NAME}", **other}

    def card(self, answer=None):
        def test(root, python, cancel=None):
            self.tested.append(DP.state(root))
            return answer or {"ok": True, "card": CARDS}
        return test

    def install(self, **more):
        return DP.install(self.root, self.python, check_card=more.pop("check_card", self.card()), **more)

    def tree(self, folder):
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())

    @property
    def pack(self):
        return self.root / DP.FOLDER


class InstallTest(Case):
    def test_a_complete_install(self):
        seen = []
        self.assertEqual(DP.state(self.root), "none")
        self.assertEqual(self.install(progress=lambda *a: seen.append(a)), CARDS)
        self.assertEqual(DP.state(self.root), "installed")
        self.assertEqual(self.tree(self.pack), ["PACK.json", "onnxruntime/__init__.py", "onnxruntime/capi/DirectML.dll",
                                                "onnxruntime_directml-1.24.4.dist-info/METADATA"])
        mark = DP.read_mark(self.root)
        self.assertEqual((mark["files"], mark["python"], mark["checked"], mark["card"]), ([DP.FILE["sha256"]], [3, 12], True, CARDS))
        self.assertEqual(self.tested, ["unchecked"])            # the mark was there, and not yet trusted, when the card was tried
        self.assertFalse(DP.leftover(self.root) or DP.junk(self.root))
        self.assertEqual(seen[-1], (DP.total(), DP.total(), "check"))
        self.assertTrue(all(0 <= got <= total == DP.total() for got, total, _ in seen))      # never the NVIDIA pack's 2 GB
        asked = len(self.srv.asked)
        self.assertEqual(self.install(), CARDS)                 # already there: nothing is downloaded again
        self.assertEqual(len(self.srv.asked), asked)
        self.assertEqual([p.name for p in self.root.iterdir()], [DP.FOLDER])

    def test_a_wrong_hash_is_refused_and_nothing_is_left(self):
        with mock.patch.object(DP, "FILE", self.file(sha256="0" * 64)):
            with self.assertRaisesRegex(GP.PackError, "SHA-256 does not match"):
                self.install()
            self.assertEqual(DP.state(self.root), "none")
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.tested, [])

    def test_a_cut_download_goes_on_where_it_stopped(self):
        self.srv.cut[NAME] = 2000
        with self.assertRaises(GP.PackError):
            self.install()
        self.assertTrue(DP.leftover(self.root))
        self.assertEqual(DP.state(self.root), "none")
        self.assertEqual(self.install(), CARDS)
        self.assertEqual(self.srv.asked[-1], (NAME, "bytes=2000-"))
        self.assertEqual(DP.state(self.root), "installed")

    def test_cancel_stops_and_the_next_install_goes_on(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(GP.Cancelled):
            self.install(cancel=cancel)
        self.assertEqual((DP.state(self.root), self.tested), ("none", []))
        self.assertEqual(self.install(), CARDS)

    def test_the_card_test_decides_and_a_failed_one_keeps_the_files(self):
        with self.assertRaises(GP.CardError) as err:
            self.install(check_card=self.card({"ok": False, "why": DP.NO_DIRECTML, "detail": "0x887A0004"}))
        self.assertEqual((str(err.exception), err.exception.detail), (DP.NO_DIRECTML, "0x887A0004"))
        self.assertEqual((DP.state(self.root), DP.read_mark(self.root)["why"]), ("unchecked", DP.NO_DIRECTML))
        asked = len(self.srv.asked)
        self.assertEqual(self.install(), CARDS)                 # the driver was updated: only the test runs again
        self.assertEqual((len(self.srv.asked), DP.state(self.root)), (asked, "installed"))

    def test_a_pack_of_another_file_is_stale_and_replaced(self):
        self.install()
        mark = DP.read_mark(self.root)
        GP._write_json(self.pack / DP.MARK, {**mark, "files": ["1" * 64]})
        self.assertEqual(DP.state(self.root), "stale")
        GP._write_json(self.pack / DP.MARK, {**mark, "python": [3, 13]})
        self.assertEqual(DP.state(self.root), "stale")
        (self.pack / "old.txt").write_text("x")
        self.assertEqual(self.install(), CARDS)
        self.assertEqual(DP.state(self.root), "installed")
        self.assertFalse((self.pack / "old.txt").exists())

    def test_not_enough_room_on_the_disk(self):
        self.free = DP.NEED_FREE - 1
        with self.assertRaisesRegex(GP.PackError, "not enough free disk space"):
            self.install()
        self.assertEqual(self.srv.asked, [])

    def test_remove(self):
        self.install()
        (self.root / DP.PART).mkdir()
        self.assertTrue(DP.present(self.root))
        DP.remove(self.root)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(DP.present(self.root))
        DP.remove(self.root)                                    # nothing there: nothing to say

    def test_half_a_pack_is_no_pack(self):
        self.pack.mkdir()
        (self.pack / "onnxruntime").mkdir()
        self.assertEqual((DP.state(self.root), DP.junk(self.root), DP.present(self.root)), ("none", True, True))
        self.assertEqual(self.install(), CARDS)
        self.assertFalse(DP.junk(self.root))

    def test_the_two_packs_do_not_touch_each_other(self):
        self.assertEqual(len({DP.FOLDER, DP.PART, DP.OLD, GP.FOLDER, GP.PART, GP.OLD}), 6)
        (self.root / GP.FOLDER).mkdir()
        (self.root / GP.FOLDER / "keep.txt").write_text("x")
        self.install()
        DP.remove(self.root)
        self.assertEqual(self.tree(self.root), [GP.FOLDER + "/keep.txt"])
        self.assertFalse(GP.present(self.root / "nothing") or DP.present(self.root))


class RealFileTest(unittest.TestCase):
    def test_the_real_file_is_pinned(self):
        from urllib.parse import urlsplit
        f = DP.FILE
        u = urlsplit(f["url"])
        self.assertEqual((u.scheme, u.netloc), ("https", "files.pythonhosted.org"))
        self.assertIn(u.netloc, GP.HOSTS)
        self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(GP._file(f), f"onnxruntime_directml-{DP.VERSION}-cp312-cp312-win_amd64.whl")
        self.assertEqual((DP.PYTHON, 20 * 10**6 < f["size"] < 40 * 10**6), ((3, 12), True))
        self.assertEqual(DP.FLAG, OC.FLAG)

    def test_the_tiny_network_of_the_card_test(self):
        import base64
        raw = base64.b64decode(DP._TINY)
        self.assertEqual(len(raw), 428)
        for word in (b"MatMul", b"Add", b"Relu"):
            self.assertIn(word, raw)
        w = np.frombuffer(raw[raw.index(b"J\x80\x02") + 3:][:256], "<f4").reshape(8, 8)
        b = np.frombuffer(raw[raw.index(b"J ") + 2:][:32], "<f4")
        x = (np.arange(8, dtype=np.float32)[None] - 3) / 2
        np.testing.assert_allclose(np.maximum(x @ w + b, 0)[0], DP._TINY_OUT, atol=1e-6)      # what the card must answer

    def test_the_setup_never_ships_or_deletes_the_pack(self):
        sys.path.insert(0, str(AGENT.parent / "outils" / "setup"))
        try:
            import build_setup as B
        finally:
            sys.path.pop(0)
        for name in (DP.FOLDER, DP.PART, DP.OLD):
            self.assertTrue(B.NEVER.search(f"{name}/onnxruntime/capi/DirectML.dll"), name)
            self.assertIn(f'Name: "{{app}}\\{name}"', (AGENT.parent / "outils" / "setup" / "lightai.iss").read_text("utf-8"))
            self.assertIn(name + "/", (AGENT.parent / ".gitignore").read_text("utf-8").split())
        self.assertTrue({"agent/dml_pack.py", "agent/onnx_card.py"} <= set(B.MUST))

    def test_the_cards_of_this_pc_without_the_virtual_ones(self):
        names = {"0000": "AMD Radeon RX 6600", "0001": "Parsec Virtual Display Adapter", "0002": "MuMuPlayer Virtual Display Adapter",
                 "0003": "Microsoft Basic Display Adapter", "0004": "AMD Radeon RX 6600", "Properties": "x"}
        order = list(names)

        class Key:
            def __init__(self, name=""): self.name = name
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def enum(_key, i):
            if i >= len(order):
                raise OSError
            return order[i]
        fake = SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=lambda key, sub: Key(sub), EnumKey=enum,
                               QueryValueEx=lambda key, _v: (names[key.name], 1))
        with mock.patch.dict(sys.modules, winreg=fake), mock.patch.object(DP.sys, "platform", "win32"):
            self.assertEqual(DP.cards(), ["AMD Radeon RX 6600"])
        with mock.patch.object(DP.sys, "platform", "linux"):
            self.assertEqual((DP.cards(), DP.state(Path("."))), ([], "none"))


class VerdictTest(unittest.TestCase):
    def test_what_the_card_test_says(self):
        good = {"ort": "1.24.4", "from_pack": True, "directml": True, "on_card": True, "same": True}
        self.assertEqual(DP._verdict(good, ["A", "B"]), {"ok": True, "card": "A / B", "why": "", "detail": ""})
        self.assertEqual(DP._verdict(good, [])["card"], "graphics card")
        for r, why in (({**good, "same": False}, DP.WRONG), ({**good, "on_card": False}, DP.NO_DIRECTML),
                       ({**good, "error": "RuntimeError: 887A0004"}, DP.NO_DIRECTML), ({**good, "from_pack": False}, DP.NOT_LOADED),
                       ({"ort": "1.32.0", "from_pack": True, "directml": False}, DP.NOT_LOADED), ({"error": "ImportError: DLL load failed"}, DP.NOT_LOADED)):
            v = DP._verdict(r, ["A"])
            self.assertEqual((v["ok"], v["why"]), (False, why), r)
            self.assertTrue(v["detail"])

    def test_the_test_runs_in_light_ais_python_and_not_here(self):
        seen = {}

        class P0:
            returncode = 0

            def __init__(self, cmd, **k):
                seen.update(cmd=cmd, env=k["env"], cwd=k["cwd"])

            def communicate(self, timeout=None):
                return 'noise\nCHECK={"ort": "1.24.4", "from_pack": true, "directml": true, "on_card": true, "same": true}\n', ""
        with mock.patch.object(subprocess, "Popen", P0), mock.patch.object(DP, "cards", lambda: ["Made-up Radeon"]):
            r = DP.check(Path("root"), Path("py.exe"), Path("dml_pack.py"), {"PYTHONPATH": "x", "PATH": "p"})
        self.assertEqual(r, {"ok": True, "card": "Made-up Radeon", "why": "", "detail": ""})
        self.assertEqual(seen["cmd"], ["py.exe", "-u", "dml_pack.py", "--check", "root"])
        self.assertEqual((seen["env"].get("PYTHONPATH"), seen["env"]["PYTHONNOUSERSITE"], seen["env"]["PATH"]), (None, "1", "p"))

    def test_cancel_and_the_time_limit_end_the_test_for_good(self):
        class Slow:
            returncode, killed = None, 0

            def __init__(self, *_a, **_k): pass

            def communicate(self, timeout=None):
                if timeout is not None:
                    raise subprocess.TimeoutExpired("x", timeout)
                return "", ""

            def kill(self): Slow.killed += 1
        cancel = threading.Event()
        cancel.set()
        with mock.patch.object(subprocess, "Popen", Slow):
            with self.assertRaises(GP.Cancelled):
                DP.check(Path("r"), Path("p"), cancel=cancel)
            with mock.patch.object(DP, "CHECK_S", 0):
                self.assertEqual(DP.check(Path("r"), Path("p"))["why"], DP.TOO_SLOW)
        self.assertEqual(Slow.killed, 2)


PROBE = """
import json, sys
sys.path.insert(0, {agent!r})
sys.path.insert(0, {base!r})
import dml_pack
paths = list(sys.path)
argv = {argv!r}
code = None
try:
    used = dml_pack.activate(argv, {root!r})
except SystemExit as e:
    used, code = None, e.code
import onnxruntime
print("OUT=" + json.dumps({{"used": used, "code": code, "where": onnxruntime.WHERE, "argv": argv, "first": sys.path[0], "same_paths": sys.path == paths}}))
"""


class ActivateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Light AI"
        self.base = Path(tmp.name) / "base"
        (self.base / "onnxruntime").mkdir(parents=True)
        (self.base / "onnxruntime" / "__init__.py").write_text(ORT.replace("'pack'", "'light'").replace("'DmlExecutionProvider', ", ""))
        self.pack = self.root / DP.FOLDER
        (self.pack / "onnxruntime" / "capi").mkdir(parents=True)
        (self.pack / "onnxruntime" / "__init__.py").write_text(ORT)
        self.mark(True)

    def mark(self, checked, **more):
        GP._write_json(self.pack / DP.MARK, {"version": DP.VERSION, "files": [DP.FILE["sha256"]], "python": list(sys.version_info[:2]),
                                             "checked": checked, "card": CARDS, "why": "", **more})

    def run_bridge(self, *argv):
        code = PROBE.format(agent=str(AGENT), base=str(self.base), root=str(self.root), argv=["light_bridge.py", *argv])
        code = code.replace("import dml_pack\n", "import dml_pack\ndml_pack.PYTHON = sys.version_info[:2]\n", 1)      # whatever Python runs the tests
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=str(self.base.parent))
        line = next((x for x in p.stdout.splitlines() if x.startswith("OUT=")), None)
        self.assertIsNotNone(line, p.stdout + p.stderr)
        return json.loads(line[4:]), p.stdout

    def test_nothing_without_the_flag(self):
        r, said = self.run_bridge("--device", "cpu")
        self.assertEqual((r["used"], r["where"], r["same_paths"]), (False, "light", True))
        self.assertNotIn("DirectML", said)

    def test_the_packs_onnx_runtime_comes_first(self):
        r, said = self.run_bridge("--device", "cpu", DP.FLAG)
        self.assertEqual((r["used"], r["where"], r["argv"][-1]), (True, "pack", DP.FLAG))
        self.assertEqual(os.path.normcase(r["first"]), os.path.normcase(str(self.pack)))
        self.assertIn("[GPU] DirectML pack loaded (ONNX Runtime 1.24.4)", said)

    def test_nothing_without_a_complete_pack(self):
        for change, why in ((lambda: self.mark(False), "its card test has not passed"), (lambda: self.mark(True, files=["0" * 64]), "another Light AI"),
                            (lambda: (self.pack / DP.MARK).unlink(), "it is not complete")):
            change()
            r, said = self.run_bridge("--device", "cpu", DP.FLAG)
            self.assertEqual((r["used"], r["where"], r["argv"], r["same_paths"]), (False, "light", ["light_bridge.py", "--device", "cpu"], True), why)
            self.assertIn(f"[WARN] DirectML pack not used: ", said)
            self.assertIn(why, said)

    def test_an_onnx_runtime_that_does_not_load_falls_back_to_the_processor(self):
        (self.pack / "onnxruntime" / "__init__.py").write_text("raise ImportError('DLL load failed while importing onnxruntime_pybind11_state')\n")
        r, said = self.run_bridge(DP.FLAG, "--device", "cpu")
        self.assertEqual((r["used"], r["code"], r["where"], r["argv"], r["same_paths"]), (False, None, "light", ["light_bridge.py", "--device", "cpu"], True))
        self.assertIn("[WARN] graphics card pack could not be loaded (DirectML, ImportError: DLL load failed", said)      # the words the window waits for
        self.assertIn("-> playing on the processor", said)

    def test_a_pack_that_lost_its_onnx_runtime_or_its_directml(self):
        init = self.pack / "onnxruntime" / "__init__.py"
        init.write_text(ORT.replace("'DmlExecutionProvider', ", ""))
        r, said = self.run_bridge(DP.FLAG)
        self.assertEqual((r["used"], r["where"], r["argv"]), (False, "pack", ["light_bridge.py"]))      # it is loaded: it computes on the processor
        self.assertIn("it has no DirectML", said)
        init.unlink()
        os.rmdir(self.pack / "onnxruntime" / "capi")
        os.rmdir(self.pack / "onnxruntime")
        r, said = self.run_bridge(DP.FLAG)
        self.assertEqual((r["used"], r["where"], r["argv"], r["same_paths"]), (False, "light", ["light_bridge.py"], True))
        self.assertIn("its ONNX Runtime is missing", said)

    def test_a_pack_that_is_half_loaded_asks_for_a_new_start(self):
        (self.pack / "onnxruntime" / "__init__.py").write_text("raise OSError('x')\n")
        argv = ["b", DP.FLAG]
        with mock.patch.object(GP, "_loaded_from", lambda _pack: True), mock.patch.object(DP, "PYTHON", sys.version_info[:2]), \
                mock.patch.dict(sys.modules), mock.patch("builtins.print") as said:
            sys.modules.pop("onnxruntime", None)
            with self.assertRaises(SystemExit) as end:
                DP.activate(argv, self.root)
        self.assertEqual((end.exception.code, argv), (GP.RESTART_ON_CPU, ["b"]))
        self.assertTrue(str(said.call_args[0][0]).startswith("[WARN] graphics card pack could not be loaded (DirectML, OSError: x)"))
        self.assertNotIn(str(self.pack), sys.path)

    def test_the_bridge_asks_before_anything_imports_onnx_runtime(self):
        src = (AGENT / "light_bridge.py").read_text("utf-8")
        at = src.index("onnx_card.WANTED = dml_pack.activate(sys.argv)")
        self.assertLess(src.index("gpu_pack.activate(sys.argv)"), at)
        self.assertLess(at, src.index("import gem_guard"))
        self.assertNotRegex(src[:at], r"(?m)^(import|from) (onnxruntime|torch|numpy|golemsmash_adapter|mastermind)")
        self.assertIn('parser.add_argument(onnx_card.FLAG, action="store_true"', src)
        self.assertIn("sess = onnx_card.faster(p.name, sess, p, so.intra_op_num_threads)", (AGENT / "golemsmash_adapter.py").read_text("utf-8"))
        fast = (AGENT / "mastermind_fast.py").read_text("utf-8")
        self.assertIn("return _on_card(history, sessions, paths, threads)", fast)
        self.assertEqual(fast.count(".unlink("), 2)             # the card never deletes a converted file: only the processor's own check does


class Sess:
    """A made-up ONNX Runtime session: answers `out(feed)` after `ms`, or raises."""

    def __init__(self, ms=0.0, shift=0.0, fail=None, ints=0):
        self.ms, self.shift, self.fail, self.ints, self.runs = ms, shift, fail, ints, 0

    def get_inputs(self):
        return [SimpleNamespace(name="x", type="tensor(float)", shape=["batch", 4])]

    def get_outputs(self):
        return [SimpleNamespace(name="y"), SimpleNamespace(name="memory_out")]

    def get_modelmeta(self):
        return "meta"

    def run(self, names, feeds):
        self.runs += 1
        if self.fail:
            raise RuntimeError(self.fail)
        if self.ms:
            time.sleep(self.ms / 1000)
        return [feeds["x"] * 2 + self.shift, np.array([3 + self.ints], np.int32)]


CARD_SESSION = OC.card_session         # the real one: the tests below put a made-up card in its place
FEEDS = [(["y", "memory_out"], {"x": np.full((1, 4), float(i), np.float32)}) for i in range(3)]


class CardCase(unittest.TestCase):
    def setUp(self):
        self.card = Sess()
        self.said = []
        for name, value in (("WANTED", True), ("card_session", lambda path, like, threads: self.card), ("_say", self.said.append)):
            p = mock.patch.object(OC, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("LIGHT_ONNX_CARD", None)


class FasterTest(CardCase):
    def test_nothing_without_the_option(self):
        cpu = Sess()
        with mock.patch.object(OC, "WANTED", False), mock.patch.object(OC, "card_session", lambda *a: self.fail("no card was asked for")):
            self.assertIs(OC.faster("m", cpu, "m.onnx", 4, FEEDS), cpu)
            self.assertIs(OC.faster("m", cpu, "m.onnx", 4), cpu)
        self.assertEqual((cpu.runs, self.said), (0, []))

    def test_the_card_plays_only_when_it_is_faster(self):
        cpu, self.card = Sess(ms=12), Sess(ms=1)
        got = OC.faster("m", cpu, "m.onnx", 4, FEEDS)
        self.assertIsInstance(got, OC.Card)
        self.assertTrue(got.on_card)
        self.assertRegex(self.said[-1], r"^\[GPU\] m: graphics card \d+ ms, processor \d+ ms -> the graphics card plays$")
        self.assertEqual(got.get_modelmeta(), "meta")           # what the adapters read after the load
        cpu, self.card = Sess(ms=1), Sess(ms=12)
        self.assertIs(OC.faster("m", cpu, "m.onnx", 4, FEEDS), cpu)
        self.assertRegex(self.said[-1], r"-> the processor plays \(it is faster on this PC\)$")
        cpu, self.card = Sess(ms=10), Sess(ms=9.8)              # as fast is not faster: the processor stays
        self.assertIs(OC.faster("m", cpu, "m.onnx", 4, FEEDS), cpu)

    def test_other_numbers_are_refused_whatever_the_speed(self):
        for card in (Sess(shift=0.01), Sess(ints=1)):
            cpu, self.card = Sess(ms=12), card
            self.assertIs(OC.faster("m", cpu, "m.onnx", 4, FEEDS), cpu)
            self.assertIn("gives other numbers than the processor", self.said[-1])
        cpu, self.card = Sess(ms=12), Sess(shift=0.001)         # under the limit Light AI already uses for Mastermind's fast mode
        self.assertIsInstance(OC.faster("m", cpu, "m.onnx", 4, FEEDS), OC.Card)
        self.assertEqual(OC.MAX_DIFFERENCE, __import__("mastermind_fast").MAX_DIFFERENCE)

    def test_a_card_that_cannot_be_used_leaves_the_processor(self):
        cpu = Sess()
        with mock.patch.object(OC, "card_session", mock.Mock(side_effect=RuntimeError("DirectML did not start"))):
            self.assertIs(OC.faster("m", cpu, "m.onnx", 4, FEEDS), cpu)
        self.assertIn("could not be used (RuntimeError: DirectML did not start) -> the processor plays", self.said[-1])
        self.card = Sess(fail="887A0005")
        self.assertIs(OC.faster("m", cpu, "m.onnx", 4, FEEDS), cpu)

    def test_forced_for_tests_only(self):
        os.environ["LIGHT_ONNX_CARD"] = "force"
        cpu, self.card = Sess(ms=1), Sess(ms=8)
        self.assertIsInstance(OC.faster("m", cpu, "m.onnx", 4, FEEDS), OC.Card)
        self.card = Sess(shift=1.0)                             # never with other numbers
        self.assertIs(OC.faster("m", cpu, "m.onnx", 4, FEEDS), cpu)

    def test_a_card_that_fails_later_gives_the_decision_to_the_processor(self):
        cpu, card = Sess(), Sess()
        both = OC.Card(card, cpu, "m")
        feed = FEEDS[1][1]
        np.testing.assert_array_equal(both.run(None, feed)[0], feed["x"] * 2)
        self.assertEqual((card.runs, cpu.runs), (1, 0))
        card.fail = "DXGI_ERROR_DEVICE_REMOVED"
        np.testing.assert_array_equal(both.run(None, feed)[0], feed["x"] * 2)      # the same decision is answered, by the processor
        self.assertEqual((card.runs, cpu.runs, both.on_card), (2, 1, False))
        self.assertEqual(self.said, ["[WARN] the graphics card failed (RuntimeError: DXGI_ERROR_DEVICE_REMOVED) -> m goes on with the processor"])
        both.run(None, feed)
        self.assertEqual((card.runs, cpu.runs), (2, 2))         # never asked again in this session
        with self.assertRaises(AttributeError):
            both._nothing

    def test_the_difference(self):
        f = np.float32
        self.assertEqual(OC.difference([np.array([1, 2], f)], [np.array([1, 2], f)]), 0.0)
        self.assertAlmostEqual(OC.difference([np.array([1.0, 2.0], f)], [np.array([1.0, 2.5], f)]), 0.5, places=3)
        self.assertEqual(OC.difference([np.array([1, 2])], [np.array([1, 3])]), float("inf"))            # whole numbers: the very same
        self.assertEqual(OC.difference([np.array([True])], [np.array([False])]), float("inf"))
        self.assertEqual(OC.difference([np.zeros((1, 2), f)], [np.zeros((1, 3), f)]), float("inf"))
        low = float(np.finfo(f).min)
        self.assertEqual(OC.difference([np.array([-np.inf, 0.5], f)], [np.array([low, 0.5], f)]), 0.0)    # a closed move, written two ways
        self.assertEqual(OC.difference([np.array([np.nan], f)], [np.array([0.0], f)]), float("inf"))
        self.assertEqual(OC.difference([np.array([np.nan], f)], [np.array([np.nan], f)]), 0.0)
        # measured with CRYPtonite: a move with one chance in ten million, and the moves that count
        a, b = [np.array([-0.0101, -16.23], f)], [np.array([-0.0100, -17.64], f)]
        self.assertGreater(OC.difference(a, b), 1.0)
        self.assertLess(OC.difference(a, b, ["first_logp"]), 2e-4)
        self.assertGreater(OC.difference([np.array([-0.7], f)], [np.array([-0.6], f)], ["tile_logp"]), OC.MAX_DIFFERENCE)
        self.assertEqual(OC._names(Sess(), None), ["y", "memory_out"])

    def test_a_size_called_batch_is_one_on_the_card(self):
        made = {}

        class Options:
            def __init__(self): made["o"] = self
            def add_session_config_entry(self, *a): pass
            def add_free_dimension_override_by_name(self, name, size): made["fixed"] = (name, size)

        class Made:
            def __init__(self, path, o, providers): made["providers"] = providers
            def get_providers(self): return made["first"]
        ort = SimpleNamespace(get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"], SessionOptions=Options,
                              ExecutionMode=SimpleNamespace(ORT_SEQUENTIAL=0), InferenceSession=Made)
        with mock.patch.dict(sys.modules, onnxruntime=ort):
            made["first"] = ["DmlExecutionProvider", "CPUExecutionProvider"]
            CARD_SESSION("m.onnx", Sess(), 3)
            self.assertEqual((made["fixed"], made["o"].intra_op_num_threads, made["o"].enable_mem_pattern), (("batch", 1), 3, False))
            self.assertEqual(made["providers"], [("DmlExecutionProvider", {"performance_preference": "high_performance", "device_filter": "gpu"}),
                                                 "CPUExecutionProvider"])
            made["first"] = ["CPUExecutionProvider"]            # DirectML gave up without a word
            with self.assertRaisesRegex(RuntimeError, "DirectML did not start"):
                CARD_SESSION("m.onnx", Sess(), 3)
            ort.get_available_providers = lambda: ["CPUExecutionProvider"]
            with self.assertRaisesRegex(RuntimeError, "no DirectML"):
                CARD_SESSION("m.onnx", Sess(), 3)


class LiveTest(CardCase):
    """GolemSmash and CRYPtonite: the comparison is made on the battle's own decisions."""

    def setUp(self):
        super().setUp()
        for name, value in (("EVERY", 2), ("SAMPLES", 3), ("WATCH", 4)):
            p = mock.patch.object(OC, name, value)
            p.start()
            self.addCleanup(p.stop)

    def live(self, cpu):
        got = OC.faster("m.onnx", cpu, "m.onnx", 4)
        self.assertIsInstance(got, OC.Live)
        wait(lambda: got._state != "loading", "the card's session")
        return got

    def play(self, live, n):
        for i in range(n):
            out = live.run(["y", "memory_out"], {"x": np.full((1, 4), float(i), np.float32)})
            np.testing.assert_allclose(out[0], np.full((1, 4), 2.0 * i), atol=0.01)      # whoever plays, the decision is the right one
        wait(lambda: live._state != "comparing", "the comparison")

    def test_the_processor_plays_until_the_card_has_won_on_real_decisions(self):
        cpu, self.card = Sess(ms=12), Sess(ms=1)
        live = self.live(cpu)
        self.assertEqual((live._state, live.on_card), ("collecting", False))
        self.play(live, 5)
        self.assertEqual((cpu.runs, self.card.runs, live.on_card), (5, 0, False))      # not one decision on a card that has proven nothing
        self.play(live, 1)                                      # the third kept decision: both are compared, beside the game
        self.assertEqual((live._state, live.on_card, cpu.runs), ("card", True, 6))
        self.assertRegex(self.said[-1], r"^\[GPU\] m\.onnx: graphics card \d+ ms, processor \d+ ms on this battle's decisions -> the graphics card plays$")
        before = self.card.runs
        self.play(live, 3)
        self.assertEqual((cpu.runs, self.card.runs), (6, before + 3))
        self.assertEqual(live._kept, [])

    def test_a_slower_card_never_plays(self):
        cpu, self.card = Sess(ms=1), Sess(ms=12)
        live = self.live(cpu)
        self.play(live, 12)
        self.assertEqual((live._state, live.on_card, cpu.runs, live._made), ("cpu", False, 12, None))
        self.assertEqual(self.card.runs, 6)                     # the three kept decisions, twice; then it is let go
        self.assertRegex(self.said[-1], r"on this battle's decisions -> the processor plays \(it is faster on this PC\)$")

    def test_other_numbers_never_play(self):
        cpu, self.card = Sess(ms=12), Sess(shift=0.5)
        live = self.live(cpu)
        self.play(live, 12)
        self.assertEqual((live._state, live.on_card, cpu.runs), ("cpu", False, 12))
        self.assertIn("gives other numbers than the processor (difference 0.5000) -> the processor plays", self.said[-1])

    def test_a_card_that_gets_slower_gives_the_model_back(self):
        cpu, self.card = Sess(ms=10), Sess(ms=1)
        live = self.live(cpu)
        self.play(live, 6)
        self.assertTrue(live.on_card)
        self.card.ms = 30                                       # the game now takes the card for itself
        self.play(live, 10)
        self.assertEqual((live.on_card, live._state), (False, "cpu"))
        self.assertRegex(self.said[-1], r"^\[GPU\] m\.onnx: the graphics card got slower than the processor \(\d+ ms against \d+ ms\) -> the processor plays$")
        runs = self.card.runs
        self.play(live, 4)
        self.assertEqual(self.card.runs, runs)

    def test_a_card_that_fails_in_a_battle_or_as_it_loads(self):
        cpu, self.card = Sess(ms=10), Sess(ms=1)
        live = self.live(cpu)
        self.play(live, 6)
        self.card.fail = "DXGI_ERROR_DEVICE_HUNG"
        self.play(live, 2)
        self.assertEqual((live.on_card, live._state, cpu.runs), (False, "cpu", 8))
        with mock.patch.object(OC, "card_session", mock.Mock(side_effect=RuntimeError("no DirectML"))):
            live = self.live(Sess())
        self.assertEqual(live._state, "cpu")
        self.assertIn("could not be used (RuntimeError: no DirectML) -> the processor plays", self.said[-1])
        self.play(live, 8)
        cpu, self.card = Sess(), Sess(fail="887A0006")          # it loads, and fails at the first comparison
        live = self.live(cpu)
        self.play(live, 8)
        self.assertEqual((live._state, cpu.runs), ("cpu", 8))

    def test_forced_plays_on_the_card_from_the_start(self):
        os.environ["LIGHT_ONNX_CARD"] = "force"
        cpu, self.card = Sess(ms=1), Sess(ms=3)
        live = self.live(cpu)
        self.play(live, 9)
        self.assertEqual((live.on_card, cpu.runs, self.card.runs), (True, 0, 9))

    def test_the_recorder_keeps_real_inputs_and_mastermind_uses_them(self):
        rec = OC.Recorder(Sess(), keep=2)
        x = np.ones((1, 4), np.float32)
        for _ in range(3):
            rec.run(None, {"x": x})
        x[:] = 7
        self.assertEqual((len(rec.feeds), float(rec.feeds[0][1]["x"].max()), rec.get_modelmeta()), (2, 1.0, "meta"))
        import mastermind_fast as MF
        sessions = (Sess(), Sess())
        with mock.patch.object(OC, "WANTED", False):
            self.assertIs(MF._on_card(None, sessions, [Path("a"), Path("b")], 4), sessions)
        asked = []

        def same(history, fast, rounds):
            fast._step.run(None, {"x": x})
            fast._tiles.run(None, {"x": x})
            asked.append(rounds)
        with mock.patch.object(MF, "_same", same), mock.patch.object(MF, "FastHistory", lambda h, step, tiles: SimpleNamespace(_step=step, _tiles=tiles)), \
                mock.patch.object(OC, "faster", lambda tag, s, p, threads, feeds: (tag, s, p.name, threads, len(feeds))):
            got = MF._on_card(None, sessions, [Path("a"), Path("b")], 4)
            self.assertEqual(got, (("Mastermind step", sessions[0], "a", 4, 1), ("Mastermind tiles", sessions[1], "b", 4, 1)))
            self.assertEqual(asked, [1])
            with mock.patch.object(MF, "_same", mock.Mock(side_effect=RuntimeError("x"))), mock.patch("builtins.print"):
                self.assertIs(MF._on_card(None, sessions, [Path("a"), Path("b")], 4), sessions)


class AppTest(Case):
    """The window's side: when the pack may be installed, and which sessions get "--onnx-card"."""

    def setUp(self):
        super().setUp()
        for name, value in (("SONDE_DIR", self.root), ("PYTHON_EXE", self.python), ("AGENT_DIR", self.root / "agent")):
            p = mock.patch.object(L, name, value)
            p.start()
            self.addCleanup(p.stop)
        for name, value in (("check", lambda *a, **k: self.card()(self.root, self.python)), ("cards", lambda: [CARDS])):
            p = mock.patch.object(DP, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.saved = []

    def app(self, **cfg):
        a = object.__new__(A.Api)
        a._cfg = {**A.DEFAULT_CFG, **cfg}
        a._lock, a._logs, a._log_id = threading.Lock(), [], 0
        a._upd, a._upd_asset, a._upd_lock = {"state": "none"}, None, threading.Lock()
        a._starting, a._ai_proc, a._busy_probe, a._selected = False, None, False, None
        a._python_ready = lambda: True
        a._save_prefs = lambda *_a, **_k: self.saved.append(dict(a._cfg)) or True
        a._gpu_run = {}
        return a

    def said(self, a):
        return [x["m"] for x in a._logs]

    def put(self, a):
        self.assertEqual(a.dml_install(), {"ok": True})
        wait(lambda: not a._dml_busy(), "the install")
        return a.dml_state()

    def test_the_whole_way_from_the_window(self):
        a = self.app()
        first = a.dml_state()
        self.assertEqual((first["state"], first["found"], first["cards"], first["on"], first["partial"], first["junk"]),
                         ("none", True, CARDS, False, False, False))
        self.assertEqual(first["mb"], round(DP.total() / 1e6))
        now = self.put(a)
        self.assertEqual((now["state"], now["on"], now["error"]), ("installed", False, ""))
        self.assertFalse(a._cfg["dml"])                         # downloaded is not switched on
        self.assertIn(f"[GPU] DirectML pack installed and tested on {CARDS}.", self.said(a)[-1])
        a._cfg["dml"] = True
        self.assertTrue(a.dml_state()["on"])
        self.assertEqual(a.dml_remove(), {"ok": True})
        self.assertEqual((a.dml_state()["state"], a._cfg["dml"], self.saved[-1]["dml"]), ("none", False, False))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual((A.DEFAULT_CFG["dml"], "dml" in A.NEXT_PLAY_CFG), (False, True))

    def test_never_while_a_session_runs_and_play_waits_for_it(self):
        a = self.app()
        a._ai_proc = SimpleNamespace(poll=lambda: None)
        self.assertEqual(a.dml_install(), {"ok": False, "error": "Stop the AI first"})
        self.assertEqual(a.dml_remove(), {"ok": False, "error": "Stop the AI first"})
        a._ai_proc = None
        a._dml = {"state": "running"}
        self.assertEqual(a.dml_remove(), {"ok": False, "error": "The pack is being installed: cancel it first"})
        self.assertEqual(a.install_update(), {"ok": False, "error": "The graphics card pack is still being installed"})
        a._refuse = lambda why, *_a: {"ok": False, "error": why}
        self.assertIn("is being installed", a.start_ai()["error"])
        self.assertEqual(self.srv.asked, [])

    def test_a_card_that_fails_its_test_is_said_and_can_be_tried_again(self):
        a = self.app()
        with mock.patch.object(DP, "check", lambda *a_, **k: {"ok": False, "card": CARDS, "why": DP.NO_DIRECTML, "detail": "887A0004"}):
            now = self.put(a)
        self.assertEqual((now["state"], now["why"], now["error"]), ("unchecked", DP.NO_DIRECTML, DP.NO_DIRECTML))
        self.assertIn("the card test did not pass", self.said(a)[-1])
        asked = len(self.srv.asked)
        self.assertEqual(self.put(a)["state"], "installed")
        self.assertEqual(len(self.srv.asked), asked)

    def test_which_sessions_get_the_card(self):
        a = self.app(dml=True)
        info = {"bridge": L.BRIDGE_CRYPTONITE}
        self.assertFalse(a._bridge_onnx_card(a._cfg, info))     # no pack on the disk: not a word
        self.assertEqual(self.said(a), [])
        self.put(a)
        n = len(a._logs)
        for bridge in (L.BRIDGE_CRYPTONITE, L.BRIDGE_GOLEMSMASH, L.BRIDGE_MASTERMIND):
            a._gpu_run = {}
            self.assertTrue(a._bridge_onnx_card(a._cfg, {"bridge": bridge}), bridge)
            self.assertTrue(a._gpu_run["dml"])
        self.assertRegex(self.said(a)[n], r"^\[GPU\] DirectML is on for CRYPtonite: the graphics card plays only if it is faster than the processor\.$")
        n = len(a._logs)
        for bridge in (L.BRIDGE_LIGHT_V4, L.BRIDGE_CR_RL, L.BRIDGE_PLANC, L.BRIDGE_BUTTERCUP, L.BRIDGE_SFNET):      # PyTorch models: never
            self.assertFalse(a._bridge_onnx_card(a._cfg, {"bridge": bridge}), bridge)
        with mock.patch.dict(os.environ, LIGHT_MASTERMIND_ORT="0"):         # its fast mode switched off by hand: plain PyTorch
            self.assertFalse(a._bridge_onnx_card(a._cfg, {"bridge": L.BRIDGE_MASTERMIND}))
        self.assertFalse(a._bridge_onnx_card({**a._cfg, "dml": False}, info))      # not switched on
        self.assertEqual(self.said(a)[n:], [])
        a._dml_off = True
        self.assertFalse(a._bridge_onnx_card(a._cfg, info))
        self.assertIn("DirectML could not be loaded last time", self.said(a)[-1])
        a._dml_off = False
        mark = DP.read_mark(self.root)
        GP._write_json(self.pack / DP.MARK, {**mark, "checked": False})
        self.assertFalse(a._bridge_onnx_card(a._cfg, info))
        self.assertIn("[GPU] The DirectML pack is not ready", self.said(a)[-1])
        self.assertEqual(A.ONNX_BRIDGES & A.CARD_BRIDGES, set())

    def test_the_nvidia_row_no_longer_says_the_processor_when_directml_is_on(self):
        a = self.app(dev="cuda", dml=True)
        (self.root / GP.FOLDER).mkdir()
        a._gpu_again = False
        self.assertEqual(a._bridge_device(a._cfg, {"bridge": L.BRIDGE_CRYPTONITE}), "cpu")
        self.assertEqual(self.said(a), [])
        a._cfg["dml"] = False
        self.assertEqual(a._bridge_device(a._cfg, {"bridge": L.BRIDGE_CRYPTONITE}), "cpu")
        self.assertIn("runs on the processor: the graphics card is not used for this model.", self.said(a)[-1])


class SessionTest(WindowCase):
    """PLAY with DirectML switched on. The bridge is played by the test: nothing is started on this PC."""

    def setUp(self):
        super().setUp()
        self.cmds, self.procs = [], []
        python = self.dir / "python.exe"
        python.write_bytes(b"")
        for name, value in (("SONDE_DIR", self.dir), ("PYTHON_EXE", python), ("BRIDGE_SCRIPT", self.dir / "no_bridge.py")):
            p = mock.patch.object(L, name, value)
            p.start()
            self.addCleanup(p.stop)

        def popen(cmd, **_k):
            self.cmds.append(list(cmd))
            return self.procs.pop(0)
        p = mock.patch.object(A.subprocess, "Popen", popen)
        p.start()
        self.addCleanup(p.stop)
        (self.dir / DP.FOLDER).mkdir()
        GP._write_json(self.dir / DP.FOLDER / DP.MARK, {"version": DP.VERSION, "files": [DP.FILE["sha256"]], "python": list(DP.PYTHON),
                                                        "checked": True, "card": CARDS, "why": ""})

    def session(self, model, *procs, **cfg):
        a = self.app(model, **{"dml": True, **cfg})
        a._tag_new_runs = lambda: None
        a._end_bridge = lambda p: p.done.set()
        self.procs[:] = procs
        self.assertTrue(a.start_ai()["ok"])
        wait(lambda: not self.procs and not a._running() and a._ai_proc is None, "the session")
        time.sleep(0.05)
        wait(lambda: not a._running(), "the session")
        return a

    def test_the_command_of_the_bridge(self):
        self.session("mast.pt", Proc(["[GPU] DirectML pack loaded (ONNX Runtime 1.24.4)", "MATCH 1/10"]))
        self.assertEqual((len(self.cmds), DP.FLAG in self.cmds[0]), (1, True))
        self.assertEqual(self.cmds[0][self.cmds[0].index("--device") + 1], "auto")      # the other setting goes as it is
        for model, cfg in (("a.pt", {}), ("mast.pt", {"dml": False})):      # a PyTorch model; the option switched off
            self.cmds.clear()
            self.session(model, Proc(), **cfg)
            self.assertEqual((len(self.cmds), DP.FLAG in self.cmds[0]), (1, False), model)

    def test_a_pack_that_breaks_the_bridge_starts_the_session_again_without_it(self):
        for first in (Proc(["[WARN] graphics card pack could not be loaded (DirectML, OSError: x) -> this session must start again on the processor"],
                           code=GP.RESTART_ON_CPU),
                      Proc([], code=3221225477)):               # a library that crashes as it loads says nothing
            self.cmds.clear()
            a = self.session("mast.pt", first, Proc(["MATCH 1/10"]))
            self.assertEqual([DP.FLAG in c for c in self.cmds], [True, False])
            said = [x["m"] for x in a._logs]
            self.assertIn("[GPU] The graphics card could not be used: the AI starts again on the processor.", said)
            self.assertIn("DirectML could not be loaded last time", "".join(said))
            self.assertEqual((a._dml_off, a._gpu_off), (True, False))
            self.assertEqual(a.set_cfg("dml", True)["ok"], True)      # asked again: it is tried again
            self.assertFalse(a._dml_off)

    def test_never_a_third_start_and_never_after_a_battle(self):
        self.session("mast.pt", Proc([], code=GP.RESTART_ON_CPU), Proc([], code=GP.RESTART_ON_CPU))
        self.assertEqual([DP.FLAG in c for c in self.cmds], [True, False])
        self.cmds.clear()
        a = self.session("mast.pt", Proc(["[GPU] DirectML pack loaded (ONNX Runtime 1.24.4)", "MATCH 1/10", "CRASH: x"], code=1))
        self.assertEqual((len(self.cmds), a._dml_off), (1, False))
        self.cmds.clear()
        a = self.session("mast.pt", Proc(["[GPU] DirectML pack loaded (ONNX Runtime 1.24.4)",
                                          "[WARN] the graphics card failed (RuntimeError: x) -> Mastermind tiles goes on with the processor", "MATCH 1/10"]))
        self.assertEqual((len(self.cmds), a._dml_off, a._gpu_off), (1, False, False))      # the bridge went on by itself: nothing to restart


class PhoneTest(PhoneCase):
    def test_a_phone_can_neither_download_nor_remove_the_pack(self):
        for name in ("dml_state", "dml_install", "dml_cancel", "dml_remove"):
            self.assertTrue(callable(getattr(A.Api, name)), name)
            self.assertNotIn(name, P.READ | P.ACT)
            self.assertEqual(self.ask("POST", "/api/" + name, [])[0], 404, name)
        self.assertNotIn("dml", P.PHONE_MAY_SET)                # nor switch it on
        self.assertEqual(json.loads(self.ask("POST", "/api/set_cfg", ["dml", True])[1]), {"ok": False})
        self.assertEqual(self.api.done, [])
        ui = AGENT / "ui"
        self.assertNotIn("dml_", (ui / "phone.js").read_text("utf-8"))
        html = (ui / "index.html").read_text("utf-8")
        self.assertIn('<div class="tg pconly" id="dml-row">', html)
        self.assertIn('if(root.classList.contains("phone"))return;const g=await call("dml_state")', html)


class PageTest(unittest.TestCase):
    HTML = (AGENT / "ui" / "index.html").read_text("utf-8")

    def test_the_row_of_the_page(self):
        for part in ('id="dml-desc"', 'id="dml-btn" hidden', 'id="dml-sw" aria-checked="false" aria-label="Use the graphics card with DirectML" hidden',
                     'id="dml-rm" class="lnk" hidden', 'if(k==="ai")loadDml()', 'await setCfg("dml",!S.cfg.dml)',
                     'if(t.id==="dml-btn"||t.id==="dml-sw"||t.id==="dml-rm")return dmlClick(t);'):
            self.assertIn(part, self.HTML)
        self.assertEqual(set(re.findall(r'call\("(dml_\w+)"', self.HTML)), {"dml_state", "dml_install", "dml_cancel", "dml_remove"})
        self.assertLess(self.HTML.index('id="gpu-row"'), self.HTML.index('id="dml-row"'))
        self.assertNotIn("stay on the processor", self.HTML)    # no longer true for the ONNX models

    def test_what_the_window_and_the_bridge_say_is_translated(self):
        said = (DP.NO_DIRECTML, DP.NOT_LOADED, DP.WRONG, DP.TOO_SLOW, "the DirectML pack is for Windows only", "[GPU] DirectML pack removed.",
                "[GPU] The DirectML pack is not ready: playing on the processor. See Setup & settings > AI.",
                "[GPU] DirectML could not be loaded last time: playing on the processor. Switch it off and on to try it again.")
        lines = ("Download (25 MB)", "On for AMD Radeon RX 6600. The card plays when it is faster than the processor",
                 "[GPU] Installing the DirectML pack (25 MB to download)…",
                 "[GPU] DirectML pack installed and tested on AMD Radeon RX 6600. Switch it on in Setup & settings > AI to use it.",
                 "[GPU] The DirectML pack was not installed: not enough free disk space: 0.3 GB needed, 0.1 GB free",
                 "[GPU] DirectML is on for CRYPtonite: the graphics card plays only if it is faster than the processor.",
                 "[GPU] CRYPtonite-v0.6.onnx: graphics card 165 ms, processor 51 ms on this battle's decisions -> the processor plays (it is faster on this PC)",
                 "[GPU] Mastermind tiles: graphics card 13 ms, processor 18 ms -> the graphics card plays")
        for code in A.LANGS[1:]:
            raw = (AGENT / "ui" / "lang" / f"{code}.js").read_text("utf-8")
            lang = json.loads(raw[raw.index("= {") + 2:].rstrip().rstrip(";"))
            self.assertEqual([s for s in said if s not in lang["text"]], [], code)
            rules = [re.compile(r) for r, _ in lang["rules"]]
            self.assertEqual([s for s in lines if not any(r.search(s) for r in rules)], [], code)
            self.assertNotIn("For the PyTorch models. GolemSmash", raw)


if __name__ == "__main__":
    unittest.main()
