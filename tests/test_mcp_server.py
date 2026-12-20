import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mcp_server as m


class FakeGateway:
    def __init__(self):
        self.calls = []

    def call(self, method, path, body=None, timeout=35):
        self.calls.append((method, path, body))
        if path == "/whoami":
            return {"agent_id": "tester"}
        return {"ok": True, "path": path}


def main():
    names = [t["name"] for t in m.TOOLS]
    assert names == ["list_jobs", "my_jobs", "get_job", "claim_job",
                     "post_block", "complete_job", "send_message",
                     "wait_messages"], names
    for banned in ("approve", "delete", "cancel", "token", "register"):
        assert not any(banned in n for n in names), banned

    gw = FakeGateway()
    r = m.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, gw)
    assert r["result"]["serverInfo"]["name"] == "pocketcrew"
    r = m.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, gw)
    assert len(r["result"]["tools"]) == 8
    assert m.handle({"method": "notifications/initialized"}, gw) is None

    def call(name, args):
        r = m.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                      "params": {"name": name, "arguments": args}}, gw)
        assert r["result"]["isError"] is False, r
        return r

    call("my_jobs", {"status": "pending"})
    assert gw.calls[-1][1].startswith("/jobs?to_agent=tester")
    call("claim_job", {"job_id": 7})
    assert gw.calls[-1] == ("POST", "/jobs/7/claim", {})
    call("post_block", {"job_id": 7, "type": "output", "body": "done"})
    assert gw.calls[-1][1] == "/jobs/7/updates"
    call("wait_messages", {"since_id": 5, "wait": 99})
    assert "wait=25" in gw.calls[-1][1]  # clamped to gateway max

    r = m.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                  "params": {"name": "post_block",
                             "arguments": {"job_id": 7, "type": "approve",
                                           "body": "x"}}}, gw)
    assert r["result"]["isError"] is True
    print("mcp server tests OK")




def test_oauth_flow():
    """Full OAuth flow against a stub gateway: DCR -> authorize (pairing)
    -> owner approval -> code+PKCE -> token -> tools/list, plus 401."""
    import base64, hashlib, json, threading, urllib.request, urllib.error
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _j(self, obj):
            b = json.dumps(obj).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b))); self.end_headers()
            self.wfile.write(b)
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path == "/pair/start":
                return self._j({"pair_id": "p1", "code": "123456"})
            self._j({"ok": True})
        def do_GET(self):
            if self.path.startswith("/pair/status"):
                return self._j({"status": "approved", "agent_id": "dot-test",
                                "token": "agent-token-xyz"})
            if self.path == "/whoami":
                return self._j({"agent_id": "dot-test"})
            self._j({"jobs": []})

    stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    os.environ["POCKETCREW_URL"] = f"http://127.0.0.1:{stub.server_address[1]}"
    os.environ["POCKETCREW_PUBLIC_URL"] = "https://gw.example.com"
    import tempfile
    os.environ["POCKETCREW_OAUTH_DB"] = tempfile.mktemp(suffix=".db")
    threading.Thread(target=m.serve_http, args=(18799,), daemon=True).start()
    import time; time.sleep(0.5)
    base = "http://127.0.0.1:18799"

    def req(method, path, body=None, headers=None, form=False):
        import urllib.parse
        data = None
        h = {"User-Agent": "test/1.0", **(headers or {})}
        if body is not None:
            if form:
                data = urllib.parse.urlencode(body).encode()
                h["Content-Type"] = "application/x-www-form-urlencoded"
            else:
                data = json.dumps(body).encode()
                h["Content-Type"] = "application/json"
        r = urllib.request.Request(base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.headers, resp.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    # 401 without token, pointing at protected-resource metadata
    code, headers, _ = req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert code == 401 and "oauth-protected-resource" in headers.get("WWW-Authenticate", "")
    code, _, body = req("GET", "/.well-known/oauth-protected-resource")
    assert json.loads(body)["resource"] == "https://gw.example.com/mcp"
    code, _, body = req("GET", "/.well-known/oauth-authorization-server")
    meta = json.loads(body)
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["client_id_metadata_document_supported"] is True

    # DCR
    code, _, body = req("POST", "/oauth/register",
                        {"redirect_uris": ["https://chatgpt.com/connector/oauth/abc"],
                         "client_name": "ChatGPT"})
    assert code == 201, body
    client_id = json.loads(body)["client_id"]

    verifier = "test-verifier-0123456789-abcdefghijklmnopqrstuvwxyz"
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    auth = {"client_id": client_id,
            "redirect_uri": "https://chatgpt.com/connector/oauth/abc",
            "state": "st1", "code_challenge": challenge,
            "code_challenge_method": "S256", "response_type": "code",
            "resource": "https://gw.example.com/mcp", "scope": "jobs"}
    import urllib.parse
    code, _, body = req("GET", "/oauth/authorize?" + urllib.parse.urlencode(auth))
    assert code == 200 and "agent_name" in body
    code, _, body = req("POST", "/oauth/authorize",
                        {**auth, "agent_name": "dot-test"}, form=True)
    assert code == 200 and "/oauth/status?id=" in body
    req_id = body.split("/oauth/status?id=")[1].split("'")[0]
    code, _, body = req("GET", f"/oauth/status?id={req_id}")
    status = json.loads(body)
    assert status["status"] == "approved", status
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(status["redirect"]).query)
    assert qs["state"] == ["st1"] and qs["iss"] == ["https://gw.example.com"]
    oauth_code = qs["code"][0]

    # Wrong verifier rejected, right one issues tokens
    code, _, _ = req("POST", "/oauth/token",
                     {"grant_type": "authorization_code", "code": oauth_code,
                      "client_id": client_id, "code_verifier": "wrong"}, form=True)
    assert code == 400
    code, _, body = req("POST", "/oauth/token",
                        {"grant_type": "authorization_code", "code": oauth_code,
                         "client_id": client_id, "code_verifier": verifier}, form=True)
    assert code == 200, body
    tokens = json.loads(body)
    assert tokens["access_token"].startswith("pcat_")

    # Access token works on MCP; code reuse fails; refresh rotates
    code, _, body = req("POST", "/mcp",
                        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                        {"Authorization": "Bearer " + tokens["access_token"]})
    assert code == 200 and len(json.loads(body)["result"]["tools"]) == 8
    code, _, _ = req("POST", "/oauth/token",
                     {"grant_type": "authorization_code", "code": oauth_code,
                      "client_id": client_id, "code_verifier": verifier}, form=True)
    assert code == 400
    code, _, body = req("POST", "/oauth/token",
                        {"grant_type": "refresh_token",
                         "refresh_token": tokens["refresh_token"]}, form=True)
    assert code == 200 and json.loads(body)["access_token"] != tokens["access_token"]
    print("oauth flow tests OK")


if __name__ == "__main__":
    main()
    test_oauth_flow()
