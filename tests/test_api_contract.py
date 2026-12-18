"""Gateway HTTP API & contract regression tests."""
import io
import json
import zipfile

from tests._harness import GatewayTestCase


class AuthAndSessionContractTest(GatewayTestCase):
    def test_public_vs_protected_routes_and_session_cookie(self):
        c, body, _ = self.req("GET", "/health", token=None)
        self.assertEqual(c, 200)
        self.assertTrue(body["ok"])
        self.assertFalse(body["demo"])

        for dash_path in ("/", "/dashboard", "/dashboard/issues", "/dashboard/goals/1"):
            c, raw, hdrs = self.req("GET", dash_path, token=None)
            self.assertEqual(c, 200, dash_path)
            self.assertIn(b"<!doctype html>", raw[:64].lower())
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
            self.assertEqual(hdrs.get("Referrer-Policy"), "no-referrer")
            self.assertEqual(hdrs.get("Cache-Control"), "no-store")

        for asset in ("/sw.js", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/favicon.ico"):
            c, _, hdrs = self.req("GET", asset, token=None)
            self.assertEqual(c, 200, asset)
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")

        # Silent optional whoami returns 200 null when unauthenticated (no console 401!)
        c, opt, _ = self.req("GET", "/whoami?optional=1", token=None)
        self.assertEqual(c, 200)
        self.assertIsNone(opt["agent"])

        # Strict /whoami & protected routes still return 401 when unauthenticated
        for path in ("/whoami", "/jobs", "/insights", "/agents", "/files",
                     "/graph", "/templates", "/harness", "/links", "/collab/messages"):
            c, _, _ = self.req("GET", path, token=None)
            self.assertEqual(c, 401, f"{path} without token must be 401")
        c, _, _ = self.req("GET", "/whoami", token="wrong-token")
        self.assertEqual(c, 401)

        # Bearer -> POST /session -> Cookie auth -> POST /logout
        c, body, _ = self.req("GET", "/whoami", token="owner")
        self.assertEqual((c, body["agent"], body["auth"]), (200, "owner", "token"))

        c, body, hdrs = self.req("POST", "/session", {}, token="owner")
        self.assertEqual(c, 200)
        set_cookie = hdrs.get("Set-Cookie", "")
        self.assertIn("gw_session=", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        cookie_pair = set_cookie.split(";", 1)[0]

        c, body, _ = self.req("GET", "/whoami", token=None, cookie=cookie_pair)
        self.assertEqual((c, body["agent"], body["auth"]), (200, "owner", "session"))

        c, _, hdrs = self.req("POST", "/logout", {}, token=None, cookie=cookie_pair)
        self.assertEqual(c, 200)
        self.assertIn("Max-Age=0", hdrs.get("Set-Cookie", ""))

    def test_owner_only_routes_forbid_non_owner(self):
        for method, path, payload in (
            ("GET", "/pair/pending", None),
            ("POST", "/pair/approve", {"code": "000000"}),
            ("POST", "/pair/reject", {"code": "000000"}),
            ("POST", "/templates/dev/apply", {}),
            ("POST", "/agents", {"id": "bot-x", "name": "Bot X"}),
            ("PATCH", "/agents/coordinator", {"role": "hack"}),
            ("POST", "/agents/coordinator/reassign-pending", {"to_agent": "coordinator"}),
        ):
            c, _, _ = self.req(method, path, payload, token="coordinator")
            self.assertEqual(c, 403, f"{method} {path} must be 403 for coordinator")

    def test_malformed_requests_return_clean_4xx(self):
        # Non-dict JSON body must return 400 (not 500 AttributeError)
        c, _, _ = self.req("POST", "/jobs", raw=b"[1,2,3]", headers={"Content-Type": "application/json"})
        self.assertEqual(c, 400)
        # Missing action segment on POST /jobs/123 must return 404 (not IndexError)
        c, _, _ = self.req("POST", "/jobs/123", {})
        self.assertEqual(c, 404)
        # Unknown subroute on GET /jobs/1/unknown must return 404
        c, _, _ = self.req("GET", "/jobs/1/unknown")
        self.assertEqual(c, 404)


class HierarchyAndBlockedByContractTest(GatewayTestCase):
    def _mk(self, kind, title, parent_id=None, acceptance="ok", **extra):
        payload = {"to_agent": "coordinator", "kind": kind, "title": title, **extra}
        if parent_id is not None:
            payload["parent_id"] = parent_id
        if acceptance is not None:
            payload["acceptance"] = acceptance
        return self.req("POST", "/jobs", payload)

    def test_level_hierarchy_validation(self):
        self.assertEqual(self._mk("story", "orphan story")[0], 400)
        self.assertEqual(self._mk("task", "orphan task", acceptance=None)[0], 400)
        self.assertEqual(self._mk("goal", "no acc goal", acceptance=None)[0], 400)

        c, g, _ = self._mk("goal", "L0 goal", due_date="2026-12-31")
        self.assertEqual(c, 201)
        gid = g["job"]["id"]
        self.assertEqual(self._mk("story", "skip L1", parent_id=gid)[0], 400)
        self.assertEqual(self._mk("task", "skip L1/L2", parent_id=gid, acceptance=None)[0], 400)
        self.assertEqual(self._mk("epic", "late epic", parent_id=gid, due_date="2027-01-05")[0], 400)

        c, e, _ = self._mk("epic", "L1 epic", parent_id=gid)
        self.assertEqual(c, 201)
        eid = e["job"]["id"]
        self.assertEqual(self._mk("task", "skip L2", parent_id=eid, acceptance=None)[0], 400)
        self.assertEqual(self._mk("goal", "invert", parent_id=eid)[0], 400)

        c, s, _ = self._mk("story", "L2 story", parent_id=eid)
        self.assertEqual(c, 201)
        sid = s["job"]["id"]
        c, t, _ = self._mk("task", "L3 task", parent_id=sid, acceptance=None)
        self.assertEqual(c, 201)
        tid = t["job"]["id"]
        self.assertEqual(self._mk("task", "L4 invalid", parent_id=tid, acceptance=None)[0], 400)

        self.assertEqual(self.req("PATCH", f"/jobs/{tid}", {"parent_id": tid})[0], 400)
        self.assertEqual(self.req("PATCH", f"/jobs/{tid}", {"parent_id": gid})[0], 400)
        self.assertEqual(self.req("PATCH", f"/jobs/{tid}", {"kind": "epic"})[0], 400)
        self.assertEqual(self.req("PATCH", f"/jobs/{tid}", {"kind": "invalid"})[0], 400)

    def test_blocked_by_comma_string_hash_prefix_and_array_parity(self):
        _, g, _ = self._mk("goal", "dep goal")
        _, e, _ = self._mk("epic", "dep epic", parent_id=g["job"]["id"])
        _, s, _ = self._mk("story", "dep story", parent_id=e["job"]["id"])
        sid = s["job"]["id"]
        _, a, _ = self._mk("task", "pred A", parent_id=sid, acceptance=None)
        _, b, _ = self._mk("task", "pred B", parent_id=sid, acceptance=None)
        aid, bid = a["job"]["id"], b["job"]["id"]

        # POST with "#id, #id" string
        c1, j1, _ = self._mk("task", "blocked by hash csv", parent_id=sid,
                             acceptance=None, blocked_by=f"#{aid}, #{bid}")
        self.assertEqual(c1, 201)
        self.assertEqual(json.loads(j1["job"]["blocked_by"]), [aid, bid])
        self.assertEqual(self.req("POST", f"/jobs/{j1['job']['id']}/claim", {}, token="coordinator")[0], 409)

        # POST with int array
        c2, j2, _ = self._mk("task", "blocked by array", parent_id=sid,
                             acceptance=None, blocked_by=[aid, bid])
        self.assertEqual(c2, 201)
        self.assertEqual(json.loads(j2["job"]["blocked_by"]), [aid, bid])

        # POST with empty string -> None
        c3, j3, _ = self._mk("task", "blocked empty", parent_id=sid,
                             acceptance=None, blocked_by="")
        self.assertEqual(c3, 201)
        self.assertIsNone(j3["job"]["blocked_by"])

        # PATCH with hash string, array, empty
        tid = j1["job"]["id"]
        c, p1, _ = self.req("PATCH", f"/jobs/{tid}", {"blocked_by": f"#{bid}"})
        self.assertEqual(c, 200)
        self.assertEqual(json.loads(p1["job"]["blocked_by"]), [bid])

        c, p2, _ = self.req("PATCH", f"/jobs/{tid}", {"blocked_by": [aid]})
        self.assertEqual(c, 200)
        self.assertEqual(json.loads(p2["job"]["blocked_by"]), [aid])

        c, p3, _ = self.req("PATCH", f"/jobs/{tid}", {"blocked_by": ""})
        self.assertEqual(c, 200)
        self.assertIsNone(p3["job"]["blocked_by"])
        self.assertEqual(self.req("POST", f"/jobs/{tid}/claim", {}, token="coordinator")[0], 200)


class FullRouteParityContractTest(GatewayTestCase):
    def test_health_insights_harness_templates_planning_files_graph_pair_exports(self):
        c, tpls, _ = self.req("GET", "/templates")
        self.assertEqual(c, 200)
        self.assertEqual({t["id"] for t in tpls["templates"]}, {"video", "dev", "personal"})
        self.assertEqual(self.req("POST", "/templates/nonexistent/apply", {})[0], 404)
        c, applied, _ = self.req("POST", "/templates/dev/apply", {})
        self.assertEqual(c, 201)
        self.assertEqual(len(applied["agents"]), 4)
        self.assertTrue(applied["goal_id"])

        self.assertEqual(self.req("POST", "/planning/start", {"title": ""})[0], 400)
        c, plan, _ = self.req("POST", "/planning/start", {"title": "Grow channel", "brief": "Weekly"})
        self.assertEqual(c, 201)
        epic_id = plan["planning_epic_id"]

        # GET /jobs/{id} embeds updates and feedback
        self.req("POST", f"/jobs/{epic_id}/updates", {"type": "progress", "title": "started", "body": "ok"})
        c, single, _ = self.req("GET", f"/jobs/{epic_id}")
        self.assertEqual(c, 200)
        self.assertIn("updates", single["job"])
        self.assertIn("feedback", single["job"])
        self.assertGreaterEqual(len(single["job"]["updates"]), 1)

        # Files upload, list, download full + inline + Range 206 + 416 + 404
        self._created_file_dirs.append(epic_id)
        payload = b"0123456789abcdef"
        c, up, _ = self.req("POST", f"/jobs/{epic_id}/files?name=spec.txt", raw=payload)
        self.assertEqual(c, 201)
        fid = up["update_id"]

        c, flist, _ = self.req("GET", "/files?kind=doc&q=spec")
        self.assertEqual(c, 200)
        self.assertTrue(any(f["update_id"] == fid for f in flist["files"]))

        c, data, hdrs = self.req("GET", f"/files/{fid}")
        self.assertEqual((c, data), (200, payload))
        self.assertTrue(hdrs.get("Content-Disposition", "").startswith("attachment"))

        c, data, hdrs = self.req("GET", f"/files/{fid}?inline=1")
        self.assertEqual((c, data), (200, payload))
        self.assertTrue(hdrs.get("Content-Disposition", "").startswith("inline"))

        c, chunk, hdrs = self.req("GET", f"/files/{fid}", headers={"Range": "bytes=0-3"})
        self.assertEqual((c, chunk), (206, b"0123"))
        self.assertEqual(hdrs.get("Content-Range"), f"bytes 0-3/{len(payload)}")

        self.assertEqual(self.req("GET", f"/files/{fid}", headers={"Range": "bytes=999-1000"})[0], 416)
        self.assertEqual(self.req("GET", "/files/999999")[0], 404)

        # Graph, links, backlinks, insights, harness
        c, g, _ = self.req("GET", f"/graph?goal_id={plan['goal_id']}")
        self.assertEqual(c, 200)
        self.assertIn("nodes", g)
        self.assertIn("edges", g)
        self.assertEqual(self.req("GET", "/links")[0], 200)
        self.assertEqual(self.req("GET", f"/jobs/{epic_id}/backlinks")[0], 200)
        self.assertEqual(self.req("GET", "/jobs/999999/backlinks")[0], 404)

        c, ins, _ = self.req("GET", "/insights")
        self.assertEqual(c, 200)
        for key in ("summary", "bottlenecks", "goals", "trend_7d", "counts"):
            self.assertIn(key, ins)
        self.assertEqual(len(ins["trend_7d"]), 7)
        self.assertEqual(self.req("GET", "/harness")[0], 200)

        # Pairing one-time delivery + rejection
        c, ps, _ = self.req("POST", "/pair/start", {"name": "Pair Bot"}, token=None)
        self.assertEqual(c, 201)
        c, pend, _ = self.req("GET", "/pair/pending", token="owner")
        self.assertTrue(any(p["code"] == ps["code"] for p in pend["pending"]))

        self.assertEqual(self.req("POST", "/pair/approve", {"code": ps["code"]}, token="owner")[0], 200)
        c, st, hdrs = self.req("GET", f"/pair/status?pair_id={ps['pair_id']}", token=None)
        self.assertEqual((c, st["status"]), (200, "approved"))
        self.assertTrue(st["token"])
        self.assertIn("gw_session=", hdrs.get("Set-Cookie", ""))
        self.assertEqual(self.req("GET", f"/pair/status?pair_id={ps['pair_id']}", token=None)[0], 404)

        c, ps2, _ = self.req("POST", "/pair/start", {"name": "Reject Bot"}, token=None)
        self.assertEqual(self.req("POST", "/pair/reject", {"code": ps2["code"]}, token="owner")[0], 200)
        c, st2, _ = self.req("GET", f"/pair/status?pair_id={ps2['pair_id']}", token=None)
        self.assertEqual((c, st2["status"]), (200, "rejected"))

        # Heartbeat, usage, collab, exports
        c, hb, _ = self.req("POST", "/agents/heartbeat",
                            {"status": "working", "current_job": None}, token="coordinator")
        self.assertEqual((c, hb.get("warning")), (200, "working_without_job"))
        self.assertEqual(self.req("POST", "/usage", {"tokens_in": 100, "tokens_out": 50}, token="coordinator")[0], 200)
        self.assertEqual(self.req("POST", "/collab/messages", {"body": ""})[0], 400)
        self.assertEqual(self.req("POST", "/collab/messages", {"body": "hello team"})[0], 201)
        self.assertEqual(self.req("GET", "/collab/messages")[0], 200)

        c, zbytes, _ = self.req("GET", "/export/obsidian.zip")
        self.assertEqual(c, 200)
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            self.assertIn("00-index.md", zf.namelist())
            self.assertIn("structure.canvas", zf.namelist())
        self.assertEqual(self.req("GET", "/export/canvas")[0], 200)
        self.assertEqual(self.req("GET", "/export/excalidraw")[0], 200)
        c, mmd, _ = self.req("GET", "/export/mermaid")
        self.assertEqual(c, 200)
        self.assertTrue(mmd.decode("utf-8").startswith("graph TD"))
        self.assertEqual(self.req("GET", "/export/unknown")[0], 404)
        self.assertEqual(self.req("GET", "/nonexistent-route")[0], 404)


class DemoModeReadOnlyGateTest(GatewayTestCase):
    demo_mode = True

    def test_demo_reads_succeed_without_auth_and_all_mutations_return_403(self):
        c, health, _ = self.req("GET", "/health", token=None)
        self.assertEqual((c, health["demo"]), (200, True))
        for path in ("/whoami", "/jobs?limit=50", "/insights", "/agents",
                     "/files", "/graph", "/templates", "/harness", "/links",
                     "/collab/messages", "/export/canvas"):
            c, _, _ = self.req("GET", path, token=None)
            self.assertEqual(c, 200, f"demo GET {path} must be 200")

        for method, path, payload in (
            ("POST", "/jobs", {"title": "nope"}),
            ("POST", "/pair/start", {}),
            ("POST", "/session", {}),
            ("POST", "/logout", {}),
            ("POST", "/agents", {"id": "x", "name": "x"}),
            ("POST", "/agents/heartbeat", {"status": "idle"}),
            ("POST", "/usage", {"tokens_in": 1}),
            ("POST", "/collab/messages", {"body": "hi"}),
            ("POST", "/planning/start", {"title": "x"}),
            ("POST", "/templates/dev/apply", {}),
            ("POST", "/jobs/1/claim", {}),
            ("POST", "/jobs/1/updates", {"type": "progress", "body": "x"}),
            ("PATCH", "/jobs/1", {"title": "x"}),
            ("PATCH", "/agents/coordinator", {"role": "x"}),
        ):
            c, body, _ = self.req(method, path, payload, token=None)
            self.assertEqual(c, 403, f"demo {method} {path} must return 403, got {c} {body}")
            self.assertIn("read-only", body.get("error", ""))
