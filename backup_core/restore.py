"""恢复层：暂存校验、分块上传导入、宿主机恢复助手调用、状态恢复与执行。"""
import json
import os
import re
import secrets
import shutil
import socket
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from . import base
from .base import ( BACKUP_MAGIC, BACKUP_MAGIC_V2, BackupError, RESTORE_HELPER_TIMEOUT, RESTORE_HELPER_TOKEN,
    _db, _iso, _now, init_store)
from .crypto import _file_head, _sha256_file, decrypt_backup_file, get_backup_key
from .archive import _validate_db_file, snapshot_database, validate_full_archive
from .destinations import fetch_to_file_from_destination, get_destination_row
from .plans import get_run_row


def _public_restore(row):
    keys = set(row.keys())
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "source": (row["source"] if "source" in keys and row["source"] else "run"),
        "kind": (row["kind"] if "kind" in keys and row["kind"] else "db"),
        "created_at": row["created_at"],
        "file_name": row["file_name"],
        "host_path": row["host_path"],
        "pre_restore_host": row["pre_restore_host"],
        "command": row["command"],
        "status": row["status"],
        "output": (row["output"] if "output" in keys else "") or "",
        "finished_at": (row["finished_at"] if "finished_at" in keys else "") or "",
    }


def list_restores():
    init_store()
    with _db() as c:
        rows = c.execute("SELECT * FROM restores ORDER BY id DESC").fetchall()
    return [_public_restore(r) for r in rows]


def get_restore_row(restore_id):
    with _db() as c:
        return c.execute("SELECT * FROM restores WHERE id=?", (int(restore_id),)).fetchone()


def get_restore(restore_id):
    init_store()
    row = get_restore_row(restore_id)
    if not row:
        raise BackupError("恢复任务不存在", 404)
    return _public_restore(row)


def _work_tmp(suffix):
    d = os.path.join(base.BACKUP_DATA_DIR, "tmp", "restore-" + uuid.uuid4().hex)
    os.makedirs(d, exist_ok=True)
    return d


def _detect_encrypted(path):
    head = _file_head(path, 5)
    return head in (BACKUP_MAGIC, BACKUP_MAGIC_V2)


def _prepare_plain_backup(raw_path, workdir, passphrase, expected_sha=None, expected_kind=None):
    """识别加密/文件类型、解密、校验哈希和完整性；返回明文路径与元信息。"""
    was_encrypted = _detect_encrypted(raw_path)
    plain_path = raw_path
    if was_encrypted:
        if not passphrase:
            raise BackupError("该备份已加密，请输入恢复密钥/口令")
        plain_path = os.path.join(workdir, "plain.backup")
        decrypt_backup_file(raw_path, plain_path, passphrase)
    sha, size = _sha256_file(plain_path)
    if expected_sha and sha != expected_sha:
        raise BackupError("SHA-256 校验失败，备份文件可能已损坏")
    head = _file_head(plain_path, 16)
    if head.startswith(b"SQLite format 3\x00"):
        kind = "db"
        _validate_db_file(plain_path)
        meta = {"format": "db"}
    elif head.startswith(b"\x1f\x8b"):
        kind = "full"
        meta = validate_full_archive(plain_path)
    else:
        raise BackupError("无法识别的备份文件：既不是 SQLite 数据库，也不是完整备份 tar.gz")
    if expected_kind and kind != expected_kind:
        raise BackupError("备份文件类型与备份记录不一致")
    return {
        "plain_path": plain_path,
        "kind": kind,
        "sha256": sha,
        "size_bytes": size,
        "encrypted": was_encrypted,
        "meta": meta,
    }


def _create_pre_restore_snapshot(ts):
    os.makedirs(base.RESTORE_DIR, exist_ok=True)
    pre_name = f"pre-restore-{ts}.sqlite3"
    pre_path = os.path.join(base.RESTORE_DIR, pre_name)
    try:
        snapshot_database(pre_path)
        os.chmod(pre_path, 0o600)
    except Exception as e:
        raise BackupError(f"创建恢复前数据库快照失败：{e}")
    host_pre = os.path.join(base.HOST_DATA_DIR, "restore", pre_name)
    return pre_path, host_pre


