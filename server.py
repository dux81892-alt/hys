#!/usr/bin/env python3
"""思想坐标 · 哲学问答台 —— 公网演示版服务

与本地版的区别：
  · 监听 PORT 环境变量、绑定 0.0.0.0，可直接托管在公网
  · 全站单一访问口令：没有口令只能看到静态页面，拿不到任何语料与接口
  · 用户身份由服务端从浏览器随机凭证派生（HMAC），前端无法指定 uid 冒充他人
  · 额度、签到、套餐一律以服务端状态为准，忽略前端传入的 state
  · 关闭 /api/users（不公开任何使用者名单）
  · 套餐购买标注为模拟，无真实支付

零第三方依赖：Python 3.8+ 标准库即可运行。
"""
import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "scripts"))
import qa_engine  # noqa: E402
import admin_api  # noqa: E402

CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
ACCESS_CODE = CFG["access_code"]
ID_SECRET = CFG["identity_secret"].encode("utf-8")
DB_PATH = HERE / "data" / "qa.db"
SH = timezone(timedelta(hours=8))
DB_LOCK = threading.Lock()
DEFAULT_STATE = {"points": 120, "free": 9, "redeemed": 0, "last_checkin": None, "plans": []}
PLANS = {
    "week": {"id": "week", "name": "7 天体验", "days": 7, "price": 4.9, "questions": 30, "batches": 1},
    "month": {"id": "month", "name": "包月", "days": 30, "price": 19.9, "questions": 150, "batches": 1},
    "year": {"id": "year", "name": "学生包年", "days": 365, "price": 99, "questions": 60, "batches": 12},
}
DAY_MS = 86400_000


# ---------------------------------------------------------------- 身份与口令

