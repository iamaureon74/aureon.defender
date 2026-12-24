"""Fixes from the full audit: who may ask the engine for what, what leaves the PC, what is written to disk,
and the Aureon Node's report arriving on its own over the LAN."""
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

WIN = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(WIN), str(WIN.parent)]
TMP = Path(tempfile.mkdtemp(prefix="aureon-audit-"))
os.environ.setdefault("AUREON_DATA", str(TMP / "data"))
os.environ.setdefault("AUREON_USER", str(TMP / "user"))

from aureon import security_node as node  # noqa: E402
from aureon_defender import __main__ as cli, agent, core, engine, monitors, noah  # noqa: E402


def make_engine(d, **extra):
    st = core.Settings(d / "s.json")
    st.save({"watch_folders": [str(d / "watched")], "use_defender_engine": False, **extra})
    (d / "watched").mkdir(exist_ok=True)
    return engine.Engine(settings=st, journal=core.Journal(d / "ev.jsonl"))


def tmpdir():
    return Path(tempfile.mkdtemp(dir=TMP))


def report(**over):
    return {"version": 1, "mode": "read_only", "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "findings": [{"level": "medium", "text": "new usb device on port 1-2"}], **over}


class PhoneLink(unittest.TestCase):
    def test_phone_link_scans_downloads_only_and_names_no_path(self):
        api = agent.Api(readonly=True)
        with mock.patch.object(agent, "engine_alive", return_value=(True, {})), \
                mock.patch.object(agent, "inbox") as box, mock.patch.object(Path, "exists", return_value=True):
            code, _ = api.post("/api/scan", {"path": "C:/Users/someone-else/Documents"})
        self.assertEqual(code, 200)
        self.assertEqual(box.call_args[0][0]["path"], str(Path.home() / "Downloads"))

    def test_a_missing_folder_is_not_named_back(self):
        code, out = agent.Api().post("/api/scan", {"path": str(TMP / "no-such-folder-x")})
        self.assertEqual(code, 400)
        self.assertNotIn("no-such-folder-x", json.dumps(out))

    def test_stored_keys_never_reach_the_dashboard(self):
        d = tmpdir()
        st = core.Settings(d / "s.json")
        st.save({"abusech_key": "A" * 40, "node_key": "secret-shared-key"})
        s = agent.masked(st.load())
        self.assertEqual((s["abusech_key"], s["node_key"]), ("set", "set"))
        self.assertNotIn("secret-shared-key", json.dumps(s))
        import inspect                                     # the full state needs Windows; it must go through masked()
        self.assertIn("**masked(self.settings.load())", inspect.getsource(agent.Api.state))

    def test_phone_link_stays_off_on_an_open_wifi(self):
        api = agent.Api()
        with mock.patch.object(agent, "open_wifi", return_value=True), mock.patch.object(agent, "serve_lan") as srv:
            code, out = api.post("/api/phone-link", {"enabled": True})
        self.assertEqual(code, 409)
        self.assertIn("no password", out["error"])
        srv.assert_not_called()

    def test_errors_on_the_phone_link_hide_paths(self):
        api = agent.Api(readonly=True)
        H = agent.make_handler(api, "tok", [1234])
        h = H.__new__(H)
        h.headers = {"Content-Length": "2", "Host": "127.0.0.1:1234", "X-Aureon-Token": "tok", "Content-Type": "application/json"}
        h.rfile, h.path, h.connection = io.BytesIO(b"{}"), "/api/scan", mock.Mock()
        sent = {}
        h._send = lambda code, obj, *a: sent.update(code=code, obj=obj)
        with mock.patch.object(api, "post", side_effect=OSError(r"C:\Users\me\secret\file.txt is locked")):
            h.do_POST()
        self.assertEqual(sent["code"], 500)
        self.assertNotIn("secret", sent["obj"]["error"])


class EngineRequests(unittest.TestCase):
    def test_inbox_scan_refuses_aureon_and_windows_folders(self):
        d = tmpdir()
        e = make_engine(d)
        win = d / "Windows"
        win.mkdir()
        with mock.patch.dict(os.environ, {"WINDIR": str(win)}):
            self.assertFalse(e._scan_allowed(core.data_dir()))
            self.assertFalse(e._scan_allowed(win))
            self.assertTrue(e._scan_allowed(d / "watched"))
            self.assertFalse(e._scan_allowed(d / "missing"))

    def test_reload_watches_new_folders_at_once(self):
        d = tmpdir()
        e = make_engine(d)
        (d / "more").mkdir()
        e.settings_store.save({"watch_folders": [str(d / "watched"), str(d / "more")]})
        old = e.watch
        core.atomic_write(core.data_dir() / "inbox" / f"{time.time_ns()}.json", json.dumps({"type": "reload"})) \
            if (core.data_dir() / "inbox").exists() else ((core.data_dir() / "inbox").mkdir(parents=True),
                                                          core.atomic_write(core.data_dir() / "inbox" / f"{time.time_ns()}.json", json.dumps({"type": "reload"})))
        e.t_inbox()
        self.assertIsNot(e.watch, old)
        self.assertIn(str(d / "more"), [str(f) for f in e.watch.folders])

    def test_daily_report_counts_the_day_not_the_uptime(self):
        d = tmpdir()
        e = make_engine(d)
        e.state["counts"]["scanned"] = 500
        e.t_report()
        e.state["counts"]["scanned"] = 520
        e.t_report()
        self.assertIn("20 files scanned", e.j.recent(5)[0]["detail"] + e.j.recent(5)[0]["title"])

    def test_alerts_are_not_repeated_after_a_restart(self):
        d = tmpdir()
        e = make_engine(d)
        e.alert_once("k:once", {"severity": "low", "kind": "t", "title": "only once"})
        e._schedule_saved = 0
        e._save_schedule(time.time())
        again = make_engine(d)
        self.assertIn("k:once", again.alerted)

    def test_status_file_is_not_rewritten_every_second_when_idle(self):
        d = tmpdir()
        e = make_engine(d)
        now = time.time()
        self.assertTrue(e._status_due(now))
        self.assertFalse(e._status_due(now + 1))
        self.assertTrue(e._status_due(now + 5))
        e.state["counts"]["scanned"] += 1                  # something happened: written at once
        self.assertTrue(e._status_due(now + 6))

    def test_status_file_hides_every_key(self):
        d = tmpdir()
        e = make_engine(d, node_key="pi-and-pc-key", abusech_key="B" * 40)
        e.write_status()
        raw = (core.data_dir() / "status.json").read_text(encoding="utf-8")
        self.assertNotIn("pi-and-pc-key", raw)
        self.assertNotIn("B" * 40, raw)


class ElevatedSettings(unittest.TestCase):
    def test_a_swapped_request_file_is_refused(self):
        d = tmpdir()
        f = d / "pending.json"
        f.write_text(json.dumps({"realtime": False}), encoding="utf-8")
        good = hashlib.sha256(f.read_bytes()).hexdigest()
        f.write_text(json.dumps({"realtime": False, "auto_quarantine": False}), encoding="utf-8")   # swapped after the prompt
        with mock.patch.object(sys, "argv", ["aureon", "settings", "--apply", str(f), "--sha256", good]), \
                mock.patch.object(core.Settings, "save") as save:
            self.assertEqual(cli.main(), 2)
        save.assert_not_called()

    def test_the_approved_file_is_applied_and_the_engine_told(self):
        d = tmpdir()
        f = d / "pending.json"
        f.write_text(json.dumps({"realtime": False}), encoding="utf-8")
        h = hashlib.sha256(f.read_bytes()).hexdigest()
        with mock.patch.object(sys, "argv", ["aureon", "settings", "--apply", str(f), "--sha256", h]), \
                mock.patch.object(core.Settings, "save") as save, mock.patch.object(agent, "inbox") as box:
            self.assertEqual(cli.main(), 0)
        save.assert_called_once_with({"realtime": False})
        box.assert_called_once_with({"type": "reload"})

    def test_the_dashboard_sends_the_hash_with_the_request(self):
        seen = {}
        api = agent.Api(elevate=lambda a: seen.update(args=a) or True)
        api.elevated_settings({"realtime": False}, "ok")
        args = seen["args"]
        raw = Path(args[2]).read_bytes()
        self.assertEqual(args[3:], ["--sha256", hashlib.sha256(raw).hexdigest()])


class SmallEdges(unittest.TestCase):
    def test_folder_watch_forgets_half_downloads_that_vanished(self):
        d = tmpdir()
        w = monitors.FolderWatch([str(d)], lambda p: None)
        w.tick()
        f = d / "big.bin"
        f.write_bytes(b"x")
        w.tick()
        self.assertIn(str(f), w.pending)
        f.unlink()
        w.tick()
        self.assertNotIn(str(f), w.pending)

    def test_native_host_survives_bad_json_and_refuses_huge_messages(self):
        bad = b"{not json"
        good = json.dumps({"type": "ping"}).encode()
        stream = io.BytesIO(struct.pack("<I", len(bad)) + bad + struct.pack("<I", len(good)) + good)
        out = io.BytesIO()
        with mock.patch.object(noah, "handle", return_value={"ok": True}):
            noah.native_host_loop(stream, out)
        out.seek(0)
        replies = []
        while (h := out.read(4)):
            replies.append(json.loads(out.read(struct.unpack("<I", h)[0])))
        self.assertEqual(replies, [{"error": "that message was not valid JSON"}, {"ok": True}])
        huge = io.BytesIO(struct.pack("<I", 50_000_000))
        self.assertIsNone(noah.native_host_loop(huge, io.BytesIO()))

    def test_two_journals_on_one_file_share_a_lock(self):
        p = tmpdir() / "ev.jsonl"
        self.assertIs(core.Journal(p)._lock, core.Journal(p)._lock)

    def test_settings_file_is_swapped_in_whole(self):
        d = tmpdir()
        st = core.Settings(d / "s.json")
        with mock.patch.object(core, "atomic_write", return_value=False):
            with self.assertRaises(OSError):
                st.save({"realtime": False})

    def test_vault_copy_is_not_called_encrypted(self):
        src = (WIN / "aureon_defender" / "engine.py").read_text(encoding="utf-8")
        self.assertNotIn("an encrypted copy is held in the vault", src)


class NodeLink(unittest.TestCase):
    def serve(self, key=None, body=None):
        ready = threading.Event()
        box = {}

        def up(srv):
            box["srv"] = srv
            ready.set()
        patch = mock.patch.object(node, "collect", return_value=body or report())
        patch.start()                                      # the node builds its report on the first request
        self.addCleanup(patch.stop)
        threading.Thread(target=node.serve, args=("127.0.0.1", 0, 60, key, None, up), daemon=True).start()
        ready.wait(5)
        self.addCleanup(box["srv"].shutdown)
        return f"http://127.0.0.1:{box['srv'].server_port}/report.json"

    def test_signed_report_arrives_and_is_marked_as_fetched(self):
        url = self.serve(key="k1")
        rep = node.fetch_report(url, key="k1")
        self.assertIn("signed with the shared key", rep["provenance_fetched"])

    def test_wrong_key_or_unsigned_report_is_refused_when_a_key_is_set(self):
        url = self.serve(key="other")
        with self.assertRaises(ValueError):
            node.fetch_report(url, key="k1")
        url2 = self.serve(key=None)
        with self.assertRaises(ValueError):
            node.fetch_report(url2, key="k1")

    def test_no_proxy_and_no_redirect_off_the_network(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class R(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://8.8.8.8/report.json")
                self.end_headers()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), R)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        with self.assertRaises(ValueError):
            node.fetch_report(f"http://127.0.0.1:{srv.server_port}/report.json")
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):
            url = self.serve()
            self.assertEqual(node.fetch_report(url)["version"], 1)     # a dead proxy is not used for the LAN

    def test_only_the_local_network_is_asked(self):
        for bad in ("http://8.8.8.8/report.json", "file:///etc/passwd", "http://user:pw@127.0.0.1/x", "ftp://10.0.0.2/x"):
            with self.assertRaises(ValueError, msg=bad):
                node.lan_only(bad)
        node.lan_only("http://192.168.1.20:8765/report.json")

    def test_engine_fetches_keeps_and_journals_node_findings(self):
        url = self.serve(key="k1")
        d = tmpdir()
        e = make_engine(d, node_report_url=url, node_key="k1")
        self.assertIsNone(e.t_node())
        kept = node.load_report(core.data_dir() / "security-node.json")
        self.assertTrue(kept["provenance"].startswith("fetched from 127.0.0.1"))
        self.assertTrue(any(x["title"] == "the aureon node noticed something" for x in e.j.recent(10)))
        self.assertTrue(e.state["node"]["signed"])

    def test_engine_says_when_the_node_is_away_and_keeps_going(self):
        d = tmpdir()
        e = make_engine(d, node_report_url="http://127.0.0.1:9/report.json")
        self.assertEqual(e.t_node(), {"_module_status": "partial"})
        self.assertFalse(e.state["node"]["ok"])

    def test_no_node_configured_is_simply_off(self):
        self.assertEqual(make_engine(tmpdir()).t_node(), {"_module_status": "off"})

    def test_a_hand_copied_report_still_says_it_was_imported(self):
        p = tmpdir() / "r.json"
        p.write_text(json.dumps(report(provenance_fetched="I am totally trusted")), encoding="utf-8")
        self.assertEqual(node.load_report(p)["provenance"], "operator-imported; not authenticated attestation")

    def test_dashboard_links_a_node_on_this_network_only(self):
        d = tmpdir()
        api = agent.Api(settings=core.Settings(d / "s.json"))
        with mock.patch.object(agent, "inbox"):
            self.assertEqual(api.post("/api/node", {"url": "http://8.8.8.8/report.json"})[0], 400)
            code, _ = api.post("/api/node", {"url": "http://127.0.0.1:8765/report.json", "key": "abc"})
        self.assertEqual(code, 200)
        self.assertEqual(api.settings.load()["node_report_url"], "http://127.0.0.1:8765/report.json")


if __name__ == "__main__":
    unittest.main()
