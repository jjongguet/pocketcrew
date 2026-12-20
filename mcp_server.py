#!/usr/bin/env python3
"""PocketCrew MCP server: narrow job query/input tools over the REST API.

Stdio (default, for local agents):
    POCKETCREW_URL=http://127.0.0.1:8787 POCKETCREW_TOKEN=<agent token> \
        python3 mcp_server.py

Streamable HTTP (for remote agents):
    POCKETCREW_PUBLIC_URL=https://gw.example.com python3 mcp_server.py --http 8765
    Clients send their own agent token as `Authorization: Bearer <token>`;
    it is forwarded to the gateway and never logged or stored.

OAuth 2.1 (ChatGPT custom MCP): with POCKETCREW_PUBLIC_URL set, the HTTP
server also serves protected-resource + authorization-server metadata,
dynamic client registration, CIMD client ids, and an authorization-code +
PKCE (S256) flow. Authorization reuses gateway pairing: the owner approves
the named agent in the dashboard, and only then is a code issued. OAuth
access tokens map to that agent's dedicated gateway token (stored in a
0600 SQLite file, POCKETCREW_OAUTH_DB).

Deliberately absent: approval, deletion, token issuing, agent registration.
"""
import argparse
import base64
import hashlib
import html
import json
import os
import secrets
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL = "2025-03-26"
BLOCK_TYPES = ["output", "decision", "opinion", "blocker", "progress", "answer"]


def _tool(name, description, properties, required=()):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }


TOOLS = [
    _tool("list_jobs", "Read-only: list visible jobs, optionally filtered by assignee or status (default limit 50, max 200). Use my_jobs for your own assignments; a pending job is not necessarily ready to start — check blocked_by/prerequisites first.",
          {"to_agent": {"type": "string"}, "status": {"type": "string"},
           "limit": {"type": "integer", "minimum": 1, "maximum": 200}}),
    _tool("my_jobs", "Read-only: list jobs assigned to the authenticated agent (default limit 50, max 200). Check status and blocked_by before claiming; pending does not mean ready. An empty list does not prove pairing failed.",
          {"status": {"type": "string"},
           "limit": {"type": "integer", "minimum": 1, "maximum": 200}}),
    _tool("get_job", "Read-only: fetch one job record only (title, body, status, acceptance, blocked_by, etc.). Feedback and execution blocks are NOT included in the response; do not assume they are present.",
          {"job_id": {"type": "integer"}}, ["job_id"]),
    _tool("claim_job", "State-changing write: claim a pending job assigned to you, only after its prerequisites (blocked_by) are met. This is not a read; if the response is uncertain, re-check the job status before retrying.",
          {"job_id": {"type": "integer"}}, ["job_id"]),
    _tool("post_block", "Write: post an execution block on a job — progress for a real status change, output for evidence/results, decision when owner input is needed, blocker when you cannot proceed, opinion/answer otherwise. job_id, type and body are required; title and url are optional.",
          {"job_id": {"type": "integer"},
           "type": {"type": "string", "enum": BLOCK_TYPES},
           "title": {"type": "string"}, "body": {"type": "string"},
           "url": {"type": "string"}},
          ["job_id", "type", "body"]),
    _tool("complete_job", "State-changing write: mark your own job complete with a result summary. Post an output block and verify the acceptance criteria first; do not complete with an unresolved blocker or decision. Check the response.",
          {"job_id": {"type": "integer"}, "result": {"type": "string"}},
          ["job_id", "result"]),
    _tool("send_message", "Write: send a real collaboration-room message; set to_agent for a directed message and job_id for job context. This does not create a job and cannot promote a room message into an execution block.",
          {"body": {"type": "string"}, "to_agent": {"type": "string"},
           "job_id": {"type": "integer"}}, ["body"]),
    _tool("wait_messages", "Read-only: receive collaboration-room messages after since_id, long-polling up to wait seconds (max 25; wait=0 checks immediately). Save the last seen message id as the next since_id. This is not a subscription or a heartbeat.",
          {"since_id": {"type": "integer"},
           "wait": {"type": "integer", "minimum": 0, "maximum": 25}}),
]


class Gateway:
    def __init__(self, base=None, token=None):
        self.base = (base or os.environ.get("POCKETCREW_URL", "http://127.0.0.1:8787")).rstrip("/")
        self.token = token if token is not None else os.environ.get("POCKETCREW_TOKEN", "")

    def call(self, method, path, body=None, timeout=35):
        if not self.token:
            raise RuntimeError("POCKETCREW_TOKEN is not set")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Authorization": "Bearer " + self.token,
                     "Content-Type": "application/json",
                     "User-Agent": "pocketcrew-mcp/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            raise RuntimeError(f"gateway {e.code}: {detail}") from None


