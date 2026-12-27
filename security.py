"""管理后台会话与登录限流持久化（SQLite，单文件、多 worker 安全）。

- 会话：签名 Cookie 只携带随机会话 ID；服务端校验并支持单个/全部吊销。
- 限流：IP 桶硬限制 + 账号桶渐进延迟，避免多人共用出口 IP 时被单一来源锁死。
"""

import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone

ADMIN_DB = os.environ.get("ADMIN_DB", "/app/data/admin.sqlite3")
IP_WINDOW = 300
IP_MAX_FAILS = 20
ACCOUNT_WINDOW = 300
ACCOUNT_SOFT_AFTER = 3
ACCOUNT_MAX_DELAY = 3.0
_cleanup_at = 0.0


def _env_nonneg_int(name, default):
    try:
        return max(0, int(os.environ.get(name, str(default))))
    except Exception:
        return default


AUDIT_RETENTION_DAYS = _env_nonneg_int("AUDIT_RETENTION_DAYS", 180)
AUDIT_MAX_ROWS = _env_nonneg_int("AUDIT_MAX_ROWS", 100000)
AUDIT_EXPORT_BEFORE_PRUNE = os.environ.get("AUDIT_EXPORT_BEFORE_PRUNE", "1").strip().lower() not in (
    "0", "false", "no", "off",
)
AUDIT_EXPORT_KEEP_DAYS = max(1, _env_nonneg_int("AUDIT_EXPORT_KEEP_DAYS", 30))
AUDIT_PRUNE_BATCH = 1000


def _now():
    return time.time()


