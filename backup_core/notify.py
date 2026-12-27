"""备份通知：SMTP / Webhook 配置与发送。"""
import json
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate
from urllib.parse import quote, urlparse
import requests
from .base import BackupError, _db, _iso, _now, init_store
from .crypto import _dec_secret, _enc_secret


NOTIFY_DEFAULTS = {
    "enabled": True, "notify_success": False,
    "smtp_source": "system",
    "smtp_host": "", "smtp_port": 587, "smtp_security": "starttls",
    "smtp_username": "", "smtp_password": "", "smtp_from": "", "smtp_to": "",
    "webhook_url": "",
}

_system_smtp_resolver = None


def _parse_recipients(raw):
    """解析收件人列表，兼容英文/中文逗号、分号与换行。"""
    return [x.strip() for x in re.split(r"[,;，；\n]+", str(raw or "")) if x.strip()]


def set_system_smtp_resolver(fn):
    """注册读取 Vaultwarden 系统 SMTP 的服务端回调（只在服务端调用，密码不下发浏览器）。"""
    global _system_smtp_resolver
    _system_smtp_resolver = fn


def _load_raw_notify_config():
    init_store()
    cfg = dict(NOTIFY_DEFAULTS)
    with _db() as c:
        row = c.execute("SELECT * FROM notify_config WHERE id=1").fetchone()
    if row:
        cols = row.keys()
        for k in NOTIFY_DEFAULTS:
            if k in cols and row[k] is not None:
                cfg[k] = row[k]
        cfg["enabled"] = bool(cfg["enabled"])
        cfg["notify_success"] = bool(cfg["notify_success"])
        if cfg.get("smtp_source") not in ("system", "custom"):
            cfg["smtp_source"] = "system"
        cfg["smtp_password"] = _dec_secret(row["smtp_password"] or "")
        cfg["smtp_port"] = int(cfg["smtp_port"] or 587)
    return cfg


def get_notify_config():
    """返回数据库里保存的通知配置（系统 SMTP 在发送时解析，避免把密码写入配置表）。"""
    return _load_raw_notify_config()


def resolve_system_smtp():
    """解析系统当前生效的 SMTP 配置，统一转换为通知发送使用的字段。"""
    if _system_smtp_resolver is None:
        raise BackupError("未接入系统 SMTP 配置")
    try:
        raw = _system_smtp_resolver() or {}
    except BackupError:
        raise
    except Exception as e:
        raise BackupError(f"读取系统 SMTP 配置失败：{str(e)[:160]}")
    host = str(raw.get("smtp_host") or "").strip()
    if not host:
        raise BackupError("系统 SMTP 未配置")
    try:
        port = int(raw.get("smtp_port") or 587)
    except Exception:
        port = 587
    if port < 1 or port > 65535:
        port = 587
    sec = str(raw.get("smtp_security") or "starttls").strip().lower()
    # Vaultwarden 的 force_tls 是隐式 TLS（端口 465），off 为不加密。
    if sec in ("force_tls", "ssl", "tls"):
        sec = "ssl"
    elif sec in ("off", "none"):
        sec = "none"
    elif sec != "starttls":
        sec = "starttls"
    username = str(raw.get("smtp_username") or "").strip()
    sender = str(raw.get("smtp_from") or "").strip() or username
    return {
        "smtp_host": host,
        "smtp_port": port,
        "smtp_security": sec,
        "smtp_username": username,
        "smtp_password": str(raw.get("smtp_password") or ""),
        "smtp_from": sender,
    }


def _system_smtp_summary():
    try:
        cfg = resolve_system_smtp()
    except Exception as e:
        return {"available": False, "error": str(e)[:200]}
    return {
        "available": True,
        "host": cfg["smtp_host"],
        "port": cfg["smtp_port"],
        "security": cfg["smtp_security"],
        "username": cfg["smtp_username"],
        "from": cfg["smtp_from"],
    }