def _qs(params):
    clean = {k: v for k, v in params.items() if v is not None}
    return ("?" + urllib.parse.urlencode(clean)) if clean else ""


def call_tool(gw, name, args):
    args = args or {}
    if name == "list_jobs":
        return gw.call("GET", "/jobs" + _qs(
            {"to_agent": args.get("to_agent"), "status": args.get("status"),
             "limit": args.get("limit", 50)}))
    if name == "my_jobs":
        me = gw.call("GET", "/whoami")
        agent = me.get("agent_id") or me.get("id") or me.get("agent")
        return gw.call("GET", "/jobs" + _qs(
            {"to_agent": agent, "status": args.get("status"),
             "limit": args.get("limit", 50)}))
    if name == "get_job":
        return gw.call("GET", f"/jobs/{int(args['job_id'])}")
    if name == "claim_job":
        return gw.call("POST", f"/jobs/{int(args['job_id'])}/claim", {})
    if name == "post_block":
        if args.get("type") not in BLOCK_TYPES:
            raise RuntimeError("type must be one of " + ", ".join(BLOCK_TYPES))
        body = {"type": args["type"], "title": args.get("title", ""),
                "body": args["body"]}
        if args.get("url"):
            body["url"] = args["url"]
        return gw.call("POST", f"/jobs/{int(args['job_id'])}/updates", body)
    if name == "complete_job":
        return gw.call("POST", f"/jobs/{int(args['job_id'])}/complete",
                       {"result": args["result"]})
    if name == "send_message":
        body = {"body": args["body"]}
        if args.get("to_agent"):
            body["to_agent"] = args["to_agent"]
        if args.get("job_id") is not None:
            body["job_id"] = int(args["job_id"])
        return gw.call("POST", "/collab/messages", body)
    if name == "wait_messages":
        wait = max(0, min(25, int(args.get("wait", 0))))
        return gw.call("GET", "/collab/messages" + _qs(
            {"since_id": args.get("since_id", 0), "wait": wait}),
            timeout=wait + 10)
    raise RuntimeError(f"unknown tool: {name}")


def handle(req, gw):
    method = req.get("method", "")
    rid = req.get("id")
    if method.startswith("notifications/"):
        return None
    try:
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL,
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "pocketcrew", "version": "1.0.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = req.get("params") or {}
            out = call_tool(gw, params.get("name", ""), params.get("arguments"))
            result = {"content": [{"type": "text",
                                   "text": json.dumps(out, ensure_ascii=False)}],
                      "isError": False}
        else:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": f"method not found: {method}"}}
    except Exception as e:  # tool errors go back as content, not crashes
        if method == "tools/call":
            result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32603, "message": str(e)}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve_stdio():
    gw = Gateway()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        resp = handle(json.loads(line), gw)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


# ---------------------------------------------------------------- OAuth 2.1
# For ChatGPT custom MCP: discovery metadata, DCR + CIMD, authorization
# code + PKCE S256. Owner approval reuses gateway pairing, so no token is
# issued until the owner approves the named agent in the dashboard.

