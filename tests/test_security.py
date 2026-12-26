import os
import shutil
import tempfile
import unittest

from tests import testutil  # noqa: F401
import security


class SecurityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-security-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._orig_db = security.ADMIN_DB
        self._orig_now = security._now
        self._orig_cleanup = security._cleanup_at
        security.ADMIN_DB = os.path.join(self.tmp, "admin.sqlite3")
        security._cleanup_at = 0.0
        self.now = 1_000_000.0
        security._now = lambda: self.now

    def tearDown(self):
        security.ADMIN_DB = self._orig_db
        security._now = self._orig_now
        security._cleanup_at = self._orig_cleanup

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


if __name__ == "__main__":
    unittest.main()