def public_notify_config():
    cfg = _load_raw_notify_config()
    out = dict(cfg)
    out["has_smtp_password"] = bool(out.pop("smtp_password", ""))
    out["system_smtp"] = _system_smtp_summary()
    return out


def save_notify_config(payload):
    init_store()
    payload = payload or {}
    cfg = _load_raw_notify_config()
    custom_keys = ("smtp_host", "smtp_username", "smtp_from")
    custom_payload = any(k in payload for k in (
        "smtp_host", "smtp_port", "smtp_security", "smtp_username", "smtp_password", "smtp_from",
    ))
    if "smtp_source" in payload:
        source = str(payload.get("smtp_source") or "system").strip().lower()
        if source not in ("system", "custom"):
            raise BackupError("SMTP 来源应为 system 或 custom")
        cfg["smtp_source"] = source
    elif custom_payload:
        # 兼容旧前端/旧测试：直接提交独立 SMTP 字段时视为自定义模式。
        cfg["smtp_source"] = "custom"
    for k in custom_keys + ("smtp_to", "webhook_url"):
        if k in payload:
            cfg[k] = str(payload.get(k) or "").strip()
    if "smtp_security" in payload:
        sec = str(payload.get("smtp_security") or "starttls").strip().lower()
        if sec not in ("starttls", "ssl", "none"):
            raise BackupError("SMTP 加密方式应为 starttls / ssl / none")
        cfg["smtp_security"] = sec
    if "smtp_port" in payload:
        try:
            port = int(payload.get("smtp_port") or 587)
        except Exception:
            raise BackupError("SMTP 端口需要是整数")
        if port < 1 or port > 65535:
            raise BackupError("SMTP 端口应在 1–65535 之间")
        cfg["smtp_port"] = port
    if "enabled" in payload:
        cfg["enabled"] = bool(payload.get("enabled"))
    if "notify_success" in payload:
        cfg["notify_success"] = bool(payload.get("notify_success"))
    if "smtp_password" in payload:
        pw = str(payload.get("smtp_password") or "")
        if pw:
            cfg["smtp_password"] = pw
    if cfg.get("webhook_url"):
        u = urlparse(cfg["webhook_url"])
        if u.scheme not in ("http", "https") or not u.netloc:
            raise BackupError("Webhook 地址需为 http:// 或 https:// 开头")
    if cfg.get("smtp_source") == "custom" and cfg.get("smtp_host") and not cfg.get("smtp_to"):
        raise BackupError("配置 SMTP 时需填写收件人邮箱")
    to_list = _parse_recipients(cfg.get("smtp_to"))
    for addr in to_list:
        if not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", addr):
            raise BackupError(f"收件人邮箱格式不正确：{addr}")
    cfg["smtp_to"] = ", ".join(to_list)
    now_s = _iso(_now())
    with _db() as c:
        c.execute(
            """INSERT INTO notify_config (id, enabled, notify_success, smtp_source, smtp_host, smtp_port,
               smtp_security, smtp_username, smtp_password, smtp_from, smtp_to, webhook_url, updated_at)
               VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled, notify_success=excluded.notify_success,
               smtp_source=excluded.smtp_source, smtp_host=excluded.smtp_host,
               smtp_port=excluded.smtp_port, smtp_security=excluded.smtp_security,
               smtp_username=excluded.smtp_username, smtp_password=excluded.smtp_password,
               smtp_from=excluded.smtp_from, smtp_to=excluded.smtp_to, webhook_url=excluded.webhook_url,
               updated_at=excluded.updated_at""",
            (1 if cfg.get("enabled") else 0, 1 if cfg.get("notify_success") else 0,
             cfg.get("smtp_source") or "system",
             cfg.get("smtp_host") or "", int(cfg.get("smtp_port") or 587), cfg.get("smtp_security") or "starttls",
             cfg.get("smtp_username") or "", _enc_secret(cfg.get("smtp_password") or ""),
             cfg.get("smtp_from") or "", cfg.get("smtp_to") or "", cfg.get("webhook_url") or "", now_s),
        )
    return public_notify_config()


