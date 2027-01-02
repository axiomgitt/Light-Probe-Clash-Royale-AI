"""Updates, settings file and sharing switch. No network: GitHub's answers are made here."""
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import light_app as A
import light_launcher as L
import model_catalog as MC
import telemetry_uploader
import updater as UP

DATA = b"MZ this is a setup"
SHA = hashlib.sha256(DATA).hexdigest()


def asset(name, **more):
    return {"name": name, "size": len(DATA), "digest": "sha256:" + SHA,
            "browser_download_url": UP.DOWNLOADS + "v1.7.0/" + name, **more}


def release(*assets, **more):
    return {"tag_name": "v1.7.0", "body": "## New\n- **fast** [link](http://x)", "assets": list(assets), **more}


FULL, SMALL = "LightAI-Setup-1.7.0.exe", "LightAI-Update-1.7.0-0123abcd.exe"


class Resp(io.BytesIO):
    status, headers = 200, {}


class PickTest(unittest.TestCase):
    def test_versions(self):
        for tag, cur, want in (("v1.7.0", "1.6.0", True), ("v1.10.0", "1.9.9", True), ("v1.6.0", "1.6.0", False),
                               ("v1.5.4", "1.6.0", False), ("nightly", "1.6.0", False), ("v1.7", "1.6.0", False)):
            self.assertEqual(UP.pick(release(tag_name=tag), cur, "") is not None, want, tag)
        for r in ({}, [], None, release(draft=True), release(prerelease=True)):
            self.assertIsNone(UP.pick(r, "1.6.0", ""))

    def test_small_update_only_for_the_same_python(self):
        r = release(asset(FULL), asset(SMALL))
        self.assertEqual(UP.pick(r, "1.6.0", "0123abcd")["asset"]["file"], SMALL)
        self.assertEqual(UP.pick(r, "1.6.0", "ffffffff")["asset"]["file"], FULL)
        self.assertEqual(UP.pick(r, "1.6.0", "")["asset"]["file"], FULL)
        self.assertEqual(UP.pick(r, "1.6.0", "")["notes"], "New\n- fast link")

    def test_a_file_that_cannot_be_checked_is_never_run(self):
        for bad in (asset(FULL, digest=None), asset(FULL, digest="md5:1"), asset(FULL, size=0), asset(FULL, size="9"),
                    asset(FULL, browser_download_url="https://evil.example/" + FULL),
                    asset(FULL, browser_download_url=UP.DOWNLOADS + "../../x/" + FULL),
                    asset(FULL, browser_download_url=UP.DOWNLOADS + "v1.7.0/other.exe"),
                    asset("LightAI-Setup-1.6.9.exe"), asset("LightAI.exe"), asset("x/../" + FULL)):
            self.assertIsNone(UP.pick(release(bad), "1.6.0", "")["asset"], bad)

    def test_a_renamed_repository_still_updates(self):
        # 2027-01-02: the repository got a new name, and GitHub gives the files under the name of the day
        self.assertEqual(UP.REPO, "axiomgitt/LightAI")
        for repo in ("axiomgitt/LightAI", "axiomgitt/Light-Probe-Clash-Royale-AI", "axiomgitt/Another.Name_3"):
            url = f"https://github.com/{repo}/releases/download/v1.7.0/{FULL}"
            self.assertEqual(UP.pick(release(asset(FULL, browser_download_url=url)), "1.6.0", "")["asset"]["url"], url, repo)
        for url in (f"https://github.com/someone-else/LightAI/releases/download/v1.7.0/{FULL}",
                    f"https://github.com/axiomgitt.evil.example/LightAI/releases/download/v1.7.0/{FULL}",
                    f"https://github.com.evil.example/axiomgitt/LightAI/releases/download/v1.7.0/{FULL}",
                    f"http://github.com/axiomgitt/LightAI/releases/download/v1.7.0/{FULL}",
                    f"https://github.com/axiomgitt/../releases/download/v1.7.0/{FULL}",
                    f"https://github.com/axiomgitt/LightAI/releases/download/v1.7.0/x/{FULL}",
                    f"https://github.com/axiomgitt/LightAI/releases/download/v1.7.0/?x=/{FULL}",
                    f"https://github.com/axiomgitt/LightAI/raw/main/{FULL}"):
            self.assertIsNone(UP.pick(release(asset(FULL, browser_download_url=url)), "1.6.0", "")["asset"], url)
        self.assertTrue(UP.LATEST.startswith("https://api.github.com/repos/axiomgitt/LightAI/"))

    def test_download_checks_the_file(self):
        with tempfile.TemporaryDirectory() as td:
            a = UP.pick(release(asset(FULL)), "1.6.0", "")["asset"]
            (Path(td) / "LightAI-Setup-1.6.5.exe").write_bytes(b"old")
            p = UP.download(a, Path(td), opener=lambda *_a, **_k: Resp(DATA))
            self.assertEqual((p.name, p.read_bytes()), (FULL, DATA))
            self.assertEqual([x.name for x in Path(td).glob("*.exe")], [FULL])
            for wrong in (DATA[:-1] + b"X", DATA + b"X", DATA[:-1]):
                with self.assertRaises(MC.DownloadError):
                    UP.download(a, Path(td), opener=lambda *_a, w=wrong, **_k: Resp(w))
                self.assertEqual(list(Path(td).glob("*.exe")), [])

    def test_check_reads_the_runtime_of_the_folder(self):
        with tempfile.TemporaryDirectory() as td:
            rt = Path(td) / "runtime"
            rt.mkdir()
            (rt / "RUNTIME_ID").write_text("0123abcd\n")
            self.assertEqual(UP.runtime_id(Path(td)), "")          # no python.exe: the full Setup is needed
            (rt / "python.exe").write_bytes(b"")
            answer = json.dumps(release(asset(FULL), asset(SMALL))).encode()
            self.assertEqual(UP.check("1.6.0", Path(td), lambda *_a, **_k: Resp(answer))["asset"]["file"], SMALL)

    def test_check_asks_under_the_former_name_when_the_new_one_is_not_found(self):
        import urllib.error
        answer = json.dumps(release(asset(FULL))).encode()
        asked = []

        def github(known, code=404):
            def opener(req, timeout=0):
                asked.append(req.full_url)
                if not any(f"/repos/{name}/" in req.full_url for name in known):
                    raise urllib.error.HTTPError(req.full_url, code, "Not Found", None, None)
                return Resp(answer)
            return opener
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(UP.LATEST, f"https://api.github.com/repos/{UP.REPO}/releases/latest")
            self.assertEqual(UP.check("1.6.0", root, github([UP.REPO]))["asset"]["file"], FULL)
            self.assertEqual(asked, [UP.LATEST])                    # found at once: nothing else is asked
            asked.clear()
            self.assertEqual(UP.FORMER, ("axiomgitt/Light-Probe-Clash-Royale-AI",))
            self.assertEqual(UP.check("1.6.0", root, github(UP.FORMER))["asset"]["file"], FULL)
            self.assertEqual(asked, [UP.LATEST, "https://api.github.com/repos/axiomgitt/Light-Probe-Clash-Royale-AI/releases/latest"])
            with self.assertRaises(urllib.error.HTTPError) as err:  # known under no name: said, as before
                UP.check("1.6.0", root, github([]))
            self.assertEqual(err.exception.code, 404)
            asked.clear()
            with self.assertRaises(urllib.error.HTTPError):         # GitHub refuses (too many requests): no second request
                UP.check("1.6.0", root, github([], code=403))
            self.assertEqual(asked, [UP.LATEST])

            class AtRead(Resp):                                     # Windows' curl only says "not found" when it is read
                def read(self, *_a):
                    raise urllib.error.HTTPError("x", 404, "Not Found", None, None)
            self.assertEqual(UP.check("1.6.0", root, lambda req, timeout=0: Resp(answer) if UP.FORMER[0] in req.full_url else AtRead(b""))
                             ["asset"]["file"], FULL)


