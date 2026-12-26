"""备份中心基础层：路径/环境配置、错误、时间工具、SQLite 配置库与初始化。"""
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


VW_DATA_DIR = os.environ.get("VW_DATA_DIR", "/vw-data")


DB_PATH = os.path.join(VW_DATA_DIR, "db.sqlite3")


BACKUP_DATA_DIR = os.environ.get("BACKUP_DATA_DIR", "/app/data")


CONFIG_DB = os.path.join(BACKUP_DATA_DIR, "backups.sqlite3")


KEY_FILE = os.environ.get("BACKUP_KEY_FILE", os.path.join(BACKUP_DATA_DIR, "backup.key"))


CONFIG_KEY_FILE = os.environ.get("BACKUP_CONFIG_KEY_FILE", os.path.join(BACKUP_DATA_DIR, "backup-config.key"))


LOCAL_ROOT = os.path.normpath(os.environ.get("BACKUPS_LOCAL_ROOT", "/backups"))


RESTORE_DIR = os.path.join(BACKUP_DATA_DIR, "restore")


HOST_DATA_DIR = os.environ.get("HOST_DATA_DIR", "/opt/vw-admin-gateway/data")


APP_TZ = os.environ.get("APP_TZ", "Asia/Shanghai")


SCHED_POLL = int(os.environ.get("BACKUP_SCHEDULER_POLL", "20"))


RESTORE_HELPER_SOCKET = os.environ.get(
    "RESTORE_HELPER_SOCKET",
    os.path.join(BACKUP_DATA_DIR, "restore-helper", "helper.sock"),
)


RESTORE_HELPER_TOKEN = os.environ.get("RESTORE_HELPER_TOKEN", "")


RESTORE_HELPER_TIMEOUT = int(os.environ.get("RESTORE_HELPER_TIMEOUT", "600"))


RESTORE_HELPER_STATE = os.environ.get(
    "RESTORE_HELPER_STATE",
    os.path.join(BACKUP_DATA_DIR, "restore-helper", "last-result.json"),
)


_monitor_lock = threading.Lock()


_monitoring_restores = set()


try:
    UPLOAD_MAX_BYTES = int(float(os.environ.get("BACKUP_UPLOAD_MAX_MB", "2048")) * 1024 * 1024)
except Exception:
    UPLOAD_MAX_BYTES = 2048 * 1024 * 1024


try:
    UPLOAD_CHUNK_BYTES = max(1024 * 1024, int(float(os.environ.get("BACKUP_IMPORT_CHUNK_MB", "8")) * 1024 * 1024))
except Exception:
    UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024


try:
    UPLOAD_RETRIES = max(1, int(os.environ.get("BACKUP_UPLOAD_RETRIES", "3")))
except Exception:
    UPLOAD_RETRIES = 3


try:
    UPLOAD_RETRY_DELAY = max(0.0, float(os.environ.get("BACKUP_UPLOAD_RETRY_DELAY", "1.0")))
except Exception:
    UPLOAD_RETRY_DELAY = 1.0


SECRET_FIELDS = {"webdav": ["password"], "s3": ["secret_key"]}


DEST_TYPES = ("local", "webdav", "s3")


CHUNK_ROOT = os.path.join(BACKUP_DATA_DIR, "tmp", "chunks")


BACKUP_MAGIC = b"VWBK1"


BACKUP_MAGIC_V2 = b"VWBK2"


ENCRYPT_CHUNK = 1024 * 1024


BACKUP_KINDS = ("db", "full")


FULL_BACKUP_EXCLUDE = {
    "db.sqlite3", "db.sqlite3-wal", "db.sqlite3-shm", "db.sqlite3-journal",
    "icon_cache", "tmp", "backups",
}


FULL_MAX_MEMBERS = 200000


FULL_MAX_UNCOMPRESSED = 1024 * 1024 * 1024 * 1024  # 1 TiB 防护上限


backup_lock = threading.Lock()


_restore_exec_lock = threading.Lock()


_key_lock = threading.Lock()


_scheduler_lock = threading.Lock()


class BackupError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _tz():
    return ZoneInfo(APP_TZ)


def _now():
    return datetime.now(_tz())


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _parse_iso(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except Exception:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_tz())
    return d


def _ensure_dirs():
    os.makedirs(BACKUP_DATA_DIR, exist_ok=True)
    os.makedirs(RESTORE_DIR, exist_ok=True)
    os.makedirs(LOCAL_ROOT, exist_ok=True)
    os.makedirs(os.path.join(BACKUP_DATA_DIR, "tmp"), exist_ok=True)


