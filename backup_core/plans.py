"""计划与执行层：定时计划 CRUD、run_backup、保留策略、记录删除与下载。"""
import json
import os
import re
import time
import traceback
import uuid
from datetime import datetime, timedelta
from . import base
from .base import BACKUP_KINDS, BackupError, _db, _iso, _now, _parse_iso, init_store
from .crypto import _sha256_file, encrypt_backup_file, get_backup_key
from .notify import notify_backup_result
from .archive import create_full_backup_with_retry, snapshot_database
from .destinations import ( delete_from_destination, fetch_to_file_from_destination, get_destination_row,
    upload_file_with_retry)


def _validate_time(s):
    s = str(s or "").strip()
    if not re.match(r"^([01]?\d|2[0-3]):[0-5]\d$", s):
        raise BackupError("执行时间格式应为 HH:MM，例如 03:30")
    h, m = s.split(":")
    return f"{int(h):02d}:{int(m):02d}"


def compute_next_run(plan, now=None):
    now = now or _now()
    freq = plan.get("frequency") or "daily"
    if freq == "interval":
        hours = max(1, int(plan.get("interval_hours") or 24))
        return now + timedelta(hours=hours)
    t = _validate_time(plan.get("time_of_day") or "03:30")
    hh, mm = [int(x) for x in t.split(":")]
    if freq == "weekly":
        wd = int(plan.get("weekday") if plan.get("weekday") is not None else 0)
        wd = max(0, min(6, wd))
        days = (wd - now.weekday()) % 7
        target = (now + timedelta(days=days)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=7)
        return target
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def _public_plan(row):
    try:
        targets = json.loads(row["targets_json"] or "[]")
    except Exception:
        targets = []
    return {
        "id": row["id"],
        "name": row["name"],
        "enabled": bool(row["enabled"]),
        "backup_type": (row["backup_type"] if "backup_type" in row.keys() and row["backup_type"] else "db"),
        "frequency": row["frequency"],
        "time_of_day": row["time_of_day"],
        "weekday": int(row["weekday"]),
        "interval_hours": int(row["interval_hours"]),
        "encrypt": bool(row["encrypt"]),
        "targets": [int(x) for x in targets if str(x).isdigit()],
        "retain_count": int(row["retain_count"]),
        "retain_days": int(row["retain_days"]),
        "last_run_at": row["last_run_at"],
        "next_run_at": row["next_run_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_plans():
    init_store()
    with _db() as c:
        rows = c.execute("SELECT * FROM plans ORDER BY id DESC").fetchall()
    return [_public_plan(r) for r in rows]


def get_plan_row(plan_id):
    with _db() as c:
        return c.execute("SELECT * FROM plans WHERE id=?", (int(plan_id),)).fetchone()


def save_plan(payload):
    init_store()
    pid = payload.get("id")
    old = get_plan_row(pid) if pid else None
    if pid and not old:
        raise BackupError("备份计划不存在", 404)
    name = str(payload.get("name") or "").strip()
    if not name:
        raise BackupError("请填写计划名称")
    frequency = str(payload.get("frequency") or "daily")
    if frequency not in ("daily", "weekly", "interval"):
        raise BackupError("不支持的执行频率")
    time_of_day = _validate_time(payload.get("time_of_day") or (old["time_of_day"] if old else "03:30"))
    try:
        weekday = int(payload.get("weekday", old["weekday"] if old else 0))
    except Exception:
        weekday = 0
    if weekday < 0 or weekday > 6:
        raise BackupError("星期参数不正确")
    try:
        interval_hours = int(payload.get("interval_hours", old["interval_hours"] if old else 24))
    except Exception:
        interval_hours = 24
    if interval_hours < 1 or interval_hours > 720:
        raise BackupError("间隔小时应在 1–720 之间")
    try:
        retain_count = int(payload.get("retain_count", old["retain_count"] if old else 14))
        retain_days = int(payload.get("retain_days", old["retain_days"] if old else 0))
    except Exception:
        raise BackupError("保留策略需要是整数")
    if retain_count < 0 or retain_count > 10000:
        raise BackupError("保留份数应在 0–10000 之间")
    if retain_days < 0 or retain_days > 3650:
        raise BackupError("保留天数应在 0–3650 之间")
    enabled = 1 if payload.get("enabled", True) else 0
    encrypt = 1 if payload.get("encrypt", False) else 0
    if payload.get("backup_type") is not None:
        backup_type = str(payload.get("backup_type") or "").strip()
    else:
        backup_type = (old["backup_type"] if old and "backup_type" in old.keys() and old["backup_type"] else "db")
    if backup_type not in BACKUP_KINDS:
        raise BackupError("不支持的备份内容类型")
    raw_targets = payload.get("targets") or []
    target_ids = []
    for x in raw_targets:
        try:
            v = int(x)
        except Exception:
            continue
        if v not in target_ids:
            target_ids.append(v)
    if not target_ids:
        raise BackupError("请至少选择一个存储目标")
    with _db() as c:
        existing_ids = {r["id"] for r in c.execute("SELECT id FROM destinations").fetchall()}
    missing = [x for x in target_ids if x not in existing_ids]
    if missing:
        raise BackupError("选择的存储目标不存在，请刷新后重试")
    now = _now()
    next_run = _iso(compute_next_run({
        "frequency": frequency, "time_of_day": time_of_day, "weekday": weekday,
        "interval_hours": interval_hours,
    }, now)) if enabled else None
    now_s = _iso(now)
    if pid:
        with _db() as c:
            c.execute(
                """UPDATE plans SET name=?, enabled=?, backup_type=?, frequency=?, time_of_day=?, weekday=?,
                   interval_hours=?, encrypt=?, targets_json=?, retain_count=?, retain_days=?,
                   next_run_at=?, updated_at=? WHERE id=?""",
                (name, enabled, backup_type, frequency, time_of_day, weekday, interval_hours, encrypt,
                 json.dumps(target_ids), retain_count, retain_days, next_run, now_s, int(pid)),
            )
        return _public_plan(get_plan_row(pid))
    with _db() as c:
        cur = c.execute(
            """INSERT INTO plans (name, enabled, backup_type, frequency, time_of_day, weekday, interval_hours,
               encrypt, targets_json, retain_count, retain_days, next_run_at,
               created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (name, enabled, backup_type, frequency, time_of_day, weekday, interval_hours, encrypt,
             json.dumps(target_ids), retain_count, retain_days, next_run, now_s, now_s),
        )
        new_id = cur.lastrowid
    return _public_plan(get_plan_row(new_id))


def delete_plan(plan_id):
    init_store()
    if not get_plan_row(plan_id):
        raise BackupError("备份计划不存在", 404)
    with _db() as c:
        c.execute("DELETE FROM plans WHERE id=?", (int(plan_id),))
    return {"ok": True}


def _public_run(row):
    try:
        dests = json.loads(row["destinations_json"] or "[]")
    except Exception:
        dests = []
    d = dict(row)
    d["destinations"] = dests
    d.pop("destinations_json", None)
    try:
        meta = json.loads(d.pop("meta_json", "{}") or "{}")
    except Exception:
        meta = {}
    d["meta"] = meta if isinstance(meta, dict) else {}
    d["backup_type"] = d.get("backup_type") or "db"
    d["plan_id"] = d.get("plan_id")
    d["encrypted"] = bool(d.get("encrypted"))
    d["pruned"] = bool(d.get("pruned"))
    return d


def get_run_row(run_id):
    with _db() as c:
        return c.execute("SELECT * FROM runs WHERE id=?", (int(run_id),)).fetchone()


def list_runs():
    init_store()
    with _db() as c:
        rows = c.execute(
            "SELECT r.*, p.name AS plan_name FROM runs r LEFT JOIN plans p ON p.id=r.plan_id ORDER BY r.id DESC"
        ).fetchall()
    out = []
    for r in rows:
        d = _public_run(r)
        d["plan_name"] = r["plan_name"] if "plan_name" in r.keys() else None
        out.append(d)
    return out


def _insert_failed_run(plan_id, trigger, now, file_name, encrypt, error, duration_ms, backup_type="db"):
    with _db() as c:
        cur = c.execute(
            """INSERT INTO runs (plan_id, trigger, backup_type, created_at, file_name, size_bytes, sha256,
               encrypted, status, error, duration_ms, destinations_json, meta_json, pruned)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (plan_id, trigger, backup_type, _iso(now), file_name, 0, "", 1 if encrypt else 0,
             "failed", str(error)[:1000], duration_ms, "[]", "{}"),
        )
        rid = cur.lastrowid
    return get_run_row(rid)


def run_backup(payload):
    init_store()
    payload = payload or {}
    plan = None
    plan_id = payload.get("plan_id")
    if plan_id:
        plan = get_plan_row(plan_id)
        if not plan:
            raise BackupError("备份计划不存在", 404)
        encrypt = bool(plan["encrypt"])
        backup_type = (plan["backup_type"] if "backup_type" in plan.keys() and plan["backup_type"] else "db")
        try:
            target_ids = [int(x) for x in json.loads(plan["targets_json"] or "[]")]
        except Exception:
            target_ids = []
        trigger = str(payload.get("trigger") or "manual")
    else:
        encrypt = bool(payload.get("encrypt", False))
        backup_type = str(payload.get("backup_type") or "full").strip()
        raw = payload.get("targets")
        if raw is None or raw == []:
            with _db() as c:
                target_ids = [r["id"] for r in c.execute("SELECT id FROM destinations WHERE enabled=1 ORDER BY id").fetchall()]
        else:
            target_ids = []
            for x in raw:
                try:
                    v = int(x)
                except Exception:
                    continue
                if v not in target_ids:
                    target_ids.append(v)
        trigger = "manual"
    if backup_type not in BACKUP_KINDS:
        raise BackupError("不支持的备份内容类型")
    if not target_ids:
        raise BackupError("没有可用的备份目标，请先创建并启用存储目标")
    dest_rows = []
    for tid in target_ids:
        row = get_destination_row(tid)
        if row:
            dest_rows.append(row)
    if not dest_rows:
        raise BackupError("选择的存储目标不存在，请刷新后重试")
    if not base.backup_lock.acquire(blocking=False):
        raise BackupError("已有备份任务正在运行，请稍后再试", 409)

    now = _now()
    started = time.time()
    kind_prefix = "vaultwarden-full-" if backup_type == "full" else "vaultwarden-db-"
    kind_ext = ".tar.gz" if backup_type == "full" else ".sqlite3"
    file_stem = kind_prefix + now.strftime("%Y%m%d-%H%M%S")
    suffix = kind_ext + (".enc" if encrypt else "")
    file_name = file_stem + suffix
    with _db() as c:
        if c.execute("SELECT 1 FROM runs WHERE file_name=?", (file_name,)).fetchone():
            file_name = file_stem + "-" + uuid.uuid4().hex[:4] + suffix
    run_id = None
    tmp_paths = []
    try:
        raw_path = os.path.join(base.BACKUP_DATA_DIR, "tmp", uuid.uuid4().hex + kind_ext)
        tmp_paths.append(raw_path)
        if backup_type == "full":
            meta = create_full_backup_with_retry(raw_path)
        else:
            snapshot_database(raw_path)
            meta = {}
        sha, size_bytes = _sha256_file(raw_path)

        final_src = raw_path
        if encrypt:
            key = get_backup_key()
            if not key:
                raise BackupError("尚未配置备份加密密钥，请先在备份计划页设置或生成恢复密钥")
            enc_path = raw_path + ".enc"
            tmp_paths.append(enc_path)
            encrypt_backup_file(raw_path, enc_path, key)
            final_src = enc_path

        results = []
        for dest in dest_rows:
            entry = {
                "destination_id": dest["id"], "name": dest["name"], "type": dest["type"],
                "status": "failed", "remote_path": "", "error": "",
            }
            if not dest["enabled"]:
                entry["error"] = "目标已停用"
                results.append(entry)
                continue
            try:
                remote = upload_file_with_retry(dest, file_name, final_src)
                entry["status"] = "success"
                entry["remote_path"] = remote
            except Exception as e:
                entry["error"] = str(e)
            results.append(entry)

        ok_count = sum(1 for r in results if r["status"] == "success")
        fail_count = len(results) - ok_count
        status = "success" if fail_count == 0 else ("partial" if ok_count > 0 else "failed")
        err = "; ".join(f"{r['name']}: {r['error']}" for r in results if r["status"] != "success")[:1000]
        duration_ms = int((time.time() - started) * 1000)
        with _db() as c:
            cur = c.execute(
                """INSERT INTO runs (plan_id, trigger, backup_type, created_at, file_name, size_bytes, sha256,
                   encrypted, status, error, duration_ms, destinations_json, meta_json, pruned)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                (plan["id"] if plan else None, trigger, backup_type, _iso(now), file_name, size_bytes, sha,
                 1 if encrypt else 0, status, err, duration_ms, json.dumps(results),
                 json.dumps(meta, ensure_ascii=False)),
            )
            run_id = cur.lastrowid
            if plan:
                c.execute("UPDATE plans SET last_run_at=?, updated_at=? WHERE id=?",
                          (_iso(now), _iso(now), plan["id"]))
        if status in ("success", "partial") and plan:
            try:
                prune_plan_runs(plan["id"])
            except Exception:
                traceback.print_exc()
        notify_backup_result(plan["name"] if plan else "手动备份", status, file_name, backup_type, trigger, err)
        if status == "failed":
            raise BackupError(err or "所有备份目标均上传失败", 502)
        return _public_run(get_run_row(run_id))
    except Exception as e:
        duration_ms = int((time.time() - started) * 1000)
        if run_id is None:
            err_msg = e.message if isinstance(e, BackupError) else str(e)
            try:
                _insert_failed_run(plan["id"] if plan else None, trigger, now, file_name, encrypt, err_msg, duration_ms, backup_type)
                if plan:
                    with _db() as c:
                        c.execute("UPDATE plans SET last_run_at=?, updated_at=? WHERE id=?",
                                  (_iso(now), _iso(now), plan["id"]))
            except Exception:
                traceback.print_exc()
            notify_backup_result(plan["name"] if plan else "手动备份", "failed", file_name, backup_type, trigger, err_msg)
        if isinstance(e, BackupError):
            raise
        raise BackupError(f"备份失败：{e}", 502)
    finally:
        for p in tmp_paths:
            try:
                if os.path.exists(p):
                    os.unlink(p)
            except OSError:
                pass
        base.backup_lock.release()


def prune_plan_runs(plan_id):
    plan = get_plan_row(plan_id)
    if not plan:
        return
    retain_count = int(plan["retain_count"] or 0)
    retain_days = int(plan["retain_days"] or 0)
    if retain_count <= 0 and retain_days <= 0:
        return
    with _db() as c:
        rows = c.execute(
            "SELECT * FROM runs WHERE plan_id=? AND pruned=0 ORDER BY created_at DESC, id DESC",
            (int(plan_id),),
        ).fetchall()
    cutoff = _now() - timedelta(days=retain_days) if retain_days > 0 else None
    for idx, row in enumerate(rows):
        too_many = retain_count > 0 and idx >= retain_count
        ts = _parse_iso(row["created_at"])
        too_old = cutoff is not None and ts is not None and ts < cutoff
        if not (too_many or too_old):
            continue
        try:
            dests = json.loads(row["destinations_json"] or "[]")
        except Exception:
            dests = []
        for d in dests:
            if d.get("status") != "success":
                continue
            dest_row = get_destination_row(d.get("destination_id")) if d.get("destination_id") else None
            if dest_row:
                try:
                    delete_from_destination(dest_row, d.get("remote_path") or "", row["file_name"])
                except Exception:
                    pass
            d["status"] = "pruned"
        with _db() as c:
            c.execute("UPDATE runs SET pruned=1, destinations_json=? WHERE id=?",
                      (json.dumps(dests), row["id"]))


def delete_run(run_id):
    init_store()
    run = get_run_row(run_id)
    if not run:
        raise BackupError("备份记录不存在", 404)
    try:
        dest_results = json.loads(run["destinations_json"] or "[]")
    except Exception:
        dest_results = []
    for d in dest_results:
        if d.get("status") != "success":
            continue
        dest_row = get_destination_row(d.get("destination_id")) if d.get("destination_id") else None
        if dest_row:
            try:
                delete_from_destination(dest_row, d.get("remote_path") or "", run["file_name"])
            except Exception:
                pass
    with _db() as c:
        c.execute("DELETE FROM runs WHERE id=?", (int(run_id),))
    return {"ok": True}


def download_run_to_file(run_id, dest_id, dest_path):
    run = get_run_row(run_id)
    if not run:
        raise BackupError("备份记录不存在", 404)
    if run["pruned"]:
        raise BackupError("该备份文件已被保留策略清理")
    try:
        dest_results = json.loads(run["destinations_json"] or "[]")
    except Exception:
        dest_results = []
    chosen = None
    for d in dest_results:
        if d.get("status") != "success":
            continue
        if dest_id is not None and str(d.get("destination_id")) == str(dest_id):
            chosen = d
            break
        if dest_id is None and chosen is None:
            chosen = d
    if not chosen:
        raise BackupError("找不到可用的备份文件", 404)
    dest_row = get_destination_row(chosen.get("destination_id"))
    if not dest_row:
        raise BackupError("存储目标已被删除", 404)
    fetch_to_file_from_destination(dest_row, chosen.get("remote_path") or "", run["file_name"], dest_path)
    return run["file_name"]
