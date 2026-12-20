"""Browser check of the truncated-output label on decision cards
(issue #9 item 3). Optional: runs only where node and playwright are
available, otherwise it is skipped.

  NODE_PATH=<node_modules holding playwright> python -m unittest tests.test_outputs_truncation_ui

Starts an isolated gateway (temporary DB, test token), seeds one decision
with 5 body outputs and one with 6, and drives tests/ui_outputs_truncation.js.

To see the behaviour without the fix, serve an older dashboard.html and
expect the old result:
  GW_TEST_DASHBOARD_HTML=<old dashboard.html> GW_TEST_EXPECT=before \\
    NODE_PATH=... python -m unittest tests.test_outputs_truncation_ui
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import gateway

TOKEN = "test-owner-token-not-real"
HERE = Path(__file__).resolve().parent


class QuietHandler(gateway.Handler):
    def log_message(self, *_args):
        pass


def playwright_available():
    if not shutil.which("node"):
        return False, "node not found"
    probe = subprocess.run(["node", "-e", "require('playwright')"],
                           capture_output=True, text=True, timeout=60)
    if probe.returncode != 0:
        return False, ("playwright for node not found (set NODE_PATH to a"
                       " node_modules that has it)")
    return True, ""


def _chat_schema():
    """Trees that have chat rooms create their tables once per process;
    this test uses a fresh database each time."""
    rooms = getattr(gateway, "chatrooms", None)
    if rooms is not None:
        rooms._ready = False
        rooms.init_schema()


class TruncatedOutputsUiTest(unittest.TestCase):
    def setUp(self):
        ok, why = playwright_available()
        if not ok:
            self.skipTest(why)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        patches = (
            patch.object(gateway, "DB_PATH", self.base / "test.db"),
            patch.object(gateway, "TOKENS_PATH", self.base / "tokens.json"),
            patch.object(gateway, "DEMO", False),
            patch.dict(os.environ, {"GW_OWNER_CIDRS": "",
                                    "GW_NOTIFY_CMD": "",
                                    "GW_NOTIFY_WEBHOOK": "",
                                    "GW_AUTOMATION": "0"}),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        older = os.environ.get("GW_TEST_DASHBOARD_HTML")
        if older:
            served = self.base / "older"
            served.mkdir()
            shutil.copy(older, served / "dashboard.html")
            p = patch.object(gateway, "BASE", served)
            p.start()
            self.addCleanup(p.stop)
        self.expect = os.environ.get("GW_TEST_EXPECT", "after")
        (self.base / "tokens.json").write_text(json.dumps({"owner": TOKEN}))
        gateway.init_db()
        _chat_schema()
        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0),
                                                  QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever,
                                  kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        if os.environ.get("GW_TEST_SHOTS"):
            Path(os.environ["GW_TEST_SHOTS"]).mkdir(parents=True, exist_ok=True)
        chain = None
        for kind, title in (("goal", "결과물 표시 확인"), ("epic", "브라우저 확인"),
                            ("story", "아웃풋 5개와 6개")):
            body = {"to_agent": "coordinator", "title": title,
                    "body": "isolated browser test", "kind": kind,
                    "acceptance": "isolated browser test"}
            if chain is not None:
                body["parent_id"] = chain
            chain = self.call("/jobs", body)["job"]["id"]
        self.story = chain
        self.meta = {"decisions": [
            {"job": job, "decision": decision, "outputs": outputs}
            for outputs, job, decision in
            (self.seed(5), self.seed(6))]}

    def call(self, path, data=None):
        req = Request(self.url + path, method="POST" if data else "GET",
                      data=json.dumps(data).encode() if data else None,
                      headers={"Content-Type": "application/json",
                               "Authorization": f"Bearer {TOKEN}"})
        try:
            with urlopen(req, timeout=10) as res:
                return json.load(res)
        except HTTPError as res:
            self.fail(f"{path}: HTTP {res.code} {res.read()[:200]!r}")

    def seed(self, outputs):
        job = self.call("/jobs", {"to_agent": "coordinator",
                                  "title": f"아웃풋 {outputs}개 일감",
                                  "body": "isolated browser test",
                                  "kind": "task",
                                  "parent_id": self.story})["job"]["id"]
        for n in range(1, outputs + 1):
            self.call(f"/jobs/{job}/updates",
                      {"type": "output", "title": f"아웃풋 {n}",
                       "body": f"{n}번째 본문형 아웃풋입니다."})
        decision = self.call(f"/jobs/{job}/updates",
                             {"type": "decision", "title": "확인해 주세요",
                              "body": "결정 본문"})["update_id"]
        return outputs, job, decision

    def browser(self):
        env = dict(os.environ, GW_UI_URL=self.url, GW_UI_TOKEN=TOKEN,
                   GW_UI_META=json.dumps(self.meta),
                   GW_UI_SHOTS=os.environ.get("GW_TEST_SHOTS", ""))
        run = subprocess.run(["node", str(HERE / "ui_outputs_truncation.js")],
                             env=env, capture_output=True, text=True,
                             timeout=240)
        self.assertNotIn("fatal", run.stdout, run.stderr[-800:])
        return json.loads(run.stdout.strip().splitlines()[-1])

    def test_six_outputs_are_labelled_and_expand(self):
        seen = self.browser()
        six, five = seen["decisions"]["desktop:6"], seen["decisions"]["desktop:5"]
        if self.expect == "before":
            # The old dashboard cut the list without a word.
            self.assertEqual((six["closed"]["rows"], six["closed"]["label"]),
                             (5, None))
            return
        self.assertEqual(
            (six["closed"]["rows"], six["closed"]["label"],
             six["closed"]["button"]),
            (5, "📦 아웃풋 전체 6개 중 5개 표시", "모두 보기 (1개 더)"))
        self.assertEqual(
            (six["opened"]["rows"], six["opened"]["label"],
             six["opened"]["button"]),
            (6, "📦 아웃풋 전체 6개 중 6개 표시", "접기"))
        self.assertEqual(six["keptAfterRender"], 6)
        self.assertEqual(
            (six["reclosed"]["rows"], six["reclosed"]["button"]),
            (5, "모두 보기 (1개 더)"))
        # Exactly five: everything shown, no label.
        self.assertEqual((five["closed"]["rows"], five["closed"]["label"],
                          five["closed"]["button"]), (5, None, None))

    def test_no_script_errors_or_layout_overflow(self):
        if self.expect == "before":
            self.skipTest("the old dashboard has nothing to expand")
        seen = self.browser()
        self.assertEqual(seen["errors"], [])
        self.assertEqual(seen["csp"], [])
        phone = seen["decisions"]["phone:6"]
        self.assertEqual(phone["closed"]["rows"], 5)
        self.assertEqual(phone["opened"]["rows"], 6)
        self.assertFalse(phone["closed"]["overflows"])
        self.assertFalse(seen["phonePageOverflows"])


if __name__ == "__main__":
    unittest.main()