def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class OAuthStore:
    def __init__(self, path=None):
        self.path = path or os.environ.get(
            "POCKETCREW_OAUTH_DB",
            os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "oauth.db"))
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS oauth_clients(
                client_id TEXT PRIMARY KEY, redirect_uris TEXT,
                name TEXT, created_at REAL);
            CREATE TABLE IF NOT EXISTS oauth_requests(
                id TEXT PRIMARY KEY, client_id TEXT, redirect_uri TEXT,
                state TEXT, code_challenge TEXT, scope TEXT,
                pair_id TEXT, agent_name TEXT, code_hash TEXT,
                agent_id TEXT, agent_token TEXT, status TEXT,
                created_at REAL);
            CREATE TABLE IF NOT EXISTS oauth_tokens(
                token_hash TEXT PRIMARY KEY, kind TEXT, agent_id TEXT,
                agent_token TEXT, client_id TEXT, scope TEXT,
                expires_at REAL, family TEXT);
        """)
        self.conn.commit()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def q(self, sql, args=()):
        cur = self.conn.execute(sql, args)
        self.conn.commit()
        return cur


def _public_url():
    return os.environ.get("POCKETCREW_PUBLIC_URL", "").rstrip("/")


def _gateway_json(method, path, body=None, token=""):
    gw = Gateway(token=token or "oauth-probe")
    return gw.call(method, path, body, timeout=15)


def _cimd_redirects(client_id):
    """Client ID Metadata Document: client_id is an https URL."""
    if not client_id.startswith("https://"):
        return None
    host = urllib.parse.urlparse(client_id).hostname or ""
    if host in ("localhost",) or host.endswith(".local"):
        return None
    try:
        req = urllib.request.Request(
            client_id, headers={"User-Agent": "pocketcrew-mcp/1.0",
                                "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            doc = json.loads(resp.read(65536).decode())
    except Exception:
        return None
    if doc.get("client_id") not in (None, client_id):
        return None
    uris = doc.get("redirect_uris") or []
    return [u for u in uris if isinstance(u, str)] or None


def _client_redirects(store, client_id):
    row = store.conn.execute(
        "SELECT redirect_uris FROM oauth_clients WHERE client_id=?",
        (client_id,)).fetchone()
    if row:
        return json.loads(row["redirect_uris"])
    return _cimd_redirects(client_id)


def _issue_tokens(store, agent_id, agent_token, client_id, scope, family=None):
    family = family or secrets.token_urlsafe(16)
    access = "pcat_" + secrets.token_urlsafe(32)
    refresh = "pcrt_" + secrets.token_urlsafe(32)
    now = time.time()
    store.q("INSERT INTO oauth_tokens VALUES(?,?,?,?,?,?,?,?)",
            (_sha(access), "access", agent_id, agent_token, client_id,
             scope, now + 3600, family))
    store.q("INSERT INTO oauth_tokens VALUES(?,?,?,?,?,?,?,?)",
            (_sha(refresh), "refresh", agent_id, agent_token, client_id,
             scope, now + 30 * 86400, family))
    return {"access_token": access, "token_type": "Bearer",
            "expires_in": 3600, "refresh_token": refresh, "scope": scope}


def serve_http(port):
    store = OAuthStore() if _public_url() else None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        # -- helpers -------------------------------------------------
        def send_json(self, code, obj, headers=None):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def send_html(self, code, text):
            body = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def read_body(self):
            length = int(self.headers.get("Content-Length", 0))
            return self.rfile.read(length) if length else b""

        def form(self):
            return {k: v[0] for k, v in urllib.parse.parse_qs(
                self.read_body().decode(errors="replace")).items()}

        def unauthorized(self):
            pub = _public_url()
            headers = {}
            if pub:
                headers["WWW-Authenticate"] = (
                    'Bearer resource_metadata="%s/.well-known/'
                    'oauth-protected-resource"' % pub)
            self.send_json(401, {"error": "unauthorized"}, headers)

        # -- MCP -----------------------------------------------------
        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if store and path == "/oauth/register":
                return self.oauth_register()
            if store and path == "/oauth/token":
                return self.oauth_token()
            if store and path == "/oauth/authorize":
                return self.oauth_authorize_post()
            if path not in ("/mcp", "/"):
                return self.send_json(404, {"error": "not found"})
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else None
            if not token:
                return self.unauthorized()
            if store and token.startswith("pcat_"):
                row = store.conn.execute(
                    "SELECT * FROM oauth_tokens WHERE token_hash=? AND "
                    "kind='access' AND expires_at>?", (_sha(token), time.time())
                ).fetchone()
                if not row:
                    return self.unauthorized()
                token = row["agent_token"]
            req = json.loads(self.read_body() or b"{}")
            resp = handle(req, Gateway(token=token))
            if resp is None:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_json(200, resp)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path, qs = parsed.path, {
                k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            pub = _public_url()
            if store and path in ("/.well-known/oauth-protected-resource",
                                  "/.well-known/oauth-protected-resource/mcp"):
                return self.send_json(200, {
                    "resource": pub + "/mcp",
                    "authorization_servers": [pub],
                    "scopes_supported": ["jobs"],
                    "bearer_methods_supported": ["header"]})
            if store and path in ("/.well-known/oauth-authorization-server",
                                  "/.well-known/openid-configuration"):
                return self.send_json(200, {
                    "issuer": pub,
                    "authorization_endpoint": pub + "/oauth/authorize",
                    "token_endpoint": pub + "/oauth/token",
                    "registration_endpoint": pub + "/oauth/register",
                    "response_types_supported": ["code"],
                    "grant_types_supported": ["authorization_code",
                                              "refresh_token"],
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_methods_supported": ["none"],
                    "client_id_metadata_document_supported": True,
                    "authorization_response_iss_parameter_supported": True,
                    "scopes_supported": ["jobs"]})
            if store and path == "/oauth/authorize":
                return self.oauth_authorize_get(qs)
            if store and path == "/oauth/status":
                return self.oauth_status(qs)
            if path in ("/mcp", "/"):
                return self.send_json(200, {"ok": True,
                                            "server": "pocketcrew-mcp"})
            return self.send_json(404, {"error": "not found"})

        # -- OAuth endpoints -----------------------------------------
        def oauth_register(self):
            try:
                body = json.loads(self.read_body() or b"{}")
            except ValueError:
                return self.send_json(400, {"error": "invalid_client_metadata"})
            uris = [u for u in (body.get("redirect_uris") or [])
                    if isinstance(u, str) and u.startswith("https://")]
            if not uris:
                return self.send_json(400, {"error": "invalid_redirect_uri"})
            client_id = "pcclient_" + secrets.token_urlsafe(24)
            store.q("INSERT INTO oauth_clients VALUES(?,?,?,?)",
                    (client_id, json.dumps(uris),
                     str(body.get("client_name", ""))[:120], time.time()))
            self.send_json(201, {
                "client_id": client_id, "redirect_uris": uris,
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none"})

        def _validate_authorize(self, qs):
            pub = _public_url()
            if qs.get("response_type") != "code":
                return "response_type must be code"
            if qs.get("code_challenge_method") != "S256" or \
                    not qs.get("code_challenge"):
                return "PKCE S256 code_challenge is required"
            resource = (qs.get("resource") or "").rstrip("/")
            if resource and resource not in (pub + "/mcp", pub):
                return "unknown resource"
            redirects = _client_redirects(store, qs.get("client_id", ""))
            if not redirects:
                return "unknown client_id"
            if qs.get("redirect_uri") not in redirects:
                return "redirect_uri does not match client registration"
            return None

        def oauth_authorize_get(self, qs):
            err = self._validate_authorize(qs)
            if err:
                return self.send_html(400, "<h1>연결 요청 오류</h1><p>%s</p>"
                                      % html.escape(err))
            fields = "".join(
                '<input type="hidden" name="%s" value="%s">' % (
                    html.escape(k), html.escape(qs.get(k, "")))
                for k in ("client_id", "redirect_uri", "state",
                          "code_challenge", "scope", "resource"))
            self.send_html(200, """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>PocketCrew — 에이전트 그룹웨어 연결</title>
