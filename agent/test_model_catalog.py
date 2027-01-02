"""Tests for model_catalog.download: every way it can fail leaves no file and says why."""
from __future__ import annotations

import hashlib
import io
import socket
import threading
import unittest
import urllib.error
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import model_catalog as MC

DATA = b"x" * (3 * MC.CHUNK + 123)


def make_entry(data: bytes = DATA, name: str = "m.onnx", tag: str = "GolemSmash") -> dict:
    return {"id": "t", "file": name, "label": "Test", "bridge_tag": tag, "url": "https://example.invalid/m",
            "page": "https://example.invalid", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class FakeResp(io.BytesIO):
    def __init__(self, data: bytes, status: int = 200, length: str | None = "auto"):
        super().__init__(data)
        self.status = status
        self.headers = {} if length is None else {"Content-Length": str(len(data)) if length == "auto" else length}


def opener_for(data: bytes, **kw):
    return lambda req, timeout: FakeResp(data, **kw)


def raiser(err: BaseException):
    def op(req, timeout):
        raise err
    return op


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def files(self) -> list[str]:
        return sorted(str(p.relative_to(self.dir)) for p in self.dir.rglob("*") if p.is_file())

    def fail(self, e, opener, detect=lambda p: "GolemSmash", **kw) -> str:
        with self.assertRaises(MC.DownloadError) as cm:
            MC.download(e, self.dir, detect, opener=opener, **kw)
        self.assertEqual(self.files(), [], "a failed download must leave no file")
        return str(cm.exception)

    def test_success_installs_and_reports_progress(self):
        seen = []
        got = MC.download(make_entry(), self.dir, lambda p: "GolemSmash",
                          progress=lambda g, t: seen.append((g, t)), opener=opener_for(DATA))
        self.assertEqual(got, self.dir / "m.onnx")
        self.assertEqual(got.read_bytes(), DATA)
        self.assertEqual(self.files(), ["m.onnx"])
        self.assertEqual(seen[0], (0, len(DATA)))
        self.assertEqual(seen[-1], (len(DATA), len(DATA)))

    def test_detect_sees_real_extension(self):
        seen = []
        MC.download(make_entry(), self.dir, lambda p: seen.append(p.suffix) or "GolemSmash", opener=opener_for(DATA))
        self.assertEqual(seen, [".onnx"])

    def test_hash_mismatch(self):
        bad = b"y" * len(DATA)
        self.assertIn("SHA-256", self.fail(make_entry(), opener_for(bad)))

    def test_wrong_bridge(self):
        msg = self.fail(make_entry(), opener_for(DATA), detect=lambda p: "Light V4")
        self.assertIn("not a GolemSmash model", msg)

    def test_truncated(self):
        msg = self.fail(make_entry(), opener_for(DATA[:-10], length=None))
        self.assertIn("stopped early", msg)

    def test_too_long(self):
        msg = self.fail(make_entry(), opener_for(DATA + b"zz", length=None))
        self.assertIn("more data", msg)

    def test_content_length_differs(self):
        msg = self.fail(make_entry(), opener_for(DATA, length=str(len(DATA) + 1)))
        self.assertIn("different file", msg)

    def test_http_errors(self):
        for code, word in ((404, "no longer available"), (401, "no longer available"), (403, "made private"), (429, "rate"), (500, "HTTP 500")):
            err = urllib.error.HTTPError("u", code, "x", {}, None)
            self.assertIn(word, self.fail(make_entry(), raiser(err)))

    def test_no_network(self):
        msg = self.fail(make_entry(), raiser(urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed"))))
        self.assertIn("no internet", msg)

    def test_timeout(self):
        self.assertIn("timed out", self.fail(make_entry(), raiser(socket.timeout("timed out"))))

    def test_cancel(self):
        ev = threading.Event()
        ev.set()
        with self.assertRaises(MC.Cancelled):
            MC.download(make_entry(), self.dir, lambda p: "GolemSmash", cancel=ev, opener=opener_for(DATA))
        self.assertEqual(self.files(), [])

    def test_same_name_other_file_is_kept_and_new_one_gets_another_name(self):
        (self.dir / "m.onnx").write_bytes(b"mine")
        got = MC.download(make_entry(), self.dir, lambda p: "GolemSmash", opener=opener_for(DATA))
        self.assertEqual(got.name, "m_t.onnx")
        self.assertEqual((self.dir / "m.onnx").read_bytes(), b"mine")
        self.assertEqual(got.read_bytes(), DATA)

    def test_both_names_taken(self):
        (self.dir / "m.onnx").write_bytes(b"mine")
        (self.dir / "m_t.onnx").write_bytes(b"also mine")
        with self.assertRaises(MC.DownloadError) as cm:
            MC.download(make_entry(), self.dir, lambda p: "GolemSmash", opener=opener_for(DATA))
        self.assertIn("both taken", str(cm.exception))
        self.assertEqual((self.dir / "m.onnx").read_bytes(), b"mine")

    def test_same_file_already_there_is_not_downloaded_again(self):
        (self.dir / "m.onnx").write_bytes(DATA)
        got = MC.download(make_entry(), self.dir, lambda p: "GolemSmash", opener=raiser(AssertionError("no network call")))
        self.assertEqual(got, self.dir / "m.onnx")

    def test_connection_drop_mid_download(self):
        import http.client
        for err in (ConnectionResetError(10054, "forcibly closed"), http.client.IncompleteRead(b"x", 10),
                    http.client.RemoteDisconnected("closed")):
            class Dropping(FakeResp):
                n = 0
                def read(self, size=-1):
                    Dropping.n += 1
                    if Dropping.n > 2:
                        raise err
                    return super().read(size)
            msg = self.fail(make_entry(), lambda req, timeout: Dropping(DATA))
            self.assertIn("connection was lost", msg)

    def test_stall_times_out(self):
        class Stalling(FakeResp):
            def read(self, size=-1):
                raise socket.timeout("timed out")
        self.assertIn("timed out", self.fail(make_entry(), lambda req, timeout: Stalling(DATA)))

    def test_falls_back_to_windows_curl(self):
        req = MC.urllib.request.Request("https://example.invalid/m")
        cert = urllib.error.URLError("CERTIFICATE_VERIFY_FAILED")
        with mock.patch.object(MC.urllib.request, "urlopen", side_effect=cert), \
                mock.patch.object(MC.Path, "is_file", return_value=True), \
                mock.patch.object(MC, "_CurlResponse") as curl:
            self.assertIs(MC._open(req, 30), curl.return_value)
        for err in (urllib.error.HTTPError("u", 404, "x", {}, None),
                    urllib.error.URLError(socket.gaierror(11001, "x"))):
            with mock.patch.object(MC.urllib.request, "urlopen", side_effect=err), \
                    mock.patch.object(MC, "_CurlResponse") as curl, self.assertRaises(urllib.error.URLError):
                MC._open(req, 30)
            curl.assert_not_called()

    def test_clean_partial(self):
        (self.dir / ".download").mkdir()
        (self.dir / ".download" / "m.onnx").write_bytes(b"half")
        (self.dir / "keep.pt").write_bytes(b"k")
        MC.clean_partial(self.dir)
        self.assertEqual(self.files(), ["keep.pt"])

    def test_catalog_is_well_formed(self):
        ids = [e["id"] for e in MC.CATALOG]
        self.assertEqual(len(ids), len(set(ids)))
        for e in MC.CATALOG:
            self.assertTrue(e["url"].startswith(("https://huggingface.co/", "https://github.com/")))
            self.assertTrue(e["url"].endswith("/" + e["file"]))
            self.assertEqual(len(e["sha256"]), 64)
            self.assertGreater(e["size"], 1_000_000)

    def test_golemsmash_versions_with_a_note_about_root(self):
        import golemsmash_rules
        root = {e["id"]: golemsmash_rules.root_recommended(e["sha256"]) for e in MC.CATALOG if e["bridge_tag"] == "GolemSmash"}
        self.assertEqual(root, {"golemsmash-v3": True, "golemsmash-v2": False, "golemsmash-v1": False})


class DefaultModelTest(unittest.TestCase):
    def test_a_new_player_gets_a_model_that_plays_any_deck(self):
        import model_catalog as MC
        e = MC.entry(MC.DEFAULT_ID)
        self.assertEqual((e["id"], e["label"], e["deck"], e["bridge_tag"]), ("cryptonite-v0.6", "CRYPtonite v0.6", "Any deck", "CRYPtonite"))
        self.assertRegex(e["commit"], r"^[0-9a-f]{40}$")             # one exact file of its author's page, never "the latest"
        self.assertRegex(e["sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(e["url"].startswith("https://huggingface.co/crip-torium/CRYPtonite/resolve/" + e["commit"] + "/"))
        credits = (Path(MC.__file__).resolve().parents[1] / "CREDITS.md").read_text("utf-8")
        self.assertIn("CRYPtonite by crip-torium", credits)
        self.assertIn("CC BY-NC 4.0", credits)


if __name__ == "__main__":
    unittest.main()
