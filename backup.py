"""Vaultwarden 备份中心兼容入口。

实现已按域拆分到 backup_core/（基础层、加密、通知、打包、存储目标、计划与执行、恢复、调度）。
本文件仅做兼容导出，app.py、网关路由与测试继续通过 `import backup` 使用同一套公开接口。
"""

from backup_core.base import (
    VW_DATA_DIR, DB_PATH, BACKUP_DATA_DIR, CONFIG_DB,
    KEY_FILE, CONFIG_KEY_FILE, LOCAL_ROOT, RESTORE_DIR,
    HOST_DATA_DIR, APP_TZ, SCHED_POLL, RESTORE_HELPER_SOCKET,
    RESTORE_HELPER_TOKEN, RESTORE_HELPER_TIMEOUT, RESTORE_HELPER_STATE, _monitor_lock,
    _monitoring_restores, SECRET_FIELDS, DEST_TYPES, CHUNK_ROOT,
    BACKUP_MAGIC, BACKUP_MAGIC_V2, ENCRYPT_CHUNK, BACKUP_KINDS,
    FULL_BACKUP_EXCLUDE, FULL_MAX_MEMBERS, FULL_MAX_UNCOMPRESSED, backup_lock,
    _restore_exec_lock, _key_lock, _scheduler_lock, BackupError,
    _tz, _now, _iso, _parse_iso,
    _ensure_dirs, _db, init_store, _ensure_columns,
    UPLOAD_MAX_BYTES, UPLOAD_CHUNK_BYTES, UPLOAD_RETRIES, UPLOAD_RETRY_DELAY,
)

from backup_core.crypto import (
    _config_key_material, _config_cipher_key, _legacy_config_cipher_key, _enc_secret,
    _dec_secret, migrate_destination_secrets, _decode_config, _encode_config,
    _derive_key, encrypt_backup_bytes, decrypt_backup_bytes, _sha256_file,
    _file_head, encrypt_backup_file, decrypt_backup_file, get_backup_key,
    set_backup_key, generate_backup_key,
)

from backup_core.notify import (
    NOTIFY_DEFAULTS, get_notify_config, public_notify_config, save_notify_config,
    set_system_smtp_resolver, resolve_system_smtp,
    _send_notify_email, _send_notify_webhook, send_backup_notification, notify_backup_result,
)

from backup_core.archive import (
    snapshot_database, _validate_db_file, _safe_tar_name, validate_full_archive,
    _full_backup_entries, create_full_backup_tar, create_full_backup_with_retry,
)

from backup_core.destinations import (
    _clean_rel_dir, _normalize_destination_config, _public_destination, list_destinations,
    get_destination_row, save_destination, delete_destination, _test_destination_config,
    test_destination, _webdav_auth, _webdav_url, _webdav_ensure_dir,
    _webdav_upload, _webdav_get, _webdav_delete, _s3_client,
    _s3_key, _s3_upload, _s3_get, _s3_delete,
    upload_to_destination, upload_file_to_destination, _webdav_remote_size, verify_remote_upload,
    upload_file_with_retry, fetch_to_file_from_destination, fetch_from_destination, delete_from_destination,
)

from backup_core.plans import (
    _validate_time, compute_next_run, _public_plan, list_plans,
    get_plan_row, save_plan, delete_plan, _public_run,
    get_run_row, list_runs, _insert_failed_run, run_backup,
    prune_plan_runs, delete_run, download_run_to_file,
)

from backup_core.restore import (
    _public_restore, list_restores, get_restore_row, get_restore,
    _work_tmp, _detect_encrypted, _prepare_plain_backup, _create_pre_restore_snapshot,
    _insert_restore_record, _stage_plain_file, stage_restore, _chunk_root,
    _cleanup_stale_upload_sessions, _session_dir, _get_upload_session_row, create_upload_session,
    get_upload_session, save_upload_chunk, abort_upload_session, complete_upload_session,
    stage_upload_restore, cancel_restore, _call_helper, _read_helper_state,
    _apply_helper_result, _monitor_helper_restore, recover_stale_restores, _restore_worker,
    execute_restore,
)

from backup_core.scheduler import (
    _scheduler_started, _last_maintenance_date, SCHED_LEASE_TTL, _scheduler_owner, _acquire_scheduler_lease,
    _renew_scheduler_lease, _release_scheduler_lease, _plan_interval_seconds, _claim_due_plan,
    _run_daily_maintenance, _maybe_run_daily_maintenance, _scheduler_tick, _scheduler_loop, start_scheduler,
)