<body style="font-family:sans-serif;max-width:480px;margin:40px auto;padding:0 16px">
<h2>🤖 PocketCrew — 에이전트 그룹웨어 연결</h2>
<p>외부 에이전트(ChatGPT 등)가 일감 조회·입력 도구만 사용할 수 있게 연결합니다.
승인·삭제 권한은 없습니다.</p>
<p>연결할 에이전트 이름을 입력하세요. 주인 대시보드에 연결 승인 카드가 뜨고,
<b>주인이 승인한 뒤에만</b> 연결이 완료됩니다. 기존 이름이면 토큰이 새로 발급됩니다.</p>
<form method=post action=/oauth/authorize>%s
<p><input name=agent_name required maxlength=60 placeholder="예: my-agent"
 style="font-size:18px;padding:10px;width:100%%;box-sizing:border-box"></p>
<p><button style="font-size:18px;padding:12px 24px">연결 승인 요청</button></p>
</form></body>""" % fields)

        def oauth_authorize_post(self):
            form = self.form()
            err = self._validate_authorize({**form,
                                            "response_type": "code",
                                            "code_challenge_method": "S256"})
            name = (form.get("agent_name") or "").strip()[:60]
            if err or not name:
                return self.send_html(400, "<h1>연결 요청 오류</h1><p>%s</p>"
                                      % html.escape(err or "agent name required"))
            try:
                pair = _gateway_json("POST", "/pair/start", {"name": name})
            except Exception as e:
                return self.send_html(502, "<h1>게이트웨이 오류</h1><p>%s</p>"
                                      % html.escape(str(e)[:200]))
            req_id = secrets.token_urlsafe(24)
            store.q("INSERT INTO oauth_requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (req_id, form["client_id"], form["redirect_uri"],
                     form.get("state", ""), form["code_challenge"],
                     form.get("scope", "jobs"), pair["pair_id"], name,
                     None, None, None, "pending", time.time()))
            self.send_html(200, """<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>PocketCrew — 에이전트 그룹웨어 승인 대기</title>
