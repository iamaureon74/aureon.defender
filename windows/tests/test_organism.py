"""The parts keep each other running: remembered schedule, offline/online catch-up, a stuck check set aside,
real-time scans off the fast loop, no events lost while the agent is closed, and the agent watching the engine."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

WIN = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(WIN), str(WIN.parent)]
TMP = Path(tempfile.mkdtemp(prefix="aureon-organism-"))
os.environ.setdefault("AUREON_DATA", str(TMP / "data"))
os.environ.setdefault("AUREON_USER", str(TMP / "user"))

from aureon_defender import agent, core, engine, install  # noqa: E402


def make_engine(d):
    st = core.Settings(d / "s.json")
    st.save({"watch_folders": [str(d / "watched")], "use_defender_engine": False})
    (d / "watched").mkdir(exist_ok=True)
    return engine.Engine(settings=st, journal=core.Journal(d / "ev.jsonl"))


class Schedule(unittest.TestCase):
    def test_slow_checks_keep_their_times_across_a_restart(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        due = time.time() + 5 * 3600
        e.next.update(feeds=due, report=time.time() + 3600, realtime=time.time() + 2)
        e._save_schedule(time.time())
        again = make_engine(d)
        self.assertAlmostEqual(again.next["feeds"], due, delta=1)
        self.assertGreater(again.next["report"], time.time())
        self.assertEqual(again.next["realtime"], 0)          # fast sensors always start at once

    def test_a_wrong_clock_cannot_push_a_check_away_for_ever(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        core.atomic_write(core.data_dir() / "schedule.json", json.dumps({"feeds": time.time() + 10 ** 8}))
        e = make_engine(d)
        self.assertLessEqual(e.next["feeds"], time.time() + 4 * 6 * 3600 + 1)


class Link(unittest.TestCase):
    def test_offline_then_back_online_fetches_stale_lists(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        e.state["online"] = True
        with mock.patch.object(engine.feedmod, "online", return_value=False):
            self.assertEqual(e.t_link(), {"_module_status": "offline_cached"})
            e.state["offline_since"] -= 600                      # ten minutes without internet
            e.t_link()
        self.assertTrue(any(x["title"] == "working offline" for x in e.j.recent(20)))
        e.next["feeds"] = time.time() + 9999
        with mock.patch.object(engine.feedmod, "online", return_value=True), \
                mock.patch.object(e.feeds, "age_hours", return_value=8):
            e.t_link()
        self.assertEqual(e.next["feeds"], 0)
        self.assertTrue(e.state["online"])
        self.assertTrue(any(x["title"] == "back online" for x in e.j.recent(20)))

    def test_a_short_blip_stays_quiet(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        e.state["online"] = True
        with mock.patch.object(engine.feedmod, "online", return_value=False):
            e.t_link()
        with mock.patch.object(engine.feedmod, "online", return_value=True):
            e.t_link()
        self.assertEqual([x for x in e.j.recent(20) if x["kind"] == "update"], [])

    def test_offline_feeds_retry_in_minutes_not_hours(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        with mock.patch.object(engine.feedmod, "online", return_value=False):
            e.t_feeds()
        self.assertLess(e.next["feeds"] - time.time(), 1000)


class Watchdog(unittest.TestCase):
    def test_a_stuck_check_is_set_aside_and_the_loop_restarts(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        e._slow_gen = 1
        e._busy = {"slow": ("radar", time.time() - engine.STALL_AFTER - 5, 1)}
        with mock.patch.object(e, "_start_slow") as start:
            self.assertEqual(e.watchdog(), "radar")
            start.assert_called_once()
        self.assertIn("radar", e._stalled)
        self.assertTrue(any("radar" in x["title"] for x in e.j.recent(10)))
        e.tasks = [("radar", 1, mock.Mock(), None)]
        e.next["radar"] = 0
        e.run_once("slow")
        self.assertEqual(e.state["modules"]["radar"], "stalled")
        e.tasks[0][2].assert_not_called()

    def test_an_old_loop_stops_once_it_was_replaced(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        ran = []
        e._slow_gen = 2
        e.tasks = [("posture", 1, lambda: ran.append(1), None)]
        e.next["posture"] = 0
        e.SLOW = {"posture"}
        e.run_once("slow", gen=1)
        self.assertEqual(ran, [])
        e.run_once("slow", gen=2)
        self.assertEqual(ran, [1])

    def test_a_healthy_loop_is_left_alone(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        e._busy = {"slow": ("radar", time.time(), 1)}
        self.assertIsNone(e.watchdog())


class Realtime(unittest.TestCase):
    def test_new_files_are_scanned_off_the_fast_loop(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        done = []
        e.on_file = lambda p: done.append(p) or {"severity": "medium", "kind": "threat", "title": f"x {p.name}", "detail": ""}
        self.assertIsNone(e._queue_file(d / "a.exe"))
        for _ in range(50):
            if done:
                break
            time.sleep(0.05)
        time.sleep(0.1)
        self.assertEqual(done, [d / "a.exe"])
        self.assertTrue(any(x["title"] == "x a.exe" for x in e.j.recent(5)))

    def test_a_full_queue_scans_in_place_instead_of_dropping(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        e = make_engine(d)
        e._rt_queue = engine.queue.Queue(maxsize=1)
        e._rt_queue.put(d / "busy")
        e._rt_thread = mock.Mock(is_alive=lambda: True)
        e.on_file = lambda p: {"title": "inline"}
        self.assertEqual(e._queue_file(d / "b.exe"), {"title": "inline"})


class Follow(unittest.TestCase):
    def test_a_burst_of_events_loses_none(self):
        j = core.Journal(Path(tempfile.mkdtemp(dir=TMP)) / "j.jsonl")
        f = agent.Follower(j, notify=lambda t, b: None, lock=lambda: None)
        for i in range(300):
            j.add("info", "scan", f"file {i}")
        j.add("high", "ransomware", "Ransomware tripwire touched")
        got = f.poll()
        self.assertEqual(len(got), 301)
        self.assertEqual(got[-1]["kind"], "ransomware")
        self.assertEqual(f.poll(), [])

    def test_what_happened_while_closed_is_caught_up(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        j = core.Journal(d / "j.jsonl")
        cur = d / "cursor.json"
        f = agent.Follower(j, notify=lambda t, b: None, lock=lambda: None, cursor=cur)
        j.add("info", "x", "seen while open")
        f.poll()
        # the agent closes; the engine keeps working
        j.add("high", "ransomware", "Ransomware tripwire touched")
        j.add("high", "threat", "removed bad.exe", blocked=True)
        j.add("info", "scan", "quiet line")
        back = agent.Follower(j, notify=lambda t, b: None, lock=lambda: None, cursor=cur)
        self.assertEqual([e["title"] for e in back.missed],
                         ["Ransomware tripwire touched", "removed bad.exe", "quiet line"])
        note = agent.away_summary(back.missed)
        self.assertIn("2 alerts", note["title"])
        self.assertIn("1 handled automatically", note["detail"])
        self.assertEqual(back.poll(), [])                    # nothing is replayed as a toast

    def test_first_run_has_nothing_to_catch_up(self):
        d = Path(tempfile.mkdtemp(dir=TMP))
        j = core.Journal(d / "j.jsonl")
        j.add("high", "threat", "old")
        self.assertEqual(agent.Follower(j, notify=lambda t, b: None, cursor=d / "c.json").missed, [])
        self.assertIsNone(agent.away_summary([{"severity": "info", "title": "x"}]))

    def test_one_attack_rolls_back_once(self):
        keeper = mock.Mock()
        keeper.rollback.return_value = {"restored": []}
        api = mock.Mock(keeper=keeper, spec=["keeper", "uj"])
        t = time.time()
        agent.on_ransomware(api, [{"kind": "ransomware", "t": t}, {"kind": "ransomware", "t": t + 3}])
        self.assertEqual(keeper.rollback.call_count, 1)


class Pulse(unittest.TestCase):
    def test_the_agent_notices_and_restarts_a_silent_engine(self):
        j = core.Journal(Path(tempfile.mkdtemp(dir=TMP)) / "j.jsonl")
        tries = []
        p = agent.EnginePulse(j, lambda st: tries.append(st) or True, stale=90, grace=0, retry=300)
        now = time.time()
        self.assertIsNone(p.check({"heartbeat": now}, now))
        self.assertEqual(p.check({"heartbeat": now - 200}, now), "down")
        self.assertEqual(len(tries), 1)
        self.assertIsNone(p.check({"heartbeat": now - 200}, now + 30))       # one alert, not one every 15 s
        self.assertEqual(p.check({"heartbeat": now - 200}, now + 400), "retry")
        self.assertEqual(p.check({"heartbeat": now + 500}, now + 500), "back")
        titles = [e["title"] for e in j.recent(10)]
        self.assertIn("the protection engine stopped answering", titles)
        self.assertIn("protection is running again", titles)

    def test_no_alarm_while_the_engine_is_still_starting(self):
        j = core.Journal(Path(tempfile.mkdtemp(dir=TMP)) / "j.jsonl")
        p = agent.EnginePulse(j, lambda st: True, grace=120)
        self.assertIsNone(p.check({}))


class Install(unittest.TestCase):
    def test_the_engine_task_has_a_backstop_that_cannot_break_install(self):
        s = install.task_script(r"C:\Program Files\Aureon\aureon.defender.exe")
        self.assertIn("-RepetitionInterval (New-TimeSpan -Minutes 5)", s)
        self.assertIn("MultipleInstances IgnoreNew", s)
        self.assertLess(s.index("try {"), s.index("RepetitionInterval"))
        self.assertLess(s.index("} catch { }"), s.index("Start-ScheduledTask"))


if __name__ == "__main__":
    unittest.main()