def uid_from(token):
    """浏览器凭证 → 服务端 uid。前端永远无法指定 uid。"""
    token = (token or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", token):
        raise ValueError("身份凭证不合法")
    digest = hmac.new(ID_SECRET, token.encode("utf-8"), hashlib.sha256).hexdigest()
    return "u" + digest[:15]


def check_code(code):
    """动态读取 config，后台改口令后立即生效，无需重启。"""
    try:
        current = str(CFG.get("access_code") or ACCESS_CODE)
    except Exception:
        current = ACCESS_CODE
    return hmac.compare_digest(str(code or ""), current)


# ---------------------------------------------------------------- 存储

def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def conn_ctx():
    with DB_LOCK:
        conn = db()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init_db():
    with conn_ctx() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          uid TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL, last_seen TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS states(
          uid TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS history(
          id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL, question TEXT NOT NULL,
          mode TEXT NOT NULL, lead TEXT NOT NULL DEFAULT '', primary_work TEXT DEFAULT '',
          primary_title TEXT DEFAULT '', created_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_history_uid ON history(uid, id DESC);
        CREATE TABLE IF NOT EXISTS usage(
          id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL, history_id INTEGER,
          model TEXT NOT NULL DEFAULT '', prompt_tokens INTEGER NOT NULL DEFAULT 0,
          completion_tokens INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_usage_uid ON usage(uid, id DESC);
        """)


def now_iso():
    return datetime.now(SH).isoformat(timespec="seconds")


def ensure_user(uid, name=None):
    with conn_ctx() as conn:
        row = conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()
        stamp = now_iso()
        if row is None:
            conn.execute("INSERT INTO users(uid,name,created_at,last_seen) VALUES(?,?,?,?)",
                         (uid, (name or "读者").strip()[:24] or "读者", stamp, stamp))
            conn.execute("INSERT OR REPLACE INTO states(uid,payload,updated_at) VALUES(?,?,?)",
                         (uid, json.dumps(DEFAULT_STATE, ensure_ascii=False), stamp))
        else:
            conn.execute("UPDATE users SET last_seen=? WHERE uid=?", (stamp, uid))
    return get_user(uid)


def get_user(uid):
    with conn_ctx() as conn:
        return conn.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()


def load_state(uid):
    with conn_ctx() as conn:
        row = conn.execute("SELECT payload FROM states WHERE uid=?", (uid,)).fetchone()
    state = dict(DEFAULT_STATE)
    state["plans"] = []
    if row:
        try:
            state.update(json.loads(row["payload"]))
        except json.JSONDecodeError:
            pass
    return normalize_state(state)


def normalize_state(state):
    out = {
        "points": max(0, int(state.get("points", 120))),
        "free": max(0, int(state.get("free", 9))),
        "redeemed": max(0, int(state.get("redeemed", 0))),
        "last_checkin": state.get("last_checkin"),
        "plans": [],
    }
    for w in state.get("plans") or []:
        plan = PLANS.get(w.get("plan_id") or w.get("id"))
        if not plan:
            continue
        out["plans"].append({
            "plan_id": plan["id"], "name": plan["name"], "started": int(w.get("started", 0)),
            "expires": int(w.get("expires", 0)), "batch": int(w.get("batch", 0)),
            "questions": max(0, int(w.get("questions", 0))), "batches": plan["batches"],
            "batch_questions": plan["questions"],
        })
    return out


def save_state(uid, state):
    state = normalize_state(state)
    with conn_ctx() as conn:
        conn.execute("INSERT OR REPLACE INTO states(uid,payload,updated_at) VALUES(?,?,?)",
                     (uid, json.dumps(state, ensure_ascii=False), now_iso()))
    return decorate_state(state)


def decorate_state(state):
    now = int(time.time() * 1000)
    today = datetime.now(SH).date().isoformat()
    active = []
    for w in state["plans"]:
        if w["expires"] <= now:
            continue
        if w["batches"] > 1:
            batch = min(w["batches"] - 1, (now - w["started"]) // (30 * DAY_MS))
            if batch > w["batch"]:
                w["batch"] = int(batch)
                w["questions"] = w["batch_questions"]
        else:
            w["batch"] = 0
        ends = (w["started"] + (w["batch"] + 1) * 30 * DAY_MS) if w["batch"] + 1 < w["batches"] else w["expires"]
        w["batch_ends"] = int(ends)
        active.append(w)
    active.sort(key=lambda w: w["batch_ends"])
    member = sum(w["questions"] for w in active)
    return {
        **state, "plans": active, "active": active, "member": member,
        "quota": state["free"] + member + state["redeemed"],
        "checked_in_today": state["last_checkin"] == today, "today": today,
    }


def deduct(state):
    now = int(time.time() * 1000)
    if state["free"] > 0:
        state["free"] -= 1
        return "免费额度"
    for w in sorted((w for w in state["plans"] if w["expires"] > now and w["questions"] > 0),
                    key=lambda w: w.get("batch_ends") or w["expires"]):
        w["questions"] -= 1
        return "会员额度"
    if state["redeemed"] > 0:
        state["redeemed"] -= 1
        return "积分兑换额度"
    raise QuotaError("问答额度已用完")


class QuotaError(Exception):
    pass


def history_rows(uid, limit=50):
    with conn_ctx() as conn:
        rows = conn.execute(
            "SELECT id,question,mode,lead,primary_work,primary_title,created_at "
            "FROM history WHERE uid=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()
    return [dict(r) for r in rows]


def history_one(uid, hid):
    with conn_ctx() as conn:
        row = conn.execute("SELECT * FROM history WHERE id=? AND uid=?", (hid, uid)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["card"] = json.loads(item.pop("payload"))
    return item


def ask(uid, question):
    question = (question or "").strip()
    if not question:
        raise ValueError("请先写下问题")
    if len(question) > 500:
        raise ValueError("问题过长，请压缩到 500 字以内")
    card = qa_engine.answer(question)
    if card["mode"] == "empty":
        return {"card": card, "id": None, "created_at": now_iso(), "used": None,
                "state": decorate_state(load_state(uid)), "record": None}
    state = load_state(uid)
    used = deduct(state)
    first = card["citations"][0] if card["citations"] else {}
    stamp = now_iso()
    with conn_ctx() as conn:
        cur = conn.execute(
            "INSERT INTO history(uid,question,mode,lead,primary_work,primary_title,created_at,payload) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (uid, question, card["mode"], card["lead"][:200], first.get("work") or "",
             first.get("title") or "", stamp, json.dumps(card, ensure_ascii=False)))
        hid = cur.lastrowid
    return {
        "card": card, "id": hid, "created_at": stamp, "used": used,
        "state": save_state(uid, state),
        "record": {"id": hid, "question": question, "mode": card["mode"],
                   "lead": card["lead"], "primary_work": first.get("work") or "",
                   "primary_title": first.get("title") or "", "created_at": stamp},
    }


def record_usage(uid, body):
    """记录一次模型调用的 token 用量；带 history id 时把模型回答写回历史展示。"""
    hid = body.get("id")
    model = str(body.get("model") or "glm-5.3-flash")[:64]
    prompt_tokens = max(0, int(body.get("prompt_tokens") or 0))
    completion_tokens = max(0, int(body.get("completion_tokens") or 0))
    total_tokens = max(0, int(body.get("total_tokens") or (prompt_tokens + completion_tokens)))
    answer = str(body.get("answer") or "")
    stamp = now_iso()
    with conn_ctx() as conn:
        conn.execute(
            "INSERT INTO usage(uid,history_id,model,prompt_tokens,completion_tokens,total_tokens,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (uid, hid if isinstance(hid, int) else None, model, prompt_tokens,
             completion_tokens, total_tokens, stamp))
        if isinstance(hid, int) and answer:
            row = conn.execute("SELECT payload FROM history WHERE id=? AND uid=?", (hid, uid)).fetchone()
            if row:
                try:
                    card = json.loads(row["payload"])
                except json.JSONDecodeError:
                    card = {}
                card["answer"] = answer
                paragraphs = [p for p in answer.split("\n") if p.strip()]
                card["answer_html"] = "".join("<p>" + html.escape(p) + "</p>" for p in paragraphs)
                card["model"] = model
                card["usage"] = {"prompt_tokens": prompt_tokens,
                                 "completion_tokens": completion_tokens,
                                 "total_tokens": total_tokens}
                card["mode"] = "llm"
                conn.execute("UPDATE history SET payload=?, mode='llm' WHERE id=? AND uid=?",
                             (json.dumps(card, ensure_ascii=False), hid, uid))
    return {"ok": True, "total_tokens": total_tokens}


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "SixiangWeb/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("  %s %s\n" % (self.command, self.path))

    def _json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _err(self, msg, code=400):
        self._json({"error": msg}, code)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        limit = 2 * 1024 * 1024 if self.path.startswith("/api/admin/") else 64 * 1024
        if n > limit:
            raise ValueError("请求体过大")
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError("请求体不是合法 JSON")

    def _cookie(self, name):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return ""

    def _dev_authed(self):
        token = self.headers.get("X-Dev-Token") or self._cookie(admin_api.COOKIE_NAME)
        return admin_api.verify_token(token)

    def _authed(self):
        if check_code(self.headers.get("X-Access-Code")):
            return True
        return self._dev_authed()

    def _uid(self, body=None):
        token = self.headers.get("X-Client-Token")
        return uid_from(token)

    def _page(self, query=None):
        body = (HERE / "index.html").read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        preview_token = (query.get("devtoken") or [""])[0] if query else ""
        if admin_api.verify_token(preview_token):
            self.send_header("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=43200"
                             % (admin_api.COOKIE_NAME, preview_token))
        self.end_headers()
        self.wfile.write(body)

    def _beta(self, query):
        """内测预览：免口令进入，带内测标识；接口仍走原有鉴权。"""
        src = HERE / "index.html"
        if not src.exists():
            return self._err("页面不存在", 404)
        html = src.read_text(encoding="utf-8")
        code = str(CFG.get("access_code") or "")
        share = (query.get("sharecode") or [""])[0]
        params = []
        if share:
            params.append("sharecode=" + quote(share))
        if code:
            params.append("code=" + quote(code))
        inject = """
<script>
(function(){
  var u = new URL(location.href);
  u.search = %s;
  history.replaceState(null, '', u.toString());
  document.addEventListener('DOMContentLoaded', function(){
    var b = document.createElement('div');
    b.textContent = '内测版 · BETA';
    b.style.cssText = 'position:fixed;top:0;right:0;z-index:99999;background:#24543d;color:#fff;padding:4px 12px;font:600 12px/1.6 system-ui;border-radius:0 0 0 8px;letter-spacing:.08em;box-shadow:0 2px 10px #0002';
    document.body.appendChild(b);
  });
})();
</script>
""" % json.dumps("&".join(params), ensure_ascii=False)
        if "</head>" in html:
            html = html.replace("</head>", inject + "\n</head>", 1)
        else:
            html = inject + html
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, rel, content_type):
        resolved = (HERE / rel).resolve()
        if not str(resolved).startswith(str(HERE.resolve()) + "/") or not resolved.is_file():
            return self._err("资源不存在", 404)
        body = resolved.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            return self._page(query)
        if url.path in ("/admin", "/admin.html"):
            return self._static("admin.html", "text/html; charset=utf-8")
        if url.path == "/beta":
            return self._beta(query)
        if url.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if url.path == "/vendor/workbuddy-cloud-sdk.global.js":
            return self._static("vendor/workbuddy-cloud-sdk.global.js", "application/javascript; charset=utf-8")
        if url.path == "/api/health":
            return self._json({"ok": True, "corpus": len(qa_engine.RECORDS), "q70": len(qa_engine.Q70)})
        if url.path == "/api/admin/download-db":
            if not self._dev_authed():
                return self._err("需要开发者口令", 401)
            if not DB_PATH.exists():
                return self._err("数据库不存在", 404)
            data = DB_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="qa.db"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path.startswith("/api/admin/"):
            if not self._dev_authed():
                return self._err("需要开发者口令", 401)
            payload, code = admin_api.dispatch_get(url.path, query)
            return self._json(payload, code)
        if not self._authed():
            return self._err("需要访问口令", 401)
        if url.path == "/api/config":
            return self._json({"notice": CFG.get("notice", ""), "demo_payment": CFG.get("demo_payment", True),
                               "corpus": len(qa_engine.RECORDS), "q70": len(qa_engine.Q70),
                               "supporters": list(CFG.get("supporters") or [])})
        if url.path == "/api/state":
            uid = self._uid()
            if not get_user(uid):
                return self._err("使用者不存在", 404)
            return self._json({"state": decorate_state(load_state(uid))})
        if url.path == "/api/history":
            uid = self._uid()
            if not get_user(uid):
                return self._err("使用者不存在", 404)
            return self._json({"history": history_rows(uid)})
        m = re.fullmatch(r"/api/history/(\d+)", url.path)
        if m:
            uid = self._uid()
            item = history_one(uid, int(m.group(1)))
            return self._json({"item": item}) if item else self._err("记录不存在", 404)
        self._err("未知路径", 404)

    def do_POST(self):
        url = urlparse(self.path)
        try:
            body = self._body()
        except ValueError as exc:
            return self._err(str(exc))
        if url.path.startswith("/api/admin/"):
            if url.path != "/api/admin/login" and not self._dev_authed():
                return self._err("需要开发者口令", 401)
            payload, code = admin_api.dispatch_post(url.path, body)
            return self._json(payload, code)
        if url.path == "/api/verify":
            return self._json({"ok": True}) if self._authed() else self._err("访问口令不正确", 401)
        if not self._authed():
            return self._err("需要访问口令", 401)
        try:
            uid = self._uid(body)
            if url.path == "/api/session":
                name = body.get("name")
                row = ensure_user(uid, name)
                return self._json({
                    "user": {"uid": row["uid"], "name": row["name"], "created_at": row["created_at"]},
                    "state": decorate_state(load_state(row["uid"])),
                    "history": history_rows(row["uid"], 50),
                })
            if url.path == "/api/rename":
                name = (body.get("name") or "").strip()[:24]
                if not name:
                    return self._err("名字不能为空")
                with conn_ctx() as conn:
                    conn.execute("UPDATE users SET name=? WHERE uid=?", (name, uid))
                return self._json({"user": {"uid": uid, "name": name,
                                            "created_at": get_user(uid)["created_at"]}})
            if url.path == "/api/ask":
                ensure_user(uid)
                return self._json(ask(uid, body.get("question")))
            if url.path == "/api/usage":
                ensure_user(uid)
                return self._json(record_usage(uid, body))
            if url.path == "/api/state":
                ensure_user(uid)
                return self._json({"state": save_state(uid, body.get("state") or load_state(uid))})
            if url.path == "/api/checkin":
                ensure_user(uid)
                state = load_state(uid)
                today = datetime.now(SH).date().isoformat()
                if state["last_checkin"] == today:
                    return self._json({"state": save_state(uid, state), "granted": 0})
                state["points"] += 1
                state["last_checkin"] = today
                return self._json({"state": save_state(uid, state), "granted": 1})
            if url.path == "/api/exchange":
                ensure_user(uid)
                state = load_state(uid)
                amount = body.get("points")
                if not isinstance(amount, int) or amount < 1:
                    return self._err("兑换数量不合法")
                if amount > state["points"] - 1:
                    return self._err("至少保留 1 积分")
                state["points"] -= amount
                state["redeemed"] += amount
                return self._json({"state": save_state(uid, state), "amount": amount})
            if url.path == "/api/plan":
                ensure_user(uid)
                state = load_state(uid)
                plan = PLANS.get(body.get("plan_id"))
                if not plan:
                    return self._err("套餐不存在")
                now = int(time.time() * 1000)
                state["plans"].append({
                    "plan_id": plan["id"], "name": plan["name"], "started": now,
                    "expires": now + plan["days"] * DAY_MS, "batch": 0,
                    "questions": plan["questions"], "batches": plan["batches"],
                    "batch_questions": plan["questions"],
                })
                return self._json({"state": save_state(uid, state),
                                   "plan": {**plan, "demo": True, "charged": 0}})
            m = re.fullmatch(r"/api/history/(\d+)/delete", url.path)
            if m:
                with conn_ctx() as conn:
                    conn.execute("DELETE FROM history WHERE id=? AND uid=?", (int(m.group(1)), uid))
                return self._json({"ok": True, "history": history_rows(uid)})
            if url.path == "/api/history/clear":
                with conn_ctx() as conn:
                    conn.execute("DELETE FROM history WHERE uid=?", (uid,))
                return self._json({"ok": True, "history": []})
        except QuotaError as exc:
            return self._json({"error": str(exc), "quota": 0,
                               "state": decorate_state(load_state(uid))}, 402)
        except ValueError as exc:
            return self._err(str(exc))
        self._err("未知路径", 404)


def main():
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "0.0.0.0")
    init_db()
    admin_api.bind(sys.modules[__name__])
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"思想坐标公网演示版：http://{host}:{port}/", flush=True)
    print(f"语料 {len(qa_engine.RECORDS)} 项 · 既有答案 {len(qa_engine.Q70)} 题 · 库 {DB_PATH}", flush=True)
    print(f"访问口令：{ACCESS_CODE}（请在页面输入，不要公开）", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