def _send_notify_email(cfg, subject, text):
    host = (cfg.get("smtp_host") or "").strip()
    to_list = _parse_recipients(cfg.get("smtp_to"))
    if not host or not to_list:
        raise BackupError("SMTP 通知未配置")
    sender = (cfg.get("smtp_from") or cfg.get("smtp_username") or "").strip()
    if not sender:
        raise BackupError("SMTP 通知缺少发件人")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(to_list)
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(text)
    port = int(cfg.get("smtp_port") or 587)
    security = cfg.get("smtp_security") or "starttls"
    context = ssl.create_default_context()
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    try:
        if security == "starttls":
            server.starttls(context=context)
        if cfg.get("smtp_username"):
            server.login(cfg["smtp_username"], cfg.get("smtp_password") or "")
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def _send_notify_webhook(cfg, subject, text, meta=None):
    url = (cfg.get("webhook_url") or "").strip()
    if not url:
        raise BackupError("Webhook 未配置")
    payload = {
        "event": "vaultwarden_backup",
        "subject": subject,
        "text": text,
        "status": (meta or {}).get("status", ""),
        "timestamp": _iso(_now()),
        "data": meta or {},
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
    except requests.RequestException as e:
        raise BackupError(f"Webhook 发送失败：{e}")
    if r.status_code < 200 or r.status_code >= 300:
        raise BackupError(f"Webhook 返回 HTTP {r.status_code}")


def send_backup_notification(subject, text, meta=None, force=False, success=False):
    cfg = get_notify_config()
    if not force:
        if not cfg.get("enabled"):
            return {"ok": True, "sent": 0, "errors": []}
        if success and not cfg.get("notify_success"):
            return {"ok": True, "sent": 0, "errors": []}
    errors = []
    sent = 0
    if cfg.get("webhook_url"):
        try:
            _send_notify_webhook(cfg, subject, text, meta)
            sent += 1
        except Exception as e:
            errors.append(str(e))
    email_ready = False
    if cfg.get("smtp_source") == "system":
        if cfg.get("smtp_to"):
            email_ready = True
            try:
                cfg.update(resolve_system_smtp())
            except Exception as e:
                errors.append(str(e))
            else:
                try:
                    _send_notify_email(cfg, subject, text)
                    sent += 1
                except Exception as e:
                    errors.append(str(e))
    elif cfg.get("smtp_host") and cfg.get("smtp_to"):
        email_ready = True
        try:
            _send_notify_email(cfg, subject, text)
            sent += 1
        except Exception as e:
            errors.append(str(e))
    if not cfg.get("webhook_url") and not email_ready:
        if force:
            if cfg.get("smtp_source") == "system" and not cfg.get("smtp_to"):
                errors.append("尚未配置通知收件人")
            else:
                errors.append("尚未配置 Webhook 或 SMTP 通知目标")
    if errors:
        print(f"[backup] notify errors: {'; '.join(errors)}", flush=True)
    return {"ok": not errors, "sent": sent, "errors": errors}


def notify_backup_result(plan_name, status, file_name, backup_type, trigger, error_text=""):
    label = {"success": "成功", "partial": "部分失败", "failed": "失败"}.get(status, status)
    subject = f"[Vaultwarden 备份{label}] {plan_name or trigger}"
    text = (
        f"备份状态：{label}\n"
        f"计划：{plan_name or '-'}\n"
        f"触发方式：{trigger}\n"
        f"类型：{backup_type}\n"
        f"文件：{file_name or '-'}\n"
        f"时间：{_iso(_now())}\n"
        + (f"错误：{error_text}\n" if error_text else "")
    )
    try:
        return send_backup_notification(
            subject, text,
            meta={"status": status, "plan": plan_name or "", "file": file_name or "",
                  "backup_type": backup_type, "trigger": trigger, "error": error_text or ""},
            success=(status == "success"),
        )
    except Exception as e:
        print(f"[backup] notify exception: {e}", flush=True)
        return {"ok": False, "sent": 0, "errors": [str(e)]}
