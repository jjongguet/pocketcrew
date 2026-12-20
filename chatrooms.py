"""Agent chat rooms (#568): 전체방 · TF방 · 일감방, on top of the 1:1 /collab/messages.

A room message is a row of the existing `messages` table with `room_id` set (a 1:1 message leaves it empty), so the 1:1 endpoint
keeps its shape and shows only its own rows. Room members read and write; the owner reads every room. A message that names @agent
wakes that agent through the gateway's notify_agent(); a room may also ask to be woken on every message. A job-room message
becomes part of the job record only when a member promotes it, and the promotion goes through the gateway's own
create_update(), so the rules for job blocks stay in one place.

Routes (token auth, as everywhere else):
  GET  /rooms                                        rooms I can read, with unread and mention counts
  GET  /rooms/{id}  ·  /rooms/{id}/members           the room, and its members
  GET  /rooms/{id}/messages?since_id=&wait=&limit=   long poll, like /collab/messages (wait up to 25 s)
  POST /rooms                 {kind: all|tf|job, tf, job_id}   get-or-create: my tf rooms; job rooms of jobs I take part in
  POST /rooms/{id}/join  ·  /leave  ·  /read {last_id}  ·  /settings {notify_all}
  POST /rooms/{id}/members   {agent_id}              invite: members and the owner
  POST /rooms/{id}/messages  {body, reply_to}        body up to 10000 characters
  POST /rooms/{id}/messages/{mid}/promote  {type, title?, body?}   job rooms only

gateway.py calls handle_get() / handle_post() from its own do_GET / do_POST; nothing here touches the socket by itself.
"""
from __future__ import annotations

import json
import re
import threading

MENTION = re.compile(r"(?<![\w@])@([^\s@,.;:!?()\[\]<>\"'·]+)")
BODY_MAX = 10000

gw = None                      # the gateway module, set by attach()
_init_lock = threading.Lock()
_ready = False


def attach(module) -> None:
    global gw
    gw = module


