"""Vaultwarden 管理后台：同域名登录网关 + 自定义 Ant Design 风格管理台。

部署形态：
- 登录页 / 自定义后台：https://<主站域名>/vw-admin/
- 官方后台（兼容回退）：https://<主站域名>/admin   （浏览器路径保持官方 /admin，网关鉴权后代理到 Vaultwarden）
- 自定义后台接口：/vw-admin/api/*，服务端用 ADMIN_TOKEN 桥接 Vaultwarden 官方 /admin 接口/页面，ADMIN_TOKEN 不下发浏览器。
"""

import base64
import hashlib
import io
import ipaddress
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from argon2 import Type, low_level
from flask import Flask, Response, after_this_request, jsonify, make_response, redirect, render_template, request, send_file, send_from_directory
from itsdangerous import URLSafeTimedSerializer

from admin_parser import (
    current_editable_config,
    parse_diagnostics,
    parse_orgs_overview,
    parse_settings,
    parse_users_overview,
)
import backup as backups
import security

VW = os.environ.get("VW_INTERNAL_URL", "http://127.0.0.1:8080").rstrip("/")
BASE_PATH = os.environ.get("BASE_PATH", "/vw-admin").strip().rstrip("/")
if BASE_PATH and not BASE_PATH.startswith("/"):
    BASE_PATH = "/" + BASE_PATH
ADMIN_TOKEN = os.environ["ADMIN_TOKEN"]
ADMIN_EMAIL_LIST = []
for _item in os.environ.get("ADMIN_EMAIL", "").replace(";", ",").split(","):
    _email = _item.strip().lower()
    if _email and _email not in ADMIN_EMAIL_LIST:
        ADMIN_EMAIL_LIST.append(_email)
ADMIN_EMAILS = set(ADMIN_EMAIL_LIST)
# 第一个配置的邮箱为主管理员，其余为普通管理员（保持 .env 原始顺序）
PRIMARY_ADMIN_EMAIL = ADMIN_EMAIL_LIST[0] if ADMIN_EMAIL_LIST else ""
ADMIN_EMAIL = PRIMARY_ADMIN_EMAIL
SECRET_KEY = os.environ["SECRET_KEY"]
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "1") == "1"
SESSION_MAX_AGE = int(os.environ.get("SESSION_MAX_AGE", "28800"))
COOKIE_NAME = "vwa_sess"
# Vaultwarden 1.38+ 登录接口要求 Bitwarden-Client-Version 头（V2 加密账号最低 2026.10.1）
CLIENT_VERSION = os.environ.get("VW_CLIENT_VERSION", "2026.12.0")
CLIENT_HEADERS = {"Bitwarden-Client-Version": CLIENT_VERSION}
APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "static")
BRAND_NAME = (os.environ.get("BRAND_NAME") or "Vaultwarden Admin").strip()[:60] or "Vaultwarden Admin"
BRAND_SHORT = (os.environ.get("BRAND_SHORT") or BRAND_NAME[:1]).strip()[:4].upper() or "V"
ASSET_VERSION = (os.environ.get("ASSET_VERSION") or "20261226-split").strip()

app = Flask(__name__)
serializer = URLSafeTimedSerializer(SECRET_KEY, salt="vw-admin-gateway-session")

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
}
PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

# ---------- 客户端 IP / 失败限流（SQLite 持久化） ----------
def _valid_ip(value):
    value = (value or "").strip()
    if not value:
        return ""
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return ""


def client_ip():
    """优先取 Cloudflare 传递的真实客户端 IP，其次 Nginx/直连地址。"""
    cf = _valid_ip(request.headers.get("CF-Connecting-IP"))
    if cf:
        return cf
    real = _valid_ip(request.headers.get("X-Real-IP"))
    if real:
        return real
    return _valid_ip(request.remote_addr) or (request.remote_addr or "?")


def _rate_error(ip, email):
    wait = security.rate_check(ip, email)
    if wait <= 0:
        return None
    resp = jsonify(ok=False, error=f"尝试次数过多，请 {wait} 秒后再试", retry_after=wait)
    resp.status_code = 429
    resp.headers["Retry-After"] = str(wait)
    return resp


# ---------- 会话（服务端可吊销） ----------
def _admin_email_allowed(email):
    return (not ADMIN_EMAILS) or ((email or "").strip().lower() in ADMIN_EMAILS)


def admin_role(email):
    """返回后台角色：primary / admin / ""（非后台管理员）。"""
    e = (email or "").strip().lower()
    if not e or not _admin_email_allowed(e):
        return ""
    if PRIMARY_ADMIN_EMAIL and e == PRIMARY_ADMIN_EMAIL:
        return "primary"
    return "admin"


def current_role():
    return admin_role(current_email())


def _require_primary(capability):
    if current_role() != "primary":
        audit("authz.denied", target=request.path, detail=capability)
        raise AdminError("仅主管理员可执行此操作", 403)


def _is_primary_email(email):
    return bool(PRIMARY_ADMIN_EMAIL and (email or "").strip().lower() == PRIMARY_ADMIN_EMAIL)


def _target_user_email(user_id):
    r = _admin_raw("GET", "/admin/users")
    if r.status_code != 200:
        raise AdminError("无法校验目标用户，请稍后重试", 502)
    try:
        users = r.json()
    except Exception:
        raise AdminError("用户数据解析失败", 502)
    if not isinstance(users, list):
        raise AdminError("用户数据格式异常", 502)
    for u in users:
        if isinstance(u, dict) and str(u.get("id") or "") == str(user_id):
            return str(u.get("email") or "").strip().lower()
    return ""


def _guard_target_user(user_id, capability):
    """普通管理员不能对主管理员账号执行任何用户操作。"""
    if current_role() == "primary":
        return
    if _is_primary_email(_target_user_email(user_id)):
        audit("authz.denied", target=user_id, detail=capability + ":primary_admin_target")
        raise AdminError("主管理员账号受保护，普通管理员不能操作", 403)


