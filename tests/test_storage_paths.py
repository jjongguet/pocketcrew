"""Regression tests for data-dir storage paths, icon generation, and build config."""
import importlib.util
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

ROOT = Path(__file__).resolve().parent.parent


class QuietHandler(gateway.Handler):
    def log_message(self, *_args):
        pass


class StorageAndBuildConfigTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data_dir = Path(self.temp.name) / "data"
        self.data_dir.mkdir()
        self.db_path = self.data_dir / "gateway.db"
        self.tokens_path = self.data_dir / "tokens.json"
        self.tokens_path.write_text(json.dumps({"owner": "tok-owner", "coordinator": "tok-coord"}))
        patches = (
            patch.object(gateway, "DB_PATH", self.db_path),
            patch.object(gateway, "TOKENS_PATH", self.tokens_path),
            patch.object(gateway, "SESSION_SECRET_PATH", None),
            patch.object(gateway, "DEMO", False),
            patch.dict(os.environ, {"GW_OWNER_CIDRS": "", "GW_DATA_DIR": "",
                                    "GW_NOTIFY_CMD": "", "GW_NOTIFY_WEBHOOK": ""}),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        gateway.init_db()
        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _req(self, path, method="GET", body=None, token="tok-owner", content_type="application/json"):
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None and isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            headers["Content-Type"] = content_type
        else:
            data = body
        req = Request(url, method=method, data=data, headers=headers)
        try:
            with urlopen(req, timeout=5) as res:
                return res.status, res.headers, res.read()
        except HTTPError as res:
            with res:
                return res.code, res.headers, res.read()

    def test_session_secret_and_uploads_use_db_data_dir(self):
        status, headers, _ = self._req("/session", method="POST", body={})
        self.assertEqual(status, 200)
        self.assertIn("gw_session=", headers.get("Set-Cookie", ""))
        self.assertTrue((self.data_dir / ".session-secret").exists())
        self.assertFalse((ROOT / ".session-secret").exists())

        status, _, raw = self._req("/jobs", method="POST", body={
            "to_agent": "coordinator", "kind": "goal",
            "title": "storage test", "acceptance": "file saved in data_dir",
        })
        self.assertEqual(status, 201)
        job_id = json.loads(raw)["job"]["id"]

        status, _, raw = self._req(
            f"/jobs/{job_id}/files?name=hello.txt", method="POST", body=b"payload-bytes"
        )
        self.assertEqual(status, 201)
        uid = json.loads(raw)["update_id"]
        saved = self.data_dir / "files" / str(job_id) / "hello.txt"
        self.assertTrue(saved.exists())
        self.assertFalse((ROOT / "files" / str(job_id) / "hello.txt").exists())

        status, _, data = self._req(f"/files/{uid}")
        self.assertEqual(status, 200)
        self.assertEqual(data, b"payload-bytes")

        status, _, raw = self._req("/files")
        self.assertEqual(status, 200)
        files = json.loads(raw)["files"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["size"], len(b"payload-bytes"))

    def test_resolve_stored_file_blocks_traversal_and_absolute_paths(self):
        self.assertIsNone(gateway._resolve_stored_file("../gateway.py"))
        self.assertIsNone(gateway._resolve_stored_file("/etc/passwd"))
        self.assertIsNone(gateway._resolve_stored_file(""))

    def test_make_icons_web_only_creates_only_pwa_icons(self):
        spec = importlib.util.spec_from_file_location("make_icons", ROOT / "make-icons.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as out_dir:
            written = mod.generate_icons(out_dir, web_only=True)
            sizes = (16, 32, 180, 192, 512)
            self.assertEqual(len(written), len(sizes))
            for size in sizes:
                p = Path(out_dir) / f"icon-{size}.png"
                self.assertTrue(p.exists())
                self.assertEqual(p.read_bytes(),
                                 (ROOT / "brand" / f"pocketcrew-icon-{size}.png").read_bytes())
            self.assertFalse((Path(out_dir) / "android").exists())

    def test_dockerfile_generates_icons_instead_of_copying_untracked_pngs(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("make-icons.py", dockerfile)
        self.assertIn("python3 make-icons.py --web-only", dockerfile)
        self.assertNotIn("icon-192.png", dockerfile)
        self.assertNotIn("icon-512.png", dockerfile)


if __name__ == "__main__":
    unittest.main()
