"""备份打包层：SQLite 在线快照、完整数据 tar.gz 创建与校验。"""
import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
import time
import uuid
from urllib.parse import quote, urlparse
from . import base
from .base import BackupError, FULL_BACKUP_EXCLUDE, FULL_MAX_MEMBERS, FULL_MAX_UNCOMPRESSED, _iso, _now
from .crypto import _file_head


def snapshot_database(dest_path):
    if not os.path.exists(base.DB_PATH):
        raise BackupError(f"找不到 Vaultwarden 数据库：{base.DB_PATH}", 502)
    uri = "file:" + quote(os.path.abspath(base.DB_PATH)) + "?mode=ro"
    src = None
    dst = None
    try:
        src = sqlite3.connect(uri, uri=True, timeout=30)
        src.execute("PRAGMA busy_timeout=30000")
        dst = sqlite3.connect(dest_path)
        src.backup(dst)
        dst.commit()
        # 备份快照改为 DELETE 日志模式，确保单个 .sqlite3 文件自包含；
        # 否则复制 WAL 模式头会让打开备份时在旁路生成 -wal/-shm 文件。
        dst.execute("PRAGMA journal_mode=DELETE")
        dst.commit()
        check = dst.execute("PRAGMA integrity_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise BackupError(f"SQLite 完整性检查失败：{check[0] if check else '未知'}", 502)
    except sqlite3.Error as e:
        raise BackupError(f"读取 SQLite 数据库失败：{e}", 502)
    finally:
        if dst is not None:
            dst.close()
        if src is not None:
            src.close()


def _validate_db_file(path):
    if not _file_head(path, 16).startswith(b"SQLite format 3\x00"):
        raise BackupError("备份内容不是有效的 SQLite 数据库")
    uri = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    con = None
    try:
        con = sqlite3.connect(uri, uri=True, timeout=20)
        chk = con.execute("PRAGMA integrity_check").fetchone()
        if not chk or str(chk[0]).lower() != "ok":
            raise BackupError(f"SQLite 完整性检查失败：{chk[0] if chk else '未知'}")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        missing = [x for x in ("users", "ciphers") if x not in tables]
        if missing:
            raise BackupError("备份数据库缺少关键表：" + ", ".join(missing))
    except sqlite3.Error as e:
        raise BackupError(f"读取 SQLite 数据库失败：{e}")
    finally:
        if con is not None:
            con.close()


def _safe_tar_name(name):
    if not name or name.startswith("/") or "\\" in name:
        raise BackupError("压缩包包含非法路径")
    parts = [p for p in name.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise BackupError("压缩包包含非法路径")
    norm = "/".join(parts)
    if norm != "manifest.json" and not norm.startswith("data/"):
        raise BackupError(f"压缩包包含未知路径：{norm}")
    return norm


def validate_full_archive(tar_path):
    """严格校验完整备份 tar.gz；返回 manifest 统计信息。不会信任压缩包内路径。"""
    workdir = os.path.join(base.BACKUP_DATA_DIR, "tmp", "verify-" + uuid.uuid4().hex)
    os.makedirs(workdir, exist_ok=True)
    db_tmp = os.path.join(workdir, "db.sqlite3")
    manifest = None
    manifest_seen = 0
    db_seen = 0
    members = 0
    total = 0
    attachments_files = 0
    sends_files = 0
    db_hash = hashlib.sha256()
    try:
        with tarfile.open(tar_path, "r:gz") as tf:
            for m in tf:
                members += 1
                if members > FULL_MAX_MEMBERS:
                    raise BackupError("压缩包文件数量过多，拒绝处理")
                name = _safe_tar_name(m.name)
                if m.isdir():
                    continue
                if not m.isfile():
                    raise BackupError("压缩包包含不支持的文件类型（链接/设备等）")
                total += max(0, int(m.size))
                if total > FULL_MAX_UNCOMPRESSED:
                    raise BackupError("压缩包解压后体积超过安全上限")
                if name == "manifest.json":
                    manifest_seen += 1
                    if manifest_seen > 1:
                        raise BackupError("压缩包包含重复的 manifest.json")
                    f = tf.extractfile(m)
                    if f is None:
                        raise BackupError("无法读取 manifest.json")
                    raw = f.read(2 * 1024 * 1024)
                    try:
                        manifest = json.loads(raw.decode("utf-8"))
                    except Exception:
                        raise BackupError("manifest.json 格式错误")
                elif name == "data/db.sqlite3":
                    db_seen += 1
                    if db_seen > 1:
                        raise BackupError("压缩包包含重复的 data/db.sqlite3")
                    f = tf.extractfile(m)
                    if f is None:
                        raise BackupError("无法读取备份数据库")
                    with open(db_tmp, "wb") as out:
                        while True:
                            buf = f.read(1024 * 1024)
                            if not buf:
                                break
                            out.write(buf)
                            db_hash.update(buf)
                elif name.startswith("data/attachments/"):
                    attachments_files += 1
                elif name.startswith("data/sends/"):
                    sends_files += 1
        if not manifest or not isinstance(manifest, dict):
            raise BackupError("完整备份缺少 manifest.json")
        if manifest.get("format") != "vaultwarden-full-backup" or int(manifest.get("version") or 0) != 1:
            raise BackupError("不支持的完整备份格式或版本")
        if db_seen != 1:
            raise BackupError("完整备份缺少 data/db.sqlite3")
        db_sha = db_hash.hexdigest()
        if str(manifest.get("db_sha256") or "") != db_sha:
            raise BackupError("完整备份中的数据库校验不一致，文件可能已损坏")
        _validate_db_file(db_tmp)
        return {
            "format": "full",
            "attachments_files": attachments_files,
            "sends_files": sends_files,
            "file_count": max(0, members - 1),
            "uncompressed_bytes": total,
            "db_sha256": db_sha,
            "created_at": manifest.get("created_at") or "",
            "included_entries": manifest.get("included_entries") or [],
        }
    except BackupError:
        raise
    except (tarfile.TarError, OSError, EOFError) as e:
        raise BackupError(f"完整备份压缩包校验失败：{e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _full_backup_entries():
    entries = []
    try:
        names = os.listdir(base.VW_DATA_DIR)
    except OSError as e:
        raise BackupError(f"无法读取 Vaultwarden 数据目录：{e}", 502)
    for name in sorted(names):
        if name in FULL_BACKUP_EXCLUDE or name.startswith(".vw-"):
            continue
        p = os.path.join(base.VW_DATA_DIR, name)
        if os.path.islink(p):
            continue
        if os.path.isfile(p) or os.path.isdir(p):
            entries.append((name, p))
    return entries


def create_full_backup_tar(dest_path):
    """创建完整备份 tar.gz：先打包附件等数据文件，再做 DB 在线快照，最后写 manifest。"""
    workdir = os.path.join(base.BACKUP_DATA_DIR, "tmp", "full-" + uuid.uuid4().hex)
    os.makedirs(workdir, exist_ok=True)
    db_tmp = os.path.join(workdir, "db.sqlite3")
    manifest_tmp = os.path.join(workdir, "manifest.json")
    try:
        entries = _full_backup_entries()
        file_count = 0
        total_bytes = 0
        attachments_files = 0
        sends_files = 0
        archived_files = set()
        for name, p in entries:
            if os.path.isdir(p):
                for root, dirs, files in os.walk(p):
                    dirs[:] = sorted([d for d in dirs if not os.path.islink(os.path.join(root, d))])
                    for fn in files:
                        fp = os.path.join(root, fn)
                        if os.path.islink(fp):
                            continue
                        rel = os.path.relpath(fp, base.VW_DATA_DIR).replace(os.sep, "/")
                        try:
                            total_bytes += os.path.getsize(fp)
                        except OSError:
                            continue
                        file_count += 1
                        if rel.startswith("attachments/"):
                            attachments_files += 1
                        elif rel.startswith("sends/"):
                            sends_files += 1
            else:
                try:
                    total_bytes += os.path.getsize(p)
                except OSError:
                    continue
                file_count += 1

        with tarfile.open(dest_path, "w:gz", compresslevel=6) as tf:
            for name, p in entries:
                arc = "data/" + name
                if os.path.isdir(p):
                    for root, dirs, files in os.walk(p):
                        dirs[:] = sorted([d for d in dirs if not os.path.islink(os.path.join(root, d))])
                        rel_dir = os.path.relpath(root, base.VW_DATA_DIR).replace(os.sep, "/")
                        try:
                            tf.add(root, arcname="data/" + rel_dir, recursive=False)
                        except OSError:
                            pass
                        for fn in sorted(files):
                            fp = os.path.join(root, fn)
                            if os.path.islink(fp):
                                continue
                            rel = os.path.relpath(fp, base.VW_DATA_DIR).replace(os.sep, "/")
                            try:
                                tf.add(fp, arcname="data/" + rel, recursive=False)
                                archived_files.add("data/" + rel)
                            except OSError:
                                continue
                elif os.path.isfile(p):
                    try:
                        tf.add(p, arcname=arc, recursive=False)
                        archived_files.add(arc)
                    except OSError:
                        pass

            # 文件打完后对数据库做在线快照，尽量缩短“快照之后又新增附件”的时间窗
            snapshot_database(db_tmp)
            with open(db_tmp, "rb") as f:
                db_hash = hashlib.sha256()
                while True:
                    buf = f.read(1024 * 1024)
                    if not buf:
                        break
                    db_hash.update(buf)
            db_sha = db_hash.hexdigest()
            db_size = os.path.getsize(db_tmp)
            tf.add(db_tmp, arcname="data/db.sqlite3", recursive=False)
            file_count += 1
            total_bytes += db_size

            # 校验数据库里引用的附件是否都已经进入归档（极小概率的并发上传会导致缺少）
            con = sqlite3.connect("file:" + quote(os.path.abspath(db_tmp)) + "?mode=ro", uri=True)
            try:
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "attachments" in tables:
                    missing = []
                    for cipher_uuid, aid in con.execute("SELECT cipher_uuid, id FROM attachments").fetchall():
                        expected = f"data/attachments/{cipher_uuid}/{aid}"
                        if expected not in archived_files:
                            missing.append(expected)
                    if missing:
                        raise BackupError("备份期间检测到附件发生变化，请重试")
            finally:
                con.close()

            manifest = {
                "format": "vaultwarden-full-backup",
                "version": 1,
                "created_at": _iso(_now()),
                "backup_type": "full",
                "db_sha256": db_sha,
                "included_entries": [x[0] for x in entries],
                "excluded_entries": sorted(FULL_BACKUP_EXCLUDE),
                "file_count": file_count,
                "total_bytes": total_bytes,
                "attachments_files": attachments_files,
                "sends_files": sends_files,
            }
            with open(manifest_tmp, "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=2)
            tf.add(manifest_tmp, arcname="manifest.json", recursive=False)
        return manifest
    except BackupError:
        try:
            os.unlink(dest_path)
        except OSError:
            pass
        raise
    except Exception as e:
        try:
            os.unlink(dest_path)
        except OSError:
            pass
        raise BackupError(f"创建完整备份失败：{e}", 502)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def create_full_backup_with_retry(dest_path):
    last_err = None
    for _ in range(2):
        try:
            return create_full_backup_tar(dest_path)
        except BackupError as e:
            last_err = e
            if "附件发生变化" not in (e.message or ""):
                raise
            time.sleep(1)
    raise last_err
