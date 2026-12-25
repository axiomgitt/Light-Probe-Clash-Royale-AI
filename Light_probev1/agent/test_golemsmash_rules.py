"""Rules of the GolemSmash author: who needs root, who keeps the user's settings. No model file needed."""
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
        patcher = mock.patch.dict(rules.BEFORE_ROOT_RULE, {sha: "v2"})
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

    def test_only_the_new_golemsmash_forces_root(self):
        for model, rootless, taps in ((self.new, False, True), (self.old, True, True), (self.other, True, False)):
            self.app._selected = model
            self.assertEqual((self.app._rootless_on(), self.app._gs_plain_taps()), (rootless, taps), model["name"])

    def test_the_file_name_does_not_matter(self):
        self.app._selected = self.model("golemsmash_v2_copy.onnx", b"unknown")
        self.assertFalse(self.app._rootless_on())

    def test_the_settings_of_the_other_models_stay(self):
        self.app._selected = self.new
        for key in ("rootless", "human", "human_drag"):
            self.app.set_cfg(key, False)
        self.assertEqual((self.app._cfg["rootless"], self.app._cfg["human"], self.app._cfg["human_drag"]), (True,) * 3)
        self.app._selected = self.other
        self.assertTrue(self.app._rootless_on())

    def test_released_versions(self):
        self.assertFalse(rules.needs_root("8553771C3D9BF231CBA6F3B5C396EE3F4988F56D858E7AD414D32F3DA4031514"))
        self.assertFalse(rules.needs_root("c18d6988a061694575f7752b5d85b02efb68a508649cd44c5929c9bf5526d95c"))
        self.assertTrue(rules.needs_root("0" * 64) and rules.needs_root(None))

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
            except B.BridgeError as err:
                return str(err)
            except ZeroDivisionError:
                return seen["human"]

    def test_bridge_in_rootless(self):
        old_sha = next(iter(rules.BEFORE_ROOT_RULE))
        self.assertIn("never plays in Rootless", self.start_rootless(NS(is_golemsmash=True, checkpoint_sha256="0" * 64)))
        self.assertEqual(self.start_rootless(NS(is_golemsmash=True, checkpoint_sha256=old_sha)), "0")   # plain taps
        self.assertEqual(self.start_rootless(NS(is_golemsmash=False)), "1")       # other models: as the user set it


if __name__ == "__main__":
    unittest.main()