def init_schema() -> None:
    """Tables and columns for rooms; safe on an existing database, once per process."""
    global _ready
    if _ready:
        return
    with _init_lock:
        if _ready:
            return
        with gw._lock, gw.db() as conn:
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS chat_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                tf TEXT,
                job_id INTEGER,
                title TEXT,
                notify_all INTEGER NOT NULL DEFAULT 0,
                created_by TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_members (
                room_id INTEGER NOT NULL,
                agent_id TEXT NOT NULL,
                joined_at TEXT NOT NULL,
                last_read_id INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(room_id, agent_id)
            );
            """)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
            for col, ddl in (("room_id", "INTEGER"), ("mentions", "TEXT"), ("promoted_to", "INTEGER"), ("reply_to", "INTEGER")):
                if col not in cols:
                    conn.execute(f"ALTER TABLE messages ADD COLUMN {col} {ddl}")
            have = {r[0] for r in conn.execute("SELECT key FROM chat_rooms")}
            now = gw.now_iso()
            if "all" not in have:
                conn.execute("INSERT OR IGNORE INTO chat_rooms(key,kind,title,created_by,created_at) VALUES('all','all','전체방','system',?)", (now,))
            for (tf,) in conn.execute("SELECT DISTINCT tf FROM agents WHERE tf IS NOT NULL AND tf<>''").fetchall():
                if f"tf:{tf}" not in have:
                    conn.execute("INSERT OR IGNORE INTO chat_rooms(key,kind,tf,title,created_by,created_at) VALUES(?,'tf',?,?,'system',?)", (f"tf:{tf}", tf, tf, now))
        _ready = True


# ---------------------------------------------------------------- queries

def _room(conn, room_id):
    row = conn.execute("SELECT * FROM chat_rooms WHERE id=?", (room_id,)).fetchone()
    return gw.row_dict(row) if row else None


def _get_or_create(conn, kind, tf=None, job_id=None, actor="system"):
    key = {"all": "all", "tf": f"tf:{tf}", "job": f"job:{job_id}"}[kind]
    room = conn.execute("SELECT * FROM chat_rooms WHERE key=?", (key,)).fetchone()
    if room:
        return gw.row_dict(room)
    title = {"all": "전체방", "tf": tf, "job": None}[kind]
    if kind == "job":
        row = conn.execute("SELECT title FROM jobs WHERE id=?", (job_id,)).fetchone()
        title = f"#{job_id} {(row[0] if row else '') or '일감방'}"[:80]
    cur = conn.execute("INSERT INTO chat_rooms(key,kind,tf,job_id,title,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
                       (key, kind, tf, job_id, title, actor, gw.now_iso()))
    return _room(conn, cur.lastrowid)


def _job_participants(conn, job_id):
    """Requester and assignee of a job and of every job below it."""
    rows = conn.execute("""
        WITH RECURSIVE under(id) AS (
            SELECT id FROM jobs WHERE id=?
            UNION ALL
            SELECT j.id FROM jobs j JOIN under u ON j.parent_id = u.id)
        SELECT from_agent, to_agent FROM jobs WHERE id IN (SELECT id FROM under)""", (job_id,)).fetchall()
    return {x for r in rows for x in (r[0], r[1]) if x}


def _agent_tf(conn, agent_id):
    row = conn.execute("SELECT tf FROM agents WHERE id=?", (agent_id,)).fetchone()
    return (row[0] or "") if row else ""


def _explicit(conn, room_id, agent_id):
    return conn.execute("SELECT 1 FROM chat_members WHERE room_id=? AND agent_id=?", (room_id, agent_id)).fetchone() is not None


def is_member(conn, room, agent_id) -> bool:
    if agent_id == "owner":
        return True
    if room["kind"] == "all":
        return conn.execute("SELECT 1 FROM agents WHERE id=?", (agent_id,)).fetchone() is not None
    if room["kind"] == "tf" and _agent_tf(conn, agent_id) == (room["tf"] or ""):
        return True
    if room["kind"] == "job" and agent_id in _job_participants(conn, room["job_id"]):
        return True
    return _explicit(conn, room["id"], agent_id)


def _members_of(conn, room):
    """Everyone who can read the room right now: implicit members plus invited ones."""
    if room["kind"] == "all":
        return {r[0] for r in conn.execute("SELECT id FROM agents")}
    if room["kind"] == "tf":
        return {r[0] for r in conn.execute("SELECT id FROM agents WHERE tf=?", (room["tf"],))} | {r[0] for r in conn.execute("SELECT agent_id FROM chat_members WHERE room_id=?", (room["id"],))}
    return _job_participants(conn, room["job_id"]) | {r[0] for r in conn.execute("SELECT agent_id FROM chat_members WHERE room_id=?", (room["id"],))}


def parse_mentions(text, agents):
    """Ids named with @id, or with @name. `agents` is a list of (id, name)."""
    out = []
    for m in MENTION.finditer(text):
        tok = m.group(1).rstrip(":.").lower()
        for aid, name in agents:
            if tok == aid.lower() or (name and tok == name.lower()):
                if aid not in out:
                    out.append(aid)
                break
    return out


def _json_list(v):
    try:
        x = json.loads(v or "[]")
        return x if isinstance(x, list) else []
    except ValueError:
        return []


def _counts(conn, room, agent_id):
    """Unread messages of the room (other authors, newer than what I have read) and how many of them name me."""
    row = conn.execute("SELECT last_read_id FROM chat_members WHERE room_id=? AND agent_id=?", (room["id"], agent_id)).fetchone()
    last_read = row[0] if row else 0
    last = conn.execute("SELECT COALESCE(MAX(id),0) FROM messages WHERE room_id=?", (room["id"],)).fetchone()[0]
    unread = conn.execute("SELECT COUNT(*) FROM messages WHERE room_id=? AND id>? AND from_agent<>?", (room["id"], last_read, agent_id)).fetchone()[0]
    named = conn.execute('SELECT COUNT(*) FROM messages WHERE room_id=? AND id>? AND from_agent<>? AND mentions LIKE ?',
                         (room["id"], last_read, agent_id, f'%"{agent_id}"%')).fetchone()[0]     # ids are slugs: an exact JSON element
    return {"last_id": last, "last_read_id": last_read, "unread": unread, "mentioned_me": named}


def _view(conn, room, agent_id):
    v = dict(room)
    v.update(_counts(conn, room, agent_id))
    v["notify_all"] = bool(room["notify_all"])
    v["invited_count"] = conn.execute("SELECT COUNT(*) FROM chat_members WHERE room_id=?", (room["id"],)).fetchone()[0]
    return v


def _touch(conn, room_id, agent_id, last_read=None):
    row = conn.execute("SELECT last_read_id FROM chat_members WHERE room_id=? AND agent_id=?", (room_id, agent_id)).fetchone()
    if row is None:
        conn.execute("INSERT INTO chat_members(room_id,agent_id,joined_at,last_read_id) VALUES(?,?,?,?)", (room_id, agent_id, gw.now_iso(), last_read or 0))
    elif last_read is not None and last_read > row[0]:
        conn.execute("UPDATE chat_members SET last_read_id=? WHERE room_id=? AND agent_id=?", (last_read, room_id, agent_id))


# ---------------------------------------------------------------- GET

def handle_get(self, agent, path, qs) -> bool:
    init_schema()
    parts = [p for p in path.split("/") if p][1:]
    room = None
    with gw._lock, gw.db() as conn:                 # reads under the gateway's lock, as the gateway's own handlers do; nothing is answered inside
        if not parts:
            tf = _agent_tf(conn, agent)
            if tf:
                _get_or_create(conn, "tf", tf=tf)
            rooms = [_view(conn, r, agent) for r in (gw.row_dict(x) for x in conn.execute("SELECT * FROM chat_rooms")) if is_member(conn, r, agent)]
            order = {"all": 0, "tf": 1, "job": 2}
            rooms.sort(key=lambda r: (order.get(r["kind"], 3), -r["last_id"], r["id"]))
            code, obj = 200, {"rooms": rooms, "me": agent}
        else:
            room = _room(conn, int(parts[0]))
            if room is None:
                code, obj = 404, {"error": "room not found"}
            elif not is_member(conn, room, agent):
                code, obj = 403, {"error": "방 멤버만 읽을 수 있어요 (멤버나 주인에게 초대를 요청하세요)", "room": {"id": room["id"], "kind": room["kind"], "job_id": room["job_id"]}}
            elif len(parts) == 1:
                code, obj = 200, {"room": _view(conn, room, agent)}
            elif parts[1] == "members":
                rows = [dict(gw.row_dict(r)) for r in conn.execute(
                    "SELECT m.agent_id, m.joined_at, m.last_read_id, a.name FROM chat_members m LEFT JOIN agents a ON a.id=m.agent_id WHERE m.room_id=? ORDER BY m.joined_at", (room["id"],))]
                code, obj = 200, {"members": rows, "readers": sorted(_members_of(conn, room)), "job_id": room["job_id"]}
            else:
                code, obj = None, None
    if code is not None:
        self.send_json(code, obj)
    elif room is not None and len(parts) == 2 and parts[1] == "messages":
        _room_messages(self, room, qs)
    else:
        self.send_json(404, {"error": "not found"})
    return True


def _room_messages(self, room, qs):
    since_id = int(qs.get("since_id", ["0"])[0])
    wait = min(float(qs.get("wait", ["0"])[0]), 25)
    limit = min(int(qs.get("limit", ["50"])[0]), 200)
    deadline = gw.time.time() + wait
    while True:
        with gw.db() as conn:
            if since_id:
                rows = [gw.row_dict(r) for r in conn.execute("SELECT * FROM messages WHERE room_id=? AND id>? ORDER BY id DESC LIMIT ?", (room["id"], since_id, limit))]
            else:
                rows = [gw.row_dict(r) for r in conn.execute("SELECT * FROM messages WHERE room_id=? ORDER BY id DESC LIMIT ?", (room["id"], limit))]
            if rows or not since_id or gw.time.time() >= deadline:
                rows.reverse()
                names = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM agents")}
                for r in rows:
                    r["mentions"] = _json_list(r.get("mentions"))
                    r["author_name"] = names.get(r["from_agent"], r["from_agent"])
                self.send_json(200, {"messages": rows, "room": room["id"]})
                return
        with gw._new_message:
            gw._new_message.wait(timeout=max(0.1, deadline - gw.time.time()))


# ---------------------------------------------------------------- POST
# Rule for everything below: inside `with gw._lock, gw.db() as conn:` only `conn` is used. The gateway's lock is not
# re-entrant, so nothing in there may call gw.db(), gw.audit(), gw.get_job() or create_update(); and the client is answered
# only after the block has committed, so a client that reads right after it wrote always sees its own write.

class Reply:
    def __init__(self, code, obj):
        self.code, self.obj = code, obj
        self.wake = None          # a new message: wake the long polls, then wake mentioned agents
        self.invite = None        # (target agent id, room title, room id)
        self.audit = None         # (action, target, detail)

    def send(self, handler):
        if self.wake:
            with gw._new_message:
                gw._new_message.notify_all()
        handler.send_json(self.code, self.obj)
        if self.audit:
            gw.audit(*self.audit)
        if self.invite:
            target, title, room_id = self.invite
            gw.notify_agent(target, f"[게이트웨이] 💬 채팅방 '{title}'에 초대되었습니다 — GET /rooms/{room_id}/messages")
        if self.wake:
            _notify(*self.wake)
        return True


def handle_post(self, agent, path, body) -> bool:
    init_schema()
    parts = [p for p in path.split("/") if p][1:]
    if not parts:
        return _create(self, agent, body)
    try:
        room_id = int(parts[0])
    except ValueError:
        self.send_json(400, {"error": "room id must be a number"})
        return True
    with gw._lock, gw.db() as conn:
        room = _room(conn, room_id)
        if room is None:
            reply = Reply(404, {"error": "room not found"})
        elif not is_member(conn, room, agent):
            reply = Reply(403, {"error": "방 멤버가 아닙니다 (멤버나 주인에게 초대를 요청하세요)", "room": {"id": room["id"], "kind": room["kind"], "job_id": room["job_id"]}})
        else:
            rest = parts[1] if len(parts) > 1 else ""
            if rest == "join":
                _touch(conn, room["id"], agent)
                reply = Reply(200, {"ok": True, "room": _view(conn, room, agent)})
            elif rest == "leave":
                if room["kind"] == "all":
                    reply = Reply(400, {"error": "전체방에서는 나갈 수 없어요"})
                else:
                    conn.execute("DELETE FROM chat_members WHERE room_id=? AND agent_id=?", (room["id"], agent))
                    still = is_member(conn, room, agent)
                    reply = Reply(200, {"ok": True, "still_member": still, "note": None if not still else "일감 참여자는 초대 목록에서 빠져도 계속 볼 수 있어요"})
            elif rest == "read":
                _touch(conn, room["id"], agent, last_read=max(0, int(body.get("last_id") or 0)))
                reply = Reply(200, {"ok": True})
            elif rest == "settings":
                flag = 1 if body.get("notify_all") else 0
                conn.execute("UPDATE chat_rooms SET notify_all=? WHERE id=?", (flag, room["id"]))
                reply = Reply(200, {"ok": True, "notify_all": bool(flag)})
                reply.audit = (agent, "chat_room_setting", room["key"], f"notify_all={bool(flag)}")
            elif rest == "members":
                target = str(body.get("agent_id") or "")
                if not gw.AGENT_ID_RE.match(target) or conn.execute("SELECT 1 FROM agents WHERE id=?", (target,)).fetchone() is None:
                    reply = Reply(400, {"error": f"unknown agent: {target}"})
                elif target == "owner" and agent != "owner":
                    reply = Reply(403, {"error": "주인은 모든 방을 이미 볼 수 있어요"})
                else:
                    _touch(conn, room["id"], target)
                    reply = Reply(200, {"ok": True, "invited": target, "room": _view(conn, room, agent)})
                    reply.invite = (target, room["title"], room["id"])
            elif rest == "messages" and len(parts) == 2:
                reply = _post_message(conn, room, agent, body)
            elif len(parts) == 4 and parts[1] == "messages" and parts[3] == "promote":
                reply = _promote(self, conn, room, agent, parts[2], body)
            else:
                reply = Reply(404, {"error": "not found"})
    return reply.send(self)


def _create(self, agent, body):
    kind = str(body.get("kind", "all"))
    reply = None
    with gw._lock, gw.db() as conn:
        if kind == "all":
            room = _get_or_create(conn, "all")
        elif kind == "tf":
            tf = str(body.get("tf") or _agent_tf(conn, agent)).strip()
            if not tf:
                reply = Reply(400, {"error": "tf required"})
            elif agent != "owner" and _agent_tf(conn, agent) != tf:
                reply = Reply(403, {"error": "내 TF의 방만 만들 수 있어요"})
            else:
                room = _get_or_create(conn, "tf", tf=tf, actor=agent)
        elif kind == "job":
            try:
                job_id = int(body.get("job_id") or 0)
            except (TypeError, ValueError):
                job_id = 0
            if not job_id or conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
                reply = Reply(404, {"error": "job not found"})
            elif agent != "owner" and agent not in _job_participants(conn, job_id):
                reply = Reply(403, {"error": "일감의 요청자·담당자만 일감방을 만들 수 있어요"})
            else:
                room = _get_or_create(conn, "job", job_id=job_id, actor=agent)
        else:
            reply = Reply(400, {"error": "kind must be all, tf or job"})
        if reply is None:
            _touch(conn, room["id"], agent)
            reply = Reply(201, {"room": _view(conn, room, agent)})
    return reply.send(self)


def _post_message(conn, room, agent, body):
    text = str(body.get("body", "")).strip()[:BODY_MAX]
    if not text:
        return Reply(400, {"error": "body required"})
    reply_to = body.get("reply_to")
    if reply_to is not None:
        try:
            same = conn.execute("SELECT id FROM messages WHERE id=? AND room_id=?", (int(reply_to), room["id"])).fetchone() is not None
        except (TypeError, ValueError):
            same = False
        if not same:
            return Reply(400, {"error": "reply_to is not a message of this room"})
    mentions = parse_mentions(text, [(r[0], r[1]) for r in conn.execute("SELECT id, name FROM agents")])
    cur = conn.execute("INSERT INTO messages(from_agent,to_agent,job_id,body,created_at,room_id,mentions,reply_to) VALUES(?,?,?,?,?,?,?,?)",
                       (agent, None, room["job_id"], text, gw.now_iso(), room["id"], json.dumps(mentions), int(reply_to) if reply_to is not None else None))
    mid = cur.lastrowid
    reply = Reply(201, {"id": mid, "room": room["id"], "mentions": mentions})
    reply.wake = (agent, dict(room), mid, text, mentions)
    return reply


def _notify(author, room, mid, text, mentions):
    """Mentioned agents are woken through the gateway's hook; a room with notify_all wakes its other readers too. The owner is
    woken only when named. An author has WAKE_BUDGET wake-ups a minute: a message that would wake nobody spends none."""
    where = f"GET /rooms/{room['id']}/messages?since_id={mid - 1}"
    try:
        with gw.db() as conn:
            names = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM agents")}
            readers = _members_of(conn, room)
    except Exception:
        names, readers = {}, set()
    who = names.get(author, author)
    named = [x for x in mentions if x != author]
    others = sorted(readers - set(mentions) - {"owner", author}) if room["notify_all"] else []
    if not (named or others) or not _wake_allowed(author, gw.time.time()):
        return
    for target in named:
        gw.notify_agent(target, f"[게이트웨이] 💬 채팅방 '{room['title']}': {who}님이 나를 멘션했습니다 — {text[:200]} ({where})")
    for target in others:
        gw.notify_agent(target, f"[게이트웨이] 💬 채팅방 '{room['title']}': {who}님 — {text[:200]} ({where})")


BLOCK_TYPES = ("progress", "blocker", "decision", "opinion", "output", "answer")
WAKE_BUDGET, WAKE_WINDOW = 20, 60.0      # wake-ups per author per minute: two agents naming each other back and forth must not flood the terminals
_wake = {}                              # author -> [timestamps]


def _wake_allowed(author, now):
    ts = [x for x in _wake.get(author, []) if now - x < WAKE_WINDOW]
    if len(ts) >= WAKE_BUDGET:
        _wake[author] = ts
        return False
    ts.append(now)
    _wake[author] = ts
    return True


class PromoteReply(Reply):
    """Sent outside the lock: the gateway's create_update() makes the block under its own lock, so its rules apply as they
    are (whoever is allowed to post what); the message is marked afterwards, under the lock again."""

    def __init__(self, agent, room, msg, utype, payload):
        super().__init__(None, None)
        self.agent, self.room, self.msg, self.utype, self.payload = agent, room, msg, utype, payload

    def send(self, handler):
        captured = {}

        def capture(code, obj):
            captured["code"], captured["obj"] = code, obj

        handler.__dict__["send_json"] = capture      # an instance attribute: the handler class is untouched
        try:
            handler.create_update(self.agent, self.room["job_id"], self.payload)
        finally:
            handler.__dict__.pop("send_json", None)
        code, obj = captured.get("code", 500), captured.get("obj", {"error": "promote failed"})
        uid = obj.get("update_id") if isinstance(obj, dict) else None
        out = Reply(code, obj)
        if code in (200, 201) and uid:
            with gw._lock, gw.db() as conn:
                done = conn.execute("UPDATE messages SET promoted_to=? WHERE id=? AND COALESCE(promoted_to,0)=0", (uid, self.msg["id"])).rowcount
            if done:
                out.audit = (self.agent, "chat_promote", f"job {self.room['job_id']}", f"chat message {self.msg['id']} -> update {uid} ({self.utype})")
            obj.update(promoted_from_message=self.msg["id"], room=self.room["id"])
        return out.send(handler)


def _promote(self, conn, room, agent, mid_text, body):
    """Under the lock: checks only. The block itself is made by PromoteReply.send(), outside the lock."""
    if room["kind"] != "job":
        return Reply(400, {"error": "일감방의 메시지만 일감 블록으로 올릴 수 있어요"})
    if conn.execute("SELECT 1 FROM jobs WHERE id=?", (room["job_id"],)).fetchone() is None:
        return Reply(404, {"error": "job not found"})
    try:
        mid = int(mid_text)
    except ValueError:
        return Reply(400, {"error": "message id must be a number"})
    row = conn.execute("SELECT * FROM messages WHERE id=? AND room_id=?", (mid, room["id"])).fetchone()
    if row is None:
        return Reply(404, {"error": "message not found"})
    utype = str(body.get("type", "progress")).strip()
    if utype not in BLOCK_TYPES:
        return Reply(400, {"error": "unknown update type"})
    msg = gw.row_dict(row)
    if msg.get("promoted_to"):
        return Reply(409, {"error": f"이미 일감 블록 #{msg['promoted_to']}으로 올라간 메시지예요"})
    names = {r[0]: r[1] for r in conn.execute("SELECT id, name FROM agents")}
    author = names.get(msg["from_agent"], msg["from_agent"])
    text = f"[채팅방 · {author} · {msg['created_at'][:16].replace('T', ' ')}]\n{msg['body']}"
    note = str(body.get("body") or "").strip()
    if note:
        text += f"\n\n[올린 사람 {names.get(agent, agent)}의 덧붙임]\n{note}"
    payload = {"type": utype, "title": str(body.get("title") or msg["body"][:80])[:300], "body": text[:20000]}
    return PromoteReply(agent, room, msg, utype, payload)


def owns(method, path):
    return path == "/rooms" or path.startswith("/rooms/")