def current_session():
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    try:
        data = serializer.loads(token, max_age=SESSION_MAX_AGE)
    except Exception:
        return None
    sid = data.get("sid")
    email = (data.get("e") or "").lower()
    if not sid:
        return None
    if not _admin_email_allowed(email):
        return None
    row = security.validate_session(sid, email)
    return row


def current_email():
    row = current_session()
    return row["email"] if row else None


def set_session(resp, email):
    sid = security.create_session(
        email, SESSION_MAX_AGE, ip=client_ip(),
        user_agent=request.headers.get("User-Agent", ""),
    )
    token = serializer.dumps({"sid": sid, "e": email})
    # Cookie 需要同时发送到 /admin 与 /vw-admin/api/*，所以 path 用 "/"；Cookie 名 vwa_sess 不与 Vaultwarden 冲突
    resp.set_cookie(
        COOKIE_NAME, token, max_age=SESSION_MAX_AGE, httponly=True,
        secure=COOKIE_SECURE, samesite="Lax", path="/",
    )
    return resp


def clear_session(resp):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            data = serializer.loads(token, max_age=SESSION_MAX_AGE)
            security.revoke_session(data.get("sid"))
        except Exception:
            pass
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.before_request
def _guard_console_api():
    path = request.path
    prefix = BASE_PATH + "/api/"
    if not path.startswith(prefix):
        return None
    if path in (prefix + "login", prefix + "login/2fa"):
        return None
    if not current_email():
        return jsonify(ok=False, error="登录已失效，请重新登录"), 401
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("X-VW-Admin") != "1":
        return jsonify(ok=False, error="请求校验失败，请刷新页面后重试"), 403
    # 备份配置、存储目标、下载、恢复等全部敏感接口仅主管理员可用；
    # 普通管理员只允许读取脱敏后的备份历史摘要。
    if path.startswith(prefix + "backups/") and current_role() != "primary":
        if not (request.method == "GET" and path == prefix + "backups/runs"):
            audit("authz.denied", target=path, detail="backup.access")
            return jsonify(ok=False, error="仅主管理员可访问备份配置与文件"), 403
    return None


# ---------- 主站账号校验（Bitwarden 协议客户端 KDF，再走官方登录接口） ----------
def _master_password_hash(email, password):
    r = requests.post(VW + "/identity/accounts/prelogin", json={"email": email}, headers=CLIENT_HEADERS, timeout=10)
    r.raise_for_status()
    d = r.json()
    kdf = int(d.get("kdf") or 0)
    iterations = int(d.get("kdfIterations") or 600000)
    salt = email.lower().encode("utf-8")
    pw = password.encode("utf-8")
    if kdf == 1:  # Argon2id
        memory = int(d.get("kdfMemory") or 64)
        parallelism = int(d.get("kdfParallelism") or 4)
        master_key = low_level.hash_secret_raw(
            secret=pw, salt=salt, time_cost=iterations, memory_cost=memory * 1024,
            parallelism=parallelism, hash_len=32, type=Type.ID, version=19,
        )
    else:  # PBKDF2-SHA256
        master_key = hashlib.pbkdf2_hmac("sha256", pw, salt, iterations, 32)
    return base64.b64encode(hashlib.pbkdf2_hmac("sha256", master_key, pw, 1, 32)).decode()


def verify_login_hash(email, pw_hash, totp=None):
    """用已计算的客户端主密码哈希请求官方 token 接口。返回 (status, providers)。"""
    data = {
        "grant_type": "password",
        "username": email,
        "password": pw_hash,
        "scope": "api offline_access",
        "client_id": "web",
        "deviceType": "9",
        "deviceIdentifier": str(uuid.uuid4()),
        "deviceName": "vw-admin-gateway",
    }
    if totp:
        data["twoFactorToken"] = totp
        data["twoFactorProvider"] = "0"   # Authenticator (TOTP)
        data["twoFactorRemember"] = "0"
    r = requests.post(VW + "/identity/connect/token", data=data, headers=CLIENT_HEADERS, timeout=20)
    if r.status_code == 200:
        return "ok", []
    try:
        j = r.json()
    except Exception:
        j = {}
    providers = [str(p) for p in (j.get("TwoFactorProviders") or [])]
    desc = str(j.get("error_description") or "").lower()
    if providers or "two factor" in desc or "two factor" in r.text.lower() or "twofactor" in r.text.lower():
        return "2fa", providers
    return "bad", []


def verify_login(email, password, totp=None):
    """返回 (status, providers)。status: ok / 2fa / bad。"""
    return verify_login_hash(email, _master_password_hash(email, password), totp=totp)


def audit(action, target="", detail="", actor=None):
    try:
        security.add_audit(
            actor if actor is not None else (current_email() or "anonymous"),
            action, target, detail, client_ip(),
        )
    except Exception:
        pass


# ---------- 官方 /admin 会话桥接 ----------
_admin_lock = threading.Lock()
_admin_cookie = {"value": None}


def _get_admin_cookie(force=False):
    with _admin_lock:
        if _admin_cookie["value"] and not force:
            return _admin_cookie["value"]
        s = requests.Session()
        s.post(VW + "/admin", data={"token": ADMIN_TOKEN}, allow_redirects=False, timeout=15)
        for c in s.cookies:
            if c.name == "VW_ADMIN":
                _admin_cookie["value"] = c.value
                return c.value
        return None


def _admin_raw(method, path, payload=None, retry=True):
    """用服务端缓存的 VW_ADMIN 会话请求 Vaultwarden 官方 /admin 接口。"""
    cookie = _get_admin_cookie()
    headers = {"Accept": "application/json", "Bitwarden-Client-Version": CLIENT_VERSION}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = "VW_ADMIN=" + cookie
    r = requests.request(
        method, VW + path, headers=headers, json=payload if payload is not None else None,
        timeout=60, allow_redirects=False,
    )
    if r.status_code == 401 and retry:
        _get_admin_cookie(force=True)
        return _admin_raw(method, path, payload, retry=False)
    return r


def _admin_html(path):
    r = _admin_raw("GET", path)
    if r.status_code != 200:
        raise AdminError(_error_text(r), r.status_code)
    return r.text


