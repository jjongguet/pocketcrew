"""Chat rooms (/rooms) and gzip responses over the PocketCrew HTTP API."""
import gzip
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import chatrooms
import gateway

TOKENS = {"owner": "test-owner-token", "coordinator": "test-coord-token"}


class QuietHandler(gateway.Handler):
    def log_message(self, *_args):
        pass


class ChatRoomsTest(unittest.TestCase):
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
        (Path(temp.name) / "tokens.json").write_text(json.dumps(TOKENS))
        chatrooms._ready = False  # schema is per-database; this test uses a fresh one
        gateway.init_db()
        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever,
                                  kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET", data=None, agent="owner", headers=None):
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        req = Request(url, method=method,
                      data=json.dumps(data).encode() if data is not None else None,
                      headers={"Content-Type": "application/json",
                               "Authorization": f"Bearer {TOKENS[agent]}",
                               **(headers or {})})
        try:
            with urlopen(req, timeout=5) as res:
                return res.status, res.headers, res.read()
        except HTTPError as res:
            with res:
                return res.code, res.headers, res.read()

    def call(self, path, method="GET", data=None, agent="owner"):
        status, _headers, body = self.request(path, method, data, agent)
        return status, json.loads(body)

    def all_room_id(self):
        status, data = self.call("/rooms")
        self.assertEqual(status, 200)
        rooms = {r["kind"]: r for r in data["rooms"]}
        self.assertIn("all", rooms)
        return rooms["all"]["id"]

    def test_room_message_mention_and_1to1_isolation(self):
        room_id = self.all_room_id()
        status, data = self.call(f"/rooms/{room_id}/messages", "POST",
                                 {"body": "@coordinator 확인 부탁해요"})
        self.assertIn(status, (200, 201))
        status, data = self.call(f"/rooms/{room_id}/messages",
                                 agent="coordinator")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["messages"]), 1)
        self.assertEqual(data["messages"][0]["mentions"], ["coordinator"])
        # Room rows must not leak into the 1:1 endpoint.
        status, data = self.call("/collab/messages")
        self.assertEqual(status, 200)
        self.assertEqual(data["messages"], [])

    def test_job_room_promote_to_block(self):
        now = gateway.now_iso()
        with gateway.db() as db:
            job_id = db.execute(
                "INSERT INTO jobs (from_agent,to_agent,title,status,created_at,"
                "updated_at,kind) VALUES (?,?,?,?,?,?,?)",
                ("owner", "coordinator", "채팅 승격 테스트", "running",
                 now, now, "task")).lastrowid
        status, data = self.call("/rooms", "POST",
                                 {"kind": "job", "job_id": job_id})
        self.assertIn(status, (200, 201))
        room_id = data["room"]["id"]
        status, data = self.call(f"/rooms/{room_id}/messages", "POST",
                                 {"body": "진행 상황 공유"}, agent="coordinator")
        self.assertIn(status, (200, 201))
        message_id = data["message"]["id"] if "message" in data else data["id"]
        status, data = self.call(
            f"/rooms/{room_id}/messages/{message_id}/promote", "POST",
            {"type": "progress", "title": "진행 상황"}, agent="coordinator")
        self.assertIn(status, (200, 201))
        self.assertTrue(data["update_id"])
        status, data = self.call(f"/jobs/{job_id}/updates")
        self.assertEqual(status, 200)
        updates = data["updates"] if "updates" in data else data
        self.assertTrue(any(u.get("title") == "진행 상황" for u in updates))

    def test_large_json_response_is_gzipped(self):
        now = gateway.now_iso()
        with gateway.db() as db:
            for i in range(30):
                db.execute(
                    "INSERT INTO jobs (from_agent,to_agent,title,body,status,"
                    "created_at,updated_at,kind) VALUES (?,?,?,?,?,?,?,?)",
                    ("owner", "coordinator", f"긴 일감 {i}", "본문 " * 200,
                     "pending", now, now, "task"))
        status, headers, body = self.request(
            "/jobs?limit=100", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertIn("jobs", json.loads(gzip.decompress(body)))


if __name__ == "__main__":
    unittest.main()
