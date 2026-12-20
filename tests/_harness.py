"""Shared zero-dependency in-process HTTP harness for PocketCrew regression tests."""
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import gateway

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TOKENS = {
    "owner": "test-owner-token",
    "coordinator": "test-coord-token",
}


class QuietHandler(gateway.Handler):
    def log_message(self, *_args):
        pass


class GatewayTestCase(unittest.TestCase):
    demo_mode = False
    owner_cidrs = ""  # strict Bearer/Cookie auth by default

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.tokens_path = tmp / "tokens.json"
        self.tokens_path.write_text(json.dumps(DEFAULT_TOKENS), encoding="utf-8")
        self._created_file_dirs = []
        self.addCleanup(self._cleanup_uploaded_files)

        patches = (
            patch.object(gateway, "DB_PATH", tmp / "test.db"),
            patch.object(gateway, "TOKENS_PATH", self.tokens_path),
            patch.object(gateway, "SESSION_SECRET_PATH", tmp / ".session-secret"),
            patch.object(gateway, "DEMO", self.demo_mode),
            patch.object(gateway, "_auth_failures", {}),
            patch.object(gateway, "_last_seen_touch", {}),
            patch.object(gateway.Handler, "_pair_starts", {}),
            patch.dict(os.environ, {
                "GW_OWNER_CIDRS": self.owner_cidrs,
                "GW_NOTIFY_CMD": "",
                "GW_NOTIFY_WEBHOOK": "",
            }),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        if getattr(gateway, "chatrooms", None) is not None:
            gateway.chatrooms._ready = False
        gateway.init_db()
        if self.demo_mode:
            gateway.seed_demo()

        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self._thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}
        )
        self._thread.start()
        self.addCleanup(self._thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _cleanup_uploaded_files(self):
        for job_id in self._created_file_dirs:
            shutil.rmtree(gateway.BASE / "files" / str(job_id), ignore_errors=True)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server.server_port}"

    def req(self, method, path, payload=None, *, token="owner", cookie=None,
            raw=None, headers=None):
        """Return (status, parsed_json_or_bytes, response_headers)."""
        hdrs = {"User-Agent": "pocketcrew-test/1.0"}
        if token is not None:
            tok = DEFAULT_TOKENS.get(token, token)
            hdrs["Authorization"] = f"Bearer {tok}"
        if cookie:
            hdrs["Cookie"] = cookie
        if raw is not None:
            data = raw
        elif payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        else:
            data = None
        if headers:
            hdrs.update(headers)
        request = Request(self.base_url + path, method=method, data=data, headers=hdrs)
        try:
            with urlopen(request, timeout=5) as resp:
                body = resp.read()
                try:
                    return resp.status, json.loads(body), resp.headers
                except ValueError:
                    return resp.status, body, resp.headers
        except HTTPError as err:
            with err:
                body = err.read()
                try:
                    return err.code, json.loads(body or b"{}"), err.headers
                except ValueError:
                    return err.code, body, err.headers