class PythonTest(unittest.TestCase):
    def test_the_setup_python_comes_first(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ):
            os.environ.pop("LIGHT_PYTHON", None)
            root, none = Path(td), Path(td) / "none.exe"
            self.assertEqual(L.find_python(root, none), none)
            for sub in (".venv/Scripts", "runtime"):
                (root / sub).mkdir(parents=True)
                (root / sub / "python.exe").write_bytes(b"")
                self.assertEqual(L.find_python(root, none), root / sub / "python.exe")
            os.environ["LIGHT_PYTHON"] = sys.executable
            self.assertEqual(L.find_python(root, none), Path(sys.executable))


class PrefsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "launcher_prefs.json"
        p = mock.patch.object(L, "PREFS_PATH", self.path)
        p.start()
        self.addCleanup(p.stop)
        self.sent = threading.Event()

    def window(self):
        a = object.__new__(A.Api)
        a._cfg, a._prefs, a._unsaved = dict(A.DEFAULT_CFG), {}, set()
        a._lock, a._logs, a._log_id = threading.Lock(), [], 0
        a._world_models, a._status_seq = {}, 0
        a.upload_replays = self.sent.set
        a.told = []                               # what the "players online" signal says about sharing
        a._online = mock.Mock(changed=lambda: a.told.append(a._cfg["telemetry"]))
        a._load_prefs()
        return a

    def on_disk(self):
        return json.loads(self.path.read_text("utf-8"))["app"]["telemetry"]

    def test_damaged_files_do_not_stop_light(self):
        for text in ("[]", "null", '"x"', "{", '{"app": 5}', ""):
            self.path.write_text(text, "utf-8")
            a = self.window()
            self.assertFalse(a._cfg["telemetry"])
            self.assertTrue(a._save_prefs())

    def test_off_in_one_window_is_not_undone_by_another(self):
        one, two = self.window(), self.window()
        one.set_cfg("telemetry", True)
        self.assertTrue(self.sent.wait(5) and self.on_disk())
        two.set_cfg("sound", False)
        self.assertTrue(self.on_disk())
        two.set_cfg("telemetry", False)
        one.set_cfg("sound", False)
        self.assertFalse(self.on_disk())
        self.assertFalse(one._cfg["telemetry"])

    def test_a_yes_of_an_older_light_ai_still_counts_for_its_own_server(self):
        """1.6.5 sends to the server of 1.6.4: who was sharing goes on sharing, and nothing is asked again."""
        self.assertEqual(telemetry_uploader.host_of(A.DEFAULT_TELEMETRY_URL), telemetry_uploader.FIRST_HOST)
        self.path.write_text(json.dumps({"app": {"telemetry": True, "telemetry_prompted": True, "sound": True}}), "utf-8")
        a = self.window()
        self.assertEqual((a._cfg["telemetry"], a._cfg["telemetry_prompted"], a._share_moved), (True, True, False))
        self.assertTrue(a._may_share() and telemetry_uploader.still_allowed(self.path, A._telemetry_url()))
        a.set_cfg("sound", False)                 # another setting is saved: the "yes" stays
        self.assertTrue(self.on_disk() and a._cfg["telemetry"])
        for app, host in (({}, telemetry_uploader.FIRST_HOST), ({"telemetry_host": ""}, telemetry_uploader.FIRST_HOST),
                          ({"telemetry_host": 3}, telemetry_uploader.FIRST_HOST), ({"telemetry_host": "a.example"}, "a.example"),
                          (None, telemetry_uploader.FIRST_HOST)):
            self.assertEqual(telemetry_uploader.yes_host(app), host, app)

    def test_a_yes_given_for_another_server_is_asked_again(self):
        """The day the battles go to a new server: the player is asked again before any goes there."""
        self.path.write_text(json.dumps({"app": {"telemetry": True, "telemetry_prompted": True, "sound": True}}), "utf-8")
        p = mock.patch.object(A, "DEFAULT_TELEMETRY_URL", "https://new.example/v1/replays")
        p.start()
        self.addCleanup(p.stop)
        a = self.window()
        self.assertEqual((a._cfg["telemetry"], a._cfg["telemetry_prompted"], a._share_moved), (False, False, True))
        self.assertFalse(a._may_share())
        self.assertFalse(telemetry_uploader.still_allowed(self.path, A._telemetry_url()))
        a.set_cfg("sound", False)                 # another setting is saved: the old "yes" does not come back
        self.assertFalse(self.on_disk() or a._cfg["telemetry"] or self.sent.is_set())
        self.assertEqual(a.set_cfg("telemetry_host", "x"), {"ok": False})
        a.set_cfg("telemetry_prompted", True)
        a.set_cfg("telemetry", True)
        self.assertTrue(self.sent.wait(5) and self.on_disk() and a._may_share())
        self.assertFalse(a._share_moved)
        b = self.window()                         # the next start asks nothing
        self.assertEqual((b._cfg["telemetry"], b._cfg["telemetry_prompted"], b._share_moved), (True, True, False))

    def test_two_windows_asked_again_keep_the_answer_given_in_one(self):
        p = mock.patch.object(A, "DEFAULT_TELEMETRY_URL", "https://new.example/v1/replays")
        p.start()
        self.addCleanup(p.stop)
        old = json.dumps({"app": {"telemetry": True, "telemetry_prompted": True}})
        for answer, want in (("telemetry", (True, True)), ("telemetry_prompted", (False, True))):
            self.path.write_text(old, "utf-8")
            self.sent.clear()
            one, two = self.window(), self.window()
            one.set_cfg(answer, True)
            two.set_cfg("sound", False)            # the other window saves something, or is closed
            app = json.loads(self.path.read_text("utf-8"))["app"]
            self.assertEqual((app["telemetry"], app["telemetry_prompted"]), want, answer)
            self.assertEqual(one._may_share(), want[0])

    def test_automatic_updates_are_switched_on_once_and_the_switch_stays_the_players(self):
        self.assertIs(A.DEFAULT_CFG["auto_update"], True)       # a new player
        self.assertIs(self.window()._cfg["auto_update"], True)
        # a player of 1.6.4 or older: "off" was only the default of that version
        self.path.write_text(json.dumps({"app": {"auto_update": False, "sound": True}}), "utf-8")
        a = self.window()
        self.assertIs(a._cfg["auto_update"], True)
        self.assertNotIn(A.AUTO_UPDATE_MARK, json.loads(self.path.read_text("utf-8")))      # nothing is written just by starting
        self.assertIs(self.window()._cfg["auto_update"], True)
        a.set_cfg("sound", False)                               # any setting is saved: the mark goes with it
        saved = json.loads(self.path.read_text("utf-8"))
        self.assertEqual((saved[A.AUTO_UPDATE_MARK], saved["app"]["auto_update"]), (True, True))
        self.assertEqual(a.set_cfg("auto_update", False), {"ok": True, "value": False})       # the player decides otherwise
        for _ in range(2):                                      # and is never switched back on
            b = self.window()
            self.assertIs(b._cfg["auto_update"], False)
            b.set_cfg("sound", True)
        saved = json.loads(self.path.read_text("utf-8"))
        self.assertEqual((saved[A.AUTO_UPDATE_MARK], saved["app"]["auto_update"]), (True, False))
        self.assertNotIn(A.AUTO_UPDATE_MARK, A.DEFAULT_CFG)     # not a setting: the page and the phone cannot change it
        self.assertEqual(a.set_cfg(A.AUTO_UPDATE_MARK, False), {"ok": False})

    def test_a_yes_is_written_in_one_go(self):
        a = self.window()
        self.assertEqual(a.set_cfg("telemetry", True), {"ok": True, "value": True})
        app = json.loads(self.path.read_text("utf-8"))["app"]
        self.assertTrue(app["telemetry"] and app["telemetry_prompted"] and app["telemetry_host"])

    def test_a_yes_that_could_not_be_written_is_asked_again(self):
        a = self.window()
        with mock.patch.object(A.os, "replace", side_effect=PermissionError):
            self.assertFalse(a.set_cfg("telemetry", True)["value"])
        self.assertFalse(a._cfg["telemetry"] or a._cfg["telemetry_prompted"])
        a.set_cfg("sound", False)
        app = json.loads(self.path.read_text("utf-8"))["app"]
        self.assertFalse(app["telemetry"] or app["telemetry_prompted"])

    def test_an_address_without_a_server_is_nobody_s_yes(self):
        self.path.write_text(json.dumps({"app": {"telemetry": True, "telemetry_prompted": True}}), "utf-8")
        with mock.patch.dict(A.os.environ, {"LIGHT_TELEMETRY_URL": "https://"}):
            a = self.window()
            self.assertFalse(a._cfg["telemetry"] or a._may_share())
            self.assertFalse(telemetry_uploader.still_allowed(self.path, "https://"))

    def test_a_no_is_not_asked_again(self):
        self.path.write_text(json.dumps({"app": {"telemetry": False, "telemetry_prompted": True}}), "utf-8")
        a = self.window()
        self.assertEqual((a._cfg["telemetry"], a._cfg["telemetry_prompted"], a._share_moved), (False, True, False))

    def test_another_window_keeps_the_server_of_the_yes(self):
        p = mock.patch.object(A, "DEFAULT_TELEMETRY_URL", "https://new.example/v1/replays")
        p.start()
        self.addCleanup(p.stop)
        one, two = self.window(), self.window()
        one.set_cfg("telemetry", True)
        self.assertTrue(self.sent.wait(5))
        two.set_cfg("sound", False)
        self.assertTrue(telemetry_uploader.still_allowed(self.path, A._telemetry_url()) and two._may_share())
        older = json.loads(self.path.read_text("utf-8"))
        del older["app"]["telemetry_host"]         # a Light AI of before 1.6.5, still open, writes the file
        self.path.write_text(json.dumps(older), "utf-8")
        two.set_cfg("sound", True)
        self.assertFalse(two._cfg["telemetry"] or two._may_share())

    def test_battles_and_counter_go_to_one_server(self):
        import online_count
        # the server of 1.6.4 has one name for the battles and one for the counter
        self.assertEqual((telemetry_uploader.host_of(A.DEFAULT_TELEMETRY_URL), telemetry_uploader.host_of(online_count.DEFAULT_URL)),
                         ("telemetry.ofthevalley.cc", "presence.ofthevalley.cc"))
        self.assertEqual(telemetry_uploader.host_of("https://A.Example:8443/v1/replays"), "a.example")
        self.assertEqual(telemetry_uploader.host_of("http://[bad"), "")

    def test_a_choice_that_cannot_be_saved_means_no_sharing(self):
        a = self.window()
        a.set_cfg("telemetry", True)
        with mock.patch.object(A.os, "replace", side_effect=PermissionError):
            self.assertEqual(a.set_cfg("telemetry", False), {"ok": True, "value": False})
            self.assertTrue(self.on_disk())
            a.set_cfg("telemetry", True)           # a "yes" that could not be written is a "no" for the server too
        self.assertEqual(a.told, [True, False, False])
        self.assertFalse(a._may_share())
        self.assertFalse(telemetry_uploader.still_allowed(self.path))      # the bridge stops too
        self.assertFalse(self.window()._cfg["telemetry"])                 # and so does the next start
        a.set_cfg("sound", False)                 # the next save writes the choice at last
        self.assertFalse(self.on_disk() or a._cfg["telemetry"])
        self.sent.clear()
        with mock.patch.object(A.os, "replace", side_effect=PermissionError):
            self.assertFalse(a.set_cfg("telemetry", True)["value"])
        self.assertFalse(self.sent.is_set() or a._may_share())
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_the_off_mark_goes_away_with_the_next_yes(self):
        a = self.window()
        for value in (True, False, True):
            a.set_cfg("telemetry", value)
            self.assertFalse(telemetry_uploader.off_mark(self.path).exists())
            self.assertEqual((self.on_disk(), a._may_share()), (value, value))

    def test_a_file_that_cannot_be_read_is_not_overwritten(self):
        one, two = self.window(), self.window()
        one.set_cfg("telemetry", True)
        two.set_cfg("telemetry", False)
        one._cfg["telemetry"] = True
        with mock.patch.object(A.Path, "read_text", side_effect=PermissionError):
            self.assertFalse(one._save_prefs("sound"))
        self.assertFalse(self.on_disk())
        self.path.write_text("{", "utf-8")
        one._save_prefs("sound")
        self.assertFalse(self.on_disk())