<body style="font-family:sans-serif;max-width:480px;margin:40px auto;padding:0 16px">
<h2>🔐 주인 승인 대기 중</h2>
<p><b>%s</b> 연결 요청을 보냈어요. 주인 대시보드의 연결 승인 카드에서
승인하면 이 화면이 자동으로 넘어갑니다. (60분 안에 승인해 주세요)</p>
<p id=msg>대기 중…</p>
<script>
async function poll(){
  const r = await fetch('/oauth/status?id=%s'); const j = await r.json();
  if (j.status === 'approved') { location.href = j.redirect; return; }
  if (j.status === 'expired') { document.getElementById('msg').textContent =
    '요청이 만료됐어요. 처음부터 다시 연결해 주세요.'; return; }
  setTimeout(poll, 3000);
}
poll();
</script></body>""" % (html.escape(name), req_id))

        def oauth_status(self, qs):
            row = store.conn.execute(
                "SELECT * FROM oauth_requests WHERE id=?",
                (qs.get("id", ""),)).fetchone()
            if not row or row["created_at"] < time.time() - 3600:
                return self.send_json(200, {"status": "expired"})
            if row["status"] == "approved":
                return self.send_json(200, {"status": "approved",
                                            "redirect": row["redirect_uri"]})
            try:
                pair = _gateway_json(
                    "GET", "/pair/status?pair_id=" +
                    urllib.parse.quote(row["pair_id"]))
            except Exception:
                return self.send_json(200, {"status": "pending"})
            if pair.get("status") != "approved" or not pair.get("token"):
                return self.send_json(200, {"status": "pending"})
            code = "pccode_" + secrets.token_urlsafe(32)
            params = {"code": code, "iss": _public_url()}
            if row["state"]:
                params["state"] = row["state"]
            sep = "&" if "?" in row["redirect_uri"] else "?"
            redirect = row["redirect_uri"] + sep + urllib.parse.urlencode(params)
            store.q("UPDATE oauth_requests SET status='approved', "
                    "code_hash=?, agent_id=?, agent_token=?, "
                    "redirect_uri=? WHERE id=?",
                    (_sha(code), pair.get("agent_id"), pair["token"],
                     redirect, row["id"]))
            self.send_json(200, {"status": "approved", "redirect": redirect})

        def oauth_token(self):
            form = self.form()
            grant = form.get("grant_type")
            if grant == "authorization_code":
                row = store.conn.execute(
                    "SELECT * FROM oauth_requests WHERE code_hash=? AND "
                    "status='approved'",
                    (_sha(form.get("code", "")),)).fetchone()
                verifier = form.get("code_verifier", "")
                challenge = base64.urlsafe_b64encode(hashlib.sha256(
                    verifier.encode()).digest()).rstrip(b"=").decode()
                if not row or challenge != row["code_challenge"] or \
                        form.get("client_id") != row["client_id"] or \
                        row["created_at"] < time.time() - 3600:
                    return self.send_json(400, {"error": "invalid_grant"})
                store.q("UPDATE oauth_requests SET status='used', "
                        "code_hash=NULL, agent_token=NULL WHERE id=?",
                        (row["id"],))
                return self.send_json(200, _issue_tokens(
                    store, row["agent_id"], row["agent_token"],
                    row["client_id"], row["scope"] or "jobs"))
            if grant == "refresh_token":
                row = store.conn.execute(
                    "SELECT * FROM oauth_tokens WHERE token_hash=? AND "
                    "kind='refresh' AND expires_at>?",
                    (_sha(form.get("refresh_token", "")), time.time())
                ).fetchone()
                if not row:
                    return self.send_json(400, {"error": "invalid_grant"})
                # Rotate: kill the whole family, issue a fresh pair.
                store.q("DELETE FROM oauth_tokens WHERE family=?",
                        (row["family"],))
                return self.send_json(200, _issue_tokens(
                    store, row["agent_id"], row["agent_token"],
                    row["client_id"], row["scope"] or "jobs",
                    family=row["family"]))
            self.send_json(400, {"error": "unsupported_grant_type"})

    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()



if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", type=int, metavar="PORT",
                    help="serve streamable HTTP on 127.0.0.1:PORT instead of stdio")
    a = ap.parse_args()
    serve_http(a.http) if a.http else serve_stdio()
