"""The graphics card pack. No Internet and no graphics card: small made-up wheels come from a server on this PC, and
the card test is played by the tests. What a real NVIDIA card does with the real files is not proven here."""
import contextlib
import ctypes
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote
from unittest import mock

import gpu_pack as GP
import light_app as A
import light_launcher as L
import phone_server as P
import setup_check as SC
from test_phone import PhoneCase
from test_v163_launcher import Base as WindowCase, Proc

AGENT = Path(GP.__file__).resolve().parent
CARD = "Made-up RTX"


NOISE = b"".join(hashlib.sha256(bytes([i])).digest() for i in range(160))      # 5 KB that do not compress


def wheel(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


TORCH_WHEEL = {
    "torch/__init__.py": "WHERE = 'pack'\n__version__ = '2.16.0+cu132'\n",
    "torch/lib/torch_cuda.dll": b"MZ" + NOISE,
    "torch/lib/torch_cuda.lib": b"x" * 500,                  # not needed to run
    "torch/include/torch/script.h": "// header",
    "torch/share/cmake/Torch.cmake": "# cmake",
    "torch-2.16.0+cu132.dist-info/METADATA": "Name: torch\nVersion: 2.16.0+cu132\n",
    "torch-2.16.0+cu132.data/scripts/torchrun.exe": b"MZ",
}
NVIDIA_WHEEL = {
    "nvidia/cu13/bin/x86_64/cublas64_13.dll": b"MZ" + NOISE[::-1],
    "nvidia/cu13/include/cublas.h": "// header",
    "nvidia_cublas-13.4.1.3.dist-info/METADATA": "Name: nvidia-cublas\n",
}
OTHER_WHEEL = {
    "cuda_pathfinder-1.10.2.data/purelib/cuda/pathfinder/__init__.py": "X = 1\n",
    "cuda_pathfinder-1.10.2.dist-info/METADATA": "Name: cuda-pathfinder\n",
}


class Server:
    """Serves the wheels on 127.0.0.1 and can misbehave: cut a download, ignore "Range", point somewhere else."""

    def __init__(self, files: dict):
        self.files, self.asked, self.cut, self.no_range, self.moved = dict(files), [], {}, False, {}
        self.answer = {}                                    # name -> "416" (no part of the file is given) or "wrong" (another part)
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                name, rng = unquote(self.path.lstrip("/")), self.headers.get("Range")
                outer.asked.append((name, rng))
                if name in outer.moved:
                    self.send_response(302)
                    self.send_header("Location", outer.moved[name])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = outer.files.get(name)
                if data is None:
                    self.send_error(404)
                    return
                start = int(re.fullmatch(r"bytes=(\d+)-", rng)[1]) if rng and not outer.no_range else 0
                if start and outer.answer.get(name) == "416":
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(data)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206 if start else 200)
                if start:
                    self.send_header("Content-Range", f"bytes {0 if outer.answer.get(name) == 'wrong' else start}-{len(data) - 1}/{len(data)}")
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                body = data[start:]
                if name in outer.cut:                       # once: the connection goes away in the middle
                    body = body[:outer.cut.pop(name)]
                self.wfile.write(body)
                self.close_connection = True

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.http.daemon_threads = True
        self.host = f"127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class Case(unittest.TestCase):
    """A made-up Light AI folder with its Python, and the pack served from this PC."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Light AI"
        site = self.root / "runtime" / "Lib" / "site-packages"
        (site / "torch-2.16.0.dist-info").mkdir(parents=True)
        self.python = self.root / "runtime" / "python.exe"
        self.python.write_bytes(b"")
        (self.root / "runtime" / "RUNTIME_ID").write_text("0123abcd", "utf-8")
        self.wheels = {"torch-2.16.0+cu132-cp312-cp312-win_amd64.whl": wheel(TORCH_WHEEL),
                       "nvidia_cublas-13.4.1.3-py3-none-win_amd64.whl": wheel(NVIDIA_WHEEL),
                       "cuda_pathfinder-1.10.2-py3-none-any.whl": wheel(OTHER_WHEEL)}
        self.srv = Server(self.wheels)
        self.addCleanup(self.srv.close)
        self.free = 10**12
        for name, value in (("FILES", self.manifest()), ("HOSTS", (self.srv.host,)), ("SCHEME", "http"),
                            ("_free", lambda _folder: self.free)):
            p = mock.patch.object(GP, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.tested = []

    def manifest(self):
        return [{"name": n.split("-")[0], "size": len(d), "sha256": hashlib.sha256(d).hexdigest(),
                 "url": f"http://{self.srv.host}/{n.replace('+', '%2B')}"} for n, d in self.wheels.items()]

    def card(self, answer=None):
        def test(root, python, cancel=None):
            self.tested.append(GP.state(root, python))
            return answer or {"ok": True, "card": CARD}
        return test

    def install(self, **more):
        return GP.install(self.root, self.python, check_card=more.pop("check_card", self.card()), **more)

    def state(self):
        return GP.state(self.root, self.python)

    def tree(self, folder):
        return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())

    @property
    def pack(self):
        return self.root / GP.FOLDER


class InstallTest(Case):
    def test_a_complete_install(self):
        seen = []
        self.assertEqual(self.state(), "none")
        self.assertEqual(self.install(progress=lambda *a: seen.append(a)), CARD)
        self.assertEqual(self.state(), "installed")
        self.assertEqual(self.tree(self.pack), [
            "PACK.json", "cuda/pathfinder/__init__.py", "cuda_pathfinder-1.10.2.dist-info/METADATA",
            "nvidia/cu13/bin/x86_64/cublas64_13.dll", "nvidia_cublas-13.4.1.3.dist-info/METADATA",
            "torch-2.16.0+cu132.dist-info/METADATA", "torch/__init__.py", "torch/lib/torch_cuda.dll"])
        mark = GP.read_mark(self.root)
        self.assertEqual((mark["torch"], mark["runtime"], mark["checked"], mark["card"]), ("2.16.0", "0123abcd", True, CARD))
        self.assertEqual(mark["dll_dirs"], ["nvidia/cu13/bin/x86_64", "torch/lib"])
        self.assertEqual(self.tested, ["unchecked"])            # the mark was there, and not yet trusted, when the card was tried
        self.assertFalse(GP.leftover(self.root))
        self.assertEqual(seen[-1], (GP.total(), GP.total(), "check"))
        self.assertTrue(all(0 <= got <= total == GP.total() for got, total, _ in seen))
        self.assertEqual([got for got, _, _ in seen], sorted(got for got, _, _ in seen))
        asked = len(self.srv.asked)
        self.assertEqual(self.install(), CARD)                  # already there: nothing is downloaded again
        self.assertEqual(len(self.srv.asked), asked)

    def test_a_wrong_hash_is_refused_and_nothing_is_left(self):
        name = next(iter(self.wheels))
        good = self.srv.files[name]
        self.srv.files[name] = good[:-1] + bytes([good[-1] ^ 1])
        with self.assertRaisesRegex(GP.PackError, "SHA-256"):
            self.install()
        self.assertEqual((self.state(), self.tested), ("none", []))
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])

    def test_a_file_of_another_size_is_refused(self):
        name = next(iter(self.wheels))
        good = self.srv.files[name]
        self.srv.files[name] = good + b"more"
        with self.assertRaisesRegex(GP.PackError, "more data than expected"):
            self.install()
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])
        self.srv.files[name] = good[:-10]
        with self.assertRaisesRegex(GP.PackError, "stopped early"):
            self.install()
        self.assertEqual(self.state(), "none")
        self.srv.files[name] = good                             # the part that came is kept, and only the end is asked for
        self.assertEqual(self.install(), CARD)
        self.assertEqual(self.srv.asked[-3], (name, f"bytes={len(good) - 10}-"))

    def test_a_cut_download_goes_on_where_it_stopped(self):
        names = list(self.wheels)
        self.srv.cut[names[1]] = 700
        with self.assertRaisesRegex(GP.PackError, "stopped early"):
            self.install()
        self.assertEqual(self.state(), "none")
        self.assertTrue(GP.leftover(self.root))
        self.assertFalse(self.pack.exists())
        self.srv.asked.clear()
        self.assertEqual(self.install(), CARD)
        self.assertEqual(self.srv.asked, [(names[1], "bytes=700-"), (names[2], None)])      # the first file is not asked for again
        self.assertEqual(self.state(), "installed")
        self.assertEqual(hashlib.sha256((self.pack / "nvidia/cu13/bin/x86_64/cublas64_13.dll").read_bytes()).hexdigest(),
                         hashlib.sha256(NVIDIA_WHEEL["nvidia/cu13/bin/x86_64/cublas64_13.dll"]).hexdigest())

    def test_a_server_that_ignores_the_range_starts_the_file_again(self):
        names = list(self.wheels)
        self.srv.cut[names[0]] = 100
        with self.assertRaises(GP.PackError):
            self.install()
        self.srv.no_range = True
        self.assertEqual(self.install(), CARD)
        self.assertEqual(self.state(), "installed")

    def test_leftovers_of_another_list_of_files_are_cleaned(self):
        part = self.root / GP.PART
        (part / "old").mkdir(parents=True)
        (part / "old" / "x.dll").write_bytes(b"old")
        (part / GP.DONE).write_text(json.dumps({"files": ["another"], "done": ["another"]}), "utf-8")
        self.install()
        self.assertFalse((self.pack / "old").exists())
        self.assertEqual(GP.read_mark(self.root)["dll_dirs"], ["nvidia/cu13/bin/x86_64", "torch/lib"])

    def test_cancel_stops_and_the_next_install_goes_on(self):
        stop = threading.Event()

        def seen(got, total, step):
            if step == "unpack":
                stop.set()                                      # after the first download
        with self.assertRaises(GP.Cancelled):
            self.install(progress=seen, cancel=stop)
        self.assertEqual((self.state(), self.tested), ("none", []))
        self.assertTrue(GP.leftover(self.root))
        self.assertEqual(self.install(), CARD)
        self.assertEqual(self.state(), "installed")
        stop.set()
        GP.remove(self.root)
        with self.assertRaises(GP.Cancelled):                   # cancelled before anything came: no trace
            self.install(cancel=stop)
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])

    def test_a_wheel_that_writes_outside_the_pack_is_refused(self):
        outside = self.root.parent / "evil.py"
        for bad in ("../evil.py", "../../evil.py", "/evil.py", "torch/../../evil.py", "..\\evil.py", "C:/evil.py", "C:evil.py",
                    "torch/x.py:stream", "torch//x.py", "PACK.json", "pack.json", ".download/x.whl", str(outside),
                    "PACK.json.", "x-1.0.data/purelib/PACK.json", "torch/nul.py"):
            with self.subTest(bad):
                GP.remove(self.root)
                name = next(iter(self.wheels))
                self.srv.files[name] = self.wheels[name] = wheel({"torch/ok.py": "x = 1\n", bad: "print('out')\n"})
                with mock.patch.object(GP, "FILES", self.manifest()):
                    with self.assertRaisesRegex(GP.PackError, "not allowed"):
                        self.install()
                    self.assertEqual(self.state(), "none")
                self.assertFalse(outside.exists())
                self.assertFalse((self.root / GP.PART / "torch").exists())      # not even its good files
                self.assertEqual([p.name for p in self.root.parent.iterdir()], ["Light AI"])

    def test_names_windows_would_write_somewhere_else(self):
        for bad in ("x-1.0.data/purelib/PACK.json", "x-1.0.data/platlib/DONE.json", "x-1.0.data/purelib/.download/y.whl",
                    "x-1.0.data/platlib/pack.JSON", "PACK.json.", "DONE.json ", "PACK.json. .", "torch./evil.py", "torch/x.py.", "torch/x.py ",
                    "torch/.../x.py", "NUL", "nul.txt", "torch/aux.py", "torch/COM1", "torch/lpt9.dll", "torch/Con/x.py", "torch/PRN .txt"):
            with self.assertRaises(GP.PackError, msg=bad):
                GP._target(bad)
        for good, to in (("torch/console.py", "torch/console.py"), ("nvidia/cu13/bin/nul_device.dll", "nvidia/cu13/bin/nul_device.dll"),
                         ("torch/aux_tools/com10.py", "torch/aux_tools/com10.py"), ("x-1.0.data/purelib/cuda/a.py", "cuda/a.py"),
                         ("x-1.0.data/data/Lib/site-packages/z.py", "x-1.0.data/data/Lib/site-packages/z.py"), ("torch/.hidden", "torch/.hidden"),
                         ("x-1.0.data/scripts/run.exe", None), ("torch/lib/x.lib", None)):
            self.assertEqual(GP._target(good), to, good)

    def test_not_enough_room_on_the_disk(self):
        self.free = GP.NEED_FREE - 1
        with self.assertRaisesRegex(GP.PackError, r"not enough free disk space: 8\.0 GB needed"):
            self.install()
        self.assertEqual((self.srv.asked, [p.name for p in self.root.iterdir()]), ([], ["runtime"]))
        self.free = 10**12
        with mock.patch.object(GP, "MARGIN", 10**13):           # room for all of it at the start, no longer for the next file
            with self.assertRaisesRegex(GP.PackError, "not enough free disk space"):
                self.install()
        self.assertEqual((self.srv.asked, self.state()), ([], "none"))
        name = next(iter(self.wheels))                          # and what comes out of a file is counted before it is unpacked
        (self.root / name).write_bytes(self.wheels[name])
        self.free = GP.MARGIN + len(NOISE)
        with self.assertRaisesRegex(GP.PackError, "not enough free disk space"):
            GP._unpack(self.root / name, self.root / "out", None)
        self.assertFalse((self.root / "out").exists())

    def test_the_card_test_decides_and_a_failed_one_keeps_the_files(self):
        with self.assertRaises(GP.CardError) as e:
            self.install(check_card=self.card({"ok": False, "why": GP.OLD_DRIVER, "detail": "found version 53000"}))
        self.assertEqual((str(e.exception), e.exception.detail), (GP.OLD_DRIVER, "found version 53000"))
        self.assertEqual(self.state(), "unchecked")
        self.assertEqual(GP.read_mark(self.root)["why"], GP.OLD_DRIVER)
        with mock.patch.object(GP.sys, "executable", str(self.python)), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertFalse(GP.activate(["b.py", "--device", "cuda"], self.root))
        self.assertEqual(said.getvalue(), "[WARN] graphics card pack not used: its card test has not passed\n")
        self.srv.asked.clear()
        self.assertEqual(self.install(), CARD)                  # the driver was updated: only the test runs again
        self.assertEqual((self.srv.asked, self.state(), GP.read_mark(self.root)["why"]), ([], "installed", ""))

    def test_a_python_with_another_pytorch_is_told_before_any_download(self):
        site = self.python.parent / "Lib" / "site-packages"
        (site / "torch-2.16.0.dist-info").rename(site / "torch-2.5.1.dist-info")
        with self.assertRaisesRegex(GP.PackError, "needs PyTorch 2.16.0 and this Light AI has 2.5.1"):
            self.install()
        self.assertEqual(self.srv.asked, [])

    def test_a_folder_that_cannot_take_its_name_loses_nothing(self):
        """An antivirus or OneDrive keeps a new file open: Windows then refuses to rename the folder above it."""
        real = os.replace

        def locked(src, dst):
            if str(dst).endswith(GP.FOLDER):
                raise PermissionError(5, "Access is denied", str(src))
            return real(src, dst)
        with mock.patch.object(GP.os, "replace", locked), mock.patch.object(GP, "PUT_TRIES", 3), mock.patch.object(time, "sleep") as nap:
            with self.assertRaisesRegex(GP.PackError, "keeps its files open .*nothing is downloaded again"):
                self.install()
        self.assertEqual((nap.call_count, len(self.srv.asked), self.tested), (2, 3, []))
        self.assertEqual((self.state(), GP.leftover(self.root)), ("none", True))
        self.srv.asked.clear()
        self.assertEqual(self.install(), CARD)                  # every file is found done: only the rename is left
        self.assertEqual((self.srv.asked, self.state()), ([], "installed"))
        self.assertEqual(self.tree(self.pack), [
            "PACK.json", "cuda/pathfinder/__init__.py", "cuda_pathfinder-1.10.2.dist-info/METADATA",
            "nvidia/cu13/bin/x86_64/cublas64_13.dll", "nvidia_cublas-13.4.1.3.dist-info/METADATA",
            "torch-2.16.0+cu132.dist-info/METADATA", "torch/__init__.py", "torch/lib/torch_cuda.dll"])
        self.assertFalse(GP.leftover(self.root))

    def test_the_wait_for_the_name_is_long_and_hears_cancel(self):
        self.assertGreaterEqual(GP.PUT_TRIES * 0.5, 120)
        stop, real = threading.Event(), os.replace

        def locked(src, dst):
            if str(dst).endswith(GP.FOLDER):
                stop.set()                                      # Cancel is clicked while it waits
                raise PermissionError(5, "Access is denied", str(src))
            return real(src, dst)
        with mock.patch.object(GP.os, "replace", locked), mock.patch.object(time, "sleep") as nap:
            with self.assertRaises(GP.Cancelled):
                self.install(cancel=stop)
        self.assertEqual((nap.call_count, GP.leftover(self.root)), (0, True))
        self.srv.asked.clear()
        self.assertEqual((self.install(), self.srv.asked), (CARD, []))

    def test_a_file_is_written_down_as_done_before_its_wheel_goes(self):
        real, seen = GP._write_json, []

        def write(path, data):
            if path.name == GP.DONE:
                seen.append([x.name for x in (path.parent / ".download").iterdir()])
            return real(path, data)
        with mock.patch.object(GP, "_write_json", write):
            self.install()
        self.assertEqual(seen, [[name] for name in self.wheels])

    def test_a_python_without_its_number_is_told_before_any_download(self):
        (self.root / "runtime" / "RUNTIME_ID").unlink()
        with self.assertRaisesRegex(GP.PackError, "RUNTIME_ID cannot be read"):
            self.install()
        (self.root / "runtime" / "RUNTIME_ID").write_bytes(b"\xff\xfe0\x001\x00")      # not UTF-8
        with self.assertRaisesRegex(GP.PackError, "RUNTIME_ID cannot be read"):
            self.install()
        self.assertEqual((self.srv.asked, [p.name for p in self.root.iterdir()]), ([], ["runtime"]))
        site = self.root / ".venv" / "Lib" / "site-packages" / "torch-2.16.0.dist-info"
        site.mkdir(parents=True)                                # run from the source: there is no number, and none is asked
        venv = self.root / ".venv" / "Scripts" / "python.exe"
        (self.root / "runtime" / "RUNTIME_ID").unlink()
        self.assertEqual(GP.install(self.root, venv, check_card=self.card()), CARD)
        self.assertEqual((GP.read_mark(self.root)["runtime"], GP.state(self.root, venv)), ("", "installed"))

    def test_partial_files_the_server_or_the_disk_got_wrong(self):
        name = next(iter(self.wheels))
        data, part = self.wheels[name], self.root / GP.PART / ".download" / name
        curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
        ways = [GP._open] + ([lambda req, timeout: GP._Curl(curl, req, timeout)] if curl.is_file() else [])
        for opener in ways:                                     # no part of the file is given (HTTP 416): from the start next time
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(data[:300])
            self.srv.answer[name] = "416"
            with self.assertRaisesRegex(GP.PackError, "416"):
                self.install(opener=opener)
            self.assertFalse(part.exists())
        self.srv.answer[name] = "wrong"                         # another part than the one asked for: nothing is added to ours
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(data[:300])
        with self.assertRaisesRegex(GP.PackError, "did not ask for"):
            self.install()
        self.assertEqual(part.read_bytes(), data[:300])
        self.srv.answer.clear()
        part.write_bytes(data + b"more than the whole file")    # too long to be ours: asked for again, whole
        self.srv.asked.clear()
        self.assertEqual((self.install(), self.srv.asked[0]), (CARD, (name, None)))
        GP.remove(self.root)
        part.parent.mkdir(parents=True)
        part.write_bytes(bytes([data[0] ^ 1]) + data[1:200])    # one byte changed on the disk
        with self.assertRaisesRegex(GP.PackError, "SHA-256"):
            self.install()
        self.assertFalse(part.exists())
        self.assertEqual((self.install(), self.state()), (CARD, "installed"))

    def test_a_pack_in_use_is_left_whole(self):
        """Another program holds one file (an antivirus, the bridge of a second Light AI window)."""
        self.install()
        before = self.tree(self.pack)
        with open(self.pack / "nvidia" / "cu13" / "bin" / "x86_64" / "cublas64_13.dll", "rb"):
            with self.assertRaisesRegex(GP.PackError, "close the programs that use it"):
                GP.remove(self.root)
            self.assertEqual((self.state(), self.tree(self.pack), GP.junk(self.root)), ("installed", before, False))
            (self.root / "runtime" / "RUNTIME_ID").write_text("ffffffff", "utf-8")      # stale: downloading again must not tear it up either
            with self.assertRaisesRegex(GP.PackError, "close the programs that use it"):
                self.install()
            self.assertEqual((self.state(), self.tree(self.pack)), ("stale", before))
        GP.remove(self.root)
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])

    def test_what_a_removal_left_is_seen_and_cleaned(self):
        old = self.root / GP.OLD / "torch" / "lib"
        old.mkdir(parents=True)
        (old / "x.dll").write_bytes(b"MZ")
        self.assertEqual((self.state(), GP.leftover(self.root), GP.junk(self.root), GP.present(self.root)), ("none", False, True, True))
        GP.remove(self.root)
        self.assertEqual(([p.name for p in self.root.iterdir()], GP.junk(self.root), GP.present(self.root)), (["runtime"], False, False))
        old.mkdir(parents=True)
        (old / "x.dll").write_bytes(b"MZ")
        self.assertEqual(self.install(), CARD)                  # the next install cleans it too
        self.assertFalse((self.root / GP.OLD).exists())
        (self.pack / GP.MARK).unlink()                          # a folder without its mark: no pack, and not hidden
        self.assertEqual((self.state(), GP.leftover(self.root), GP.junk(self.root)), ("none", False, True))
        GP.remove(self.root)
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])

    def test_a_link_to_another_folder_is_never_written_or_emptied(self):
        import _winapi
        other = self.root.parent / "other disk"
        for name in (GP.FOLDER, GP.PART, GP.OLD):
            with self.subTest(name):
                other.mkdir()
                (other / GP.MARK).write_text("not ours", "utf-8")
                (other / GP.DONE).write_text("not ours", "utf-8")
                _winapi.CreateJunction(str(other), str(self.root / name))
                for act in (lambda: GP.remove(self.root), self.install):
                    with self.assertRaisesRegex(GP.PackError, f"{re.escape(name)} is a link to another folder"):
                        act()
                self.assertEqual((sorted(x.name for x in other.iterdir()), (other / GP.MARK).read_text("utf-8")), ([GP.DONE, GP.MARK], "not ours"))
                self.assertEqual((self.srv.asked, self.tested), ([], []))
                os.rmdir(self.root / name)                      # the link alone
                shutil.rmtree(other)

    def test_remove(self):
        self.install()
        (self.root / GP.PART / "x").mkdir(parents=True)
        GP.remove(self.root)
        self.assertEqual(([p.name for p in self.root.iterdir()], self.state()), (["runtime"], "none"))
        GP.remove(self.root)                                    # nothing to remove is not an error


class SourceTest(Case):
    def test_only_the_two_hosts_over_https(self):
        for scheme, hosts in (("https", (self.srv.host,)), ("http", ("files.pythonhosted.org",))):
            with mock.patch.object(GP, "SCHEME", scheme), mock.patch.object(GP, "HOSTS", hosts):
                with self.assertRaisesRegex(GP.PackError, "not one the pack may come from"):
                    self.install()
        self.assertEqual(self.srv.asked, [])

    def test_a_redirect_is_not_followed(self):
        other = Server(self.wheels)
        self.addCleanup(other.close)
        name = next(iter(self.wheels))
        self.srv.moved[name] = f"http://{other.host}/{name}"
        with self.assertRaisesRegex(GP.PackError, "another address"):
            self.install()
        self.assertEqual((other.asked, self.state()), ([], "none"))

    def test_the_same_through_windows_curl(self):
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
        if not exe.is_file():
            self.skipTest("no curl.exe on this PC")
        import urllib.request
        name = next(iter(self.wheels))
        data, url = self.srv.files[name], GP.FILES[0]["url"]
        opener = lambda req, timeout: GP._Curl(exe, req, timeout)
        with opener(urllib.request.Request(url, headers={"Range": "bytes=5-"}), 10) as r:
            self.assertEqual((r.status, r.headers.get("Content-Range"), r.read()), (206, f"bytes 5-{len(data) - 1}/{len(data)}", data[5:]))
        self.srv.cut[name] = 300
        with self.assertRaises(GP.PackError):
            self.install(opener=opener)
        self.assertEqual(self.install(opener=opener), CARD)
        GP.remove(self.root)
        other = Server(self.wheels)
        self.addCleanup(other.close)
        self.srv.moved[name] = f"http://{other.host}/{name}"
        with self.assertRaisesRegex(GP.PackError, "HTTP 302"):
            self.install(opener=opener)
        self.assertEqual(other.asked, [])

    def test_curl_only_when_python_itself_cannot_connect(self):
        import socket
        import ssl
        import urllib.error
        import urllib.request
        if not (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe").is_file():
            self.skipTest("no curl.exe on this PC")
        req, made = urllib.request.Request("https://files.pythonhosted.org/x.whl"), []

        def fails(err):
            return mock.patch.object(urllib.request, "build_opener", return_value=mock.Mock(open=mock.Mock(side_effect=err)))
        with mock.patch.object(GP, "_Curl", lambda exe, r, timeout: made.append((exe.name, r.full_url, timeout)) or "curl"):
            with fails(urllib.error.URLError(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED"))) as build:
                self.assertEqual(GP._open(req, 7), "curl")      # a certificate Python does not know
            handler = build.call_args[0][0]
            self.assertTrue(issubclass(handler, urllib.request.HTTPRedirectHandler))
            self.assertIsNone(handler().redirect_request(req, None, 302, "Found", {}, "https://evil.example/x.whl"))
            with fails(ConnectionResetError()):
                self.assertEqual(GP._open(req, 7), "curl")
            self.assertEqual(made, [("curl.exe", req.full_url, 7)] * 2)
            for err, kind in ((urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")), urllib.error.URLError),      # no Internet at all
                              (urllib.error.HTTPError(req.full_url, 404, "Not Found", None, None), urllib.error.HTTPError)):
                with fails(err), self.assertRaises(kind):
                    GP._open(req, 7)
            self.assertEqual(len(made), 2)

    def test_no_server_is_said_in_plain_words(self):
        self.srv.close()
        with self.assertRaises(GP.PackError) as e:
            self.install(opener=lambda req, timeout: (_ for _ in ()).throw(ConnectionResetError()))
        self.assertIn("connection was lost", str(e.exception))
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])


class RealListTest(unittest.TestCase):
    def test_the_real_files_are_pinned(self):
        self.assertEqual((len(GP.FILES), GP.total()), (15, 2257160660))
        self.assertEqual((GP.SCHEME, GP.HOSTS), ("https", ("download-r2.pytorch.org", "files.pythonhosted.org")))
        for f in GP.FILES:
            GP._allowed(f["url"])
            self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(f["url"].endswith(("win_amd64.whl", "none-any.whl")) and f["size"] > 0, f)
        self.assertEqual(len({f["sha256"] for f in GP.FILES} | {f["url"] for f in GP.FILES}), 30)
        self.assertEqual((GP.FILES[0]["name"], GP._file(GP.FILES[0])), ("torch", "torch-2.16.0+cu132-cp312-cp312-win_amd64.whl"))
        self.assertEqual(GP.TORCH, "2.16.0")
        self.assertGreater(GP.NEED_FREE, 3 * GP.total())

    def test_what_curl_is_asked(self):
        import urllib.request
        answer = mock.Mock(stdout=io.BufferedReader(io.BytesIO(b"HTTP/1.1 200 Connection established\r\n\r\n"
                                                               b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 7-9/10\r\n\r\nabc")),
                           stderr=io.BytesIO(), poll=lambda: 0, wait=lambda: 0)
        with mock.patch.object(subprocess, "Popen", return_value=answer) as popen:
            r = GP._Curl(Path("curl.exe"), urllib.request.Request(GP.FILES[0]["url"], headers={"Range": "bytes=7-"}), 9)
        cmd = popen.call_args[0][0]
        self.assertEqual((cmd[cmd.index("--proto") + 1], cmd[-2:], cmd[cmd.index("-H") + 1]), ("=https", ["--url", GP.FILES[0]["url"]], "Range: bytes=7-"))
        self.assertFalse({"-L", "--location", "--location-trusted", "-k", "--insecure", "--proto-redir"} & set(cmd))
        self.assertEqual(popen.call_args[1]["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual((r.status, r.headers.get("Content-Range"), r.read()), (206, "bytes 7-9/10", b"abc"))

    def test_words_of_a_card_error(self):
        for text in ("RuntimeError: CUDA error: out of memory", "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 20.00 MiB",
                     "RuntimeError: cuDNN error: CUDNN_STATUS_NOT_INITIALIZED", "RuntimeError: CUDA error: CUBLAS_STATUS_ALLOC_FAILED",
                     "MATCH 3 interrupted: CUDA error: device-side assert triggered"):
            self.assertTrue(GP.card_error(text), text)
        for text in ("probe rootless ready: abc (device=cuda)", "[GPU] graphics card pack loaded (PyTorch 2.16.0+cu132)", "MATCH 1/10",
                     "STOP: MuMu is not open", "[GPU] Light V4 runs on the graphics card (NVIDIA GeForce RTX 3060).", ""):
            self.assertFalse(GP.card_error(text), text)

    def test_the_pytorch_of_the_setup_is_the_one_the_pack_is_made_for(self):
        req = (AGENT.parent / "requirements.txt").read_text("utf-8")
        self.assertIn(f"torch=={GP.TORCH}\n", req.replace("\r", ""))

    def test_the_setup_never_ships_or_deletes_the_pack(self):
        setup = AGENT.parent / "outils" / "setup"
        if not setup.is_dir():                                  # not in the Setup itself
            self.skipTest("no outils/setup here")
        iss = (setup / "lightai.iss").read_text("utf-8-sig")
        before, uninstall = iss.split("[UninstallDelete]")
        self.assertNotIn("runtime-gpu", before)
        for name in ("runtime-gpu", "runtime-gpu.part", "runtime-gpu.old"):
            self.assertIn(f'Type: filesandordirs; Name: "{{app}}\\{name}"', uninstall.split("[Code]")[0])
        build = (setup / "build_setup.py").read_text("utf-8")
        never = re.compile(re.search(r'^NEVER = re\.compile\(r"(.*)", re\.I\)', build, re.M)[1], re.I)
        for path in ("runtime-gpu/torch/__init__.py", "runtime-gpu.part/.download/torch.whl", "x/runtime-gpu/PACK.json", "runtime-gpu.old/torch/lib/a.dll"):
            self.assertTrue(never.search(path), path)
        self.assertFalse(never.search("agent/gpu_pack.py"))
        self.assertIn('"agent/gpu_pack.py"', build)
        self.assertLessEqual({"runtime-gpu/", "runtime-gpu.part/", "runtime-gpu.old/"}, set((AGENT.parent / ".gitignore").read_text("utf-8").split()))
        self.assertEqual((GP.FOLDER, GP.PART, GP.OLD), ("runtime-gpu", "runtime-gpu.part", "runtime-gpu.old"))


class StateTest(Case):
    def test_a_pack_made_for_something_else_is_stale_and_never_used(self):
        self.install()
        site = self.python.parent / "Lib" / "site-packages"
        for change, undo in (
                (lambda: (self.root / "runtime" / "RUNTIME_ID").write_text("ffffffff", "utf-8"),
                 lambda: (self.root / "runtime" / "RUNTIME_ID").write_text("0123abcd", "utf-8")),
                (lambda: (site / "torch-2.16.0.dist-info").rename(site / "torch-2.17.0.dist-info"),
                 lambda: (site / "torch-2.17.0.dist-info").rename(site / "torch-2.16.0.dist-info"))):
            change()
            self.assertEqual(self.state(), "stale")
            with mock.patch.object(GP.sys, "executable", str(self.python)), contextlib.redirect_stdout(io.StringIO()) as said:
                argv = ["b.py", "--device", "cuda"]
                self.assertFalse(GP.activate(argv, self.root))
                self.assertEqual(argv, ["b.py", "--device", "cuda"])
            self.assertEqual(said.getvalue(), "[WARN] graphics card pack not used: it was made for another Light AI\n")
            undo()
            self.assertEqual(self.state(), "installed")
        with mock.patch.object(GP, "FILES", GP.FILES[:2]):      # a newer Light AI wants other files
            self.assertEqual(self.state(), "stale")
        (self.root / "runtime" / "RUNTIME_ID").write_text("ffffffff", "utf-8")
        (self.pack / "old.dll").write_bytes(b"old")
        self.assertEqual(self.install(), CARD)                  # downloading again replaces it
        self.assertEqual((self.state(), (self.pack / "old.dll").exists()), ("installed", False))

    def test_the_number_of_the_python_the_pack_was_made_for(self):
        self.install()
        number, mark = self.root / "runtime" / "RUNTIME_ID", self.pack / GP.MARK
        made = json.loads(mark.read_text("utf-8"))
        number.write_text("  0123abcd\r\n", "utf-8")
        self.assertEqual(self.state(), "installed")
        number.write_bytes(b"\xff\xfe0\x001\x00")                 # not UTF-8: cannot be the one it was made for
        self.assertEqual(self.state(), "stale")
        number.unlink()
        self.assertEqual(self.state(), "stale")
        GP._write_json(mark, {**made, "runtime": ""})           # made for a Python without a number (run from the source)
        self.assertEqual(self.state(), "installed")
        number.write_text("0123abcd", "utf-8")                  # a Setup came since
        self.assertEqual(self.state(), "stale")
        GP._write_json(mark, {k: v for k, v in made.items() if k != "runtime"})
        self.assertEqual(self.state(), "stale")

    def test_half_a_pack_is_no_pack(self):
        (self.pack / "torch").mkdir(parents=True)
        self.assertEqual(self.state(), "none")
        for text in ("", "{", "[]", '{"torch": "2.16.0"}'):
            (self.pack / GP.MARK).write_text(text, "utf-8")
            self.assertEqual(self.state(), "none", text)
        with mock.patch.object(GP.sys, "platform", "darwin"):
            self.assertRaisesRegex(GP.PackError, "Windows only", self.install)
            self.assertEqual((self.state(), GP.nvidia()["found"]), ("none", False))

    def test_the_card_is_read_from_the_driver_tool(self):
        answer = mock.Mock(returncode=0, stdout="NVIDIA GeForce RTX 3060, 566.36\nNVIDIA GeForce RTX 3060, 566.36\n")
        with mock.patch.object(subprocess, "run", return_value=answer) as run, mock.patch.object(Path, "is_file", return_value=True):
            self.assertEqual(GP.nvidia(), {"found": True, "name": "NVIDIA GeForce RTX 3060", "driver": "566.36"})
        self.assertTrue(run.call_args[0][0][0].lower().endswith("system32\\nvidia-smi.exe"))
        with mock.patch.object(subprocess, "run", side_effect=OSError), mock.patch.object(Path, "is_file", return_value=False):
            self.assertEqual(GP.nvidia(), {"found": False, "name": "", "driver": ""})
        failed = mock.Mock(returncode=9, stdout="NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver.\n")
        with mock.patch.object(subprocess, "run", return_value=failed), mock.patch.object(Path, "is_file", lambda p: p.name == "nvidia-smi.exe"):
            self.assertEqual(GP.nvidia(), {"found": False, "name": "", "driver": ""})


class VerdictTest(unittest.TestCase):
    def test_what_the_card_test_says(self):
        good = {"torch": "2.16.0+cu132", "from_pack": True, "cuda": True, "card": "RTX 3060", "cap": [8, 6],
                "built_for": ["sm_75", "sm_80", "sm_86", "sm_90"], "same": True}
        self.assertEqual(GP._verdict(good), {"ok": True, "card": "RTX 3060", "why": "", "detail": ""})
        no = {"torch": "2.16.0+cu132", "from_pack": True, "cuda": False}
        for r, why in (
                ({**good, "same": False}, GP.WRONG),
                ({**good, "from_pack": False}, GP.NOT_LOADED),
                ({**good, "cap": [6, 1], "same": None, "error": "RuntimeError: CUDA error: no kernel image is available"}, GP.OLD_CARD),
                ({**good, "cap": [6, 1], "same": False}, GP.OLD_CARD),
                ({**good, "same": None, "error": "OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 MiB"}, GP.NO_MEMORY),
                ({**no, "error": "RuntimeError: The NVIDIA driver on your system is too old (found version 53000)."}, GP.OLD_DRIVER),
                ({**no, "error": "RuntimeError: Found no NVIDIA driver on your system."}, GP.NO_DRIVER),
                ({**no, "error": "RuntimeError: No CUDA GPUs are available"}, GP.NO_CARD),
                ({**no, "error": "AssertionError: Torch not compiled with CUDA enabled"}, GP.NOT_LOADED),
                ({"error": "OSError: [WinError 126] The specified module could not be found"}, GP.NOT_LOADED),
                ({}, GP.NOT_LOADED)):
            out = GP._verdict(r)
            self.assertEqual((out["ok"], out["why"]), (False, why), r)
            self.assertTrue(out["detail"])

    def test_the_test_runs_in_light_ais_python_and_not_here(self):
        def answer(out, code=0):
            return mock.Mock(returncode=code, communicate=mock.Mock(return_value=(out, "")))
        with tempfile.TemporaryDirectory() as td:
            good = 'noise\nCHECK={"torch": "2.16.0+cu132", "from_pack": true, "cuda": true, "card": "RTX 4070", "same": true}\n'
            with mock.patch.object(subprocess, "Popen", return_value=answer(good)) as popen:
                self.assertEqual(GP.check(Path(td), "py.exe", Path("gpu_pack.py"), {"PYTHONHOME": "x", "TCL_LIBRARY": "y", "A": "b"}),
                                 {"ok": True, "card": "RTX 4070", "why": "", "detail": ""})
            cmd, kw = popen.call_args[0][0], popen.call_args[1]
            self.assertEqual(cmd, ["py.exe", "-u", "gpu_pack.py", "--check", td])
            self.assertEqual((kw["env"].get("PYTHONHOME"), kw["env"]["A"], kw["env"]["PYTHONNOUSERSITE"]), (None, "b", "1"))
            self.assertEqual(kw["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertNotIn("torch", sys.modules.keys() - BEFORE)
            with mock.patch.object(subprocess, "Popen", return_value=answer("", 3221225477)):
                out = GP.check(Path(td), "py.exe")
            self.assertEqual((out["ok"], out["why"]), (False, GP.NOT_LOADED))
            self.assertIn("3221225477", out["detail"])
            with mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError("py.exe")):
                self.assertEqual(GP.check(Path(td), "py.exe")["why"], GP.NOT_LOADED)

    def test_cancel_and_the_time_limit_end_the_test_for_good(self):
        """A real program that never answers: it is ended and waited for, nothing of it stays behind."""
        real, made = subprocess.Popen, []

        def popen(*args, **kw):
            made.append(real(*args, **kw))
            return made[-1]
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td, mock.patch.object(subprocess, "Popen", popen):
            script = Path(td) / "slow.py"
            script.write_text("import time\ntime.sleep(120)\n", "utf-8")
            stop = threading.Event()
            threading.Thread(target=lambda: (wait(lambda: made, "the test program"), time.sleep(0.3), stop.set()), daemon=True).start()
            t = time.monotonic()
            with self.assertRaises(GP.Cancelled):
                GP.check(Path(td), sys.executable, script, cancel=stop)
            self.assertLess(time.monotonic() - t, 20)           # not the 300 s of the time limit
            self.assertIsNotNone(made[0].returncode)            # ended, and its end was read
            with mock.patch.object(GP, "CHECK_S", 0.6):
                out = GP.check(Path(td), sys.executable, script, cancel=threading.Event())
            self.assertEqual((out["ok"], out["why"], len(made)), (False, GP.TOO_SLOW, 2))
            self.assertIsNotNone(made[1].returncode)
            self.assertEqual(made[1].args[-2:], ["--check", td])

    def test_a_pack_without_pytorch_fails_the_real_test(self):
        """The real test program, in a real Python: an empty pack has no PyTorch with CUDA to show."""
        with tempfile.TemporaryDirectory() as td:
            pack = Path(td) / GP.FOLDER / "torch"
            pack.mkdir(parents=True)
            (pack / "__init__.py").write_text("raise ImportError('DLL load failed while importing _C')\n", "utf-8")
            (Path(td) / GP.FOLDER / GP.MARK).write_text(json.dumps({"dll_dirs": []}), "utf-8")
            out = GP.check(Path(td), sys.executable)
            self.assertEqual((out["ok"], out["why"]), (False, GP.NOT_LOADED))
            self.assertIn("DLL load failed", out["detail"])


def wait(done, what="the end"):
    for _ in range(400):
        if done():
            return
        time.sleep(0.01)
    raise AssertionError(f"waited too long for {what}")


class AppTest(Case):
    """The window's side: when the pack may be installed, and which sessions get the card."""

    def setUp(self):
        super().setUp()
        for name, value in (("SONDE_DIR", self.root), ("PYTHON_EXE", self.python), ("AGENT_DIR", self.root / "agent"),
                            ("BRIDGE_SCRIPT", self.root / "agent" / "no_bridge.py")):
            p = mock.patch.object(L, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(GP, "check", lambda *a, **k: self.card()(self.root, self.python))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(GP, "nvidia", lambda: {"found": True, "name": "Made-up RTX", "driver": "600.1"})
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
        return a

    def said(self, a):
        return [x["m"] for x in a._logs]

    def put(self, a):
        self.assertEqual(a.gpu_install(), {"ok": True})
        wait(lambda: not a._gpu_busy(), "the install")
        return a.gpu_state()

    def test_the_whole_way_from_the_window(self):
        a = self.app()
        first = a.gpu_state()
        self.assertEqual((first["state"], first["nvidia"], first["card"], first["on"], first["partial"]), ("none", True, "Made-up RTX", False, False))
        self.assertEqual((first["gb"], first["free_gb"], first["junk"]), (round(GP.total() / 1e9, 1), 8, False))
        now = self.put(a)
        self.assertEqual((now["state"], now["card"], now["on"], now["error"]), ("installed", CARD, False, ""))
        self.assertEqual(a._cfg["dev"], "auto")                 # downloaded is not switched on
        self.assertIn(f"[GPU] Graphics card pack installed and tested on {CARD}.", self.said(a)[-1])
        a._cfg["dev"] = "cuda"
        self.assertTrue(a.gpu_state()["on"])
        self.assertEqual(a.gpu_remove(), {"ok": True})
        self.assertEqual((a.gpu_state()["state"], a._cfg["dev"], self.saved[-1]["dev"]), ("none", "auto", "auto"))
        self.assertEqual([p.name for p in self.root.iterdir()], ["runtime"])

    def test_never_while_a_session_runs(self):
        a = self.app(dev="cuda")
        self.put(a)
        a._starting = True
        for call in (a.gpu_install, a.gpu_remove):
            self.assertEqual(call(), {"ok": False, "error": "Stop the AI first"})
        self.assertEqual((self.state(), a._cfg["dev"]), ("installed", "cuda"))
        GP.remove(self.root)
        asked = len(self.srv.asked)
        self.assertEqual(a.gpu_install(), {"ok": False, "error": "Stop the AI first"})
        self.assertEqual((len(self.srv.asked), a._gpu_busy()), (asked, False))
        a._starting, a._upd = False, {"state": "downloading"}
        self.assertEqual(a.gpu_install()["error"], "Light AI is being updated")

    def test_play_and_the_update_wait_for_the_pack(self):
        a = self.app()
        hold, seen = threading.Event(), threading.Event()

        def slow(*_a, **_k):
            seen.set()
            hold.wait(10)
            raise GP.PackError("no network")
        with mock.patch.object(GP, "install", slow):
            self.assertEqual(a.gpu_install(), {"ok": True})
            self.assertTrue(seen.wait(5))
            self.assertEqual(a.gpu_state()["state"], "installing")
            r = a.start_ai()
            self.assertFalse(r["ok"])
            self.assertIn("graphics card pack is being installed", r["error"])
            self.assertEqual(self.said(a)[-1], r["error"])
            self.assertFalse(a._running())
            self.assertEqual(a.install_update(), {"ok": False, "error": "The graphics card pack is still being installed"})
            self.assertEqual(a.gpu_remove()["error"], "The pack is being installed: cancel it first")
            self.assertEqual(a.gpu_install(), {"ok": True})     # a second click starts nothing more
            hold.set()
            wait(lambda: not a._gpu_busy(), "the install")
        self.assertEqual((a.gpu_state()["state"], a.gpu_state()["error"]), ("none", "no network"))

    def test_cancel_from_the_window_and_go_on(self):
        a = self.app()
        started = threading.Event()
        real = GP._unpack

        def slow(*args):
            started.set()
            wait(lambda: a._gpu_cancel.is_set(), "the click on Cancel")
            return real(*args)
        with mock.patch.object(GP, "_unpack", slow):
            a.gpu_install()
            self.assertTrue(started.wait(5))
            self.assertEqual(a.gpu_cancel(), {"ok": True})
            wait(lambda: not a._gpu_busy(), "the cancel")
        now = a.gpu_state()
        self.assertEqual((now["state"], now["partial"], now["error"]), ("none", True, ""))
        self.assertEqual(self.put(a)["state"], "installed")

    def test_a_card_that_fails_its_test_is_said_and_can_be_tried_again(self):
        a = self.app(dev="cuda")
        with mock.patch.object(GP, "check", lambda *_a, **_k: {"ok": False, "why": GP.OLD_DRIVER, "detail": "found 53000"}):
            now = self.put(a)
        self.assertEqual((now["state"], now["why"], now["error"]), ("unchecked", GP.OLD_DRIVER, GP.OLD_DRIVER))
        self.assertIn("found 53000", self.said(a)[-1])
        self.assertEqual(a._bridge_device(a._cfg, {"bridge": L.BRIDGE_LIGHT_V4}), "cpu")
        asked = len(self.srv.asked)
        self.assertEqual(self.put(a)["state"], "installed")
        self.assertEqual(len(self.srv.asked), asked)

    def test_without_the_pack_nothing_changes(self):
        """Before the pack existed the setting went to the bridge as it was: it still does for who has no pack."""
        v4, onnx, a = {"bridge": L.BRIDGE_LIGHT_V4}, {"bridge": L.BRIDGE_GOLEMSMASH}, self.app()
        with mock.patch.object(GP, "state", side_effect=AssertionError("not asked for: no file is read")), \
                mock.patch.object(GP, "present", side_effect=AssertionError("not asked for: no file is read")):
            for dev in ("auto", "cpu"):
                self.assertEqual(a._bridge_device({"dev": dev}, v4), dev)
        for python in (self.python, self.root / ".venv" / "Scripts" / "python.exe"):      # the Setup's Python, then one's own
            with mock.patch.object(L, "PYTHON_EXE", python):
                self.assertEqual([a._bridge_device({"dev": dev}, info) for dev in ("auto", "cuda", "cpu") for info in (v4, onnx)],
                                 ["auto", "auto", "cuda", "cuda", "cpu", "cpu"])
        self.assertEqual((a._logs, a._gpu_run["pack"]), ([], False))      # and not a word in the log
        now = self.app(dev="cuda").gpu_state()                  # a "cuda" saved by the old Auto / CUDA / CPU row
        self.assertEqual((now["state"], now["on"]), ("none", True))

    def test_the_card_only_when_asked_for_and_ready(self):
        v4, a = {"bridge": L.BRIDGE_LIGHT_V4}, self.app(dev="cuda")
        (self.root / GP.PART).mkdir()                           # a download that is not finished
        self.assertEqual(a._bridge_device(a._cfg, v4), "cpu")
        self.assertIn("not ready: playing on the processor", self.said(a)[-1])
        os.rmdir(self.root / GP.PART)
        self.put(a)
        for bridge in (L.BRIDGE_LIGHT_V4, L.BRIDGE_CR_RL, L.BRIDGE_PLANC, L.BRIDGE_BUTTERCUP):
            self.assertEqual(a._bridge_device(a._cfg, {"bridge": bridge}), "cuda", bridge)
            self.assertTrue(a._gpu_run["pack"])
        self.assertEqual(self.said(a)[-1], f"[GPU] Buttercup runs on the graphics card ({CARD}).")
        n = len(a._logs)
        self.assertEqual((a._bridge_device({"dev": "auto"}, v4), a._gpu_run["pack"], len(a._logs)), ("auto", False, n))      # installed is not asked for
        (self.root / "runtime" / "RUNTIME_ID").write_text("ffffffff", "utf-8")
        self.assertEqual((a._bridge_device(a._cfg, v4), a._gpu_run["pack"]), ("cpu", False))      # stale
        (self.root / "runtime" / "RUNTIME_ID").write_text("0123abcd", "utf-8")
        a._gpu_off = True
        self.assertEqual(a._bridge_device(a._cfg, v4), "cpu")
        self.assertIn("could not be used last time", self.said(a)[-1])
        a._online = mock.Mock()
        self.assertEqual(a.set_cfg("dev", "cuda"), {"ok": True, "value": "cuda"})      # the switch, used again
        self.assertEqual((a._gpu_off, a._bridge_device(a._cfg, v4)), (False, "cuda"))

    def test_cancel_also_ends_the_card_test(self):
        a, started = self.app(), threading.Event()

        def slow(root, python, script, env, cancel):
            started.set()
            wait(cancel.is_set, "the click on Cancel")
            raise GP.Cancelled("cancelled")
        with mock.patch.object(GP, "check", slow):
            a.gpu_install()
            self.assertTrue(started.wait(5))
            self.assertEqual((a.gpu_state()["state"], a.gpu_state()["step"]), ("installing", "check"))
            self.assertFalse(a.start_ai()["ok"])                # PLAY still waits: Cancel has to work here
            self.assertEqual(a.gpu_cancel(), {"ok": True})
            wait(lambda: not a._gpu_busy(), "the cancel")
        now = a.gpu_state()
        self.assertEqual((now["state"], now["error"], now["why"]), ("unchecked", "", ""))
        self.assertEqual(self.said(a)[-1], "[GPU] The card test was stopped. Press Try again to run it.")
        asked = len(self.srv.asked)
        self.assertEqual((self.put(a)["state"], len(self.srv.asked)), ("installed", asked))

    def test_what_is_left_of_a_pack_can_be_removed_from_the_window(self):
        a = self.app()
        (self.root / GP.OLD / "torch").mkdir(parents=True)
        now = a.gpu_state()
        self.assertEqual((now["state"], now["partial"], now["junk"]), ("none", False, True))
        self.assertEqual(a.gpu_remove(), {"ok": True})
        self.assertEqual((a.gpu_state()["junk"], [p.name for p in self.root.iterdir()]), (False, ["runtime"]))
        self.put(a)
        with open(self.pack / "torch" / "__init__.py", "rb"):   # in use somewhere else: refused, and the pack stays a pack
            r = a.gpu_remove()
            self.assertFalse(r["ok"])
            self.assertIn("close the programs that use it", r["error"])
            self.assertEqual(a.gpu_state()["state"], "installed")

    def test_onnx_models_stay_on_the_processor_and_the_log_says_it_once(self):
        a = self.app(dev="cuda")
        self.put(a)
        for bridge, name in ((L.BRIDGE_GOLEMSMASH, "GolemSmash"), (L.BRIDGE_CRYPTONITE, "CRYPtonite"), (L.BRIDGE_MASTERMIND, "Mastermind"),
                             (L.BRIDGE_SFNET, "SF-Net")):
            n = len(a._logs)
            with mock.patch.dict(os.environ):
                os.environ.pop("LIGHT_MASTERMIND_ORT", None)
                self.assertEqual(a._bridge_device(a._cfg, {"bridge": bridge}), "cpu", bridge)
            self.assertEqual(self.said(a)[n:], [f"[GPU] {name} runs on the processor: the graphics card is not used for this model."])
        with mock.patch.dict(os.environ, LIGHT_MASTERMIND_ORT="0"):         # its fast mode switched off by hand: plain PyTorch
            self.assertEqual(a._bridge_device(a._cfg, {"bridge": L.BRIDGE_MASTERMIND}), "cuda")
        self.assertEqual(set(A.BRIDGES) - {L.BRIDGE_ALL} - A.CARD_BRIDGES,
                         {L.BRIDGE_GOLEMSMASH, L.BRIDGE_CRYPTONITE, L.BRIDGE_MASTERMIND, L.BRIDGE_SFNET})

    def test_check_setup_speaks_of_the_pack_only_when_there_is_one(self):
        self.assertEqual(SC.card_items(self.root, self.python, {"dev": "auto"}), [])
        a = self.app()
        self.put(a)
        on, off = (SC.card_items(self.root, self.python, {"dev": d})[0] for d in ("cuda", "auto"))
        self.assertEqual((on["ok"], on["detail"], off["detail"]), (True, f"{CARD} \u00b7 used by the PyTorch models",
                                                                   f"{CARD} \u00b7 switched off, the AI plays on the processor"))
        (self.root / "runtime" / "RUNTIME_ID").write_text("ffffffff", "utf-8")
        stale = SC.card_items(self.root, self.python, {"dev": "cuda"})[0]
        self.assertEqual((stale["ok"], bool(stale["fix"])), (None, True))


class SessionTest(WindowCase):
    """PLAY with the card switched on. The bridge is played by the test: nothing is started on this PC."""

    def setUp(self):
        super().setUp()
        self.cmds, self.procs = [], []
        site = self.dir / "runtime" / "Lib" / "site-packages" / "torch-2.16.0.dist-info"
        site.mkdir(parents=True)
        python = self.dir / "runtime" / "python.exe"
        python.write_bytes(b"")
        for name, value in (("SONDE_DIR", self.dir), ("PYTHON_EXE", python), ("BRIDGE_SCRIPT", self.dir / "no_bridge.py")):
            p = mock.patch.object(L, name, value)
            p.start()
            self.addCleanup(p.stop)

        def popen(cmd, **_k):                                   # stays in place to the end: a second start is also ours
            self.cmds.append(list(cmd))
            return self.procs.pop(0)
        p = mock.patch.object(A.subprocess, "Popen", popen)
        p.start()
        self.addCleanup(p.stop)
        (self.dir / GP.FOLDER).mkdir()
        GP._write_json(self.dir / GP.FOLDER / GP.MARK, {"torch": "2.16.0", "runtime": "", "files": GP._shas(), "dll_dirs": [],
                                                        "checked": True, "card": CARD})

    def session(self, *procs, **cfg):
        a = self.app("a.pt", **{"dev": "cuda", **cfg})
        a._tag_new_runs = lambda: None
        a._end_bridge = lambda p: p.done.set()
        self.procs[:] = procs
        self.assertTrue(a.start_ai()["ok"])
        wait(lambda: not self.procs and not a._running() and a._ai_proc is None, "the session")
        time.sleep(0.05)                                        # a new start would have come by now
        wait(lambda: not a._running(), "the session")
        return a

    def device(self, i):
        return self.cmds[i][self.cmds[i].index("--device") + 1]

    def test_the_command_of_the_bridge(self):
        self.session(Proc(["[GPU] graphics card pack loaded (PyTorch 2.16.0+cu132)"]))
        self.assertEqual((len(self.cmds), self.device(0)), (1, "cuda"))
        for cfg in ({"dev": "auto"}, {"dev": "cpu"}):           # not asked for: the setting goes as it is, as it always did
            self.cmds.clear()
            self.session(Proc(), **cfg)
            self.assertEqual((len(self.cmds), self.device(0)), (1, cfg["dev"]), cfg)
        (self.dir / GP.FOLDER / GP.MARK).unlink()               # files of a pack, but no pack
        self.cmds.clear()
        self.session(Proc())
        self.assertEqual(self.device(0), "cpu")
        os.rmdir(self.dir / GP.FOLDER)                          # nothing at all: "cuda" is the player's own business, as before
        self.cmds.clear()
        a = self.session(Proc(["[WARN] CUDA requested but PyTorch has no CUDA support -> falling back to cpu", "CRASH: x"], code=1))
        self.assertEqual((len(self.cmds), self.device(0), a._gpu_off), (1, "cuda", False))

    def test_a_pack_that_breaks_the_bridge_starts_the_session_again_on_the_processor(self):
        for first in (Proc(["[WARN] graphics card pack could not be loaded (OSError: x) -> this session must start again on the processor"],
                           code=GP.RESTART_ON_CPU),
                      Proc([], code=3221225477)):               # a library that crashes as it loads says nothing
            self.cmds.clear()
            a = self.session(first, Proc(["MATCH 1/10"]))
            self.assertEqual((len(self.cmds), self.device(0), self.device(1)), (2, "cuda", "cpu"))
            said = [x["m"] for x in a._logs]
            self.assertIn("[GPU] The graphics card could not be used: the AI starts again on the processor.", said)
            self.assertIn("could not be used last time", "".join(said))
            self.assertTrue(a._gpu_off)
            self.cmds.clear()
            self.session(Proc())                                # a new window tries the card again, this one would not
            self.assertEqual(self.device(0), "cuda")

    def test_never_a_third_start(self):
        self.session(Proc([], code=GP.RESTART_ON_CPU), Proc([], code=GP.RESTART_ON_CPU))
        self.assertEqual([self.device(i) for i in range(len(self.cmds))], ["cuda", "cpu"])
        a = self.app("a.pt", dev="cuda")                        # even if the second one were given the pack again
        a._tag_new_runs, a._end_bridge = (lambda: None), (lambda p: p.done.set())
        a._cancel_start = False
        self.cmds.clear()
        self.procs[:] = [Proc([], code=GP.RESTART_ON_CPU)]
        threading.Thread(target=lambda: a._start_ai(again=True), daemon=True).start()
        wait(lambda: not self.procs and not a._running() and a._ai_proc is None, "the session")
        time.sleep(0.05)
        self.assertEqual(([self.device(i) for i in range(len(self.cmds))], a._gpu_off), (["cuda"], False))

    def test_an_ordinary_end_starts_nothing_again(self):
        loaded = "[GPU] graphics card pack loaded (PyTorch 2.16.0+cu132)"
        for proc in (Proc([loaded, "STOP: MuMu is not open"], code=2),
                     Proc(["[WARN] graphics card pack could not be loaded (ImportError: x) -> playing on the processor", "probe rootless ready: x (device=cpu)"], code=1),
                     Proc(["probe rootless ready: x (device=cuda)"], code=1),
                     Proc([loaded], code=0)):
            self.cmds.clear()
            a = self.session(proc)
            self.assertEqual((len(self.cmds), a._gpu_off), (1, False))
        self.cmds.clear()
        a, proc = self.app("a.pt", dev="cuda"), Proc(hold=True)
        a._tag_new_runs = lambda: None
        a._end_bridge = lambda p: (setattr(p, "code", 1), p.done.set())
        self.procs[:] = [proc]
        a.start_ai()
        wait(lambda: a._ai_proc is proc, "the bridge")
        a.stop_ai()                                             # STOP by the player, whatever the bridge answers
        wait(lambda: not a._running() and a._ai_proc is None, "the stop")
        time.sleep(0.05)
        self.assertEqual((len(self.cmds), a._gpu_off), (1, False))

    def test_a_session_that_played_is_never_started_again(self):
        """Hours later, any error: a new start would play the matches, and spend the gems, a second time."""
        for lines, code in ((["[WARN] graphics card pack not used: it was made for another Light AI", "MATCH 1/10", "AI side = 0",
                              "MATCH 7/10", "STOP: MuMu is not open"], 2),
                            (["MATCH 1/10", "AI side = 0"], 3221225477),          # nothing said about the pack, then a crash
                            (["MATCH 1/10"], GP.RESTART_ON_CPU)):
            self.cmds.clear()
            a = self.app("a.pt", dev="cuda")
            a._tag_new_runs, a._end_bridge = (lambda: None), (lambda p: p.done.set())
            self.procs[:] = [Proc(lines, code=code), Proc(["MATCH 1/10"])]
            self.assertTrue(a.start_ai()["ok"])
            wait(lambda: len(self.procs) == 1 and not a._running() and a._ai_proc is None, "the session")
            time.sleep(0.2)                                     # a new start would have come by now
            self.assertEqual((len(self.cmds), len(self.procs), a._session_no, a._gpu_off), (1, 1, 1, False), lines)

    def test_a_card_that_fails_after_it_loaded_is_not_tried_at_every_play(self):
        loaded = "[GPU] graphics card pack loaded (PyTorch 2.16.0+cu132)"
        for lines, code in (([loaded, "MATCH 1/10", "AI side = 0", "MATCH 1 interrupted: CUDA out of memory. Tried to allocate 20.00 MiB",
                              "CRASH: the bridge stopped on an error"], 1),
                            ([loaded, "MATCH 1/10", "[WARN] the graphics card failed (RuntimeError: x) -> the AI goes on with the processor"], 0),
                            ([loaded, "[WARN] the graphics card could not be used (OutOfMemoryError: x) -> playing on the processor", "MATCH 1/10"], 0)):
            self.cmds.clear()
            a = self.session(Proc(lines, code=code))
            said = [x["m"] for x in a._logs]
            self.assertEqual((len(self.cmds), a._gpu_off), (1, True), lines)
            self.assertEqual(len([m for m in said if m.startswith("[GPU] The graphics card failed in this session")]), 1)
            self.procs[:] = [Proc()]                            # the next PLAY of the same window
            self.assertTrue(a.start_ai()["ok"])
            wait(lambda: not self.procs and not a._running() and a._ai_proc is None, "the session")
            self.assertEqual((len(self.cmds), self.device(1)), (2, "cpu"))
            self.assertIn("could not be used last time", "".join(x["m"] for x in a._logs))

    def test_stop_around_the_new_start_is_kept(self):
        a = self.app("a.pt", dev="cuda")
        a._end_bridge = lambda p: p.done.set()
        a._tag_new_runs = lambda: a._session_no == 1 and a._ai_proc is None and a.stop_ai()      # STOP lands as the first bridge has just ended
        self.procs[:] = [Proc([], code=GP.RESTART_ON_CPU), Proc(["MATCH 1/10"])]
        self.assertTrue(a.start_ai()["ok"])
        wait(lambda: len(self.procs) == 1 and not a._running(), "the first bridge")
        time.sleep(0.2)
        self.assertEqual((len(self.cmds), a._running(), a._session_no), (1, False, 1))
        a = self.app("a.pt", dev="cuda")                        # and a STOP that lands just after the new start was decided
        a._tag_new_runs, a._end_bridge = (lambda: None), (lambda p: p.done.set())
        a._by_user = a._cancel_start = True
        self.cmds.clear()
        self.procs.clear()
        self.assertTrue(a._start_ai(again=True)["ok"])
        wait(lambda: not a._running(), "the new start")
        self.assertEqual((self.cmds, a._by_user), ([], True))
        self.assertIn("Stopped before the AI started.", [x["m"] for x in a._logs])
        self.procs[:] = [Proc()]                                # an ordinary PLAY forgets that STOP
        self.assertTrue(a.start_ai()["ok"])
        wait(lambda: not self.procs and not a._running() and a._ai_proc is None, "the session")
        self.assertEqual(len(self.cmds), 1)


class PhoneTest(PhoneCase):
    def test_a_phone_can_neither_download_nor_remove_the_pack(self):
        for name in ("gpu_state", "gpu_install", "gpu_cancel", "gpu_remove"):
            self.assertTrue(callable(getattr(A.Api, name)), name)
            self.assertNotIn(name, P.READ | P.ACT)
            self.assertEqual(self.ask("POST", "/api/" + name, [])[0], 404, name)
        self.assertNotIn("dev", P.PHONE_MAY_SET)                # nor switch the card on
        self.assertEqual(json.loads(self.ask("POST", "/api/set_cfg", ["dev", "cuda"])[1]), {"ok": False})
        self.assertEqual(self.api.done, [])
        ui = AGENT / "ui"
        self.assertNotIn("gpu_", (ui / "phone.js").read_text("utf-8"))
        html = (ui / "index.html").read_text("utf-8")
        self.assertIn('<div class="tg pconly" id="gpu-row" hidden>', html)      # not shown in 1.6.5, and then nothing is asked
        self.assertIn('if($("gpu-row").hidden)return;', html)
        self.assertIn(".tg[hidden]{display:none}", html)
        self.assertIn(".phone .pconly{display:none}", (ui / "phone.css").read_text("utf-8"))
        self.assertIn('if(root.classList.contains("phone"))return;const g=await call("gpu_state")', html)
        self.assertNotIn('id="dml-row" hidden', html)           # the row for every brand stays


class PageTest(unittest.TestCase):
    HTML = (AGENT / "ui" / "index.html").read_text("utf-8")

    def test_the_row_of_the_page(self):
        self.assertNotIn('data-segk="dev"', self.HTML)          # the old Auto / CUDA / CPU choice did nothing on its own
        for part in ('id="gpu-desc"', 'id="gpu-btn" hidden', 'id="gpu-sw" aria-checked="false" aria-label="Use the graphics card" hidden',
                     'id="gpu-rm" class="lnk" hidden', 'data-cat="ai"', 'if(k==="ai")loadGpu()'):
            self.assertIn(part, self.HTML)
        calls = set(re.findall(r'call\("(gpu_\w+)"', self.HTML))
        self.assertEqual(calls, {"gpu_state", "gpu_install", "gpu_cancel", "gpu_remove"})
        self.assertIn('await setCfg("dev",S.cfg.dev==="cuda"?"auto":"cuda")', self.HTML)
        self.assertIn('$("gpu-sw").hidden=st!=="installed"&&!g.on;', self.HTML)      # an old "cuda" can be switched off without any pack
        self.assertIn('$("gpu-rm").hidden=busy||(st==="none"&&!g.partial&&!g.junk)', self.HTML)      # what is left of a pack can be removed
        self.assertEqual(A.DEFAULT_CFG["dev"], "auto")

    def test_what_the_card_test_says_is_translated(self):
        for code in A.LANGS[1:]:
            path = AGENT / "ui" / "lang" / f"{code}.js"
            raw = path.read_text("utf-8")
            lang = json.loads(raw[raw.index("= {") + 2:].rstrip().rstrip(";"))
            said = (GP.NO_DRIVER, GP.OLD_DRIVER, GP.OLD_CARD, GP.NO_MEMORY, GP.NO_CARD, GP.NOT_LOADED, GP.WRONG, GP.TOO_SLOW)
            self.assertEqual([s for s in said if s not in lang["text"]], [], code)      # the page shows them as they are


BEFORE = set(sys.modules)

FAKE_BASE = "WHERE = 'light'\n__version__ = '2.16.0'\n"
PROBE = """
import json, os, site, sys
sys.path.insert(0, {agent!r})
sys.path.insert(0, {base!r})
import gpu_pack
path, paths = os.environ["PATH"], list(sys.path)
argv = ["light_bridge.py", "--serial", "x", "--device", "cuda"]
used = gpu_pack.activate(argv, {root!r})
import torch
print("OUT=" + json.dumps({{"used": used, "where": torch.WHERE, "argv": argv, "first": sys.path[0], "same_paths": sys.path == paths,
      "same_path": os.environ["PATH"] == path, "path": os.environ["PATH"][:400], "site": site.getsitepackages()}}))
"""


class ActivateTest(unittest.TestCase):
    """What the bridge does first. Each try runs in its own Python: a PyTorch that was imported stays imported."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pack = self.root / GP.FOLDER
        (self.pack / "torch" / "lib").mkdir(parents=True)
        (self.pack / "nvidia" / "cu13" / "bin").mkdir(parents=True)
        (self.pack / "torch" / "__init__.py").write_text(TORCH_WHEEL["torch/__init__.py"], "utf-8")
        (self.root / "base" / "torch").mkdir(parents=True)
        (self.root / "base" / "torch" / "__init__.py").write_text(FAKE_BASE, "utf-8")
        self.mark(checked=True)

    def mark(self, **more):
        GP._write_json(self.pack / GP.MARK, {"torch": GP.runtime_torch(sys.executable), "runtime": "", "files": GP._shas(),
                                             "dll_dirs": ["torch/lib", "nvidia/cu13/bin", "gone", "../outside"], **more})

    def run_bridge(self):
        code = PROBE.format(agent=str(AGENT), base=str(self.root / "base"), root=str(self.root))
        p = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=60,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = next((json.loads(x[4:]) for x in p.stdout.splitlines() if x.startswith("OUT=")), None)
        return p, out

    def test_nothing_without_device_cuda(self):
        with mock.patch.object(GP, "state", side_effect=AssertionError("no file may be read")):
            for argv in ([], ["b.py"], ["b.py", "--device", "cpu"], ["b.py", "--device", "auto"], ["b.py", "--device"],
                         ["b.py", "--device=cpu"], ["b.py", "--checkpoint", "cuda"], ["b.py", "cuda"]):
                before = list(argv)
                self.assertFalse(GP.activate(argv, self.root))
                self.assertEqual(argv, before)
        self.assertEqual([GP._device_at(a) for a in (["--device", "cuda"], ["--device=cuda:0"], ["--device", "CUDA"])], [1, 0, 1])

    def test_nothing_without_a_complete_pack(self):
        path, paths = os.environ.get("PATH"), list(sys.path)
        for change, why in ((lambda: self.mark(checked=False), "[WARN] graphics card pack not used: its card test has not passed\n"),
                            (lambda: self.mark(checked=True, torch="0.0.1"), "[WARN] graphics card pack not used: it was made for another Light AI\n"),
                            (lambda: (self.pack / GP.MARK).unlink(), "[WARN] graphics card pack not used: it is not complete\n"),
                            (lambda: shutil.rmtree(self.pack), "")):      # no pack at all: not a word, as before the pack existed
            change()
            argv, said = ["b.py", "--device", "cuda"], io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertFalse(GP.activate(argv, self.root))
            self.assertEqual((argv, os.environ.get("PATH"), sys.path), (["b.py", "--device", "cuda"], path, paths))
            self.assertEqual(said.getvalue(), why)
        self.assertNotIn("torch", sys.modules.keys() - BEFORE)

    def test_the_packs_pytorch_comes_first(self):
        if not GP.runtime_torch(sys.executable):
            self.skipTest("this Python has no PyTorch to stand for Light AI's own")
        p, out = self.run_bridge()
        self.assertEqual((p.returncode, out["used"], out["where"], out["argv"][-1]), (0, True, "pack", "cuda"), p.stderr)
        self.assertEqual(out["first"], str(self.pack))
        dirs = out["path"].split(os.pathsep)[:2]
        self.assertEqual(dirs, [str(self.pack / "torch" / "lib"), str(self.pack / "nvidia" / "cu13" / "bin")])
        self.assertIn(str(self.pack), out["site"])
        self.assertIn("[GPU] graphics card pack loaded (PyTorch 2.16.0+cu132)", p.stdout)

    def test_a_pytorch_that_does_not_load_falls_back_to_the_processor(self):
        if not GP.runtime_torch(sys.executable):
            self.skipTest("this Python has no PyTorch to stand for Light AI's own")
        (self.pack / "torch" / "__init__.py").write_text(
            "import torch.version\nraise OSError('[WinError 126] The specified module could not be found')\n", "utf-8")
        (self.pack / "torch" / "version.py").write_text("cuda = '13.2'\n", "utf-8")
        p, out = self.run_bridge()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((out["used"], out["where"], out["argv"][-2:]), (False, "light", ["--device", "cpu"]))
        self.assertTrue(out["same_paths"] and out["same_path"])
        self.assertNotIn(str(self.pack), out["site"])
        warn = [x for x in p.stdout.splitlines() if x.startswith("[WARN]")]
        self.assertEqual(len(warn), 1)
        self.assertRegex(warn[0], r"graphics card pack could not be loaded \(OSError: .*WinError 126.*\) -> playing on the processor")

    def test_a_pack_that_lost_its_pytorch_keeps_the_one_of_light_ai(self):
        if not GP.runtime_torch(sys.executable):
            self.skipTest("this Python has no PyTorch to stand for Light AI's own")
        shutil.rmtree(self.pack / "torch")
        p, out = self.run_bridge()
        self.assertEqual((p.returncode, out["used"], out["where"], out["argv"][-1]), (0, False, "light", "cpu"), p.stderr)
        self.assertTrue(out["same_paths"] and out["same_path"])
        self.assertEqual(p.stdout.count("[WARN] graphics card pack could not be loaded (its PyTorch is missing) -> playing on the processor"), 1)

    def test_a_pack_that_is_half_loaded_asks_for_a_new_start(self):
        """A library of the pack stays in the process: Light AI's own PyTorch cannot be loaded beside it safely."""
        lib = Path(sys.base_prefix) / "DLLs" / "sqlite3.dll"
        if not lib.is_file() or not GP.runtime_torch(sys.executable):
            self.skipTest("no spare library to load on this Python")
        shutil.copy2(lib, self.pack / "torch" / "lib" / "torch_made_up.dll")
        (self.pack / "torch" / "__init__.py").write_text(
            "import ctypes, os\nctypes.WinDLL(os.path.join(os.path.dirname(__file__), 'lib', 'torch_made_up.dll'))\n"
            "raise OSError('Error loading torch_cuda.dll or one of its dependencies')\n", "utf-8")
        p, out = self.run_bridge()
        self.assertEqual((p.returncode, out), (GP.RESTART_ON_CPU, None), p.stderr)
        self.assertRegex(p.stdout, r"\[WARN\] graphics card pack could not be loaded .* must start again on the processor")

    def test_a_loaded_library_is_seen(self):
        lib = Path(sys.base_prefix) / "DLLs" / "sqlite3.dll"
        if not lib.is_file():
            self.skipTest("no spare library to load on this Python")
        self.assertFalse(GP._loaded_from(self.pack))
        there = self.pack / "nvidia" / "cu13" / "bin" / "made_up.dll"
        shutil.copy2(lib, there)
        handle = ctypes.WinDLL(str(there))
        try:
            self.assertTrue(GP._loaded_from(self.pack))
            self.assertFalse(GP._loaded_from(self.root / "base"))
        finally:
            free = ctypes.WinDLL("kernel32").FreeLibrary
            free.argtypes = [ctypes.c_void_p]
            free(handle._handle)

    def test_the_bridge_asks_before_anything_imports_pytorch(self):
        src = (AGENT / "light_bridge.py").read_text("utf-8")
        at = src.index("gpu_pack.activate(sys.argv)")
        self.assertLess(src.index("import cpu_threads"), at)     # it sets how PyTorch's threads wait
        head = src[:at]
        self.assertNotRegex(head, r"(?m)^\s*(import|from) (torch|numpy|gem_guard|native_runner)")
        for name in ("cpu_threads.py", "gpu_pack.py"):           # what is imported before it brings no PyTorch with it
            top = [x for x in (AGENT / name).read_text("utf-8").splitlines() if re.match(r"(import|from) ", x)]
            self.assertFalse([x for x in top if re.search(r"\b(torch|numpy|urllib|subprocess|zipfile|hashlib|model_catalog)\b", x)], name)

    def test_the_bridge_tries_the_card_before_any_battle_and_leaves_it_when_it_fails(self):
        import ast
        src = (AGENT / "light_bridge.py").read_text("utf-8")
        self.assertRegex(src, r"(?s)    try:\n        loaded = _load_model\(args\.checkpoint, args\.device\)\n        if str\(args\.device\)\.startswith\(\"cuda\"\):\n"
                              r"            _warm_up_card\(args\.device\)\n    except Exception as error:\n        if not str\(args\.device\)\.startswith\(\"cuda\"\):\n"
                              r"            raise\n.{0,400}args\.device = \"cpu\"\n        loaded = _load_model\(args\.checkpoint, args\.device\)")
        self.assertRegex(src, r"(?s)failures \+= 1\n\s+if _card_failed\(args\.device, .{0,500}"
                              r"\[WARN\] the graphics card failed .{0,200}args\.device = \"cpu\"\n\s+loaded = _load_model\(args\.checkpoint, args\.device\)")
        warm = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_warm_up_card")
        space: dict = {}
        exec(compile(ast.Module([warm], []), "light_bridge.py", "exec"), space)
        torch = mock.MagicMock()                                # a made-up PyTorch: what is asked of the card, and that a failure is not hidden
        with mock.patch.dict(sys.modules, {"torch": torch}):
            space["_warm_up_card"]("cuda")
            self.assertTrue(torch.nn.functional.conv2d.called and torch.nn.LSTM.called and torch.cuda.synchronize.called)
            self.assertTrue(all(c.kwargs.get("device") == "cuda" for c in torch.rand.call_args_list) and torch.rand.call_count >= 5)
            torch.nn.functional.conv2d.side_effect = RuntimeError("CUDA out of memory")
            with self.assertRaisesRegex(RuntimeError, "out of memory"):
                space["_warm_up_card"]("cuda")


if __name__ == "__main__":
    unittest.main()