@contextmanager
def _db():
    _ensure_dirs()
    c = sqlite3.connect(CONFIG_DB, timeout=20)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=10000")
        yield c
        c.commit()
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise
    finally:
        c.close()


def init_store():
    _ensure_dirs()
    with _db() as c:
        existing_notify_cols = {r[1] for r in c.execute("PRAGMA table_info(notify_config)").fetchall()}
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS destinations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                config_json TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                backup_type TEXT NOT NULL DEFAULT 'db',
                frequency TEXT NOT NULL DEFAULT 'daily',
                time_of_day TEXT NOT NULL DEFAULT '03:30',
                weekday INTEGER NOT NULL DEFAULT 0,
                interval_hours INTEGER NOT NULL DEFAULT 24,
                encrypt INTEGER NOT NULL DEFAULT 0,
                targets_json TEXT NOT NULL DEFAULT '[]',
                retain_count INTEGER NOT NULL DEFAULT 14,
                retain_days INTEGER NOT NULL DEFAULT 0,
                last_run_at TEXT,
                next_run_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id INTEGER,
                trigger TEXT NOT NULL DEFAULT 'manual',
                backup_type TEXT NOT NULL DEFAULT 'db',
                created_at TEXT NOT NULL,
                file_name TEXT NOT NULL DEFAULT '',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT NOT NULL DEFAULT '',
                encrypted INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'failed',
                error TEXT NOT NULL DEFAULT '',
                duration_ms INTEGER NOT NULL DEFAULT 0,
                destinations_json TEXT NOT NULL DEFAULT '[]',
                meta_json TEXT NOT NULL DEFAULT '{}',
                pruned INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS restores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'run',
                kind TEXT NOT NULL DEFAULT 'db',
                created_at TEXT NOT NULL,
                file_name TEXT NOT NULL DEFAULT '',
                staged_path TEXT NOT NULL,
                host_path TEXT NOT NULL,
                pre_restore_path TEXT NOT NULL DEFAULT '',
                pre_restore_host TEXT NOT NULL DEFAULT '',
                command TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                output TEXT NOT NULL DEFAULT '',
                finished_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS notify_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                enabled INTEGER NOT NULL DEFAULT 1,
                notify_success INTEGER NOT NULL DEFAULT 0,
                smtp_source TEXT NOT NULL DEFAULT 'system',
                smtp_host TEXT NOT NULL DEFAULT '',
                smtp_port INTEGER NOT NULL DEFAULT 587,
                smtp_security TEXT NOT NULL DEFAULT 'starttls',
                smtp_username TEXT NOT NULL DEFAULT '',
                smtp_password TEXT NOT NULL DEFAULT '',
                smtp_from TEXT NOT NULL DEFAULT '',
                smtp_to TEXT NOT NULL DEFAULT '',
                webhook_url TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS scheduler_leases (
                name TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                expires_at REAL NOT NULL,
                updated_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS upload_sessions (
                id TEXT PRIMARY KEY,
                file_name TEXT NOT NULL DEFAULT '',
                total_size INTEGER NOT NULL DEFAULT 0,
                chunk_size INTEGER NOT NULL DEFAULT 0,
                total_chunks INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            );
            """
        )
        _ensure_columns(c, "scheduler_leases", [
            ("updated_at", "updated_at TEXT NOT NULL DEFAULT ''"),
        ])
        _ensure_columns(c, "plans", [
            ("backup_type", "backup_type TEXT NOT NULL DEFAULT 'db'"),
        ])
        _ensure_columns(c, "runs", [
            ("backup_type", "backup_type TEXT NOT NULL DEFAULT 'db'"),
            ("meta_json", "meta_json TEXT NOT NULL DEFAULT '{}'"),
        ])
        _ensure_columns(c, "restores", [
            ("source", "source TEXT NOT NULL DEFAULT 'run'"),
            ("kind", "kind TEXT NOT NULL DEFAULT 'db'"),
            ("output", "output TEXT NOT NULL DEFAULT ''"),
            ("finished_at", "finished_at TEXT NOT NULL DEFAULT ''"),
        ])
        if existing_notify_cols and "smtp_source" not in existing_notify_cols:
            # 旧版本只有独立 SMTP 配置；已填过 SMTP 的保留为自定义，未填过的默认跟随系统。
            _ensure_columns(c, "notify_config", [
                ("smtp_source", "smtp_source TEXT NOT NULL DEFAULT 'system'"),
            ])
            c.execute("UPDATE notify_config SET smtp_source='custom' WHERE trim(smtp_host) <> ''")


def _ensure_columns(conn, table, columns):
    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for name, ddl in columns:
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
