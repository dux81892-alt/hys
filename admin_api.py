#!/usr/bin/env python3
"""思想坐标 · 开发者后台 API

与读者接口完全隔离：独立口令、独立令牌、独立操作日志。
本模块不自启服务，由 server.py 在启动时 bind() 后转发 /api/admin/* 请求。
"""
import base64
import hashlib
import hmac
import importlib
import json
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

S = None
DEV = {}
TOKEN_TTL = 12 * 3600
COOKIE_NAME = "dev_preview"


# ---------------------------------------------------------------- 绑定与鉴权

def bind(server_module):
    global S, DEV
    S = server_module
    DEV = {
        "code": str(S.CFG.get("dev_code") or ""),
        "secret": str(S.CFG.get("dev_secret") or "dev-fallback").encode("utf-8"),
    }
    with S.conn_ctx() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS admin_logs(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
          action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS idx_admin_logs_ts ON admin_logs(id DESC);
        """)


def issue_token():
    payload = {"exp": int(time.time()) + TOKEN_TTL, "n": secrets.token_hex(8)}
    raw = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(DEV["secret"], raw.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return raw + "." + sig


def verify_token(token):
    if not token or not isinstance(token, str) or "." not in token:
        return False
    try:
        raw, sig = token.split(".", 1)
        expect = hmac.new(DEV["secret"], raw.encode("ascii"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expect):
            return False
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8"))
        return int(payload.get("exp", 0)) > int(time.time())
    except Exception:
        return False


def log(action, detail=""):
    with S.conn_ctx() as conn:
        conn.execute("INSERT INTO admin_logs(ts,action,detail) VALUES(?,?,?)",
                     (S.now_iso(), str(action)[:80], str(detail)[:1200]))


# ---------------------------------------------------------------- 工具

def _state_of(uid):
    st = S.decorate_state(S.load_state(uid))
    return {k: st.get(k) for k in ("points", "free", "redeemed", "quota", "member", "checked_in_today")}


def _reload_engine():
    import search as corpus
    importlib.reload(corpus)
    importlib.reload(S.qa_engine)
    return {"corpus": len(S.qa_engine.RECORDS), "q70": len(S.qa_engine.Q70)}


def _page_backup(reason):
    src = S.HERE / "index.html"
    if not src.exists():
        return None
    folder = S.HERE / "data" / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(S.SH).strftime("%Y%m%d-%H%M%S")
    dst = folder / ("index-%s-%s.html" % (stamp, secrets.token_hex(2)))
    dst.write_bytes(src.read_bytes())
    log("页面备份", "%s → %s" % (reason, dst.name))
    return dst.name


# ---------------------------------------------------------------- GET

def overview():
    today = datetime.now(S.SH).date().isoformat()
    week = (datetime.now(S.SH) - timedelta(days=6)).date()
    with S.conn_ctx() as conn:
        users = conn.execute("SELECT count(*) FROM users").fetchone()[0]
        active = conn.execute("SELECT count(*) FROM users WHERE substr(last_seen,1,10)=?", (today,)).fetchone()[0]
        asked = conn.execute("SELECT count(*) FROM history").fetchone()[0]
        asked_today = conn.execute("SELECT count(*) FROM history WHERE substr(created_at,1,10)=?", (today,)).fetchone()[0]
        u = conn.execute("SELECT coalesce(sum(total_tokens),0) AS t, coalesce(sum(prompt_tokens),0) AS p, coalesce(sum(completion_tokens),0) AS c, count(*) AS n FROM usage").fetchone()
        utoday = conn.execute("SELECT coalesce(sum(total_tokens),0) AS t FROM usage WHERE substr(created_at,1,10)=?", (today,)).fetchone()[0]
        modes = [dict(r) for r in conn.execute("SELECT mode, count(*) AS n FROM history GROUP BY mode ORDER BY n DESC")]
        recent = [dict(r) for r in conn.execute(
            "SELECT h.id,h.question,h.mode,h.created_at,coalesce(u.name,'读者') AS name "
            "FROM history h LEFT JOIN users u ON u.uid=h.uid ORDER BY h.id DESC LIMIT 8")]
        days = []
        for i in range(7):
            d = (week + timedelta(days=i)).isoformat()
            q = conn.execute("SELECT count(*) FROM history WHERE substr(created_at,1,10)=?", (d,)).fetchone()[0]
            t = conn.execute("SELECT coalesce(sum(total_tokens),0) FROM usage WHERE substr(created_at,1,10)=?", (d,)).fetchone()[0]
            days.append({"date": d, "questions": q, "tokens": t})
        db_size = S.DB_PATH.stat().st_size if S.DB_PATH.exists() else 0
        top = [dict(r) for r in conn.execute(
            "SELECT coalesce(u.name,'读者') AS name, u.uid, count(*) AS n, sum(s.total_tokens) AS tokens "
            "FROM usage s LEFT JOIN users u ON u.uid=s.uid GROUP BY s.uid ORDER BY n DESC LIMIT 5")]
    return {
        "users": users, "active_today": active, "questions": asked, "questions_today": asked_today,
        "tokens": int(u["t"] or 0), "prompt_tokens": int(u["p"] or 0),
        "completion_tokens": int(u["c"] or 0), "calls": int(u["n"] or 0), "tokens_today": int(utoday or 0),
        "avg_tokens": round(int(u["t"] or 0) / int(u["n"] or 1), 1),
        "modes": modes, "recent": recent, "days": days, "top": top,
        "system": {
            "corpus": len(S.qa_engine.RECORDS), "q70": len(S.qa_engine.Q70),
            "db_kb": round(db_size / 1024, 1), "model": "glm-5.3-flash",
            "notice": S.CFG.get("notice", ""), "demo_payment": bool(S.CFG.get("demo_payment", True)),
            "access_code": S.CFG.get("access_code", ""),
        },
    }


def users(q=None):
    kw = ("%" + q + "%") if q else None
    with S.conn_ctx() as conn:
        rows = conn.execute("""
        SELECT u.uid,u.name,u.created_at,u.last_seen,s.payload,
          (SELECT count(*) FROM history h WHERE h.uid=u.uid) AS questions,
          (SELECT coalesce(sum(total_tokens),0) FROM usage g WHERE g.uid=u.uid) AS tokens
        FROM users u LEFT JOIN states s ON s.uid=u.uid
        WHERE ? IS NULL OR u.name LIKE ? OR u.uid LIKE ?
        ORDER BY u.last_seen DESC LIMIT 300
        """, (kw, kw, kw)).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item.pop("payload", None)
        try:
            state = json.loads(r["payload"] or "{}")
        except (json.JSONDecodeError, TypeError):
            state = {}
        item["state"] = _state_of(r["uid"]) if state else {}
        item["tokens"] = int(item["tokens"] or 0)
        out.append(item)
    return {"users": out, "total": len(out)}


def history(q=None, uid=None, mode=None, limit=100, offset=0):
    limit = min(max(int(limit or 100), 1), 300)
    offset = max(int(offset or 0), 0)
    where, args = ["1=1"], []
    if q:
        where.append("h.question LIKE ?")
        args.append("%" + q + "%")
    if uid:
        where.append("h.uid=?")
        args.append(uid)
    if mode:
        where.append("h.mode=?")
        args.append(mode)
    clause = " AND ".join(where)
    with S.conn_ctx() as conn:
        total = conn.execute("SELECT count(*) FROM history h WHERE " + clause, args).fetchone()[0]
        rows = conn.execute("""
        SELECT h.id,h.uid,h.question,h.mode,h.lead,h.created_at,coalesce(u.name,'读者') AS name,
          (SELECT coalesce(sum(total_tokens),0) FROM usage g WHERE g.history_id=h.id) AS tokens
        FROM history h LEFT JOIN users u ON u.uid=h.uid
        WHERE %s ORDER BY h.id DESC LIMIT ? OFFSET ?""" % clause, args + [limit, offset]).fetchall()
    return {"total": total, "items": [dict(r) for r in rows]}


def history_one(hid):
    with S.conn_ctx() as conn:
        row = conn.execute("""
        SELECT h.*,coalesce(u.name,'读者') AS name FROM history h
        LEFT JOIN users u ON u.uid=h.uid WHERE h.id=?""", (hid,)).fetchone()
        usage = conn.execute("SELECT * FROM usage WHERE history_id=? ORDER BY id DESC", (hid,)).fetchall()
    if not row:
        return None
    item = dict(row)
    item["card"] = json.loads(item.pop("payload") or "{}")
    item["usage"] = [dict(r) for r in usage]
    return item


def usage(q=None, uid=None, limit=200):
    limit = min(max(int(limit or 200), 1), 500)
    where, args = ["1=1"], []
    if q:
        where.append("g.model LIKE ?")
        args.append("%" + q + "%")
    if uid:
        where.append("g.uid=?")
        args.append(uid)
    clause = " AND ".join(where)
    with S.conn_ctx() as conn:
        rows = conn.execute("""
        SELECT g.id,g.uid,g.history_id,g.model,g.prompt_tokens,g.completion_tokens,g.total_tokens,g.created_at,
          coalesce(u.name,'读者') AS name
        FROM usage g LEFT JOIN users u ON u.uid=g.uid WHERE %s ORDER BY g.id DESC LIMIT ?""" % clause,
                            args + [limit]).fetchall()
        agg = conn.execute("""
        SELECT g.model, count(*) AS calls, sum(g.prompt_tokens) AS prompt,
          sum(g.completion_tokens) AS completion, sum(g.total_tokens) AS total
        FROM usage g WHERE %s GROUP BY g.model ORDER BY total DESC""" % clause, args).fetchall()
    return {"items": [dict(r) for r in rows], "agg": [dict(r) for r in agg]}


def logs(limit=200):
    with S.conn_ctx() as conn:
        rows = conn.execute("SELECT * FROM admin_logs ORDER BY id DESC LIMIT ?",
                            (min(int(limit or 200), 500),)).fetchall()
        n = conn.execute("SELECT count(*) FROM admin_logs").fetchone()[0]
    return {"total": n, "items": [dict(r) for r in rows]}


def corpus(q=None):
    rows = list(S.qa_engine.RECORDS.values())
    if q:
        kw = q.lower()
        rows = [r for r in rows if kw in (r.get("title") or "").lower()
                or kw in str(r.get("code", "")).lower() or kw in str(r.get("topics") or "").lower()]
    return {"items": rows, "total": len(rows), "weights": S.qa_engine.INDEX.get("weights", {})}


def q70(q=None):
    rows = list(S.qa_engine.Q70)
    if q:
        kw = q.lower()
        rows = [r for r in rows if kw in (r.get("title") or "").lower() or kw in (r.get("body") or "").lower()]
    files = sorted(p.name for p in (S.HERE / "references" / "q70").glob("*.md"))
    return {"items": rows, "total": len(rows), "files": files}


def config():
    return {
        "notice": S.CFG.get("notice", ""),
        "demo_payment": bool(S.CFG.get("demo_payment", True)),
        "access_code": S.CFG.get("access_code", ""),
        "dev_code": DEV.get("code", ""),
        "supporters": list(S.CFG.get("supporters") or []),
        "plans": S.PLANS,
    }


def page():
    src = S.HERE / "index.html"
    html = src.read_text(encoding="utf-8") if src.exists() else ""
    folder = S.HERE / "data" / "backups"
    backups = []
    if folder.exists():
        backups = sorted((p.name for p in folder.glob("index-*.html")), reverse=True)[:30]
    return {
        "html": html, "chars": len(html),
        "updated": datetime.fromtimestamp(src.stat().st_mtime, S.SH).isoformat(timespec="seconds") if src.exists() else "",
        "backups": backups,
    }


def export_all():
    with S.conn_ctx() as conn:
        return {
            "exported_at": S.now_iso(),
            "users": [dict(r) for r in conn.execute("SELECT * FROM users")],
            "states": [dict(r) for r in conn.execute("SELECT * FROM states")],
            "history": [dict(r) for r in conn.execute("SELECT * FROM history")],
            "usage": [dict(r) for r in conn.execute("SELECT * FROM usage")],
            "admin_logs": [dict(r) for r in conn.execute("SELECT * FROM admin_logs")],
            "config": config(),
        }


# ---------------------------------------------------------------- POST

def login(body):
    code = str(body.get("code") or "")
    if not DEV.get("code") or not hmac.compare_digest(code, DEV["code"]):
        return {"error": "开发者口令不正确"}, 401
    token = issue_token()
    log("开发者登录", "登录成功")
    return {"token": token, "ttl": TOKEN_TTL}, 200


def user_update(body):
    uid = str(body.get("uid") or "")
    with S.conn_ctx() as conn:
        if not conn.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone():
            return {"error": "使用者不存在"}, 404
    st = S.load_state(uid)
    for key in ("points", "free", "redeemed"):
        if key in body and body[key] is not None:
            st[key] = max(0, int(body[key]))
    if body.get("name"):
        with S.conn_ctx() as conn:
            conn.execute("UPDATE users SET name=? WHERE uid=?", (str(body["name"]).strip()[:24], uid))
    if body.get("add_questions"):
        st["redeemed"] += max(0, int(body["add_questions"]))
    S.save_state(uid, st)
    log("调整用户额度", "%s %s" % (uid, json.dumps(body, ensure_ascii=False)[:300]))
    return {"ok": True, "state": _state_of(uid)}, 200


def user_delete(body):
    uid = str(body.get("uid") or "")
    with S.conn_ctx() as conn:
        conn.execute("DELETE FROM users WHERE uid=?", (uid,))
        conn.execute("DELETE FROM states WHERE uid=?", (uid,))
        conn.execute("DELETE FROM history WHERE uid=?", (uid,))
        conn.execute("DELETE FROM usage WHERE uid=?", (uid,))
    log("删除使用者", uid)
    return {"ok": True}, 200


def history_delete(body):
    hid = int(body.get("id") or 0)
    with S.conn_ctx() as conn:
        conn.execute("DELETE FROM history WHERE id=?", (hid,))
        conn.execute("DELETE FROM usage WHERE history_id=?", (hid,))
    log("删除提问记录", str(hid))
    return {"ok": True}, 200


def history_clear(body):
    uid = str(body.get("uid") or "")
    with S.conn_ctx() as conn:
        if uid:
            conn.execute("DELETE FROM history WHERE uid=?", (uid,))
            conn.execute("DELETE FROM usage WHERE uid=?", (uid,))
            log("清空使用者记录", uid)
        else:
            conn.execute("DELETE FROM history")
            conn.execute("DELETE FROM usage")
            log("清空全部提问记录", "")
    return {"ok": True}, 200


def save_config(body):
    path = S.HERE / "config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if "notice" in body:
        cfg["notice"] = str(body["notice"])[:300]
    if "demo_payment" in body:
        cfg["demo_payment"] = bool(body["demo_payment"])
    if body.get("access_code"):
        cfg["access_code"] = str(body["access_code"]).strip()[:64]
    if body.get("dev_code"):
        cfg["dev_code"] = str(body["dev_code"]).strip()[:64]
        DEV["code"] = cfg["dev_code"]
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    S.CFG = cfg
    log("修改系统配置", ",".join(k for k in body if k in ("notice", "demo_payment", "access_code", "dev_code")))
    return {"ok": True, "config": config()}, 200


def save_supporters(body):
    names = body.get("supporters")
    if not isinstance(names, list):
        return {"error": "名单格式不正确"}, 400
    clean, seen = [], set()
    for raw in names:
        name = re.sub(r"\s+", " ", str(raw or "")).strip()[:40]
        if not name or name in seen:
            continue
        seen.add(name)
        clean.append(name)
    if len(clean) > 200:
        return {"error": "名单最多 200 位"}, 400
    path = S.HERE / "config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg["supporters"] = clean
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    S.CFG = cfg
    log("更新公益赞助人", "%d 位：%s" % (len(clean), "、".join(clean[:12])))
    return {"ok": True, "supporters": clean}, 200


def save_page(body):
    html = str(body.get("html") or "")
    if len(html) < 1000 or "<html" not in html.lower():
        return {"error": "页面内容不完整，已拒绝保存"}, 400
    backup = _page_backup(str(body.get("note") or "编辑保存"))
    (S.HERE / "index.html").write_text(html, encoding="utf-8")
    log("保存页面文件", "chars=%d backup=%s" % (len(html), backup))
    return {"ok": True, "chars": len(html), "backup": backup}, 200


def restore_page(body):
    name = str(body.get("file") or "")
    if not re.fullmatch(r"index-\d{8}-\d{6}-[0-9a-f]{4}\.html", name):
        return {"error": "备份文件名不合法"}, 400
    src = S.HERE / "data" / "backups" / name
    if not src.exists():
        return {"error": "备份不存在"}, 404
    _page_backup("回滚前备份")
    (S.HERE / "index.html").write_bytes(src.read_bytes())
    log("回滚页面", name)
    return {"ok": True, "file": name}, 200


def save_q70(body):
    n = int(body.get("n") or 0)
    text = str(body.get("body") or "")
    if not n or not text.strip():
        return {"error": "题号或正文为空"}, 400
    refs = S.HERE / "references" / "q70"
    target = None
    for p in refs.glob("*.md"):
        if re.search(r"^##\s*%d\.\s" % n, p.read_text(encoding="utf-8"), re.M):
            target = p
            break
    if not target:
        return {"error": "未找到题目 %d 所在文件" % n}, 404
    raw = target.read_text(encoding="utf-8")
    pattern = re.compile(r"(^##\s*%d\.\s*.+?$\n)(.*?)(?=^##\s|\Z)" % n, re.M | re.S)
    if not pattern.search(raw):
        return {"error": "题目定位失败"}, 400
    new = pattern.sub(lambda m: m.group(1) + "\n" + text.strip() + "\n\n", raw, count=1)
    (refs / ("dev-backup-" + target.name)).write_text(raw, encoding="utf-8")
    target.write_text(new, encoding="utf-8")
    info = _reload_engine()
    log("修改既有答案", "第 %d 题" % n)
    return {"ok": True, "engine": info}, 200


def save_corpus(body):
    code = str(body.get("code") or "")
    patch = body.get("patch") or {}
    path = S.HERE / "references" / "corpus-index.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    hit = None
    for r in data["records"]:
        if r.get("code") == code:
            hit = r
            break
    if not hit:
        return {"error": "语料编号不存在"}, 404
    for key in ("title", "time_label", "publication", "version_note", "summary"):
        if key in patch:
            hit[key] = str(patch[key])[:500]
    if "weight" in patch:
        hit["weight"] = max(0, min(5, int(patch["weight"])))
    (S.HERE / "references" / "corpus-index.dev-backup.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    info = _reload_engine()
    log("修改语料目录", code + " " + json.dumps(patch, ensure_ascii=False)[:200])
    return {"ok": True, "engine": info}, 200


def reload_engine():
    info = _reload_engine()
    log("重载检索引擎", json.dumps(info, ensure_ascii=False))
    return {"ok": True, "engine": info}, 200


def debug_ask(body):
    question = str(body.get("question") or "").strip()
    if not question:
        return {"error": "请输入问题"}, 400
    t0 = time.time()
    card = S.qa_engine.answer(question, force=body.get("force") or None)
    return {"card": card, "ms": round((time.time() - t0) * 1000, 1)}, 200


def clear_logs():
    with S.conn_ctx() as conn:
        conn.execute("DELETE FROM admin_logs")
    return {"ok": True}, 200


# ---------------------------------------------------------------- 分发

def dispatch_get(path, query):
    if path == "/api/admin/overview":
        return overview(), 200
    if path == "/api/admin/users":
        return users(query.get("q", [""])[0]), 200
    if path == "/api/admin/history":
        return history(query.get("q", [""])[0], query.get("uid", [""])[0],
                       query.get("mode", [""])[0], query.get("limit", [100])[0],
                       query.get("offset", [0])[0]), 200
    m = re.fullmatch(r"/api/admin/history/(\d+)", path)
    if m:
        item = history_one(int(m.group(1)))
        return ({"item": item}, 200) if item else ({"error": "记录不存在"}, 404)
    if path == "/api/admin/usage":
        return usage(query.get("q", [""])[0], query.get("uid", [""])[0],
                     query.get("limit", [200])[0]), 200
    if path == "/api/admin/logs":
        return logs(query.get("limit", [200])[0]), 200
    if path == "/api/admin/content/corpus":
        return corpus(query.get("q", [""])[0]), 200
    if path == "/api/admin/content/q70":
        return q70(query.get("q", [""])[0]), 200
    if path == "/api/admin/config":
        return config(), 200
    if path == "/api/admin/page":
        return page(), 200
    if path == "/api/admin/export":
        return export_all(), 200
    return {"error": "未知路径"}, 404


def dispatch_post(path, body):
    if path == "/api/admin/login":
        return login(body)
    routes = {
        "/api/admin/user/update": user_update,
        "/api/admin/user/delete": user_delete,
        "/api/admin/history/delete": history_delete,
        "/api/admin/history/clear": history_clear,
        "/api/admin/config": save_config,
        "/api/admin/supporters": save_supporters,
        "/api/admin/page": save_page,
        "/api/admin/page/restore": restore_page,
        "/api/admin/content/q70": save_q70,
        "/api/admin/content/corpus": save_corpus,
        "/api/admin/content/reload": lambda b: reload_engine(),
        "/api/admin/debug": debug_ask,
        "/api/admin/logs/clear": lambda b: clear_logs(),
    }
    fn = routes.get(path)
    if not fn:
        return {"error": "未知路径"}, 404
    try:
        return fn(body)
    except (ValueError, TypeError) as exc:
        return {"error": "参数错误：" + str(exc)}, 400
