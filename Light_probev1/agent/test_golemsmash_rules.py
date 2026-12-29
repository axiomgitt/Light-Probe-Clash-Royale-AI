"""Rules of the GolemSmash author: plain taps, and a note about root that leaves the choice to the user. No model file needed."""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import golemsmash_rules as rules  # noqa: E402
import light_app  # noqa: E402
import light_bridge as B  # noqa: E402
import light_launcher as L  # noqa: E402


class GolemSmashRules(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.old, self.new = self.model("golemsmash_v2.onnx", b"old"), self.model("golemsmash_v3.onnx", b"new")
        sha = hashlib.sha256(Path(self.old["path"]).read_bytes()).hexdigest()
        patcher = mock.patch.dict(rules.BEFORE_ROOT_ADVICE, {sha: "v2"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.other = {"bridge": L.BRIDGE_SFNET, "name": "sfnet.pt", "path": self.new["path"]}
        self.app = object.__new__(light_app.Api)
        self.app._cfg = {"world": "cr", "rootless": True, "human": True, "human_drag": True}
        self.app._save_cfg = lambda *a: None

    def model(self, name, body):
        path = Path(self.dir.name) / name
        path.write_bytes(body + b"crforge.metadata")
        return {"bridge": L.BRIDGE_GOLEMSMASH, "name": name, "path": str(path)}

    def test_the_user_chooses_rootless_for_every_model(self):
        for model, note, taps in ((self.new, True, True), (self.old, False, True), (self.other, False, False)):
            self.app._selected = model
            for choice in (False, True):
                self.app.set_cfg("rootless", choice)
                self.assertEqual((self.app._rootless_on(), self.app._gs_root_note(), self.app._gs_plain_taps()), (choice, note, taps), model["name"])

    def test_the_file_name_does_not_matter(self):
        self.app._selected = self.model("golemsmash_v2_copy.onnx", b"unknown")
        self.assertTrue(self.app._gs_root_note())

    def test_no_note_without_a_reason(self):
        self.app._selected = None
        self.assertFalse(self.app._gs_root_note())
        self.app._selected = self.new
        self.app._cfg["world"] = "nr"
        self.assertFalse(self.app._gs_root_note())

    def test_the_touch_settings_of_the_other_models_stay(self):
        self.app._selected = self.new
        for key in ("human", "human_drag"):
            self.app.set_cfg(key, False)
        self.assertEqual((self.app._cfg["human"], self.app._cfg["human_drag"]), (True, True))

    def test_released_versions(self):
        self.assertFalse(rules.root_recommended("8553771C3D9BF231CBA6F3B5C396EE3F4988F56D858E7AD414D32F3DA4031514"))
        self.assertFalse(rules.root_recommended("c18d6988a061694575f7752b5d85b02efb68a508649cd44c5929c9bf5526d95c"))
        self.assertTrue(rules.root_recommended("0" * 64) and rules.root_recommended(None))

    def start_rootless(self, loaded):
        from rootless import ipc_touch, rootless_probe
        env = {"LIGHT_ROOTLESS": "1", "LIGHT_HUMAN_TOUCH": "1"}
        seen = {}

        def touch(*_a, **_k):
            seen["human"] = os.environ["LIGHT_HUMAN_TOUCH"]
            raise ZeroDivisionError
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(rootless_probe, "RootlessProbe", lambda **k: NS(instance_index=0)), \
                mock.patch.object(B, "Gate", lambda *a, **k: NS(verify_start=lambda: {"attestation": {}})), \
                mock.patch.object(B, "_load_model", lambda *a: loaded), mock.patch.object(ipc_touch, "IpcTouch", touch), \
                mock.patch.object(B, "_watch_stop_requests", lambda *a: None):
            try:
                B.run(B.parse_args(["--checkpoint", "x.pt"]))
            except ZeroDivisionError:
                return seen["human"]

    def test_bridge_in_rootless(self):
        for sha in ("0" * 64, *rules.BEFORE_ROOT_ADVICE):
            self.assertEqual(self.start_rootless(NS(is_golemsmash=True, checkpoint_sha256=sha)), "0")   # it starts, with plain taps
        self.assertEqual(self.start_rootless(NS(is_golemsmash=False)), "1")       # other models: as the user set it


if __name__ == "__main__":
    unittest.main()
