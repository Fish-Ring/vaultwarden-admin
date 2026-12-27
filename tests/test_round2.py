import base64
import os
import shutil
import sqlite3
import tempfile
import time
import smtplib
import unittest
from datetime import timedelta

import requests
from unittest import mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tests import testutil  # noqa: F401
import app as app_module
import backup
from backup_core import base as backup_base, restore, scheduler
import security


class _BackupIsolatedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-round2-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._orig = (
            backup_base.BACKUP_DATA_DIR, backup_base.CONFIG_DB, backup_base.RESTORE_DIR,
            backup_base.LOCAL_ROOT, backup_base.RESTORE_HELPER_STATE,
            backup_base.CONFIG_KEY_FILE, backup_base.KEY_FILE,
        )
        backup_base.BACKUP_DATA_DIR = self.tmp
        backup_base.CONFIG_DB = os.path.join(self.tmp, "backups.sqlite3")
        backup_base.RESTORE_DIR = os.path.join(self.tmp, "restore")
        backup_base.LOCAL_ROOT = os.path.join(self.tmp, "backups")
        backup_base.RESTORE_HELPER_STATE = os.path.join(self.tmp, "restore-helper", "last-result.json")
        backup_base.CONFIG_KEY_FILE = os.path.join(self.tmp, "backup-config.key")
        backup_base.KEY_FILE = os.path.join(self.tmp, "backup.key")
        backup.init_store()

    def tearDown(self):
        (backup_base.BACKUP_DATA_DIR, backup_base.CONFIG_DB, backup_base.RESTORE_DIR,
         backup_base.LOCAL_ROOT, backup_base.RESTORE_HELPER_STATE,
         backup_base.CONFIG_KEY_FILE, backup_base.KEY_FILE) = self._orig