class InstallTest(unittest.TestCase):
    def app(self):
        a = object.__new__(A.Api)
        a._lock, a._logs, a._log_id = threading.Lock(), [], 0
        a._upd_lock, a._upd_asset = threading.Lock(), {"size": 5}
        a._upd = {"state": "available", "version": "1.7.0"}
        a._starting, a._ai_proc = False, None
        self.closed = threading.Event()
        a._window = mock.Mock(destroy=self.closed.set)
        a._prefs, a._cfg, self.saved = {}, {"auto_update": True}, []
        a._save_prefs = lambda **kw: self.saved.append(kw) or True
        return a

    @staticmethod
    def wait_error(a):
        for _ in range(100):
            if a._upd.get("error"):
                break
            threading.Event().wait(0.05)

    def test_installs_then_closes(self):
        a = self.app()
        with mock.patch.object(A, "FROZEN", True), mock.patch.object(UP, "download", return_value=Path("s.exe")) as d, \
                mock.patch.object(UP, "install") as i, mock.patch.object(A.time, "sleep"):
            self.assertTrue(a.install_update()["ok"])
            self.assertTrue(self.closed.wait(5))
        self.assertEqual((d.call_count, i.call_args[0][0]), (1, Path("s.exe")))
        self.assertEqual(self.saved, [{"update_tried": "1.7.0"}])

    def test_play_pressed_at_the_last_moment_wins(self):
        a = self.app()
        with mock.patch.object(A, "FROZEN", True), mock.patch.object(UP, "download", return_value=Path("s.exe")), \
                mock.patch.object(UP, "install") as i, \
                mock.patch.object(A.time, "sleep", lambda s: setattr(a, "_starting", True)):
            a.install_update()
            self.wait_error(a)
        self.assertEqual((i.called, self.closed.is_set(), self.saved), (False, False, []))

    def test_the_reopened_light_makes_its_own_temporary_folder(self):
        """Otherwise it looks for python312.dll in the folder of the Light AI that has just closed."""
        with mock.patch.object(UP.subprocess, "Popen") as p:
            UP.install(Path("C:/x/LightAI-Update.exe"), Path("C:/x"))
        env = p.call_args.kwargs["env"]
        self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertEqual(env.get("PATH"), os.environ.get("PATH"))
        setup = Path(UP.__file__).resolve().parents[1] / "outils" / "setup" / "lightai.iss"
        if setup.is_file():                                  # not in the Setup itself
            text = setup.read_text("utf-8-sig").split("procedure DeinitializeSetup;")[1]
            self.assertLess(text.index("SetEnvironmentVariable('PYINSTALLER_RESET_ENVIRONMENT', '1')"), text.index("Exec("))

    def test_play_waits_for_an_update_that_is_installing(self):
        a = self.app()
        a._upd = {"state": "installing"}
        r = a.start_ai()
        self.assertFalse(r["ok"])
        self.assertIn("being updated", r["error"])
        self.assertEqual(a._logs[-1]["m"], r["error"])

    def test_a_version_that_failed_is_not_installed_again_by_itself(self):
        for tried, installs in ((None, 1), ("1.6.5", 1), ("1.7.0", 0)):
            a = self.app()
            a._prefs = {"update_tried": tried}
            a.check_update, a.install_update = mock.Mock(), mock.Mock()
            with mock.patch.object(A.time, "sleep"):
                a._update_at_start()
            self.assertEqual(a.install_update.call_count, installs, tried)

    def test_never_during_a_session_and_a_failed_download_changes_nothing(self):
        a = self.app()
        a._starting = True
        self.assertFalse(a.install_update()["ok"])
        a._starting = False
        with mock.patch.object(A, "FROZEN", True), mock.patch.object(UP, "install") as i, \
                mock.patch.object(UP, "download", side_effect=MC.DownloadError("no network")):
            a.install_update()
            self.wait_error(a)
        self.assertEqual((a._upd["state"], a._upd["error"], i.called, self.closed.is_set()), ("available", "no network", False, False))


if __name__ == "__main__":
    unittest.main()