def _load_system_smtp():
    """读取 Vaultwarden 当前生效的 SMTP（含环境变量覆盖值；密码仅服务端使用）。"""
    cfg = current_editable_config(_admin_html("/admin"))
    return {
        "smtp_host": str(cfg.get("smtp_host") or "").strip(),
        "smtp_port": cfg.get("smtp_port"),
        "smtp_security": cfg.get("smtp_security") or "starttls",
        "smtp_username": str(cfg.get("smtp_username") or "").strip(),
        "smtp_password": str(cfg.get("smtp_password") or ""),
        "smtp_from": str(cfg.get("smtp_from") or "").strip(),
    }


backups.set_system_smtp_resolver(_load_system_smtp)


class AdminError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _error_text(r):
    try:
        j = r.json()
        if isinstance(j, dict):
            em = j.get("errorModel")
            if isinstance(em, dict) and em.get("message"):
                return str(em["message"])
            if j.get("error_description"):
                return str(j["error_description"])
            if j.get("message"):
                return str(j["message"])
            if j.get("error"):
                return str(j["error"])
    except Exception:
        pass
    txt = (r.text or "").strip()
    if txt:
        # 去掉 HTML 标签，截断
        txt = re.sub(r"<[^>]+>", " ", txt)
        txt = " ".join(txt.split())
        return txt[:300]
    return f"HTTP {r.status_code}"


def _ok_response(r, extra=None):
    if r.status_code >= 400:
        status = 400 if 400 <= r.status_code < 500 else 502
        raise AdminError(_error_text(r), status)
    data = {"ok": True}
    if extra:
        data.update(extra)
    if r.text and r.text.strip():
        try:
            j = r.json()
            if isinstance(j, str):
                data["message"] = j
            elif isinstance(j, dict) and j.get("message"):
                data["message"] = str(j["message"])
        except Exception:
            msg = " ".join(re.sub(r"<[^>]+>", " ", r.text).split())
            if msg:
                data["message"] = msg[:300]
    return jsonify(data)


def _handle_api(fn):
    try:
        return fn()
    except AdminError as e:
        return jsonify(ok=False, error=e.message), e.status
    except backups.BackupError as e:
        return jsonify(ok=False, error=e.message), e.status
    except requests.RequestException:
        return jsonify(ok=False, error="Vaultwarden 服务暂时不可用，请稍后重试"), 502
    except Exception as e:
        app.logger.exception("console api error")
        return jsonify(ok=False, error=f"处理失败：{e}"), 500


def _backup_run_summary(r):
    """普通管理员可见的备份历史摘要：不暴露存储目标、路径、错误详情和校验值。"""
    dests = r.get("destinations") if isinstance(r.get("destinations"), list) else []
    dest_ok = sum(1 for x in dests if isinstance(x, dict) and x.get("status") == "success")
    dest_failed = sum(1 for x in dests if isinstance(x, dict) and x.get("status") not in ("success", "pruned"))
    return {
        "id": r.get("id"),
        "plan_id": r.get("plan_id"),
        "plan_name": r.get("plan_name") or "",
        "trigger": r.get("trigger") or "",
        "backup_type": r.get("backup_type") or "db",
        "created_at": r.get("created_at") or "",
        "file_name": r.get("file_name") or "",
        "size_bytes": r.get("size_bytes") or 0,
        "encrypted": bool(r.get("encrypted")),
        "pruned": bool(r.get("pruned")),
        "status": r.get("status") or "",
        "duration_ms": r.get("duration_ms") or 0,
        "dest_total": len(dests),
        "dest_ok": dest_ok,
        "dest_failed": dest_failed,
    }


# ---------- 路由：登录页 / 控制台静态资源 ----------
@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.get("/")
def index():
    if current_email():
        return redirect(BASE_PATH + "/")
    return redirect(BASE_PATH + "/")


def _render(name):
    return render_template(
        name, base=BASE_PATH, brand=BRAND_NAME, brand_short=BRAND_SHORT,
        asset_version=ASSET_VERSION,
    )


@app.get(BASE_PATH + "/")
@app.get(BASE_PATH + "/login")
def console_page():
    if current_email():
        return _render("console.html")
    return _render("login.html")


@app.get(BASE_PATH + "/assets/<path:filename>")
def console_assets(filename):
    return send_from_directory(STATIC_DIR, filename, max_age=0)


@app.post(BASE_PATH + "/api/login")
def api_login():
    ip = client_ip()
    d = request.get_json(silent=True) or {}
    email = (d.get("email") or "").strip().lower()
    password = d.get("password") or ""
    if not email or not password:
        return jsonify(ok=False, error="请输入邮箱和主密码"), 400
    limited = _rate_error(ip, email)
    if limited:
        return limited
    if not _admin_email_allowed(email):
        security.record_failure(ip, email)
        audit("auth.login_failed", target=email, detail="非管理员邮箱", actor="anonymous")
        return jsonify(ok=False, error="账号或主密码不正确"), 401
    try:
        pw_hash = _master_password_hash(email, password)
        status, providers = verify_login_hash(email, pw_hash)
    except requests.RequestException:
        return jsonify(ok=False, error="Vaultwarden 服务暂时不可用，请稍后重试"), 502
    if status == "ok":
        security.clear_failures(ip, email)
        audit("auth.login", target=email)
        resp = jsonify(ok=True, redirect=BASE_PATH + "/")
        return set_session(resp, email)
    if status == "2fa":
        security.clear_failures(ip, email)
        challenge = security.create_challenge(email, pw_hash, ttl=300, ip=ip)
        audit("auth.2fa_required", target=email)
        return jsonify(
            ok=False, need_2fa=True, providers=providers, challenge=challenge,
            totp_available=(not providers) or ("0" in providers),
        )
    security.record_failure(ip, email)
    audit("auth.login_failed", target=email, actor="anonymous")
    return jsonify(ok=False, error="账号或主密码不正确"), 401