class BackupRound2Test(_BackupIsolatedTest):
    def test_destination_secret_uses_independent_key_and_migrates_legacy(self):
        dest = backup.save_destination({
            "name": "d1", "type": "webdav",
            "config": {"url": "https://dav.example.test", "username": "u", "password": "secret-pw"},
        })
        with backup._db() as c:
            raw = c.execute("SELECT config_json FROM destinations WHERE id=?", (dest["id"],)).fetchone()[0]
        self.assertIn("enc:v2:", raw)
        self.assertNotIn("secret-pw", raw)
        # 旧 SECRET_KEY 派生的 enc:v1 可读取并可迁移为 v2
        nonce = os.urandom(12)
        legacy = base64.b64encode(
            nonce + AESGCM(backup._legacy_config_cipher_key()).encrypt(nonce, b"legacy-pw", None)
        ).decode()
        cfg = {"url": "https://dav.example.test", "username": "u", "password": "enc:v1:" + legacy}
        with backup._db() as c:
            c.execute("UPDATE destinations SET config_json=? WHERE id=?", (
                __import__("json").dumps(cfg), dest["id"],
            ))
        row = backup.get_destination_row(dest["id"])
        self.assertEqual(backup._decode_config(row)["password"], "legacy-pw")
        self.assertEqual(backup.migrate_destination_secrets(), 1)
        raw2 = backup.get_destination_row(dest["id"])["config_json"]
        self.assertIn("enc:v2:", raw2)
        self.assertNotIn("enc:v1:", raw2)

    def test_upload_verify_and_retry(self):
        src = os.path.join(self.tmp, "file.bin")
        with open(src, "wb") as f:
            f.write(b"x" * 2048)
        dest = backup.save_destination({
            "name": "local1", "type": "local",
            "config": {"directory": os.path.join(backup_base.LOCAL_ROOT, "store")},
        })
        row = backup.get_destination_row(dest["id"])
        calls = {"n": 0}
        from backup_core import destinations
        real_upload = destinations.upload_file_to_destination

        def flaky(dest_row, filename, file_path):
            calls["n"] += 1
            if calls["n"] == 1:
                raise backup.BackupError("temporary")
            return real_upload(dest_row, filename, file_path)

        with mock.patch.object(destinations, "upload_file_to_destination", side_effect=flaky), \
             mock.patch.object(backup_base, "UPLOAD_RETRY_DELAY", 0.0):
            remote = backup.upload_file_with_retry(row, "file.bin", src)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(os.path.getsize(remote), 2048)

        with self.assertRaises(backup.BackupError):
            backup.verify_remote_upload(row, "file.bin", remote, 9999)

    def test_webdav_head_zero_length_falls_back_to_range(self):
        from backup_core import destinations
        dest = backup.save_destination({
            "name": "dav", "type": "webdav",
            "config": {"url": "https://dav.example.test", "username": "u", "password": "p", "directory": "backup"},
        })
        row = backup.get_destination_row(dest["id"])
        head = mock.Mock(status_code=200, headers={"Content-Length": "0"})
        rng = mock.Mock(status_code=206, headers={"Content-Range": "bytes 0-0/123", "Content-Length": "1"})
        rng.close = mock.Mock()
        with mock.patch.object(destinations.requests, "head", return_value=head) as head_mock, \
             mock.patch.object(destinations.requests, "get", return_value=rng) as get_mock:
            self.assertTrue(backup.verify_remote_upload(row, "x.bin", "https://dav.example.test/backup/x.bin", 123))
        self.assertEqual(head_mock.call_args.kwargs.get("headers"), {"Accept-Encoding": "identity"})
        self.assertEqual(get_mock.call_args.kwargs.get("headers"), {"Range": "bytes=0-0", "Accept-Encoding": "identity"})

    def test_webdav_remote_size_uses_identity_encoding(self):
        from backup_core import destinations
        dest = backup.save_destination({
            "name": "infini", "type": "webdav",
            "config": {"url": "https://dav.example.test", "username": "u", "password": "p", "directory": "backup"},
        })
        row = backup.get_destination_row(dest["id"])
        head = mock.Mock(status_code=200, headers={"Content-Length": "71471"})
        with mock.patch.object(destinations.requests, "head", return_value=head) as head_mock, \
             mock.patch.object(destinations.requests, "get") as get_mock:
            self.assertTrue(backup.verify_remote_upload(row, "x.enc", "https://dav.example.test/backup/x.enc", 71471))
        self.assertEqual(head_mock.call_args.kwargs.get("headers"), {"Accept-Encoding": "identity"})
        get_mock.assert_not_called()

    def test_webdav_remote_size_falls_back_to_propfind(self):
        from backup_core import destinations
        dest = backup.save_destination({
            "name": "apache-webdav", "type": "webdav",
            "config": {"url": "https://dav.example.test", "username": "u", "password": "p", "directory": "backup"},
        })
        row = backup.get_destination_row(dest["id"])
        head = mock.Mock(status_code=200, headers={"Transfer-Encoding": "chunked"})
        rng = mock.Mock(status_code=200, headers={"Transfer-Encoding": "chunked"})
        rng.close = mock.Mock()
        prop = mock.Mock(status_code=207, content=(
            b'<?xml version="1.0" encoding="utf-8"?>'
            b'<D:multistatus xmlns:D="DAV:" xmlns:lp1="DAV:"><D:response><D:propstat><D:prop>'
            b'<lp1:getcontentlength>71471</lp1:getcontentlength>'
            b'</D:prop></D:propstat></D:response></D:multistatus>'
        ))
        prop.close = mock.Mock()
        with mock.patch.object(destinations.requests, "head", return_value=head), \
             mock.patch.object(destinations.requests, "get", return_value=rng), \
             mock.patch.object(destinations.requests, "request", return_value=prop) as req_mock:
            self.assertTrue(backup.verify_remote_upload(row, "x.enc", "https://dav.example.test/backup/x.enc", 71471))
        self.assertEqual(req_mock.call_args.args[0], "PROPFIND")
        self.assertEqual(req_mock.call_args.kwargs["headers"].get("Depth"), "0")
        self.assertEqual(req_mock.call_args.kwargs["headers"].get("Accept-Encoding"), "identity")

    def test_notify_config_public_mask_and_email_send(self):
        pub = backup.save_notify_config({
            "enabled": True, "notify_success": False, "smtp_host": "smtp.example.test",
            "smtp_port": 587, "smtp_security": "starttls", "smtp_username": "u",
            "smtp_password": "smtp-secret", "smtp_from": "vw@example.test",
            "smtp_to": "a@example.test, b@example.test", "webhook_url": "",
        })
        self.assertTrue(pub["has_smtp_password"])
        self.assertNotIn("smtp_password", pub)
        with backup._db() as c:
            stored = c.execute("SELECT smtp_password FROM notify_config WHERE id=1").fetchone()[0]
        self.assertIn("enc:v2:", stored)
        self.assertNotIn("smtp-secret", stored)

        sent = {}

        class FakeSMTP:
            def __init__(self, host, port, timeout=None):
                sent["host"] = host
                sent["port"] = port
            def starttls(self, context=None):
                sent["tls"] = True
            def login(self, u, p):
                sent["login"] = (u, p)
            def send_message(self, msg):
                sent["to"] = msg["To"]
                sent["subject"] = msg["Subject"]
            def quit(self):
                pass

        with mock.patch.object(smtplib, "SMTP", FakeSMTP):
            res = backup.send_backup_notification("subject", "body", force=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["sent"], 1)
        self.assertEqual(sent["host"], "smtp.example.test")
        self.assertEqual(sent["login"], ("u", "smtp-secret"))
        self.assertIn("a@example.test", sent["to"])

    def test_notify_multiple_recipients_support_chinese_separators(self):
        pub = backup.save_notify_config({
            "enabled": True, "notify_success": False, "smtp_host": "smtp.example.test",
            "smtp_port": 587, "smtp_security": "starttls", "smtp_username": "u",
            "smtp_password": "smtp-secret", "smtp_from": "vw@example.test",
            "smtp_to": "a@example.test，b@example.test；c@example.test", "webhook_url": "",
        })
        self.assertEqual(pub["smtp_to"], "a@example.test, b@example.test, c@example.test")
        sent = {}

        class FakeSMTP:
            def __init__(self, host, port, timeout=None):
                pass
            def starttls(self, context=None):
                pass
            def login(self, u, p):
                pass
            def send_message(self, msg):
                sent["to"] = msg["To"]
            def quit(self):
                pass

        with mock.patch.object(smtplib, "SMTP", FakeSMTP):
            res = backup.send_backup_notification("subject", "body", force=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(sent["to"], "a@example.test, b@example.test, c@example.test")

    def test_notify_system_smtp_reuse_without_storing_password(self):
        from backup_core import notify as notify_mod
        old = notify_mod._system_smtp_resolver
        backup.set_system_smtp_resolver(lambda: {
            "smtp_host": "smtp.system.test", "smtp_port": 465,
            "smtp_security": "force_tls", "smtp_username": "sysuser",
            "smtp_password": "system-secret", "smtp_from": "sys@example.test",
        })
        self.addCleanup(backup.set_system_smtp_resolver, old)
        pub = backup.save_notify_config({
            "enabled": True, "notify_success": False, "smtp_source": "system",
            "smtp_to": "ops@example.test", "webhook_url": "",
        })
        self.assertEqual(pub["smtp_source"], "system")
        self.assertTrue(pub["system_smtp"]["available"])
        self.assertEqual(pub["system_smtp"]["host"], "smtp.system.test")
        self.assertEqual(pub["system_smtp"]["port"], 465)
        self.assertEqual(pub["system_smtp"]["security"], "ssl")
        self.assertNotIn("smtp_password", pub)
        self.assertNotIn("system-secret", str(pub))
        with backup._db() as c:
            row = c.execute("SELECT smtp_host, smtp_password FROM notify_config WHERE id=1").fetchone()
        self.assertEqual(row["smtp_host"], "")
        self.assertEqual(row["smtp_password"], "")

        sent = {}

        class FakeSMTPSSL:
            def __init__(self, host, port, timeout=None, context=None):
                sent["host"] = host
                sent["port"] = port
            def login(self, u, p):
                sent["login"] = (u, p)
            def send_message(self, msg):
                sent["to"] = msg["To"]
            def quit(self):
                pass

        with mock.patch.object(smtplib, "SMTP_SSL", FakeSMTPSSL):
            res = backup.send_backup_notification("subject", "body", force=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["sent"], 1)
        self.assertEqual(sent["host"], "smtp.system.test")
        self.assertEqual(sent["port"], 465)
        self.assertEqual(sent["login"], ("sysuser", "system-secret"))
        self.assertIn("ops@example.test", sent["to"])

    def test_notify_system_missing_keeps_webhook_working(self):
        from backup_core import notify as notify_mod
        old = notify_mod._system_smtp_resolver
        backup.set_system_smtp_resolver(lambda: {})
        self.addCleanup(backup.set_system_smtp_resolver, old)
        backup.save_notify_config({
            "enabled": True, "smtp_source": "system", "smtp_to": "ops@example.test",
            "webhook_url": "https://hook.example.test/x",
        })
        with mock.patch.object(requests, "post") as post:
            post.return_value = mock.Mock(status_code=204)
            res = backup.send_backup_notification("s", "b", force=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["sent"], 1)
        self.assertTrue(any("系统 SMTP 未配置" in e for e in res["errors"]))
        post.assert_called_once()

    def test_notify_webhook_and_invalid_config(self):
        backup.save_notify_config({"webhook_url": "https://hook.example.test/x", "enabled": True})
        with mock.patch.object(requests, "post") as post:
            post.return_value = mock.Mock(status_code=204)
            res = backup.send_backup_notification("s", "b", force=True)
        self.assertTrue(res["ok"])
        post.assert_called_once()
        with self.assertRaises(backup.BackupError):
            backup.save_notify_config({"webhook_url": "ftp://bad"})
        with self.assertRaises(backup.BackupError):
            backup.save_notify_config({"smtp_host": "smtp.x.test", "smtp_to": "not-an-email"})

    def test_scheduler_lease_and_claim_cas(self):
        self.assertTrue(backup._acquire_scheduler_lease("owner-a", ttl=60))
        self.assertFalse(backup._acquire_scheduler_lease("owner-b", ttl=60))
        self.assertTrue(backup._renew_scheduler_lease("owner-a", ttl=60))
        with backup._db() as c:
            c.execute("UPDATE scheduler_leases SET expires_at=? WHERE name='scheduler'", (time.time() - 5,))
        self.assertTrue(backup._acquire_scheduler_lease("owner-b", ttl=60))
        backup._release_scheduler_lease("owner-b")
        self.assertTrue(backup._acquire_scheduler_lease("owner-a", ttl=60))

        dest = backup.save_destination({"name": "L", "type": "local", "config": {"directory": os.path.join(backup_base.LOCAL_ROOT, "s")}})
        past = backup._iso(backup._now() - timedelta(hours=3))
        with backup._db() as c:
            cur = c.execute(
                "INSERT INTO plans (name, enabled, backup_type, frequency, time_of_day, weekday, interval_hours, encrypt, targets_json, retain_count, retain_days, next_run_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("p", 1, "db", "daily", "03:30", 0, 24, 0, "[" + str(dest["id"]) + "]", 14, 0, past, backup._iso(backup._now()), backup._iso(backup._now())),
            )
            pid = cur.lastrowid
        self.assertTrue(backup._claim_due_plan(pid, past))
        self.assertFalse(backup._claim_due_plan(pid, past))

    def test_scheduled_run_backup_records_history(self):
        src_db = os.path.join(self.tmp, "vw.sqlite3")
        with sqlite3.connect(src_db) as c:
            c.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
            c.execute("CREATE TABLE ciphers (id TEXT PRIMARY KEY)")
        dest_dir = os.path.join(backup_base.LOCAL_ROOT, "store")
        dest = backup.save_destination({
            "name": "L", "type": "local", "config": {"directory": dest_dir},
        })
        now_s = backup._iso(backup._now())
        with backup._db() as c:
            cur = c.execute(
                "INSERT INTO plans (name, enabled, backup_type, frequency, time_of_day, weekday, interval_hours, encrypt, targets_json, retain_count, retain_days, next_run_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("auto", 1, "db", "daily", "03:30", 0, 24, 0, "[" + str(dest["id"]) + "]", 14, 0, now_s, now_s, now_s),
            )
            pid = cur.lastrowid
        from backup_core import plans as backup_plans
        with mock.patch.object(backup_base, "DB_PATH", src_db), \
             mock.patch.object(backup_plans, "notify_backup_result"):
            run = backup.run_backup({"plan_id": pid, "trigger": "schedule"})
        self.assertEqual(run["trigger"], "schedule")
        self.assertEqual(run["status"], "success")
        self.assertTrue(any(r["id"] == run["id"] for r in backup.list_runs()))
        plan = backup.get_plan_row(pid)
        self.assertTrue(plan["last_run_at"])
        self.assertTrue(os.path.exists(os.path.join(dest_dir, run["file_name"])))

    def test_chunk_upload_session_assembles_and_cleans(self):
        data = b"a" * (1024 * 1024) + b"tail"
        with mock.patch.object(backup_base, "UPLOAD_CHUNK_BYTES", 1024 * 1024):
            sess = backup.create_upload_session({"file_name": "b.sqlite3", "total_size": len(data)})
            self.assertEqual(sess["total_chunks"], 2)
            # 非末尾分块必须满块
            with self.assertRaises(backup.BackupError):
                backup.save_upload_chunk(sess["id"], 0, b"short")
            backup.save_upload_chunk(sess["id"], 0, data[:1024 * 1024])
            st = backup.get_upload_session(sess["id"])
            self.assertEqual(st["uploaded_chunks"], [0])
            backup.save_upload_chunk(sess["id"], 1, data[1024 * 1024:])
            captured = {}
            def fake_stage(path, name, passphrase=""):
                with open(path, "rb") as f:
                    captured["bytes"] = f.read()
                captured["name"] = name
                captured["pass"] = passphrase
                return {"id": 1, "kind": "db"}
            with mock.patch.object(restore, "stage_upload_restore", side_effect=fake_stage):
                res = backup.complete_upload_session(sess["id"], "pw")
            self.assertEqual(res["id"], 1)
            self.assertEqual(captured["bytes"], data)
            self.assertEqual(captured["name"], "b.sqlite3")
            self.assertEqual(captured["pass"], "pw")
            self.assertFalse(os.path.exists(os.path.join(backup._chunk_root(), sess["id"])))
            with self.assertRaises(backup.BackupError):
                backup.get_upload_session(sess["id"])

    def test_cleanup_stale_upload_sessions_removes_old_chunks_and_tmp(self):
        stale = backup.create_upload_session({"file_name": "stale.sqlite3", "total_size": 4})
        fresh = backup.create_upload_session({"file_name": "fresh.sqlite3", "total_size": 4})
        self.addCleanup(backup.abort_upload_session, fresh["id"])
        stale_dir = os.path.join(backup._chunk_root(), stale["id"])
        old = time.time() - 48 * 3600
        os.utime(stale_dir, (old, old))
        with backup_base._db() as c:
            c.execute("UPDATE upload_sessions SET updated_at=? WHERE id=?", ("2000-01-01T00:00:00+08:00", stale["id"]))
        tmp_root = os.path.join(backup_base.BACKUP_DATA_DIR, "tmp")
        old_file = os.path.join(tmp_root, "leftover.backup")
        with open(old_file, "wb") as f:
            f.write(b"x")
        os.utime(old_file, (old, old))
        old_dir = os.path.join(tmp_root, "restore-leftover")
        os.makedirs(old_dir, exist_ok=True)
        os.utime(old_dir, (old, old))
        restore._cleanup_stale_upload_sessions()
        self.assertFalse(os.path.exists(stale_dir))
        self.assertTrue(os.path.isdir(os.path.join(backup._chunk_root(), fresh["id"])))
        self.assertFalse(os.path.exists(old_file))
        self.assertFalse(os.path.exists(old_dir))
        with self.assertRaises(backup.BackupError):
            backup.get_upload_session(stale["id"])
        self.assertEqual(backup.get_upload_session(fresh["id"])["id"], fresh["id"])

    def test_daily_maintenance_runs_once_per_day(self):
        orig = scheduler._last_maintenance_date
        scheduler._last_maintenance_date = None
        self.addCleanup(setattr, scheduler, "_last_maintenance_date", orig)
        with mock.patch.object(security, "run_maintenance", return_value={"audit_deleted": 0}) as rm, \
             mock.patch.object(restore, "_cleanup_stale_upload_sessions") as cu:
            scheduler._maybe_run_daily_maintenance()
            scheduler._maybe_run_daily_maintenance()
        self.assertEqual(rm.call_count, 1)
        self.assertEqual(cu.call_count, 1)


class AppRound2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-app2-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._orig_admin_db = security.ADMIN_DB
        self._orig_cleanup = security._cleanup_at
        self._orig_backup = (
            backup_base.BACKUP_DATA_DIR, backup_base.CONFIG_DB, backup_base.RESTORE_DIR,
            backup_base.LOCAL_ROOT, backup_base.CONFIG_KEY_FILE, backup_base.KEY_FILE,
        )
        self._orig_admin_cleanup = None
        backup_base.CONFIG_KEY_FILE = os.path.join(self.tmp, "bdata", "backup-config.key")
        backup_base.KEY_FILE = os.path.join(self.tmp, "bdata", "backup.key")
        security.ADMIN_DB = os.path.join(self.tmp, "admin.sqlite3")
        security._cleanup_at = 0.0
        backup_base.BACKUP_DATA_DIR = os.path.join(self.tmp, "bdata")
        backup_base.CONFIG_DB = os.path.join(backup_base.BACKUP_DATA_DIR, "backups.sqlite3")
        backup_base.RESTORE_DIR = os.path.join(backup_base.BACKUP_DATA_DIR, "restore")
        backup_base.LOCAL_ROOT = os.path.join(self.tmp, "backups")
        os.makedirs(backup_base.BACKUP_DATA_DIR, exist_ok=True)
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def tearDown(self):
        security.ADMIN_DB = self._orig_admin_db
        security._cleanup_at = self._orig_cleanup
        (backup_base.BACKUP_DATA_DIR, backup_base.CONFIG_DB, backup_base.RESTORE_DIR,
         backup_base.LOCAL_ROOT, backup_base.CONFIG_KEY_FILE, backup_base.KEY_FILE) = self._orig_backup

    def _login(self, client=None):
        c = client or self.client
        with mock.patch.object(app_module, "_master_password_hash", return_value="pw-hash"), \
             mock.patch.object(app_module, "verify_login_hash", return_value=("ok", [])):
            r = c.post("/vw-admin/api/login", json={"email": app_module.ADMIN_EMAIL, "password": "pw"},
                       headers={"CF-Connecting-IP": "203.0.113.60"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))

    def test_2fa_challenge_does_not_echo_password_and_is_single_use(self):
        with mock.patch.object(app_module, "_master_password_hash", return_value="pw-hash"), \
             mock.patch.object(app_module, "verify_login_hash", return_value=("2fa", ["0"])):
            r = self.client.post("/vw-admin/api/login", json={"email": app_module.ADMIN_EMAIL, "password": "pw"},
                                 headers={"CF-Connecting-IP": "203.0.113.61"})
        data = r.get_json()
        self.assertTrue(data["need_2fa"])
        self.assertTrue(data.get("challenge"))
        self.assertNotIn("password", data)
        self.assertNotIn("pw", str(data.values()))
        cid = data["challenge"]

        with mock.patch.object(app_module, "verify_login_hash", return_value=("2fa", ["0"])) as v:
            r = self.client.post("/vw-admin/api/login/2fa", json={"challenge": cid, "code": "111111"},
                                 headers={"CF-Connecting-IP": "203.0.113.61"})
            self.assertEqual(r.status_code, 401)
            self.assertEqual(v.call_args.kwargs["totp"], "111111")
        with mock.patch.object(app_module, "verify_login_hash", side_effect=lambda e, h, totp=None: ("ok", []) if totp == "123456" else ("2fa", ["0"])):
            r = self.client.post("/vw-admin/api/login/2fa", json={"challenge": cid, "code": "123456"},
                                 headers={"CF-Connecting-IP": "203.0.113.61"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertTrue(r.get_json()["ok"])
        self.assertIsNone(security.get_challenge(cid))

    def test_console_page_renders_external_assets_and_brand(self):
        self._login()
        r = self.client.get("/vw-admin/")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn('data-brand=', html)
        self.assertIn('data-base="/vw-admin"', html)
        self.assertIn('console.js?v=', html)
        self.assertNotIn('<script>', html)
        self.assertNotIn('window.VW_BASE', html)

    def test_audit_endpoint_and_headers(self):
        r = self.client.get("/vw-admin/login")
        self.assertEqual(r.status_code, 200)
        csp = r.headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'self'", csp)
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertNotIn("<script>", r.get_data(as_text=True))
        self._login()
        r = self.client.get("/vw-admin/api/audit?limit=10")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(data["total"], 1)
        self.assertTrue(any(row["action"] == "auth.login" for row in data["rows"]))

    def test_admin_origin_protection(self):
        self._login()
        with mock.patch.object(app_module, "_proxy_admin") as proxy:
            proxy.return_value = app_module.Response("ok", status=200)
            r = self.client.post("/admin/test", data="x", headers={"Origin": "https://evil.example"})
            self.assertEqual(r.status_code, 403)
            proxy.assert_not_called()
            r = self.client.post("/admin/test", data="x",
                                 headers={"Origin": "http://localhost"})
            self.assertEqual(r.status_code, 200)
            proxy.assert_called_once()

    def test_chunk_import_api_and_notify_api(self):
        self._login()
        r = self.client.post("/vw-admin/api/backups/import/chunk/init",
                             json={"file_name": "x.sqlite3", "total_size": 4},
                             headers={"X-VW-Admin": "1"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        sid = r.get_json()["id"]
        r = self.client.post(f"/vw-admin/api/backups/import/chunk/{sid}/0", data=b"abcd",
                             headers={"X-VW-Admin": "1", "Content-Type": "application/octet-stream"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        with mock.patch.object(restore, "stage_upload_restore", return_value={"id": 9, "file_name": "x.sqlite3", "kind": "db", "status": "pending"}):
            r = self.client.post(f"/vw-admin/api/backups/import/chunk/{sid}/complete",
                                 json={"passphrase": ""}, headers={"X-VW-Admin": "1"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertEqual(r.get_json()["restore"]["id"], 9)

        r = self.client.post("/vw-admin/api/backups/notify",
                             json={"enabled": True, "webhook_url": "https://hook.example.test/x"},
                             headers={"X-VW-Admin": "1"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        got = self.client.get("/vw-admin/api/backups/notify").get_json()["config"]
        self.assertEqual(got["webhook_url"], "https://hook.example.test/x")

    def test_origin_rejects_missing_header_for_admin_write(self):
        self._login()
        with mock.patch.object(app_module, "_proxy_admin") as proxy:
            proxy.return_value = app_module.Response("ok", status=200)
            r = self.client.post("/admin/test", data="x")
        self.assertEqual(r.status_code, 403)
        proxy.assert_not_called()


if __name__ == "__main__":
    unittest.main()