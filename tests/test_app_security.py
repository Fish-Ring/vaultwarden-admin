import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests import testutil  # noqa: F401
import backup
from backup_core import base as backup_base
import security
import app as app_module


class AppSecurityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-app-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._orig_db = security.ADMIN_DB
        self._orig_cleanup = security._cleanup_at
        security.ADMIN_DB = os.path.join(self.tmp, "admin.sqlite3")
        security._cleanup_at = 0.0
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def tearDown(self):
        security.ADMIN_DB = self._orig_db
        security._cleanup_at = self._orig_cleanup

    def _login(self, client=None):
        c = client or self.client
        with mock.patch.object(app_module, "_master_password_hash", return_value="unit-test-pw-hash"), \
             mock.patch.object(app_module, "verify_login_hash", return_value=("ok", [])):
            r = c.post(
                "/vw-admin/api/login",
                json={"email": app_module.ADMIN_EMAIL, "password": "test-password"},
                headers={"CF-Connecting-IP": "203.0.113.50"},
            )
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertTrue(r.get_json()["ok"])
        return r

    def test_login_creates_server_side_session_and_logout_revokes_it(self):
        self._login()
        r = self.client.get("/vw-admin/api/me")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["email"], app_module.ADMIN_EMAIL)

        old_cookie = self.client.get_cookie("vwa_sess").value
        r = self.client.post("/vw-admin/api/logout", json={}, headers={"X-VW-Admin": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/vw-admin/api/me").status_code, 401)

        # 已吊销的旧 Cookie 即使重新提交也不能再通过
        c2 = app_module.app.test_client()
        c2.set_cookie("vwa_sess", old_cookie)
        self.assertEqual(c2.get("/vw-admin/api/me").status_code, 401)

    def test_logout_all_revokes_other_devices(self):
        c1 = app_module.app.test_client()
        c2 = app_module.app.test_client()
        self._login(c1)
        self._login(c2)
        self.assertEqual(c1.get("/vw-admin/api/me").status_code, 200)
        self.assertEqual(c2.get("/vw-admin/api/me").status_code, 200)

        r = c1.post("/vw-admin/api/logout-all", json={}, headers={"X-VW-Admin": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c1.get("/vw-admin/api/me").status_code, 401)
        self.assertEqual(c2.get("/vw-admin/api/me").status_code, 401)

    def test_account_soft_delay_returns_429_after_repeated_failures(self):
        headers = {"CF-Connecting-IP": "203.0.113.51"}
        with mock.patch.object(app_module, "_master_password_hash", return_value="unit-test-pw-hash"), \
             mock.patch.object(app_module, "verify_login_hash", return_value=("bad", [])):
            for _ in range(3):
                r = self.client.post(
                    "/vw-admin/api/login",
                    json={"email": app_module.ADMIN_EMAIL, "password": "wrong"},
                    headers=headers,
                )
                self.assertEqual(r.status_code, 401)
            r = self.client.post(
                "/vw-admin/api/login",
                json={"email": app_module.ADMIN_EMAIL, "password": "wrong"},
                headers=headers,
            )
        self.assertEqual(r.status_code, 429)
        self.assertGreaterEqual(r.get_json()["retry_after"], 1)
        self.assertIn("Retry-After", r.headers)

    def test_admin_email_allowlist_supports_multiple_accounts(self):
        second = "second-admin@example.test"
        with mock.patch.object(app_module, "ADMIN_EMAILS", {app_module.ADMIN_EMAIL, second}), \
             mock.patch.object(app_module, "_master_password_hash", return_value="unit-test-pw-hash"), \
             mock.patch.object(app_module, "verify_login_hash", return_value=("ok", [])):
            r = self.client.post(
                "/vw-admin/api/login",
                json={"email": second, "password": "test-password"},
                headers={"CF-Connecting-IP": "203.0.113.52"},
            )
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertTrue(r.get_json()["ok"])
            me = self.client.get("/vw-admin/api/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.get_json()["email"], second)

    def test_export_recovery_key_requires_session(self):
        self.assertEqual(self.client.get("/vw-admin/api/backups/encryption/export").status_code, 401)
        self._login()
        orig_key_file = backup_base.KEY_FILE
        backup_base.KEY_FILE = os.path.join(self.tmp, "backup.key")
        self.addCleanup(setattr, backup, "KEY_FILE", orig_key_file)
        with open(backup_base.KEY_FILE, "w", encoding="utf-8") as f:
            f.write("test-recovery-key-123456")
        r = self.client.get("/vw-admin/api/backups/encryption/export")
        self.assertEqual(r.status_code, 200)
        self.assertIn("test-recovery-key-123456", r.get_data(as_text=True))
        self.assertIn("attachment", r.headers.get("Content-Disposition", ""))
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")

    def test_write_api_requires_custom_header(self):
        self._login()
        r = self.client.post("/vw-admin/api/logout", json={})
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()