@app.post(BASE_PATH + "/api/login/2fa")
def api_login_2fa():
    ip = client_ip()
    d = request.get_json(silent=True) or {}
    challenge = str(d.get("challenge") or "").strip()
    code = str(d.get("code") or "").replace(" ", "").strip()
    if not challenge:
        return jsonify(ok=False, error="登录状态已失效，请重新登录"), 400
    if not code.isdigit() or len(code) != 6:
        return jsonify(ok=False, error="请输入 6 位数字验证码"), 400
    ch = security.get_challenge(challenge)
    if not ch:
        return jsonify(ok=False, error="登录状态已失效，请重新登录"), 401
    email = ch["email"]
    if not _admin_email_allowed(email):
        security.fail_challenge(challenge)
        return jsonify(ok=False, error="账号或主密码不正确"), 401
    limited = _rate_error(ip, email)
    if limited:
        return limited
    try:
        status, _providers = verify_login_hash(email, ch["pw_hash"], totp=code)
    except requests.RequestException:
        return jsonify(ok=False, error="Vaultwarden 服务暂时不可用，请稍后重试"), 502
    if status == "ok":
        security.delete_challenge(challenge)
        security.clear_failures(ip, email)
        audit("auth.login", target=email, detail="2fa")
        resp = jsonify(ok=True, redirect=BASE_PATH + "/")
        return set_session(resp, email)
    attempts = security.fail_challenge(challenge)
    security.record_failure(ip, email)
    audit("auth.2fa_failed", target=email, detail=f"attempt={attempts}", actor="anonymous")
    if attempts >= 5:
        return jsonify(ok=False, error="验证码错误次数过多，请重新登录"), 401
    if status == "2fa":
        return jsonify(ok=False, error="验证码不正确或已过期，请用身份验证器刷新后重试"), 401
    return jsonify(ok=False, error="账号或主密码不正确"), 401


@app.post(BASE_PATH + "/api/logout")
def api_logout():
    email = current_email()
    if email:
        audit("auth.logout", target=email)
    resp = jsonify(ok=True)
    return clear_session(resp)


@app.post(BASE_PATH + "/api/logout-all")
def api_logout_all():
    email = current_email()
    security.revoke_all_sessions(email)
    if email:
        audit("auth.logout_all", target=email)
    resp = jsonify(ok=True)
    return clear_session(resp)


@app.get(BASE_PATH + "/logout")
def logout():
    resp = make_response(redirect(BASE_PATH + "/"))
    return clear_session(resp)


# ---------- 路由：自定义管理后台 API ----------
@app.get(BASE_PATH + "/api/me")
def api_me():
    email = current_email()
    return jsonify(ok=True, email=email, role=admin_role(email))


@app.get(BASE_PATH + "/api/audit")
def api_audit():
    def run():
        q = str(request.args.get("q") or "").strip()
        try:
            limit = int(request.args.get("limit") or 50)
        except ValueError:
            limit = 50
        try:
            offset = int(request.args.get("offset") or 0)
        except ValueError:
            offset = 0
        data = security.list_audit(q=q, limit=limit, offset=offset)
        rows = []
        for r in data["rows"]:
            row = dict(r)
            try:
                row["time"] = datetime.fromtimestamp(
                    float(row.get("ts") or 0), ZoneInfo(os.environ.get("APP_TZ", "Asia/Shanghai"))
                ).isoformat(timespec="seconds")
            except Exception:
                row["time"] = ""
            rows.append(row)
        return jsonify(ok=True, total=data["total"], rows=rows, limit=limit, offset=offset)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/audit/settings")
def api_audit_settings_get():
    def run():
        _require_primary("audit.settings")
        return jsonify(ok=True, settings=security.get_audit_settings())
    return _handle_api(run)


@app.post(BASE_PATH + "/api/audit/settings")
def api_audit_settings_save():
    def run():
        _require_primary("audit.settings")
        d = request.get_json(silent=True) or {}
        try:
            cfg = security.save_audit_settings(d, actor=current_email() or "")
        except ValueError as e:
            raise AdminError(str(e), 400)
        audit(
            "audit.settings.save",
            detail=(f"retention_days={cfg['retention_days']} max_rows={cfg['max_rows']} "
                    f"export={cfg['export_before_prune']} keep={cfg['export_keep_days']}"),
        )
        return jsonify(ok=True, settings=cfg)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/audit/settings/reset")
def api_audit_settings_reset():
    def run():
        _require_primary("audit.settings.reset")
        cfg = security.reset_audit_settings()
        audit(
            "audit.settings.reset",
            detail=(f"retention_days={cfg['retention_days']} max_rows={cfg['max_rows']} "
                    f"export={cfg['export_before_prune']} keep={cfg['export_keep_days']}"),
        )
        return jsonify(ok=True, settings=cfg)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/settings")
def api_settings_get():
    def run():
        html = _admin_html("/admin")
        parsed = parse_settings(html)
        if current_role() != "primary":
            # 普通管理员不返回只读环境信息（数据库路径、数据目录、密钥文件名等）
            parsed["groups"] = [g for g in (parsed.get("groups") or []) if g.get("id") != "readonly"]
        return jsonify(ok=True, data=parsed)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/settings")
def api_settings_save():
    def run():
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            raise AdminError("请求数据格式不正确", 400)
        html = _admin_html("/admin")
        parsed = parse_settings(html, include_secret_values=True)
        out = {}
        for g in parsed["groups"]:
            if g["id"] in ("readonly", "database"):
                continue
            for f in g["fields"]:
                name = f.get("name")
                if not name:
                    continue
                typ = f["type"]
                cur = f.get("value")
                # admin_token 由部署环境管理（Vaultwarden 用 Argon2 PHC，网关用原令牌桥接），自定义后台不允许直接改
                if name == "admin_token":
                    out[name] = cur
                    continue
                if name not in payload:
                    if typ == "checkbox":
                        out[name] = bool(cur)
                    elif typ == "number":
                        out[name] = int(cur) if str(cur).strip() not in ("", "None") else None
                    else:
                        out[name] = cur if str(cur) != "" else None
                    continue
                v = payload.get(name)
                if typ == "checkbox":
                    out[name] = bool(v)
                elif typ == "number":
                    if v is None or str(v).strip() == "":
                        out[name] = None
                    else:
                        try:
                            out[name] = int(str(v).strip())
                        except ValueError:
                            raise AdminError(f"配置项 {name} 需要是整数", 400)
                elif typ == "password":
                    if v is None or str(v) == "":
                        out[name] = cur if str(cur) != "" else None
                    else:
                        out[name] = str(v)
                else:
                    out[name] = str(v) if v not in (None, "") else None
        r = _admin_raw("POST", "/admin/config", out)
        resp = _ok_response(r, {"saved": True})
        audit("settings.save", detail="更新系统设置")
        return resp
    return _handle_api(run)


