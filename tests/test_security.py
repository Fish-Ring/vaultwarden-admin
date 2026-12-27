import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests import testutil  # noqa: F401
import security


class SecurityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-security-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._orig_db = security.ADMIN_DB
        self._orig_now = security._now
        self._orig_cleanup = security._cleanup_at
        self._orig_audit_cfg = (
            security.AUDIT_RETENTION_DAYS, security.AUDIT_MAX_ROWS,
            security.AUDIT_EXPORT_BEFORE_PRUNE, security.AUDIT_EXPORT_KEEP_DAYS,
        )
        security.ADMIN_DB = os.path.join(self.tmp, "admin.sqlite3")
        security._cleanup_at = 0.0
        self.now = 1_000_000.0
        security._now = lambda: self.now

    def tearDown(self):
        security.ADMIN_DB = self._orig_db
        security._now = self._orig_now
        security._cleanup_at = self._orig_cleanup
        (security.AUDIT_RETENTION_DAYS, security.AUDIT_MAX_ROWS,
         security.AUDIT_EXPORT_BEFORE_PRUNE, security.AUDIT_EXPORT_KEEP_DAYS) = self._orig_audit_cfg

    def test_sessions_create_validate_revoke_all_and_expire(self):
        sid = security.create_session("Admin@Example.Test", 100, ip="203.0.113.1", user_agent="ua")
        row = security.validate_session(sid, "admin@example.test")
        self.assertIsNotNone(row)
        self.assertEqual(row["email"], "admin@example.test")
        self.assertIsNone(security.validate_session(sid, "other@example.test"))

        self.now += 101
        self.assertIsNone(security.validate_session(sid, "admin@example.test"))

        sid2 = security.create_session("admin@example.test", 3600)
        sid3 = security.create_session("admin@example.test", 3600)
        security.revoke_session(sid2)
        self.assertIsNone(security.validate_session(sid2))
        self.assertIsNotNone(security.validate_session(sid3))

        removed = security.revoke_all_sessions("ADMIN@example.test")
        self.assertEqual(removed, 1)
        self.assertIsNone(security.validate_session(sid3))

    def test_account_soft_delay_does_not_lock_permanently(self):
        ip, email = "203.0.113.9", "admin@example.test"
        for _ in range(3):
            security.record_failure(ip, email)
            self.now += 0.05
        # 账号桶第 4 次触发渐进延迟
        self.assertGreater(security.rate_check(ip, email), 0)
        self.now += 2
        self.assertEqual(security.rate_check(ip, email), 0)
        # 成功登录后清空
        security.clear_failures(ip, email)
        self.assertEqual(security.rate_check(ip, email), 0)

    def test_ip_bucket_hard_limit_and_window(self):
        email = "somebody@example.test"
        for _ in range(20):
            security.record_failure("198.51.100.7", email)
            self.now += 0.01
        wait = security.rate_check("198.51.100.7", "other@example.test")
        self.assertGreaterEqual(wait, 299)
        self.now += 301
        self.assertEqual(security.rate_check("198.51.100.7", "other@example.test"), 0)

    def test_clear_failures_is_scoped(self):
        security.record_failure("198.51.100.8", "a@example.test")
        security.record_failure("198.51.100.9", "b@example.test")
        security.clear_failures("198.51.100.8", "a@example.test")
        self.assertEqual(security.rate_check("198.51.100.8", "a@example.test"), 0)
        # 其他 IP 的失败计数仍保留（构造 20 次验证没有被误清）
        for _ in range(20):
            security.record_failure("198.51.100.9", "c@example.test")
            self.now += 0.01
        self.assertGreater(security.rate_check("198.51.100.9", "d@example.test"), 0)

    def test_audit_retention_prunes_on_write_and_exports_before_delete(self):
        security.AUDIT_RETENTION_DAYS = 180
        security.AUDIT_MAX_ROWS = 0
        security.AUDIT_EXPORT_BEFORE_PRUNE = True
        self.now = 1_000_123.0  # 故意不落在旧实现 int(now) % 50 == 0 的触发条件上
        security.add_audit("old@example.test", "audit.old")
        with security._db() as conn:
            conn.execute("UPDATE audit_logs SET ts = ? WHERE action = 'audit.old'", (self.now - 200 * 86400,))
        self.now += 11
        security.add_audit("new@example.test", "audit.new")
        rows = security.list_audit(limit=100)["rows"]
        self.assertEqual([r["action"] for r in rows], ["audit.new"])
        files = os.listdir(security._audit_export_dir())
        self.assertEqual(len(files), 1)
        export_path = os.path.join(security._audit_export_dir(), files[0])
        with open(export_path, "r", encoding="utf-8") as f:
            exported = [json.loads(line) for line in f if line.strip()]
        self.assertEqual(len(exported), 1)
        self.assertEqual(exported[0]["action"], "audit.old")
        self.assertIn("time", exported[0])
        if os.name == "posix":
            self.assertEqual(os.stat(export_path).st_mode & 0o777, 0o600)

    def test_audit_max_rows_cap_and_no_export_when_disabled(self):
        security.AUDIT_RETENTION_DAYS = 0
        security.AUDIT_MAX_ROWS = 3
        security.AUDIT_EXPORT_BEFORE_PRUNE = False
        self.now = 1_000_131.0
        for i in range(5):
            self.now += 1
            security.add_audit("admin@example.test", f"audit.{i}")
        rows = security.list_audit(limit=100)["rows"]
        self.assertEqual([r["action"] for r in rows], ["audit.4", "audit.3", "audit.2"])
        self.assertFalse(os.path.exists(security._audit_export_dir()))

    def test_run_maintenance_cleans_expired_challenge_and_old_exports(self):
        security.AUDIT_RETENTION_DAYS = 180
        security.AUDIT_MAX_ROWS = 0
        security.AUDIT_EXPORT_BEFORE_PRUNE = False
        self.now = 1_000_153.0
        cid = security.create_challenge("admin@example.test", "hash", ttl=30)
        security.add_audit("old@example.test", "audit.old")
        with security._db() as conn:
            conn.execute("UPDATE audit_logs SET ts = ? WHERE action = 'audit.old'", (self.now - 200 * 86400,))
        export_dir = security._audit_export_dir()
        os.makedirs(export_dir, exist_ok=True)
        old_export = os.path.join(export_dir, "audit-20200101.jsonl")
        with open(old_export, "w", encoding="utf-8") as f:
            f.write("{}\n")
        old_mtime = self.now - 40 * 86400
        os.utime(old_export, (old_mtime, old_mtime))
        res = security.run_maintenance(now=self.now + 60)
        self.assertGreaterEqual(res["audit_deleted"], 1)
        with security._db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM login_challenges WHERE id=?", (cid,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], 0)
        self.assertFalse(os.path.exists(old_export))

    def test_audit_insert_survives_export_failure(self):
        security.AUDIT_RETENTION_DAYS = 180
        security.AUDIT_MAX_ROWS = 0
        security.AUDIT_EXPORT_BEFORE_PRUNE = True
        self.now = 1_000_177.0
        security.add_audit("old@example.test", "audit.old")
        with security._db() as conn:
            conn.execute("UPDATE audit_logs SET ts = ? WHERE action = 'audit.old'", (self.now - 200 * 86400,))
        self.now += 7
        with mock.patch.object(security, "_export_audit_rows", side_effect=OSError("disk full")):
            security.add_audit("new@example.test", "audit.new")
        rows = security.list_audit(limit=100)["rows"]
        self.assertEqual([r["action"] for r in rows][:1], ["audit.new"])
        self.assertIn("audit.old", [r["action"] for r in rows])

    def test_audit_settings_custom_override_and_reset(self):
        security.AUDIT_RETENTION_DAYS = 180
        security.AUDIT_MAX_ROWS = 100000
        security.AUDIT_EXPORT_BEFORE_PRUNE = True
        security.AUDIT_EXPORT_KEEP_DAYS = 30
        default = security.get_audit_settings()
        self.assertFalse(default["customized"])
        self.assertEqual(default["retention_days"], 180)

        saved = security.save_audit_settings({
            "retention_days": 30, "max_rows": 3,
            "export_before_prune": False, "export_keep_days": 7,
        }, actor="admin@example.test")
        self.assertTrue(saved["customized"])
        self.assertEqual(saved["retention_days"], 30)
        self.assertEqual(saved["max_rows"], 3)
        self.assertFalse(saved["export_before_prune"])
        self.assertEqual(saved["export_keep_days"], 7)

        self.now = 1_000_201.0
        for i in range(5):
            self.now += 1
            security.add_audit("admin@example.test", f"custom.{i}")
        rows = security.list_audit(limit=100)["rows"]
        self.assertEqual([r["action"] for r in rows], ["custom.4", "custom.3", "custom.2"])
        self.assertFalse(os.path.exists(security._audit_export_dir()))

        reset = security.reset_audit_settings()
        self.assertFalse(reset["customized"])
        self.assertEqual(reset["retention_days"], 180)
        self.assertEqual(reset["max_rows"], 100000)
        self.assertTrue(reset["export_before_prune"])
        self.assertEqual(reset["export_keep_days"], 30)

    def test_audit_settings_validation(self):
        with self.assertRaises(ValueError):
            security.save_audit_settings({
                "retention_days": 0, "max_rows": 0,
                "export_before_prune": True, "export_keep_days": 30,
            })
        with self.assertRaises(ValueError):
            security.save_audit_settings({
                "retention_days": -1, "max_rows": 100,
                "export_before_prune": True, "export_keep_days": 30,
            })
        with self.assertRaises(ValueError):
            security.save_audit_settings({
                "retention_days": 30, "max_rows": 100,
                "export_before_prune": True, "export_keep_days": 0,
            })
        with self.assertRaises(ValueError):
            security.save_audit_settings({
                "retention_days": 30, "max_rows": 100,
                "export_before_prune": "maybe", "export_keep_days": 30,
            })
        # 保存失败不会留下自定义配置
        self.assertFalse(security.get_audit_settings()["customized"])


if __name__ == "__main__":
    unittest.main()