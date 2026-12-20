"""Regression tests for decision supersede + atomic resolve transitions.

Covers gateway job #595 (issue #9 item 1, #575 reproduction, #581 review):
  1. A new decision never auto-supersedes open decisions on the same job.
  2. supersedes_id is the only way to replace a decision: same job,
     type=decision, status=open; a closed target is refused with 409 and
     the new decision is not created.
  3. reconcile_open_blocks() no longer supersedes older open decisions.
  4. resolve is an atomic open->status transition: 0 rows -> 409 with the
     current status and latest_open_decision_id, and no message/touch
     side effects run.
  5. Resolving decision B never supersedes sibling decision A (#581 item 1).
  6. An approved decision cannot be overwritten by a late rejected/resolve.
"""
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


class DecisionAtomicTest(unittest.TestCase):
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
        (Path(temp.name) / "tokens.json").write_text(
            json.dumps({"owner": "test-owner-token"}))
        gateway.init_db()
        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever,
                                  kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    # -- helpers ---------------------------------------------------------
    def job(self, title="decision job", *, status="running", to_agent="coordinator"):
        now = gateway.now_iso()
        with gateway.db() as db:
            return db.execute(
                "INSERT INTO jobs (from_agent,to_agent,title,status,created_at,"
                "updated_at,kind) VALUES (?,?,?,?,?,?,?)",
                ("worker", to_agent, title, status, now, now, "task")).lastrowid

    def agent(self, agent_id, status="idle"):
        with gateway.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO agents(id,name,status,last_seen)"
                " VALUES (?,?,?,?)",
                (agent_id, agent_id, status, "2000-01-01T00:00:00+09:00"))

    def request(self, path, method="GET", data=None):
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        req = Request(url, method=method,
                      data=json.dumps(data).encode() if data is not None else None,
                      headers={"Content-Type": "application/json",
                               "Authorization": "Bearer test-owner-token"})
        try:
            with urlopen(req, timeout=5) as res:
                return res.status, json.load(res)
        except HTTPError as res:
            with res:
                return res.code, json.load(res)

    def decision(self, job_id, title, **extra):
        payload = {"type": "decision", "title": title, "body": "options A/B"}
        payload.update(extra)
        return self.request(f"/jobs/{job_id}/updates", "POST", payload)

    def resolve(self, uid, status, note=""):
        return self.request(f"/updates/{uid}/resolve", "POST",
                            {"status": status, "note": note})

    def row(self, uid):
        with gateway.db() as db:
            return dict(db.execute(
                "SELECT * FROM job_updates WHERE id=?", (uid,)).fetchone())

    def messages(self):
        with gateway.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM messages ORDER BY id")]

    def agent_row(self, agent_id):
        with gateway.db() as db:
            row = db.execute("SELECT * FROM agents WHERE id=?",
                             (agent_id,)).fetchone()
            return dict(row) if row else None

    # -- AC 1: two decisions stay open together --------------------------
    def test_new_decision_does_not_supersede_older_open_decision(self):
        jid = self.job()
        code, a = self.decision(jid, "시안 A/B 선택")
        self.assertEqual(code, 201, a)
        self.assertEqual(a["superseded_decisions"], 0)
        code, b = self.decision(jid, "예산 선택")
        self.assertEqual(code, 201, b)
        self.assertEqual(b["superseded_decisions"], 0)
        self.assertEqual(self.row(a["update_id"])["status"], "open")
        self.assertEqual(self.row(b["update_id"])["status"], "open")

    def test_reconcile_keeps_every_open_decision(self):
        jid = self.job()
        _, a = self.decision(jid, "시안 A/B 선택")
        _, b = self.decision(jid, "예산 선택")
        result = gateway.reconcile_open_blocks()
        self.assertEqual(result, {"closed": 0, "superseded": 0})
        self.assertEqual(self.row(a["update_id"])["status"], "open")
        self.assertEqual(self.row(b["update_id"])["status"], "open")
        # Terminal-job cleanup still works.
        with gateway.db() as db:
            db.execute("UPDATE jobs SET status='done' WHERE id=?", (jid,))
        result = gateway.reconcile_open_blocks()
        self.assertEqual(result["closed"], 2)
        self.assertEqual(self.row(a["update_id"])["status"], "resolved")
        self.assertEqual(self.row(b["update_id"])["status"], "resolved")

    # -- AC 2: explicit supersedes_id ------------------------------------
    def test_explicit_supersedes_id_replaces_only_the_named_open_decision(self):
        jid = self.job()
        _, a = self.decision(jid, "시안 A/B 선택")
        _, b = self.decision(jid, "예산 선택")
        code, c = self.decision(jid, "개정 시안 선택",
                                supersedes_id=a["update_id"])
        self.assertEqual(code, 201, c)
        self.assertEqual(c["superseded_decisions"], 1)
        self.assertEqual(c["supersedes_id"], a["update_id"])
        row_a = self.row(a["update_id"])
        self.assertEqual(row_a["status"], "superseded")
        self.assertIn(f"#{c['update_id']}", row_a["resolution"])
        # Unrelated open decision B is untouched, new decision C is open.
        self.assertEqual(self.row(b["update_id"])["status"], "open")
        self.assertEqual(self.row(c["update_id"])["status"], "open")
        self.assertEqual(gateway.reconcile_open_blocks()["superseded"], 0)
        self.assertEqual(self.row(b["update_id"])["status"], "open")

    def test_supersedes_id_validation_refuses_bad_targets_without_creating(self):
        jid = self.job()
        other = self.job("other job")
        _, a = self.decision(jid, "A")
        _, b = self.decision(jid, "B")
        self.assertEqual(self.resolve(b["update_id"], "approved")[0], 200)
        _, other_dec = self.decision(other, "다른 일감 결정")
        # non-decision update on the same job
        code, blk = self.request(f"/jobs/{jid}/updates", "POST",
                                 {"type": "blocker", "title": "막힘",
                                  "body": "why"})
        self.assertEqual(code, 201, blk)

        def count():
            with gateway.db() as db:
                return db.execute(
                    "SELECT COUNT(*) FROM job_updates WHERE job_id=?",
                    (jid,)).fetchone()[0]

        before = count()
        # missing target -> 404
        code, r = self.decision(jid, "x", supersedes_id=999999)
        self.assertEqual(code, 404, r)
        # target on another job -> 400
        code, r = self.decision(jid, "x", supersedes_id=other_dec["update_id"])
        self.assertEqual(code, 400, r)
        # target is not a decision -> 400
        code, r = self.decision(jid, "x", supersedes_id=blk["update_id"])
        self.assertEqual(code, 400, r)
        # closed target (approved) -> 409 with current status + latest open
        code, r = self.decision(jid, "x", supersedes_id=b["update_id"])
        self.assertEqual(code, 409, r)
        self.assertEqual(r["status"], "approved")
        self.assertEqual(r["latest_open_decision_id"], a["update_id"])
        # bad type / non-decision registration -> 400
        code, r = self.decision(jid, "x", supersedes_id="abc")
        self.assertEqual(code, 400, r)
        code, r = self.decision(jid, "x", supersedes_id=True)
        self.assertEqual(code, 400, r)
        code, r = self.request(f"/jobs/{jid}/updates", "POST",
                               {"type": "output", "title": "out", "body": "o",
                                "supersedes_id": a["update_id"]})
        self.assertEqual(code, 400, r)
        # none of the refused calls created an update
        self.assertEqual(count(), before)
        self.assertEqual(self.row(a["update_id"])["status"], "open")

    # -- AC 3: atomic resolve, no side effects on 409 --------------------
    def test_resolve_superseded_decision_is_409_without_message_or_touch(self):
        jid = self.job()
        self.agent("coordinator")
        _, a = self.decision(jid, "A")
        _, b = self.decision(jid, "B", supersedes_id=a["update_id"])
        msg_before = len(self.messages())
        agent_before = self.agent_row("coordinator")
        code, r = self.resolve(a["update_id"], "approved", "구 화면에서 늦게 승인")
        self.assertEqual(code, 409, r)
        self.assertEqual(r["status"], "superseded")
        self.assertEqual(r["type"], "decision")
        self.assertEqual(r["latest_open_decision_id"], b["update_id"])
        self.assertEqual(self.row(a["update_id"])["status"], "superseded")
        self.assertEqual(len(self.messages()), msg_before)
        self.assertEqual(self.agent_row("coordinator"), agent_before)

    def test_second_resolve_of_blocker_is_409_without_touch_or_message(self):
        jid = self.job(to_agent="worker")
        self.agent("worker")
        code, blk = self.request(f"/jobs/{jid}/updates", "POST",
                                 {"type": "blocker", "title": "막힘",
                                  "body": "why"})
        self.assertEqual(code, 201, blk)
        code, _ = self.resolve(blk["update_id"], "resolved", "first")
        self.assertEqual(code, 200)
        self.assertEqual(self.row(blk["update_id"])["status"], "resolved")
        # Make the next touch detectable.
        with gateway.db() as db:
            db.execute("UPDATE agents SET status='idle', last_seen=?"
                       " WHERE id='worker'", ("2000-01-01T00:00:00+09:00",))
        msg_before = len(self.messages())
        agent_before = self.agent_row("worker")
        code, r = self.resolve(blk["update_id"], "resolved", "second")
        self.assertEqual(code, 409, r)
        self.assertEqual(r["status"], "resolved")
        self.assertEqual(r["type"], "blocker")
        self.assertEqual(len(self.messages()), msg_before)
        self.assertEqual(self.agent_row("worker"), agent_before)

    # -- AC 4: approved -> rejected is refused ---------------------------
    def test_late_rejected_does_not_overwrite_approved_decision(self):
        jid = self.job()
        _, a = self.decision(jid, "A")
        _, c = self.decision(jid, "C")
        code, r = self.resolve(a["update_id"], "approved", "승인")
        self.assertEqual(code, 200, r)
        msg_before = len(self.messages())
        code, r = self.resolve(a["update_id"], "rejected", "두 번째 클릭")
        self.assertEqual(code, 409, r)
        self.assertEqual(r["status"], "approved")
        self.assertEqual(r["latest_open_decision_id"], c["update_id"])
        row = self.row(a["update_id"])
        self.assertEqual(row["status"], "approved")
        self.assertEqual(row["resolution"], "승인")
        self.assertEqual(len(self.messages()), msg_before)

    # -- #581 item 1: approving B must not supersede sibling A ----------
    def test_resolving_decision_b_does_not_supersede_decision_a(self):
        jid = self.job()
        _, a = self.decision(jid, "A")
        _, b = self.decision(jid, "B")
        code, r = self.resolve(b["update_id"], "approved", "B 승인")
        self.assertEqual(code, 200, r)
        self.assertEqual(self.row(b["update_id"])["status"], "approved")
        self.assertEqual(self.row(a["update_id"])["status"], "open")
        code, r = self.resolve(a["update_id"], "rejected", "A 반려")
        self.assertEqual(code, 200, r)
        self.assertEqual(self.row(a["update_id"])["status"], "rejected")

    # -- harness description & dashboard wiring --------------------------
    def test_harness_description_describes_explicit_supersede_only(self):
        desc = {rid: d for rid, _l, d in gateway.HARNESS_RULES}[
            "decision_cleanup"]
        self.assertIn("자동으로 대체되지", desc)
        self.assertIn("supersedes_id", desc)

    def test_dashboard_handles_409_without_retry(self):
        html = (Path(__file__).resolve().parent.parent
                / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("e.status===409", html)
        self.assertIn("이미 변경된 결정입니다", html)
        self.assertIn("새 의사결정을 등록", html)
        self.assertIn("goLatestDecision", html)
        # the conflict branch must not offer a retry button
        conflict = html[html.index("if(e.conflict){"):
                        html.index("return `<div class=\"dec-error\">⚠️ ${esc(e.msg)}",
                                    html.index("if(e.conflict){"))]
        self.assertNotIn("다시 시도", conflict)


if __name__ == "__main__":
    unittest.main()