@app.post(BASE_PATH + "/api/settings/reset")
def api_settings_reset():
    def run():
        d = request.get_json(silent=True) or {}
        if d.get("confirm") != "DELETE":
            raise AdminError("请输入 DELETE 确认", 400)
        r = _admin_raw("POST", "/admin/config/delete", {})
        resp = _ok_response(r)
        audit("settings.reset", detail="重置系统配置")
        return resp
    return _handle_api(run)


@app.post(BASE_PATH + "/api/settings/backup")
def api_settings_backup():
    def run():
        _require_primary("settings.backup_db")
        r = _admin_raw("POST", "/admin/config/backup_db", {})
        resp = _ok_response(r)
        audit("settings.backup_db", detail="官方数据库备份")
        return resp
    return _handle_api(run)


@app.post(BASE_PATH + "/api/settings/test-smtp")
def api_settings_test_smtp():
    def run():
        d = request.get_json(silent=True) or {}
        email = (d.get("email") or "").strip()
        if not EMAIL_RE.match(email):
            raise AdminError("请输入有效的邮箱地址", 400)
        r = _admin_raw("POST", "/admin/test/smtp", {"email": email})
        resp = _ok_response(r)
        audit("settings.test_smtp", target=email)
        return resp
    return _handle_api(run)


@app.get(BASE_PATH + "/api/users")
def api_users_get():
    def run():
        r = _admin_raw("GET", "/admin/users")
        if r.status_code != 200:
            raise AdminError(_error_text(r), 400)
        try:
            users = r.json()
        except Exception:
            raise AdminError("用户数据解析失败", 502)
        if not isinstance(users, list):
            raise AdminError("用户数据格式异常", 502)
        overview = {}
        try:
            overview = parse_users_overview(_admin_html("/admin/users/overview"))
        except Exception:
            overview = {}
        out = []
        viewer_role = current_role()
        viewer_email = (current_email() or "").strip().lower()
        for u in users:
            uid = str(u.get("id") or "")
            email = (u.get("email") or "").strip()
            role = admin_role(email)
            protected = bool(role == "primary" and viewer_role != "primary")
            ov = overview.get(uid, {})
            actions = set(ov.get("actions") or [])
            if not actions:
                # 兜底按用户状态推断可用操作
                actions.update({"deauth", "delete"})
                if u.get("twoFactorEnabled"):
                    actions.add("remove2fa")
                actions.add("disable" if u.get("userEnabled") else "enable")
                if not u.get("emailVerified"):
                    actions.add("resend_invite")
            if protected:
                actions = set()
            elif viewer_role != "primary":
                actions.discard("delete")
            elif role == "primary" and email.lower() == viewer_email:
                actions.discard("delete")
            orgs = ov.get("orgs") or []
            if not orgs:
                for o in (u.get("organizations") or []):
                    if isinstance(o, dict) and (o.get("id") or o.get("uuid")):
                        orgs.append({
                            "uuid": o.get("id") or o.get("uuid") or "",
                            "name": o.get("name") or o.get("org_name") or "",
                            "type": str(o.get("type", "")),
                        })
            out.append({
                "id": uid,
                "email": email,
                "admin_role": role,
                "protected": protected,
                "name": u.get("name") or "",
                "culture": u.get("culture") or "",
                "email_verified": bool(u.get("emailVerified")),
                "two_factor_enabled": bool(u.get("twoFactorEnabled")),
                "enabled": bool(u.get("userEnabled")),
                "premium": bool(u.get("premium")),
                "created_at": u.get("createdAt") or ov.get("created_at") or "",
                "last_active": u.get("lastActive") or ov.get("last_active") or "",
                "entries": ov.get("entries", ""),
                "attachments": ov.get("attachments", ""),
                "actions": sorted(actions),
                "orgs": orgs,
            })
        out.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        return jsonify(ok=True, users=out)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/users/invite")
def api_users_invite():
    def run():
        d = request.get_json(silent=True) or {}
        email = (d.get("email") or "").strip()
        if not EMAIL_RE.match(email):
            raise AdminError("请输入有效的邮箱地址", 400)
        r = _admin_raw("POST", "/admin/invite", {"email": email})
        resp = _ok_response(r)
        audit("users.invite", target=email)
        return resp
    return _handle_api(run)


@app.post(BASE_PATH + "/api/users/update-revision")
def api_users_update_revision():
    def run():
        r = _admin_raw("POST", "/admin/users/update_revision", {})
        resp = _ok_response(r)
        audit("users.update_revision", detail="强制所有客户端同步")
        return resp
    return _handle_api(run)


@app.post(BASE_PATH + "/api/users/org-type")
def api_users_org_type():
    def run():
        d = request.get_json(silent=True) or {}
        user_uuid = str(d.get("user_uuid") or "")
        org_uuid = str(d.get("org_uuid") or "")
        user_type = str(d.get("user_type") or "")
        if not UUID_RE.match(user_uuid) or not UUID_RE.match(org_uuid):
            raise AdminError("用户或组织标识不正确", 400)
        if user_type not in ("0", "1", "2", "3", "4"):
            raise AdminError("角色类型不正确", 400)
        _guard_target_user(user_uuid, "users.org_type")
        r = _admin_raw("POST", "/admin/users/org_type", {
            "user_uuid": user_uuid, "org_uuid": org_uuid, "user_type": user_type,
        })
        resp = _ok_response(r)
        audit("users.org_type", target=user_uuid, detail=f"org={org_uuid} type={user_type}")
        return resp
    return _handle_api(run)