@contextmanager
def _db():
    directory = os.path.dirname(ADMIN_DB)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(ADMIN_DB, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def init_store():
    with _db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                sid TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                ip TEXT NOT NULL DEFAULT '',
                user_agent TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS auth_failures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bucket TEXT NOT NULL,
                ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_auth_failures_bucket ON auth_failures(bucket, ts);
            CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
            CREATE TABLE IF NOT EXISTS login_challenges (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                pw_hash TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                ip TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                actor TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts);
            """
        )
    try:
        os.chmod(ADMIN_DB, 0o600)
    except OSError:
        pass


def _maybe_cleanup(conn, now):
    global _cleanup_at
    if now - _cleanup_at < 60:
        return
    _cleanup_at = now
    conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
    conn.execute("DELETE FROM auth_failures WHERE ts < ?", (now - max(IP_WINDOW, ACCOUNT_WINDOW) * 2,))
    conn.execute("DELETE FROM login_challenges WHERE expires_at <= ?", (now,))


def create_session(email, max_age, ip="", user_agent=""):
    init_store()
    now = _now()
    sid = secrets.token_urlsafe(32)
    with _db() as conn:
        _maybe_cleanup(conn, now)
        conn.execute(
            "INSERT INTO sessions (sid, email, created_at, expires_at, ip, user_agent) VALUES (?,?,?,?,?,?)",
            (sid, (email or "").lower(), now, now + max(1, int(max_age)), (ip or "")[:100], (user_agent or "")[:300]),
        )
    return sid


def validate_session(sid, email=None):
    if not sid:
        return None
    init_store()
    now = _now()
    with _db() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE sid = ?", (sid,)).fetchone()
        if not row:
            return None
        if float(row["expires_at"]) <= now:
            conn.execute("DELETE FROM sessions WHERE sid = ?", (sid,))
            return None
        if email and row["email"] != email.lower():
            return None
        return dict(row)


def revoke_session(sid):
    if not sid:
        return
    init_store()
    with _db() as conn:
        conn.execute("DELETE FROM sessions WHERE sid = ?", (sid,))


def revoke_all_sessions(email):
    init_store()
    with _db() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE email = ?", ((email or "").lower(),))
        return cur.rowcount


def _email_bucket(email):
    return "acct:" + hashlib.sha256((email or "").strip().lower().encode("utf-8")).hexdigest()[:24]


def _ip_bucket(ip):
    return "ip:" + (ip or "?")[:100]


def _fail_times(conn, bucket, window, now):
    return [float(r[0]) for r in conn.execute(
        "SELECT ts FROM auth_failures WHERE bucket = ? AND ts > ? ORDER BY ts",
        (bucket, now - window),
    ).fetchall()]


def rate_check(ip, email):
    """返回需要等待的秒数；0 表示允许继续。账号桶只做渐进延迟，不永久锁死。"""
    init_store()
    now = _now()
    with _db() as conn:
        _maybe_cleanup(conn, now)
        ip_fails = _fail_times(conn, _ip_bucket(ip), IP_WINDOW, now)
        if len(ip_fails) >= IP_MAX_FAILS:
            retry = int(ip_fails[0] + IP_WINDOW - now) + 1
            return max(1, retry)
        if email:
            acct_fails = _fail_times(conn, _email_bucket(email), ACCOUNT_WINDOW, now)
            if len(acct_fails) >= ACCOUNT_SOFT_AFTER:
                delay = min(0.5 * (2 ** (len(acct_fails) - ACCOUNT_SOFT_AFTER)), ACCOUNT_MAX_DELAY)
                wait = acct_fails[-1] + delay - now
                if wait > 0:
                    return max(1, int(wait + 0.999))
    return 0


def record_failure(ip, email):
    init_store()
    now = _now()
    with _db() as conn:
        _maybe_cleanup(conn, now)
        conn.execute("INSERT INTO auth_failures (bucket, ts) VALUES (?,?)", (_ip_bucket(ip), now))
        if email:
            conn.execute("INSERT INTO auth_failures (bucket, ts) VALUES (?,?)", (_email_bucket(email), now))


def clear_failures(ip, email):
    init_store()
    with _db() as conn:
        conn.execute("DELETE FROM auth_failures WHERE bucket = ?", (_ip_bucket(ip),))
        if email:
            conn.execute("DELETE FROM auth_failures WHERE bucket = ?", (_email_bucket(email),))


# ---------- 2FA 登录短时 challenge（服务端暂存密码哈希，前端不保留主密码） ----------
def create_challenge(email, pw_hash, ttl=300, ip=""):
    init_store()
    now = _now()
    cid = secrets.token_urlsafe(24)
    with _db() as conn:
        conn.execute("DELETE FROM login_challenges WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO login_challenges (id, email, pw_hash, created_at, expires_at, attempts, ip) VALUES (?,?,?,?,?,0,?)",
            (cid, (email or "").lower(), pw_hash, now, now + max(30, int(ttl)), (ip or "")[:100]),
        )
    return cid


def get_challenge(cid):
    if not cid:
        return None
    init_store()
    now = _now()
    with _db() as conn:
        row = conn.execute("SELECT * FROM login_challenges WHERE id = ?", (cid,)).fetchone()
        if not row:
            return None
        if float(row["expires_at"]) <= now:
            conn.execute("DELETE FROM login_challenges WHERE id = ?", (cid,))
            return None
        return dict(row)


def fail_challenge(cid, max_attempts=5):
    init_store()
    with _db() as conn:
        conn.execute("UPDATE login_challenges SET attempts = attempts + 1 WHERE id = ?", (cid,))
        row = conn.execute("SELECT attempts FROM login_challenges WHERE id = ?", (cid,)).fetchone()
        attempts = int(row["attempts"]) if row else max_attempts
        if attempts >= max_attempts:
            conn.execute("DELETE FROM login_challenges WHERE id = ?", (cid,))
    return attempts


def delete_challenge(cid):
    if not cid:
        return
    init_store()
    with _db() as conn:
        conn.execute("DELETE FROM login_challenges WHERE id = ?", (cid,))


# ---------- 审计日志 ----------
def _audit_export_dir():
    return os.path.join(os.path.dirname(ADMIN_DB) or ".", "audit-exports")


def _export_audit_rows(rows, now):
    directory = _audit_export_dir()
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    path = os.path.join(directory, "audit-%s.jsonl" % time.strftime("%Y%m%d", time.gmtime(now)))
    lines = []
    for row in rows:
        item = dict(row)
        try:
            item["time"] = datetime.fromtimestamp(float(item.get("ts") or 0), timezone.utc).isoformat(timespec="seconds")
        except Exception:
            item["time"] = ""
        lines.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        f.flush()
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def _prune_audit_exports(now):
    directory = _audit_export_dir()
    if not os.path.isdir(directory):
        return
    cutoff = now - AUDIT_EXPORT_KEEP_DAYS * 86400
    for name in os.listdir(directory):
        if not (name.startswith("audit-") and name.endswith(".jsonl")):
            continue
        path = os.path.join(directory, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.unlink(path)
        except OSError:
            pass


def _prune_audit_conn(conn, now, export=None):
    do_export = AUDIT_EXPORT_BEFORE_PRUNE if export is None else bool(export)
    deleted = 0

    def delete_batch(rows):
        nonlocal deleted
        if not rows:
            return
        if do_export:
            _export_audit_rows(rows, now)
        conn.executemany("DELETE FROM audit_logs WHERE id = ?", [(int(r["id"]),) for r in rows])
        deleted += len(rows)

    if AUDIT_RETENTION_DAYS > 0:
        cutoff = now - AUDIT_RETENTION_DAYS * 86400
        while True:
            rows = conn.execute(
                "SELECT id, ts, actor, action, target, detail, ip FROM audit_logs "
                "WHERE ts < ? ORDER BY id ASC LIMIT ?",
                (cutoff, AUDIT_PRUNE_BATCH),
            ).fetchall()
            if not rows:
                break
            delete_batch(rows)

    if AUDIT_MAX_ROWS > 0:
        while True:
            count = int(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])
            excess = count - AUDIT_MAX_ROWS
            if excess <= 0:
                break
            rows = conn.execute(
                "SELECT id, ts, actor, action, target, detail, ip FROM audit_logs "
                "ORDER BY id ASC LIMIT ?",
                (min(AUDIT_PRUNE_BATCH, excess),),
            ).fetchall()
            if not rows:
                break
            delete_batch(rows)
    return deleted


def prune_audit(now=None, export=None):
    init_store()
    now = _now() if now is None else float(now)
    with _db() as conn:
        deleted = _prune_audit_conn(conn, now, export=export)
    _prune_audit_exports(now)
    return {"deleted": deleted}


def run_maintenance(now=None):
    """每日维护：清理过期会话 / 限流 / challenge，并按保留期与总行数清理审计日志。"""
    init_store()
    now = _now() if now is None else float(now)
    global _cleanup_at
    _cleanup_at = 0.0
    with _db() as conn:
        _maybe_cleanup(conn, now)
        deleted = _prune_audit_conn(conn, now)
    _prune_audit_exports(now)
    return {"audit_deleted": deleted}


def add_audit(actor, action, target="", detail="", ip=""):
    try:
        init_store()
        now = _now()
        with _db() as conn:
            _maybe_cleanup(conn, now)
            conn.execute(
                "INSERT INTO audit_logs (ts, actor, action, target, detail, ip) VALUES (?,?,?,?,?,?)",
                (now, (actor or "")[:200], (action or "")[:100], (target or "")[:300], (detail or "")[:1000], (ip or "")[:100]),
            )
            try:
                _prune_audit_conn(conn, now)
            except Exception:
                pass
    except Exception:
        pass


def list_audit(q="", limit=50, offset=0):
    init_store()
    limit = max(1, min(1000, int(limit or 50)))
    offset = max(0, int(offset or 0))
    where = ""
    params = []
    if q:
        where = " WHERE (actor LIKE ? OR action LIKE ? OR target LIKE ? OR detail LIKE ? OR ip LIKE ?)"
        like = "%" + str(q)[:200] + "%"
        params = [like] * 5
    with _db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM audit_logs" + where, params).fetchone()[0]
        rows = conn.execute(
            "SELECT id, ts, actor, action, target, detail, ip FROM audit_logs" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
    return {"total": int(total), "rows": [dict(r) for r in rows]}