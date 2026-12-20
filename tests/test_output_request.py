"""Regression tests for the '결과물 요청' (output_request) feedback flow.

Covers gateway job #596 (issue #9 item 2, #575 reproduction, #581 items 4-5):
  1. kind=output_request gets its own label 「결과물 요청」 and a follow-up job
     whose title/body/acceptance use the output-request wording — no
     decompose/planning instructions leak into it.
  2. kind=decompose is unchanged (label 「쪼개기 요청」, decompose harness).
  3. Request time + followup_job_id are derived server-side from stored
     messages and follow-up jobs (GET /jobs, GET /jobs/{id}, feedback
     response), so a reload/re-render keeps 「요청 완료 · 응답 대기(시각)」
     and only confirmed follow-up statuses are reported.
  4. A re-request while the follow-up is open stacks onto the same job
     (no duplicate follow-up, request_count increments, requested_at
     updates); after it closes a new follow-up is created.
  5. Dashboard wiring: kind output_request, feedback filter includes
     [결과물 요청], server-derived state display, in-flight guard released
     in finally, explicit re-request only after a long unanswered wait.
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


class OutputRequestTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patches = (
            patch.object(gateway, "DB_PATH", Path(temp.name) / "test.db"),
            patch.object(gateway, "TOKENS_PATH", Path(temp.name) / "tokens.json"),
            patch.object(gateway, "DEMO", False),
            patch.dict(os.environ, {"GW_OWNER_CIDRS": "127.0.0.1/32",
                                    "GW_AUTOMATION": "0",
                                    "GW_NOTIFY_CMD": "",
                                    "GW_NOTIFY_WEBHOOK": ""}),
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
    def agent(self, agent_id, status="idle"):
        with gateway.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO agents(id,name,status,last_seen,can_work)"
                " VALUES (?,?,?,?,1)",
                (agent_id, agent_id, status, "2000-01-01T00:00:00+09:00"))

    def job(self, title, *, kind="task", parent_id=None, to_agent="worker",
            status="running"):
        now = gateway.now_iso()
        with gateway.db() as db:
            return db.execute(
                "INSERT INTO jobs (from_agent,to_agent,title,status,created_at,"
                "updated_at,kind,parent_id) VALUES (?,?,?,?,?,?,?,?)",
                ("owner", to_agent, title, status, now, now, kind,
                 parent_id)).lastrowid

    def task_with_story(self, title="결과물 요청 대상 일감"):
        self.agent("worker")
        story = self.job("상위 스토리", kind="story", to_agent="coordinator")
        return self.job(title, parent_id=story, to_agent="worker")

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

    def feedback(self, job_id, kind, message, **extra):
        payload = {"message": message, "kind": kind}
        payload.update(extra)
        return self.request(f"/jobs/{job_id}/feedback", "POST", payload)

    def db_job(self, jid):
        with gateway.db() as db:
            return dict(db.execute("SELECT * FROM jobs WHERE id=?",
                                   (jid,)).fetchone())

    def db_messages(self):
        with gateway.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM messages ORDER BY id")]

    def followups_of(self, task_id):
        with gateway.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM jobs WHERE source_job_id=? ORDER BY id",
                (task_id,))]

    def listing(self, query="/jobs?limit=1000"):
        code, r = self.request(query)
        self.assertEqual(code, 200, r)
        return r["jobs"]

    # -- AC ①: kind/label/follow-up are all output-request specific ------
    def test_output_request_feedback_kind_label_and_followup_job(self):
        task = self.task_with_story()
        code, r = self.feedback(
            task, "output_request",
            "결정 전에 확인할 결과물(파일·링크)을 아웃풋 블록으로 올려줘.")
        self.assertEqual(code, 200, r)
        self.assertEqual(r["feedback"], "결과물 요청")
        self.assertEqual(r["kind"], "output_request")
        fup_id = r["followup_job_id"]
        self.assertIsNotNone(fup_id)
        self.assertEqual(r["output_request"]["followup_job_id"], fup_id)
        self.assertEqual(r["output_request"]["followup_status"], "pending")
        self.assertTrue(r["output_request"]["requested_at"])

        fup = self.db_job(fup_id)
        # Title keeps the follow-up prefix but asks for the deliverable.
        self.assertTrue(fup["title"].startswith(f"[피드백 반영] #{task} "))
        self.assertIn("결과물 아웃풋 제출", fup["title"])
        self.assertNotIn("쪼개", fup["title"])
        self.assertNotIn("분업", fup["title"])
        # Body is the output-request harness — no decompose instructions.
        self.assertIn(gateway.OUTPUT_REQUEST_MARKER, fup["body"])
        self.assertIn("결과물 제출 지침", fup["body"])
        self.assertIn(f"/jobs/{task}/updates", fup["body"])
        self.assertIn(f"/jobs/{task}/files", fup["body"])
        self.assertNotIn("쪼개", fup["body"])
        self.assertNotIn("분업", fup["body"])
        self.assertNotIn("[분할 규칙]", fup["body"])
        self.assertNotIn("PLANNING_HARNESS", fup["body"])
        # Acceptance is about the deliverable, not sub-job structure.
        self.assertIn("결과물", fup["acceptance"])
        self.assertNotIn("쪼개", fup["acceptance"])
        self.assertNotIn("하위 구조", fup["acceptance"])
        self.assertEqual(fup["source_job_id"], task)
        self.assertEqual(fup["kind"], "task")
        self.assertEqual(fup["parent_id"], self.db_job(task)["parent_id"])

        # Collab messages carry the new label and no decompose wording.
        msgs = self.db_messages()
        feedback_msgs = [m["body"] for m in msgs
                         if m["body"].startswith(f"일감 #{task} [결과물 요청]")]
        self.assertTrue(feedback_msgs)
        notices = [m["body"] for m in msgs if "피드백 반영 일감" in m["body"]]
        self.assertTrue(notices)
        self.assertIn("결과물 아웃풋 제출을 맡아줘", notices[-1])
        self.assertNotIn("쪼개기", notices[-1])

    # -- AC ① regression: decompose flow stays unchanged -----------------
    def test_decompose_feedback_still_uses_decompose_harness(self):
        task = self.task_with_story("쪼개기 대상 일감")
        code, r = self.feedback(task, "decompose", "하위 단위로 쪼개서 분업해줘")
        self.assertEqual(code, 200, r)
        self.assertEqual(r["feedback"], "쪼개기 요청")
        fup = self.db_job(r["followup_job_id"])
        self.assertIn("쪼개기·분업 세팅", fup["title"])
        self.assertIn("쪼개고 분업 구조를 세팅해줘", fup["body"])
        self.assertIn("[분할 규칙]", fup["body"])
        self.assertIn("하위 구조·분업·마감·검수기준", fup["acceptance"])
        self.assertNotIn(gateway.OUTPUT_REQUEST_MARKER, fup["body"])
        # A decompose request is not an output_request state.
        self.assertIsNone(r["output_request"])

    def test_plain_feedback_mentioning_output_request_is_not_counted(self):
        task = self.task_with_story()
        code, r = self.feedback(task, "comment",
                                "[결과물 요청] 이라는 말을 본문에 쓴 일반 의견")
        self.assertEqual(code, 200, r)
        self.assertEqual(r["feedback"], "피드백")
        self.assertIsNone(r["output_request"])
        row = next(x for x in self.listing() if x["id"] == task)
        self.assertIsNone(row["output_request"])

    # -- AC ②: server-derived state survives reloads---------------------
    def test_output_request_state_is_server_derived_and_tracks_followup(self):
        task = self.task_with_story()
        code, r = self.feedback(task, "output_request", "결과물 올려줘")
        self.assertEqual(code, 200, r)
        fup_id = r["followup_job_id"]
        requested_at = r["output_request"]["requested_at"]

        rows = self.listing()
        row = next(x for x in rows if x["id"] == task)
        st = row["output_request"]
        self.assertIsNotNone(st)
        self.assertEqual(st["requested_at"], requested_at)
        self.assertEqual(st["request_count"], 1)
        self.assertEqual(st["followup_job_id"], fup_id)
        self.assertEqual(st["followup_status"], "pending")
        self.assertEqual(st["followup_assignee"], "worker")
        # The state comes from stored feedback messages.
        self.assertTrue(any(
            m["body"].startswith(f"일감 #{task} [결과물 요청]")
            for m in row["feedback"]))

        # Derived even when the follow-up job is not on the returned page
        # (status filter excludes the pending follow-up).
        filtered = self.listing("/jobs?status=running")
        self.assertNotIn(fup_id, [x["id"] for x in filtered])
        frow = next(x for x in filtered if x["id"] == task)
        self.assertEqual(frow["output_request"]["followup_job_id"], fup_id)

        # Single-job GET carries the same derived state.
        code, one = self.request(f"/jobs/{task}")
        self.assertEqual(code, 200)
        self.assertEqual(one["job"]["output_request"]["followup_job_id"], fup_id)
        self.assertEqual(one["job"]["output_request"]["requested_at"],
                         requested_at)

        # Follow-up claimed/running -> confirmed 「요청 확인됨」 status source.
        code, claimed = self.request(f"/jobs/{fup_id}/claim", "POST", {})
        self.assertEqual(code, 200, claimed)
        st = next(x for x in self.listing() if x["id"] == task)["output_request"]
        self.assertEqual(st["followup_status"], "running")

        # Follow-up done -> done.
        code, done = self.request(f"/jobs/{fup_id}/complete", "POST",
                                  {"result": "결과물 제출", "force": True})
        self.assertEqual(code, 200, done)
        st = next(x for x in self.listing() if x["id"] == task)["output_request"]
        self.assertEqual(st["followup_status"], "done")

        # Follow-up failed/cancelled -> server reports that terminal status.
        with gateway.db() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (fup_id,))
        st = next(x for x in self.listing() if x["id"] == task)["output_request"]
        self.assertEqual(st["followup_status"], "failed")

    # -- AC ③: re-request path ------------------------------------------
    def test_rerequest_stacks_on_open_followup_and_updates_time(self):
        task = self.task_with_story()
        code, r1 = self.feedback(task, "output_request", "결과물 올려줘")
        self.assertEqual(code, 200, r1)
        fup1 = r1["followup_job_id"]
        # Backdate the first request so the new request time is distinct.
        with gateway.db() as db:
            db.execute("UPDATE messages SET created_at=? WHERE job_id=?"
                       " AND body LIKE ?", ("2020-01-01T00:00:00+09:00",
                                            task, f"일감 #{task} [결과물 요청]%"))
        at1 = next(x for x in self.listing()
                   if x["id"] == task)["output_request"]["requested_at"]
        self.assertEqual(at1, "2020-01-01T00:00:00+09:00")
        code, r2 = self.feedback(task, "output_request",
                                 "아직 결과물이 없어 다시 요청해요")
        self.assertEqual(code, 200, r2)
        self.assertEqual(r2["followup_job_id"], fup1)
        self.assertEqual(r2["output_request"]["followup_job_id"], fup1)
        self.assertEqual(r2["output_request"]["request_count"], 2)
        self.assertNotEqual(r2["output_request"]["requested_at"], at1)
        self.assertEqual(r2["output_request"]["requested_at"],
                         next(m["created_at"] for m in self.db_messages()
                              if m["job_id"] == task and
                              m["body"].startswith(f"일감 #{task} [결과물 요청]")
                              and m["id"] > 0 and
                              "다시 요청해요" in m["body"]))
        # No duplicate follow-up job was created.
        self.assertEqual(len(self.followups_of(task)), 1)
        # Stacked message to the assignee says 재요청 on the existing job.
        stacked = [m for m in self.db_messages()
                   if m["job_id"] == fup1 and "재요청" in m["body"]]
        self.assertTrue(stacked)
        # Listing reflects the latest request time + count.
        st = next(x for x in self.listing() if x["id"] == task)["output_request"]
        self.assertEqual(st["request_count"], 2)
        self.assertEqual(st["requested_at"], r2["output_request"]["requested_at"])

    def test_rerequest_after_followup_closed_creates_new_followup(self):
        task = self.task_with_story()
        code, r1 = self.feedback(task, "output_request", "결과물 올려줘")
        self.assertEqual(code, 200, r1)
        fup1 = r1["followup_job_id"]
        with gateway.db() as db:
            db.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (fup1,))
        code, r2 = self.feedback(task, "output_request",
                                 "결과물이 아직 없어 다시 요청해요")
        self.assertEqual(code, 200, r2)
        fup2 = r2["followup_job_id"]
        self.assertIsNotNone(fup2)
        self.assertNotEqual(fup2, fup1)
        self.assertEqual(r2["output_request"]["followup_job_id"], fup2)
        self.assertEqual(r2["output_request"]["followup_status"], "pending")
        self.assertEqual(r2["output_request"]["request_count"], 2)
        self.assertEqual(len(self.followups_of(task)), 2)
        self.assertIn("결과물 아웃풋 제출", self.db_job(fup2)["title"])

    def test_followup_created_with_output_request_keeps_idempotent_prefix(self):
        """The follow-up prefix is unchanged so dedupe/orphan logic still finds it."""
        task = self.task_with_story()
        code, r = self.feedback(task, "output_request", "결과물 올려줘")
        self.assertEqual(code, 200, r)
        fup = self.db_job(r["followup_job_id"])
        self.assertTrue(fup["title"].startswith(
            ("[피드백 반영]", "[이어받기]")))
        self.assertEqual(gateway._source_ref(fup), task)
        self.assertTrue(gateway._is_output_request_followup(fup))
        self.assertFalse(gateway._is_output_request_followup(
            {"title": f"[피드백 반영] #{task} x 쪼개기·분업 세팅",
             "body": "decompose"}))

    # -- AC ③/documentation regressions: dashboard wiring ----------------
    def test_dashboard_wiring_for_output_request(self):
        html = (Path(__file__).resolve().parent.parent
                / "dashboard.html").read_text(encoding="utf-8")
        # requestOutput sends kind output_request (not decompose).
        self.assertIn('kind:"output_request"', html)
        self.assertNotIn('kind:"decompose"});\n    if(btn)btn.textContent='
                         '"✅ 담당에게 요청했어요"', html)
        # Feedback filter regex includes [결과물 요청].
        self.assertIn("쪼개기 요청|결과물 요청|답변", html)
        # Status text uses server-derived state and only confirmed statuses.
        self.assertIn("요청 완료 · 응답 대기", html)
        self.assertIn("요청 확인됨 · 작업 중", html)
        self.assertIn("요청 처리 완료", html)
        self.assertIn("j.output_request", html)
        self.assertIn("(요청 시각 ", html)
        self.assertIn("후속 일감", html)
        # Explicit re-request path for long-unanswered requests.
        self.assertIn("OUTPUT_REREQUEST_AFTER_MS", html)
        self.assertIn("24*60*60*1000", html)
        self.assertIn("canRerequestOutput", html)
        self.assertIn("결과물 다시 요청", html)
        # In-flight guard is released in finally; no silent permanent block.
        fn = html[html.index("async function requestOutput"):
                  html.index("function attachmentsHtml")]
        self.assertIn("finally", fn)
        self.assertIn("outputReqSet.delete(jobId)", fn)
        self.assertNotIn("중복 요청 방지", fn)
        # Re-render after request comes from refresh() (server state).
        self.assertIn("await refresh(); // re-render from server-derived "
                      "output_request state", fn)
        # '결과물 없음' branch routes through outputRequestHtml.
        self.assertIn("${outputRequestHtml(j)}", html)
        # Server label branch for the new kind.
        self.assertEqual(gateway.FEEDBACK_LABELS.get("output_request"),
                         "결과물 요청")
        self.assertIn("output_request", gateway.FEEDBACK_LABELS)


if __name__ == "__main__":
    unittest.main()