@app.post(BASE_PATH + "/api/users/<user_id>/<action>")
def api_users_action(user_id, action):
    def run():
        if not UUID_RE.match(user_id):
            raise AdminError("用户标识不正确", 400)
        mapping = {
            "remove-2fa": ("POST", "/admin/users/{id}/remove-2fa"),
            "deauth": ("POST", "/admin/users/{id}/deauth"),
            "disable": ("POST", "/admin/users/{id}/disable"),
            "enable": ("POST", "/admin/users/{id}/enable"),
            "delete": ("POST", "/admin/users/{id}/delete"),
            "resend-invite": ("POST", "/admin/users/{id}/invite/resend"),
            "delete-sso": ("DELETE", "/admin/users/{id}/sso"),
        }
        if action not in mapping:
            raise AdminError("不支持的操作", 404)
        if action == "delete":
            if current_role() != "primary":
                audit("authz.denied", target=user_id, detail="users.delete")
                raise AdminError("仅主管理员可删除用户", 403)
            target_email = _target_user_email(user_id)
            if _is_primary_email(target_email) and target_email == (current_email() or "").strip().lower():
                raise AdminError("主管理员不能删除自己的账号", 403)
        _guard_target_user(user_id, "users." + action)
        method, path = mapping[action]
        r = _admin_raw(method, path.format(id=user_id), {})
        resp = _ok_response(r)
        audit("users." + action, target=user_id)
        return resp
    return _handle_api(run)


@app.get(BASE_PATH + "/api/orgs")
def api_orgs_get():
    def run():
        html = _admin_html("/admin/organizations/overview")
        return jsonify(ok=True, data=parse_orgs_overview(html))
    return _handle_api(run)


@app.post(BASE_PATH + "/api/orgs/<org_uuid>/delete")
def api_orgs_delete(org_uuid):
    def run():
        _require_primary("orgs.delete")
        if not UUID_RE.match(org_uuid):
            raise AdminError("组织标识不正确", 400)
        r = _admin_raw("POST", f"/admin/organizations/{org_uuid}/delete", {})
        resp = _ok_response(r)
        audit("orgs.delete", target=org_uuid)
        return resp
    return _handle_api(run)


@app.get(BASE_PATH + "/api/diagnostics")
def api_diagnostics():
    def run():
        html = _admin_html("/admin/diagnostics")
        try:
            data = parse_diagnostics(html)
        except Exception:
            raise AdminError("诊断数据解析失败", 502)
        return jsonify(ok=True, data=data)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/diagnostics/support")
def api_diagnostics_support():
    def run():
        _require_primary("diagnostics.support")
        r = _admin_raw("GET", "/admin/diagnostics/config")
        if r.status_code != 200:
            raise AdminError(_error_text(r), 400)
        try:
            data = r.json()
        except Exception:
            data = {"raw": r.text}
        return jsonify(ok=True, data=data)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/diagnostics/http")
def api_diagnostics_http():
    try:
        code = int(request.args.get("code") or 400)
    except ValueError:
        code = 400
    if code not in (400, 401, 403, 404):
        code = 400
    return jsonify(ok=False, error=f"Testing error {code} response"), code


@app.route(BASE_PATH + "/api/does-not-exist", methods=["GET", "POST"])
def api_does_not_exist():
    return jsonify(ok=False, error="Not Found"), 404


# ---------- 路由：备份中心 ----------
@app.get(BASE_PATH + "/api/backups/destinations")
def api_backup_destinations():
    def run():
        return jsonify(ok=True, destinations=backups.list_destinations())
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/destinations")
def api_backup_destination_save():
    def run():
        d = request.get_json(silent=True) or {}
        dest = backups.save_destination(d)
        audit("backup.destination.save", target=str(dest.get("id") or ""), detail=str(dest.get("name") or ""))
        return jsonify(ok=True, destination=dest)
    return _handle_api(run)


@app.delete(BASE_PATH + "/api/backups/destinations/<int:dest_id>")
def api_backup_destination_delete(dest_id):
    def run():
        res = backups.delete_destination(dest_id)
        audit("backup.destination.delete", target=str(dest_id))
        return jsonify(res)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/destinations/test")
def api_backup_destination_test():
    def run():
        d = request.get_json(silent=True) or {}
        res = backups.test_destination(d)
        audit("backup.destination.test", target=str(d.get("type") or ""), detail=str(d.get("name") or ""))
        return jsonify(res)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/plans")
def api_backup_plans():
    def run():
        return jsonify(ok=True, plans=backups.list_plans())
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/plans")
def api_backup_plan_save():
    def run():
        d = request.get_json(silent=True) or {}
        plan = backups.save_plan(d)
        audit("backup.plan.save", target=str(plan.get("id") or ""), detail=str(plan.get("name") or ""))
        return jsonify(ok=True, plan=plan)
    return _handle_api(run)


@app.delete(BASE_PATH + "/api/backups/plans/<int:plan_id>")
def api_backup_plan_delete(plan_id):
    def run():
        res = backups.delete_plan(plan_id)
        audit("backup.plan.delete", target=str(plan_id))
        return jsonify(res)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/run")
def api_backup_run():
    def run():
        d = request.get_json(silent=True) or {}
        r = backups.run_backup(d)
        audit("backup.run", target=str(r.get("id") or ""), detail=f"type={r.get('backup_type')} status={r.get('status')}")
        return jsonify(ok=True, run=r)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/runs")
def api_backup_runs():
    def run():
        runs = backups.list_runs()
        if current_role() != "primary":
            runs = [_backup_run_summary(r) for r in runs]
        return jsonify(ok=True, runs=runs)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/runs/<int:run_id>/restore")
def api_backup_run_restore(run_id):
    def run():
        d = request.get_json(silent=True) or {}
        restore = backups.stage_restore(run_id, d)
        audit("backup.restore.stage", target=f"run:{run_id}", detail=f"kind={restore.get('kind')}")
        return jsonify(ok=True, restore=restore)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/runs/<int:run_id>/delete")
