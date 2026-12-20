"""Regression tests for dependency blockers over the PocketCrew HTTP API."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import gateway


class QuietHandler(gateway.Handler):
    def log_message(self, *_args):
        pass


class DependencyBlockersTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patches = (
            patch.object(gateway, "DB_PATH", Path(temp.name) / "test.db"),
            patch.object(gateway, "TOKENS_PATH", Path(temp.name) / "tokens.json"),
            patch.object(gateway, "DEMO", False),
            patch.dict(os.environ, {"GW_OWNER_CIDRS": "127.0.0.1/32",
                                    "GW_NOTIFY_CMD": "", "GW_NOTIFY_WEBHOOK": ""}),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        (Path(temp.name) / "tokens.json").write_text(json.dumps({"owner": "test-owner-token"}))
        gateway.init_db()
        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def job(self, title, *, status="pending", blocked_by=()):
        now = gateway.now_iso()
        with gateway.db() as db:
            return db.execute(
                "INSERT INTO jobs (from_agent,to_agent,title,status,created_at,"
                "updated_at,kind,blocked_by) VALUES (?,?,?,?,?,?,?,?)",
                ("owner", "coordinator", title, status, now, now, "task",
                 json.dumps(blocked_by))).lastrowid

    def request(self, path, method="GET", data=None):
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        req = Request(url, method=method,
                      data=json.dumps(data).encode() if data is not None else None,
                      headers={"Content-Type": "application/json", "Authorization": "Bearer test-owner-token"})
        try:
            with urlopen(req, timeout=5) as res:
                return res.status, json.load(res)
        except HTTPError as res:
            with res:
                return res.code, json.load(res)

    def cards(self):
        status, data = self.request("/insights")
        self.assertEqual(status, 200)
        return data["counts"]["dependency_blocked"], {
            (b["type"], b["job_id"]): b for b in data["bottlenecks"]}

    def test_cancelled_missing_failed_predecessors_have_one_actionable_card(self):
        cancelled = self.job("cancelled predecessor", status="cancelled")
        failed = self.job("failed predecessor", status="failed")
        missing = 99991
        waiter = self.job("waiting for replacements", blocked_by=[cancelled, missing, failed, failed])
        count, cards = self.cards()
        self.assertEqual(count, 1)
        card = cards["dependency_unavailable", waiter]
        self.assertEqual(card["dependencies"], [
            {"id": cancelled, "status": "cancelled"},
            {"id": missing, "status": "missing"},
            {"id": failed, "status": "failed"}])
        self.assertEqual(self.request(f"/jobs/{waiter}/claim", "POST", {})[0], 409)

    def test_cancelled_predecessor_does_not_hide_a_waiting_job(self):
        cancelled = self.job("cancelled", status="cancelled")
        waiter = self.job("blocked only by cancelled", blocked_by=[cancelled])
        count, cards = self.cards()
        self.assertEqual(count, 1)
        self.assertIn(("dependency_unavailable", waiter), cards)
        self.assertEqual(self.request(f"/jobs/{waiter}/claim", "POST", {})[0], 409)

    def test_replace_dependency_through_existing_route_then_claim(self):
        cancelled = self.job("cancelled predecessor", status="cancelled")
        waiter = self.job("waiting", blocked_by=[cancelled])
        replacement = self.job("completed alternative", status="done")
        self.assertEqual(self.request(f"/jobs/{waiter}", "PATCH", {"blocked_by": [replacement]})[0], 200)
        count, cards = self.cards()
        self.assertEqual(count, 0)
        self.assertNotIn(("dependency_unavailable", waiter), cards)
        claim = self.request(f"/jobs/{waiter}/claim", "POST", {})
        self.assertEqual(claim[0], 200)
        self.assertEqual(claim[1]["job"]["status"], "running")

    def test_normal_wait_still_visible_and_counted_per_downstream_job(self):
        a = self.job("predecessor one")
        b = self.job("predecessor two")
        self.job("waiting", blocked_by=[a, b, b])
        self.job("already running", status="running", blocked_by=[a])
        count, cards = self.cards()
        self.assertEqual(count, 1)
        self.assertEqual(cards["dependency", a]["count"], 1)
        self.assertEqual(cards["dependency", b]["count"], 1)

    def test_readiness_notification_requires_all_predecessors_done(self):
        a = self.job("predecessor completed", status="done")
        b = self.job("predecessor cancelled", status="cancelled")
        waiter = self.job("waiting", blocked_by=[a, b])
        with patch.object(gateway, "_auto_message") as notify:
            self.assertEqual(gateway.notify_dependency_ready(gateway.get_job(a)), [])
            notify.assert_not_called()
            with gateway.db() as db:
                db.execute("UPDATE jobs SET status='done' WHERE id=?", (b,))
            self.assertEqual(gateway.notify_dependency_ready(gateway.get_job(b)), [waiter])
            self.assertEqual(gateway.notify_dependency_ready(gateway.get_job(b)), [])
            self.assertEqual(notify.call_count, 1)


if __name__ == "__main__":
    unittest.main()
