"""Regression tests for the work-sharing warning cooldown and the
truncated-output label (issue #9 item 3).

Before: one warning per fixed 6h clock bucket, computed separately in
run_automation and compute_insights. A warning sent at 05:55 UTC was
followed by another at 06:01 UTC, and the insights called it a repeat.
After: the ledger key work-sharing:{id} holds the time of the last
warning; the next one waits for the whole cooldown from that moment.
Both sides read it through _work_sharing_state.
"""
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import gateway

UTC = timezone.utc
# Five minutes before an edge of the old 6h clock buckets (06:00 UTC).
T0 = datetime(2026, 12, 19, 5, 55, tzinfo=UTC)
SIX_HOURS = timedelta(hours=6)
WORKER, COORD = "worker-a", "coordinator"


class Clock:
    """One injected clock for everything the gateway stamps."""

    def __init__(self, start):
        self.now = start

    def iso(self):
        return self.now.astimezone().isoformat(timespec="seconds")

    def datetime_cls(self):
        clock = self

        class StampedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.now.astimezone(tz) if tz else clock.now
        return StampedDatetime


class QuietHandler(gateway.Handler):
    def log_message(self, *_args):
        pass


class IsolatedGateway(unittest.TestCase):
    """A temporary database, two agents and one injected clock; the
    work-sharing rule is the only automation rule switched on."""
    __test__ = False
    with_server = False

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = {"GW_OWNER_CIDRS": "", "GW_NOTIFY_CMD": "",
               "GW_NOTIFY_WEBHOOK": ""}
        for rid, _label, _desc in gateway.HARNESS_RULES:
            env[f"GW_HARNESS_{rid.upper()}"] = (
                "1" if rid == "work_sharing" else "0")
        outside = {k: v for k, v in os.environ.items()
                   if k.startswith("GW_") and k not in env}
        for k in outside:
            os.environ.pop(k)
        self.addCleanup(os.environ.update, outside)
        self.clock = Clock(T0)
        patches = (
            patch.object(gateway, "DB_PATH", Path(temp.name) / "test.db"),
            patch.object(gateway, "TOKENS_PATH",
                         Path(temp.name) / "tokens.json"),
            patch.object(gateway, "DEMO", False),
            patch.dict(os.environ, env),
            patch.object(gateway, "now_iso", self.clock.iso),
            patch.object(gateway, "datetime", self.clock.datetime_cls()),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        gateway.init_db()
        with gateway.db() as db:
            db.executemany(
                "INSERT OR IGNORE INTO agents(id,name,status,can_work) VALUES(?,?,?,?)",
                [(COORD, "Coordinator", "idle", 1),
                 (WORKER, "Worker A", "idle", 1)])
        if self.with_server:
            self.server = gateway.ThreadingHTTPServer(
                ("127.0.0.1", 0), QuietHandler)
            thread = threading.Thread(
                target=self.server.serve_forever,
                kwargs={"poll_interval": 0.05})
            thread.start()
            self.addCleanup(thread.join, 2)
            self.addCleanup(self.server.server_close)
            self.addCleanup(self.server.shutdown)

    # -- helpers ---------------------------------------------------------
    def at(self, now, working=True):
        """Move the clock; the worker's heartbeat follows it."""
        self.clock.now = now
        with gateway.db() as db:
            db.execute(
                "UPDATE agents SET status=?, last_seen=? WHERE id=?",
                ("working" if working else "idle", self.clock.iso(),
                 WORKER))

    def sweep(self, now=None):
        if now is not None:
            self.at(now)
        return gateway.run_automation(self.clock.now)

    def sent(self, to_agent, prefix=""):
        with gateway.db() as db:
            rows = db.execute(
                "SELECT body FROM messages WHERE to_agent=? ORDER BY id",
                (to_agent,)).fetchall()
        return sum(1 for (body,) in rows if body.startswith(prefix))

    def warnings(self):
        return self.sent(WORKER, gateway.WORK_SHARING_MESSAGE)

    def escalations(self):
        return self.sent(COORD, "🚨 일감 공유 반복 경고")

    def card(self, now):
        """The worker's working_without_job insight at `now` (or None)."""
        self.at(now)
        return next((b for b in gateway.compute_insights()["bottlenecks"]
                     if b["type"] == "working_without_job"
                     and b.get("agent") == WORKER), None)

    def running_job(self):
        with gateway.db() as db:
            job_id = db.execute(
                "INSERT INTO jobs (from_agent,to_agent,title,status,"
                "created_at,updated_at,kind) VALUES(?,?,?,?,?,?,?)",
                (COORD, WORKER, "shared work", "running", self.clock.iso(),
                 self.clock.iso(), "task")).lastrowid
            db.execute("UPDATE agents SET current_job=? WHERE id=?",
                       (job_id, WORKER))


class WorkSharingCooldownTest(IsolatedGateway):
    # -- the cooldown -----------------------------------------------------
    def test_no_second_warning_inside_the_cooldown_across_a_bucket_edge(self):
        self.assertEqual(self.sweep(T0)["work_sharing_warned"], 1)
        # The old code started a new 6h bucket at 06:00 and warned again.
        self.assertEqual(self.sweep(T0 + timedelta(minutes=6))
                         ["work_sharing_warned"], 0)
        self.assertEqual(self.warnings(), 1)
        self.assertFalse(self.card(T0 + timedelta(minutes=6))["repeated"])
        self.assertEqual(
            self.sweep(T0 + SIX_HOURS - timedelta(seconds=1))
            ["work_sharing_warned"], 0)
        self.assertEqual(self.warnings(), 1)

    def test_warning_returns_exactly_when_the_cooldown_expires(self):
        self.sweep(T0)
        self.assertEqual(
            self.sweep(T0 + SIX_HOURS - timedelta(seconds=1))
            ["work_sharing_warned"], 0)
        # The expiry instant itself counts as due (>=, not >).
        self.assertEqual(self.sweep(T0 + SIX_HOURS)["work_sharing_warned"], 1)
        self.assertEqual(
            self.sweep(T0 + SIX_HOURS + timedelta(minutes=5))
            ["work_sharing_warned"], 0)
        self.assertEqual(self.sweep(T0 + 2 * SIX_HOURS)
                         ["work_sharing_warned"], 1)
        self.assertEqual(self.warnings(), 3)
        self.assertEqual(gateway._event_at(f"work-sharing:{WORKER}"),
                         T0 + 2 * SIX_HOURS)
        self.assertEqual(gateway._event_at(f"work-sharing-prev:{WORKER}"),
                         T0 + SIX_HOURS)

    def test_every_sweep_inside_the_cooldown_stays_quiet(self):
        self.sweep(T0)
        for minutes in range(5, 360, 17):
            self.assertEqual(
                self.sweep(T0 + timedelta(minutes=minutes))
                ["work_sharing_warned"], 0, f"+{minutes} min")
        self.assertEqual(self.warnings(), 1)

    def test_cooldown_setting_is_honoured(self):
        with patch.dict(os.environ, {"GW_WORK_SHARING_COOLDOWN_HOURS": "1"}):
            self.sweep(T0)
            self.assertEqual(
                self.sweep(T0 + timedelta(minutes=59))
                ["work_sharing_warned"], 0)
            self.assertEqual(self.sweep(T0 + timedelta(hours=1))
                             ["work_sharing_warned"], 1)
            self.assertEqual(self.warnings(), 2)

    def test_overlapping_sweeps_claim_one_cooldown_window_once(self):
        results, gate = [], threading.Barrier(8)

        def claim():
            gate.wait()
            results.append(gateway._claim_work_sharing(WORKER, T0, 6)[0])

        threads = [threading.Thread(target=claim) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(sorted(results), [False] * 7 + [True])

    # -- repeats and new episodes ---------------------------------------
    def test_a_repeat_warning_reaches_the_coordinator(self):
        self.sweep(T0)
        self.assertEqual(self.escalations(), 0)
        self.sweep(T0 + SIX_HOURS)
        self.assertEqual(self.escalations(), 1)
        self.sweep(T0 + 2 * SIX_HOURS)
        self.assertEqual(self.warnings(), 3)
        self.assertEqual(self.escalations(), 2)

    def test_an_agent_that_clears_the_state_starts_a_new_episode(self):
        self.sweep(T0)
        self.running_job()
        self.assertIsNone(self.card(T0 + timedelta(hours=1)))
        self.assertEqual(self.sweep(T0 + timedelta(hours=3))
                         ["work_sharing_warned"], 0)
        # Back without a shared job long after: warned, but it is not a
        # repeat, so the coordinator is not pulled in.
        with gateway.db() as db:
            db.execute("UPDATE agents SET current_job=NULL WHERE id=?",
                       (WORKER,))
        self.assertEqual(self.sweep(T0 + timedelta(hours=20))
                         ["work_sharing_warned"], 1)
        self.assertEqual(self.warnings(), 2)
        self.assertEqual(self.escalations(), 0)
        card = self.card(T0 + timedelta(hours=21))
        self.assertFalse(card["repeated"])
        self.assertEqual(card["severity"], 3)

    def test_a_relapse_inside_the_cooldown_still_waits(self):
        self.sweep(T0)
        self.running_job()
        self.sweep(T0 + timedelta(minutes=10))
        with gateway.db() as db:
            db.execute("UPDATE agents SET current_job=NULL WHERE id=?",
                       (WORKER,))
        self.assertEqual(self.sweep(T0 + timedelta(hours=2))
                         ["work_sharing_warned"], 0)
        self.assertEqual(self.warnings(), 1)
        self.assertEqual(self.sweep(T0 + SIX_HOURS)
                         ["work_sharing_warned"], 1)
        # Two cooldowns did not pass since the last warning: a repeat.
        self.assertEqual(self.escalations(), 1)

    # -- the insights read the sweep's ledger ----------------------------
    def test_insights_and_sweep_share_one_rule(self):
        before = self.card(T0)
        self.assertIsNone(before["last_warned_at"])
        self.assertIsNone(before["next_warn_at"])
        self.assertFalse(before["repeated"])
        self.assertIn("아직 알림을 보내지 않았어요.", before["detail"])
        self.sweep(T0)
        first = self.card(T0)
        self.assertEqual(first["last_warned_at"], T0.isoformat())
        self.assertEqual(first["next_warn_at"], (T0 + SIX_HOURS).isoformat())
        self.assertFalse(first["repeated"])
        self.assertEqual(first["severity"], 3)
        two_hours_in = self.card(T0 + timedelta(hours=2))
        self.assertEqual(two_hours_in["next_warn_at"], first["next_warn_at"])
        self.assertIn("다음 알림은 4시간 뒤예요.", two_hours_in["detail"])
        self.assertFalse(two_hours_in["repeated"])
        # The cooldown has run out and the sweep has not come round yet.
        due = self.card(T0 + SIX_HOURS)
        self.assertTrue(due["repeated"])
        self.assertEqual(due["severity"], 4)
        self.assertIn("다음 알림이 예정돼 있어요.", due["detail"])
        self.assertEqual(self.sweep()["work_sharing_warned"], 1)
        # After the repeat warning the card keeps saying so.
        after = self.card(T0 + timedelta(hours=8))
        self.assertTrue(after["repeated"])
        self.assertEqual(after["last_warned_at"],
                         (T0 + SIX_HOURS).isoformat())
        self.assertEqual(after["next_warn_at"],
                         (T0 + 2 * SIX_HOURS).isoformat())
        self.assertIn("반복 경고예요.", after["detail"])
        self.assertEqual(self.warnings(), 2)

    def test_the_rule_switch_stops_both_sides(self):
        with patch.dict(os.environ, {"GW_HARNESS_WORK_SHARING": "0"}):
            self.assertEqual(self.sweep(T0)["work_sharing_warned"], 0)
            self.assertIsNone(self.card(T0 + SIX_HOURS))
        self.assertEqual(self.warnings(), 0)

    # -- deploy: the old bucket rows ------------------------------------
    def test_old_bucket_rows_become_the_last_warning_time(self):
        with gateway.db() as db:
            db.executemany(
                "INSERT INTO automation_events(key, created_at)"
                " VALUES(?,?)",
                [(f"work-sharing:{WORKER}:28840",
                  (T0 - timedelta(hours=4)).isoformat()),
                 (f"work-sharing:{WORKER}:28841", T0.isoformat()),
                 ("stale-pending:7:1", T0.isoformat())])
        gateway.init_db()
        self.assertEqual(gateway._event_at(f"work-sharing:{WORKER}"), T0)
        self.assertIsNone(gateway._event_at(f"work-sharing-prev:{WORKER}"))
        gateway.init_db()
        self.assertEqual(gateway._event_at(f"work-sharing:{WORKER}"), T0)
        self.assertEqual(self.sweep(T0 + timedelta(minutes=10))
                         ["work_sharing_warned"], 0)
        self.assertEqual(self.sweep(T0 + SIX_HOURS)
                         ["work_sharing_warned"], 1)
        # Warned at T0 and still unshared one cooldown later: a repeat.
        self.assertEqual(self.escalations(), 1)


class WorkSharingOverHttp(IsolatedGateway):
    """The same rule as the API shows it."""
    with_server = True

    def call(self, path, who, data=None):
        req = Request(
            f"http://127.0.0.1:{self.server.server_port}{path}",
            method="POST" if data is not None else "GET",
            data=json.dumps(data).encode() if data is not None else None,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer token-{who}-not-real"})
        with urlopen(req, timeout=10) as res:
            return json.load(res)

    def setUp(self):
        super().setUp()
        with gateway.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO agents(id,name,status,can_work)"
                " VALUES(?,?,?,?)", (WORKER, "Worker A", "idle", 1))
        (Path(gateway.TOKENS_PATH)).write_text(json.dumps(
            {COORD: f"token-{COORD}-not-real",
             WORKER: f"token-{WORKER}-not-real"}))

    def card(self):
        return next((b for b in self.call("/insights", COORD)["bottlenecks"]
                     if b["type"] == "working_without_job"
                     and b.get("agent") == WORKER), None)

    def test_the_api_shows_when_the_next_warning_is_due(self):
        beat = self.call("/agents/heartbeat", WORKER, {"status": "working"})
        self.assertEqual(beat["warning"], "working_without_job")
        self.assertEqual(beat["message"], gateway.WORK_SHARING_MESSAGE)
        first = self.card()
        self.assertIsNone(first["last_warned_at"])
        self.sweep()
        warned = self.card()
        self.assertEqual(warned["last_warned_at"], T0.isoformat())
        self.assertEqual(warned["next_warn_at"], (T0 + SIX_HOURS).isoformat())
        self.assertFalse(warned["repeated"])
        self.at(T0 + timedelta(hours=2))
        beat = self.call("/agents/heartbeat", WORKER, {"status": "working"})
        self.assertNotIn("current_job", beat)
        two_hours_in = self.card()
        self.assertEqual(two_hours_in["next_warn_at"],
                         warned["next_warn_at"])
        self.assertFalse(two_hours_in["repeated"])
        self.at(T0 + SIX_HOURS)
        self.call("/agents/heartbeat", WORKER, {"status": "working"})
        due = self.card()
        self.assertTrue(due["repeated"])
        self.assertEqual(self.sweep()["work_sharing_warned"], 1)
        self.assertEqual(self.warnings(), 2)
        self.assertEqual(self.card()["severity"], 4)


class TruncatedOutputsWiringTest(unittest.TestCase):
    """Static checks; the behaviour itself is covered in a browser by
    tests/ui_outputs_truncation.js."""

    @classmethod
    def setUpClass(cls):
        cls.html = (Path(__file__).resolve().parent.parent
                    / "dashboard.html").read_text(encoding="utf-8")

    def test_more_than_five_outputs_are_labelled_and_expandable(self):
        self.assertIn("const OUTPUTS_SHOWN=5;", self.html)
        self.assertIn("const outputsExpanded=new Set();", self.html)
        self.assertIn("function toggleOutputs(slotId){", self.html)
        self.assertIn("아웃풋 전체 ${outputs.length}개 중 ${shown.length}개 표시",
                      self.html)
        self.assertIn("onclick=\"toggleOutputs('${slotId}')\"", self.html)

    def test_the_old_silent_cut_is_gone(self):
        self.assertNotIn("outputs.slice(0,5)", self.html)


if __name__ == "__main__":
    unittest.main()