def api_backup_run_delete(run_id):
    def run():
        _require_primary("backup.run.delete")
        res = backups.delete_run(run_id)
        audit("backup.run.delete", target=str(run_id))
        return jsonify(res)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/runs/<int:run_id>/download")
def api_backup_run_download(run_id):
    def run():
        dest_id = request.args.get("dest_id")
        try:
            did = int(dest_id) if dest_id not in (None, "") else None
        except ValueError:
            did = None
        tmpdir = os.path.join(backups.BACKUP_DATA_DIR, "tmp")
        os.makedirs(tmpdir, exist_ok=True)
        tmp_path = os.path.join(tmpdir, "download-" + uuid.uuid4().hex + ".part")
        try:
            filename = backups.download_run_to_file(run_id, did, tmp_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        os.chmod(tmp_path, 0o600)

        @after_this_request
        def _cleanup(resp):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            return resp

        return send_file(tmp_path, as_attachment=True, download_name=filename,
                         mimetype="application/octet-stream")
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/restores")
def api_backup_restores():
    def run():
        return jsonify(ok=True, restores=backups.list_restores())
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/restores/<int:restore_id>")
def api_backup_restore_get(restore_id):
    def run():
        return jsonify(ok=True, restore=backups.get_restore(restore_id))
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/import")
def api_backup_import():
    def run():
        limit = backups.UPLOAD_MAX_BYTES
        content_len = request.content_length or 0
        if content_len > limit + 1024 * 1024:
            raise backups.BackupError(f"上传文件过大（上限 {limit // 1024 // 1024} MB）", 413)
        f = request.files.get("file")
        if not f or not f.filename:
            raise backups.BackupError("请选择要上传的备份文件")
        passphrase = request.form.get("passphrase") or ""
        tmpdir = os.path.join(backups.BACKUP_DATA_DIR, "tmp")
        os.makedirs(tmpdir, exist_ok=True)
        tmp_path = os.path.join(tmpdir, "upload-" + uuid.uuid4().hex + ".part")
        try:
            f.save(tmp_path)
            size = os.path.getsize(tmp_path)
            if size <= 0:
                raise backups.BackupError("上传文件为空")
            if size > limit:
                raise backups.BackupError(f"上传文件过大（上限 {limit // 1024 // 1024} MB）", 413)
            os.chmod(tmp_path, 0o600)
            row = backups.stage_upload_restore(tmp_path, f.filename, passphrase)
            audit("backup.restore.upload", detail=f"file={os.path.basename(f.filename)[:120]} size={size}")
            return jsonify(ok=True, restore=backups._public_restore(row))
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return _handle_api(run)


# ---------- 分块上传导入恢复 ----------
@app.post(BASE_PATH + "/api/backups/import/chunk/init")
def api_backup_import_chunk_init():
    def run():
        d = request.get_json(silent=True) or {}
        return jsonify(ok=True, **(backups.create_upload_session(d)))
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/import/chunk/<sid>")
def api_backup_import_chunk_status(sid):
    def run():
        return jsonify(ok=True, **(backups.get_upload_session(sid)))
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/import/chunk/<sid>/<int:index>")
def api_backup_import_chunk_put(sid, index):
    def run():
        chunk_limit = backups.UPLOAD_CHUNK_BYTES + 1024 * 1024
        cl = request.content_length
        if cl is not None and cl > chunk_limit:
            raise backups.BackupError("单个分块过大", 413)
        data = request.stream.read(backups.UPLOAD_CHUNK_BYTES + 1)
        if len(data) > backups.UPLOAD_CHUNK_BYTES:
            raise backups.BackupError("单个分块超过限制", 413)
        state = backups.save_upload_chunk(sid, index, data)
        return jsonify(ok=True, upload=state)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/import/chunk/<sid>/complete")
def api_backup_import_chunk_complete(sid):
    def run():
        d = request.get_json(silent=True) or {}
        passphrase = d.get("passphrase") or ""
        row = backups.complete_upload_session(sid, passphrase)
        audit("backup.restore.upload", detail=f"file={row.get('file_name', '')[:120]} chunked=1")
        return jsonify(ok=True, restore=row)
    return _handle_api(run)


@app.delete(BASE_PATH + "/api/backups/import/chunk/<sid>")
def api_backup_import_chunk_abort(sid):
    def run():
        return jsonify(backups.abort_upload_session(sid))
    return _handle_api(run)


# ---------- 备份通知设置 ----------
@app.get(BASE_PATH + "/api/backups/notify")
def api_backup_notify_get():
    def run():
        return jsonify(ok=True, config=backups.public_notify_config())
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/notify")
def api_backup_notify_save():
    def run():
        d = request.get_json(silent=True) or {}
        cfg = backups.save_notify_config(d)
        audit("backup.notify.save", detail=f"enabled={cfg.get('enabled')} smtp_source={cfg.get('smtp_source')} webhook={bool(cfg.get('webhook_url'))}")
        return jsonify(ok=True, config=cfg)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/notify/test")
def api_backup_notify_test():
    def run():
        res = backups.send_backup_notification(
            "[Vaultwarden] 备份通知测试",
            "这是一条来自 Vaultwarden 管理后台的备份通知测试消息。",
            meta={"status": "test"}, force=True,
        )
        audit("backup.notify.test", detail=f"sent={res.get('sent', 0)} ok={res.get('ok')}")
        if not res.get("ok"):
            raise backups.BackupError("；".join(res.get("errors") or ["发送失败"]) or "发送失败")
        return jsonify(ok=True, result=res)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/restores/<int:restore_id>/run")
def api_backup_restore_run(restore_id):
    def run():
        r = backups.execute_restore(restore_id)
        audit("backup.restore.run", target=str(restore_id))
        return jsonify(ok=True, restore=r)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/restores/<int:restore_id>/cancel")
def api_backup_restore_cancel(restore_id):
    def run():
        res = backups.cancel_restore(restore_id)
        audit("backup.restore.cancel", target=str(restore_id))
        return jsonify(res)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/encryption")
def api_backup_encryption_get():
    def run():
        key = backups.get_backup_key()
        return jsonify(ok=True, configured=bool(key), key_hint=("已配置" if key else ""))
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/encryption")
def api_backup_encryption_set():
    def run():
        _require_primary("backup.key.set")
        d = request.get_json(silent=True) or {}
        passphrase = str(d.get("passphrase") or "").strip()
        backups.set_backup_key(passphrase)
        audit("backup.key.set", detail="手动设置备份加密密钥")
        return jsonify(ok=True, configured=True)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/encryption/generate")
def api_backup_encryption_generate():
    def run():
        _require_primary("backup.key.generate")
        key = backups.generate_backup_key()
        audit("backup.key.generate", detail="生成随机备份加密密钥")
        return jsonify(ok=True, configured=True, passphrase=key)
    return _handle_api(run)


@app.post(BASE_PATH + "/api/backups/encryption/reveal")
def api_backup_encryption_reveal():
    def run():
        _require_primary("backup.key.reveal")
        key = backups.get_backup_key()
        if not key:
            raise backups.BackupError("尚未配置备份加密密钥")
        audit("backup.key.reveal", detail="查看备份恢复密钥")
        return jsonify(ok=True, passphrase=key)
    return _handle_api(run)


@app.get(BASE_PATH + "/api/backups/encryption/export")
def api_backup_encryption_export():
    if current_role() != "primary":
        audit("authz.denied", target=request.path, detail="backup.key.export")
        return jsonify(ok=False, error="仅主管理员可查看或导出恢复密钥"), 403
    key = backups.get_backup_key()
    if not key:
        return jsonify(ok=False, error="尚未配置备份加密密钥"), 400
    audit("backup.key.export", detail="导出备份恢复密钥文件")
    created = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    body = (
        "Vaultwarden backup recovery key\n"
        "===============================\n"
        f"Created: {created}\n"
        "Format: Vaultwarden full/db backup (VWBK1 or VWBK2 encrypted files)\n\n"
        "Recovery key (keep this file offline and private):\n"
        f"{key}\n\n"
        "Decrypt without the admin console:\n"
        "  vw-decrypt decrypt <backup.enc> -o <backup> --key-file <this-file>\n"
        "  vw-decrypt extract <backup.tar.gz.enc> -o <data-dir> --key-file <this-file>\n"
        "Or run the bundled script with Python + cryptography:\n"
        "  python vw-decrypt.py extract <backup.tar.gz.enc> -o <data-dir> --key-file <this-file>\n"
    )
    resp = Response(body, mimetype="text/plain; charset=utf-8")
    resp.headers["Content-Disposition"] = 'attachment; filename="vw-backup-recovery-key.txt"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------- 路由：官方 /admin 兼容回退代理 ----------
def _proxy_admin(sub, force=False):
    url = VW + "/admin" + ("/" + sub if sub else "")
    qs = request.query_string.decode()
    if qs:
        url += "?" + qs
    headers = {}
    for k, v in request.headers.items():
        kl = k.lower()
        if kl in HOP_BY_HOP or kl in ("host", "cookie", "content-length"):
            continue
        headers[k] = v
    headers["Host"] = urlparse(VW).netloc
    headers["X-Real-IP"] = request.remote_addr or ""
    headers["X-Forwarded-For"] = request.headers.get("X-Forwarded-For", request.remote_addr or "")
    headers["X-Forwarded-Proto"] = "https"
    cookie = _get_admin_cookie()
    if cookie:
        headers["Cookie"] = "VW_ADMIN=" + cookie
    body = request.get_data() if request.method not in ("GET", "HEAD") else None
    r = requests.request(request.method, url, headers=headers, data=body, allow_redirects=False, timeout=60)
    loc_path = r.headers.get("Location", "").split("?")[0]
    if r.status_code in (301, 302, 303, 307, 308) and loc_path in ("/admin", "/admin/"):
        if not force:
            return _proxy_admin(sub, force=True)
    resp = Response(r.content, status=r.status_code)
    for k, v in r.headers.items():
        kl = k.lower()
        if kl in HOP_BY_HOP or kl in ("content-length", "content-encoding", "set-cookie"):
            continue
        resp.headers[k] = v
    return resp


@app.route("/admin", defaults={"sub": ""}, methods=PROXY_METHODS)
@app.route("/admin/<path:sub>", methods=PROXY_METHODS)
def admin_any(sub):
    if sub.strip("/") == "logout":
        email = current_email()
        if email:
            audit("auth.logout", target=email, detail="from-admin")
        resp = make_response(redirect(BASE_PATH + "/"))
        return clear_session(resp)
    # 浏览器访问 /admin 根路径时统一跳到自建后台，避免误入官方旧界面；
    # /admin/<sub> 仍保留网关代理作为官方能力回退。
    if request.method == "GET" and sub.strip("/") == "":
        return redirect(BASE_PATH + "/")
    if not current_email():
        if request.method == "GET":
            return redirect(BASE_PATH + "/")
        return jsonify(error="unauthorized"), 401
    if current_role() != "primary":
        audit("authz.denied", target=request.path, detail="official_admin_proxy")
        if request.method == "GET":
            return Response("仅主管理员可访问官方兼容入口", status=403, mimetype="text/plain; charset=utf-8")
        return jsonify(error="forbidden"), 403
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = (request.headers.get("Origin") or "").strip()
        ref = (request.headers.get("Referer") or "").strip()
        src = origin if origin and origin != "null" else ref
        if not src or urlparse(src).netloc.lower() != request.host.lower():
            return jsonify(error="forbidden origin"), 403
    return _proxy_admin(sub)


@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.path.startswith(BASE_PATH):
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


if os.environ.get("ENABLE_BACKUP_SCHEDULER", "1") == "1":
    backups.start_scheduler()

try:
    security.init_store()
    backups.init_store()
    backups.migrate_destination_secrets()
except Exception:
    app.logger.exception("init stores failed")

try:
    backups.recover_stale_restores()
except Exception:
    app.logger.exception("recover stale restores failed")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8090)