def _insert_restore_record(run_id, source, kind, file_name, staged_path, host_path, pre_path, host_pre, command):
    with _db() as c:
        cur = c.execute(
            """INSERT INTO restores (run_id, source, kind, created_at, file_name, staged_path, host_path,
               pre_restore_path, pre_restore_host, command, status, output, finished_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(run_id), source, kind, _iso(_now()), file_name, staged_path, host_path,
             pre_path, host_pre, command, "pending", "", ""),
        )
        rid = cur.lastrowid
    return get_restore_row(rid)


def _stage_plain_file(prepared, staged_prefix, ts):
    kind = prepared["kind"]
    ext = ".tar.gz" if kind == "full" else ".sqlite3"
    os.makedirs(base.RESTORE_DIR, exist_ok=True)
    staged_name = f"{staged_prefix}-{ts}{ext}"
    staged_path = os.path.join(base.RESTORE_DIR, staged_name)
    try:
        os.replace(prepared["plain_path"], staged_path)
    except OSError:
        shutil.copyfile(prepared["plain_path"], staged_path)
    os.chmod(staged_path, 0o600)
    return staged_name, staged_path


def stage_restore(run_id, payload):
    init_store()
    payload = payload or {}
    run = get_run_row(run_id)
    if not run:
        raise BackupError("备份记录不存在", 404)
    if run["pruned"]:
        raise BackupError("该备份的存储文件已被保留策略清理，无法恢复")
    try:
        dest_results = json.loads(run["destinations_json"] or "[]")
    except Exception:
        dest_results = []
    chosen = None
    req_did = payload.get("destination_id")
    for d in dest_results:
        if d.get("status") != "success":
            continue
        if req_did is not None and str(d.get("destination_id")) == str(req_did):
            chosen = d
            break
        if req_did is None and chosen is None:
            chosen = d
    if not chosen:
        raise BackupError("找不到可用的备份文件（可能已清理或上传失败）")
    dest_row = get_destination_row(chosen.get("destination_id"))
    if not dest_row:
        raise BackupError("备份所在的存储目标已被删除，无法读取文件")
    workdir = _work_tmp("run")
    raw_path = os.path.join(workdir, "source.backup")
    try:
        fetch_to_file_from_destination(dest_row, chosen.get("remote_path") or "", run["file_name"], raw_path)
        passphrase = str(payload.get("passphrase") or "").strip() or get_backup_key() or ""
        expected_kind = (run["backup_type"] if "backup_type" in run.keys() and run["backup_type"] else "db")
        prepared = _prepare_plain_backup(
            raw_path, workdir, passphrase,
            expected_sha=run["sha256"], expected_kind=expected_kind,
        )
        if bool(run["encrypted"]) != bool(prepared["encrypted"]):
            raise BackupError("备份记录与文件加密状态不一致，无法恢复")
        ts = _now().strftime("%Y%m%d-%H%M%S")
        pre_path, host_pre = _create_pre_restore_snapshot(ts)
        try:
            staged_name, staged_path = _stage_plain_file(prepared, f"restore-run{run_id}", ts)
        except Exception:
            try:
                os.unlink(pre_path)
            except OSError:
                pass
            raise
        host_staged = os.path.join(base.HOST_DATA_DIR, "restore", staged_name)
        command = f"sudo vw-restore '{host_staged}'"
        row = _insert_restore_record(
            run_id, "run", prepared["kind"], run["file_name"], staged_path, host_staged,
            pre_path, host_pre, command,
        )
        return _public_restore(row)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _chunk_root():
    return os.path.join(base.BACKUP_DATA_DIR, "tmp", "chunks")


def _cleanup_stale_upload_sessions(max_age_seconds=24 * 3600):
    root = _chunk_root()
    now_ts = time.time()
    try:
        if os.path.isdir(root):
            for name in os.listdir(root):
                d = os.path.join(root, name)
                try:
                    if os.path.isdir(d) and now_ts - os.path.getmtime(d) > max_age_seconds:
                        shutil.rmtree(d, ignore_errors=True)
                except OSError:
                    pass
        tmp_root = os.path.join(base.BACKUP_DATA_DIR, "tmp")
        if os.path.isdir(tmp_root):
            for name in os.listdir(tmp_root):
                if name == "chunks":
                    continue
                p = os.path.join(tmp_root, name)
                try:
                    if now_ts - os.path.getmtime(p) <= max_age_seconds:
                        continue
                    if os.path.isdir(p):
                        shutil.rmtree(p, ignore_errors=True)
                    elif os.path.isfile(p):
                        os.unlink(p)
                except OSError:
                    pass
        cutoff = _iso(_now() - timedelta(seconds=max_age_seconds))
        with _db() as c:
            c.execute("DELETE FROM upload_sessions WHERE updated_at < ?", (cutoff,))
    except Exception:
        traceback.print_exc()


def _session_dir(sid):
    if not re.match(r"^[A-Za-z0-9_-]{8,80}$", str(sid or "")):
        raise BackupError("上传会话 ID 无效")
    return os.path.join(_chunk_root(), sid)


def _get_upload_session_row(sid):
    with _db() as c:
        return c.execute("SELECT * FROM upload_sessions WHERE id=?", (sid,)).fetchone()


def create_upload_session(payload):
    init_store()
    _cleanup_stale_upload_sessions()
    payload = payload or {}
    filename = os.path.basename(str(payload.get("file_name") or "").replace("\\", "/")).strip()[:200]
    if not filename:
        raise BackupError("缺少文件名")
    try:
        total_size = int(payload.get("total_size") or 0)
    except Exception:
        raise BackupError("文件大小无效")
    if total_size <= 0 or total_size > base.UPLOAD_MAX_BYTES:
        raise BackupError(f"文件大小需在 1 字节到 {base.UPLOAD_MAX_BYTES // (1024 * 1024)} MB 之间")
    try:
        chunk_size = int(payload.get("chunk_size") or base.UPLOAD_CHUNK_BYTES)
    except Exception:
        raise BackupError("分块大小无效")
    chunk_size = max(1024 * 1024, min(chunk_size, 32 * 1024 * 1024))
    total_chunks = (total_size + chunk_size - 1) // chunk_size
    if total_chunks >= 100000:
        raise BackupError("文件分块数量过多")
    sid = secrets.token_urlsafe(18)
    d = _session_dir(sid)
    os.makedirs(d, mode=0o700, exist_ok=True)
    now_s = _iso(_now())
    with _db() as c:
        c.execute(
            "INSERT INTO upload_sessions (id, file_name, total_size, chunk_size, total_chunks, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (sid, filename, total_size, chunk_size, total_chunks, now_s, now_s),
        )
    return {
        "id": sid, "file_name": filename, "total_size": total_size,
        "chunk_size": chunk_size, "total_chunks": total_chunks,
        "uploaded_chunks": [], "received_bytes": 0,
    }


def get_upload_session(sid):
    init_store()
    row = _get_upload_session_row(sid)
    if not row:
        raise BackupError("上传会话不存在或已过期", 404)
    d = _session_dir(sid)
    uploaded = []
    for i in range(int(row["total_chunks"])):
        p = os.path.join(d, f"{i}.part")
        if os.path.isfile(p):
            uploaded.append(i)
    return {
        "id": row["id"], "file_name": row["file_name"], "total_size": int(row["total_size"]),
        "chunk_size": int(row["chunk_size"]), "total_chunks": int(row["total_chunks"]),
        "uploaded_chunks": uploaded,
        "received_bytes": sum(os.path.getsize(os.path.join(d, f"{i}.part")) for i in uploaded),
    }


def save_upload_chunk(sid, index, data):
    init_store()
    row = _get_upload_session_row(sid)
    if not row:
        raise BackupError("上传会话不存在或已过期", 404)
    try:
        idx = int(index)
    except Exception:
        raise BackupError("分块序号无效")
    total_chunks = int(row["total_chunks"])
    if idx < 0 or idx >= total_chunks:
        raise BackupError("分块序号超出范围")
    chunk_size = int(row["chunk_size"])
    data = data or b""
    if len(data) > chunk_size:
        raise BackupError("分块大小超过限制")
    if idx < total_chunks - 1 and len(data) != chunk_size:
        raise BackupError("非末尾分块大小不正确")
    d = _session_dir(sid)
    os.makedirs(d, mode=0o700, exist_ok=True)
    final_p = os.path.join(d, f"{idx}.part")
    tmp_p = final_p + ".tmp"
    with open(tmp_p, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_p, final_p)
    with _db() as c:
        c.execute("UPDATE upload_sessions SET updated_at=? WHERE id=?", (_iso(_now()), sid))
    return get_upload_session(sid)


def abort_upload_session(sid):
    init_store()
    row = _get_upload_session_row(sid)
    if not row:
        return {"ok": True}
    try:
        shutil.rmtree(_session_dir(sid), ignore_errors=True)
    finally:
        with _db() as c:
            c.execute("DELETE FROM upload_sessions WHERE id=?", (sid,))
    return {"ok": True}


def complete_upload_session(sid, passphrase=""):
    init_store()
    row = _get_upload_session_row(sid)
    if not row:
        raise BackupError("上传会话不存在或已过期", 404)
    d = _session_dir(sid)
    total_chunks = int(row["total_chunks"])
    total_size = int(row["total_size"])
    missing = [i for i in range(total_chunks) if not os.path.isfile(os.path.join(d, f"{i}.part"))]
    if missing:
        raise BackupError(f"还有 {len(missing)} 个分块未上传")
    uploads_dir = os.path.join(base.BACKUP_DATA_DIR, "tmp", "uploads")
    os.makedirs(uploads_dir, exist_ok=True)
    assembled = os.path.join(uploads_dir, f"{row['file_name']}.{secrets.token_hex(4)}")
    try:
        with open(assembled, "wb") as out:
            for i in range(total_chunks):
                p = os.path.join(d, f"{i}.part")
                with open(p, "rb") as src:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
        actual = os.path.getsize(assembled)
        if actual != total_size:
            raise BackupError(f"合并后的文件大小不一致（期望 {total_size} 字节，实际 {actual} 字节）")
        result = stage_upload_restore(assembled, row["file_name"], passphrase)
    finally:
        try:
            os.unlink(assembled)
        except OSError:
            pass
    # 只有恢复任务成功创建后才清理分块；密码错误等失败保留分块以便重试
    abort_upload_session(sid)
    return result


def stage_upload_restore(upload_path, original_name, passphrase=""):
    init_store()
    workdir = _work_tmp("upload")
    try:
        passphrase = str(passphrase or "").strip() or get_backup_key() or ""
        prepared = _prepare_plain_backup(upload_path, workdir, passphrase)
        ts = _now().strftime("%Y%m%d-%H%M%S")
        pre_path, host_pre = _create_pre_restore_snapshot(ts)
        try:
            staged_name, staged_path = _stage_plain_file(prepared, "restore-upload", ts)
        except Exception:
            try:
                os.unlink(pre_path)
            except OSError:
                pass
            raise
        host_staged = os.path.join(base.HOST_DATA_DIR, "restore", staged_name)
        display_name = os.path.basename(str(original_name or "").replace("\\", "/"))[:200]
        if not display_name:
            display_name = os.path.basename(staged_path)
        command = f"sudo vw-restore '{host_staged}'"
        row = _insert_restore_record(
            0, "upload", prepared["kind"], display_name, staged_path, host_staged,
            pre_path, host_pre, command,
        )
        return _public_restore(row)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def cancel_restore(restore_id):
    init_store()
    with _db() as c:
        row = c.execute("SELECT * FROM restores WHERE id=?", (int(restore_id),)).fetchone()
        if not row:
            raise BackupError("恢复任务不存在", 404)
        if row["status"] == "running":
            raise BackupError("恢复任务正在执行，无法删除暂存", 409)
        staged = row["staged_path"]
        if staged and os.path.normpath(staged).startswith(os.path.normpath(base.RESTORE_DIR) + "/"):
            try:
                os.unlink(staged)
            except OSError:
                pass
        c.execute("DELETE FROM restores WHERE id=?", (int(restore_id),))
    return {"ok": True}


def _call_helper(payload):
    if not RESTORE_HELPER_TOKEN:
        raise BackupError("未配置宿主机恢复助手令牌，无法自动执行恢复；请复制命令手动执行", 502)
    req = dict(payload or {})
    req["token"] = RESTORE_HELPER_TOKEN
    data = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(RESTORE_HELPER_TIMEOUT + 15)
    try:
        sock.connect(base.RESTORE_HELPER_SOCKET)
        sock.sendall(data)
        buf = b""
        while len(buf) < 16 * 1024 * 1024:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf:
                break
    except OSError as e:
        raise BackupError(f"宿主机恢复助手不可用（{e}）；请确认 vw-restore-helper 服务正在运行，或复制命令手动执行", 502)
    finally:
        try:
            sock.close()
        except OSError:
            pass
    try:
        resp = json.loads(buf.decode("utf-8").strip() or "{}")
    except Exception:
        raise BackupError("宿主机恢复助手返回了无法解析的结果", 502)
    return resp


def _read_helper_state():
    try:
        if os.path.getsize(base.RESTORE_HELPER_STATE) > 2 * 1024 * 1024:
            return None
        with open(base.RESTORE_HELPER_STATE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _apply_helper_result(restore_id, resp):
    ok = bool(resp.get("ok"))
    output = str(resp.get("output") or resp.get("error") or "")[-8000:]
    safety = str(resp.get("safety_path") or "")
    with _db() as c:
        row = c.execute("SELECT status FROM restores WHERE id=?", (int(restore_id),)).fetchone()
        if not row or row["status"] == "success":
            return False
        if safety:
            c.execute(
                "UPDATE restores SET status=?, output=?, finished_at=?, pre_restore_host=? WHERE id=?",
                ("success" if ok else "failed", output, _iso(_now()), safety, int(restore_id)),
            )
        else:
            c.execute(
                "UPDATE restores SET status=?, output=?, finished_at=? WHERE id=?",
                ("success" if ok else "failed", output, _iso(_now()), int(restore_id)),
            )
    return True


def _monitor_helper_restore(restore_id):
    """网关重启后，继续跟踪仍在宿主机执行的恢复任务并回写结果。"""
    deadline = time.time() + max(RESTORE_HELPER_TIMEOUT, 60) + 120
    try:
        while time.time() < deadline:
            state = _read_helper_state()
            if state and not state.get("active") and int(state.get("restore_id") or 0) == int(restore_id):
                if "ok" in state:
                    _apply_helper_result(restore_id, state)
                    return
            time.sleep(2)
        with _db() as c:
            c.execute(
                "UPDATE restores SET status=?, output=?, finished_at=? WHERE id=? AND status='running'",
                ("failed", "等待宿主机恢复结果超时，请检查 Vaultwarden 状态和宿主机恢复日志", _iso(_now()), int(restore_id)),
            )
    except Exception:
        traceback.print_exc()
    finally:
        with base._monitor_lock:
            base._monitoring_restores.discard(int(restore_id))


def recover_stale_restores():
    """启动恢复：处理上次进程退出时遗留的 running 状态，避免永久卡住。"""
    init_store()
    state = _read_helper_state()
    with _db() as c:
        rows = c.execute("SELECT id, output FROM restores WHERE status='running'").fetchall()
    for row in rows:
        rid = int(row["id"])
        if state and state.get("active") and int(state.get("restore_id") or 0) == rid:
            with base._monitor_lock:
                if rid not in base._monitoring_restores:
                    base._monitoring_restores.add(rid)
                    threading.Thread(
                        target=_monitor_helper_restore, args=(rid,),
                        name=f"vw-restore-monitor-{rid}", daemon=True,
                    ).start()
            print(f"[restore] gateway restarted; helper still running restore {rid}, monitoring", flush=True)
            continue
        if state and not state.get("active") and int(state.get("restore_id") or 0) == rid and "ok" in state:
            _apply_helper_result(rid, state)
            print(f"[restore] reconciled finished restore {rid} from helper state", flush=True)
            continue
        msg = "网关重启时恢复任务已中断，未收到宿主机助手结果；请检查 Vaultwarden 状态后重新校验并恢复"
        old = str(row["output"] or "").strip()
        out = (old + "\n" if old else "") + msg
        with _db() as c:
            c.execute(
                "UPDATE restores SET status=?, output=?, finished_at=? WHERE id=? AND status='running'",
                ("failed", out[-8000:], _iso(_now()), rid),
            )
        print(f"[restore] marked stale restore {rid} as failed on startup", flush=True)


def _restore_worker(restore_id):
    try:
        row = get_restore_row(restore_id)
        if not row:
            return
        resp = _call_helper({
            "action": "restore",
            "restore_id": int(restore_id),
            "kind": row["kind"],
            "path": row["host_path"],
        })
        _apply_helper_result(restore_id, resp)
    except Exception as e:
        msg = e.message if isinstance(e, BackupError) else str(e)
        try:
            with _db() as c:
                c.execute("UPDATE restores SET status=?, output=?, finished_at=? WHERE id=?",
                          ("failed", msg[:8000], _iso(_now()), int(restore_id)))
        except Exception:
            traceback.print_exc()
    finally:
        try:
            base._restore_exec_lock.release()
        except RuntimeError:
            pass


def execute_restore(restore_id):
    init_store()
    row = get_restore_row(restore_id)
    if not row:
        raise BackupError("恢复任务不存在", 404)
    if row["status"] == "success":
        raise BackupError("该恢复任务已成功执行，如需再次恢复请重新校验暂存", 409)
    if not base._restore_exec_lock.acquire(blocking=False):
        raise BackupError("已有恢复任务正在执行，请稍后再试", 409)
    try:
        with _db() as c:
            c.execute(
                "UPDATE restores SET status=?, output=?, finished_at=? WHERE id=?",
                ("running", "", "", int(restore_id)),
            )
    except Exception:
        base._restore_exec_lock.release()
        raise
    t = threading.Thread(target=_restore_worker, args=(int(restore_id),), name="vw-restore-worker", daemon=True)
    t.start()
    return _public_restore(get_restore_row(restore_id))
