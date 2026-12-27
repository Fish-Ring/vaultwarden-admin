import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests import testutil  # noqa: F401
import app as app_module
import security

PRIMARY = "admin@example.test"
SECOND = "second-admin@example.test"
REGULAR = "user@example.test"
PRIMARY_ID = "11111111-1111-1111-1111-111111111111"
REGULAR_ID = "22222222-2222-2222-2222-222222222222"
ORG_ID = "33333333-3333-3333-3333-333333333333"


class _FakeResp:
    def __init__(self, status=200, body=None, text=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else ("" if body is None else "{}")

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class MultiAdminPermissionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-multi-admin-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._orig_db = security.ADMIN_DB
        self._orig_cleanup = security._cleanup_at
        security.ADMIN_DB = os.path.join(self.tmp, "admin.sqlite3")
        security._cleanup_at = 0.0
        self.addCleanup(setattr, security, "ADMIN_DB", self._orig_db)
        self.addCleanup(setattr, security, "_cleanup_at", self._orig_cleanup)

        for patcher in (
            mock.patch.object(app_module, "ADMIN_EMAILS", {PRIMARY, SECOND}),
            mock.patch.object(app_module, "PRIMARY_ADMIN_EMAIL", PRIMARY),
            mock.patch.object(app_module, "ADMIN_EMAIL", PRIMARY),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        app_module.app.config["TESTING"] = True

    def _login_as(self, email, ip="203.0.113.70"):
        c = app_module.app.test_client()
        with mock.patch.object(app_module, "_master_password_hash", return_value="pw-hash"), \
             mock.patch.object(app_module, "verify_login_hash", return_value=("ok", [])):
            r = c.post(
                "/vw-admin/api/login",
                json={"email": email, "password": "test-password"},
                headers={"CF-Connecting-IP": ip},
            )
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        return c

    def _users(self):
        return [
            {
                "id": PRIMARY_ID, "email": PRIMARY, "name": "Primary",
                "emailVerified": True, "twoFactorEnabled": True, "userEnabled": True,
                "premium": True,
            },
            {
                "id": REGULAR_ID, "email": REGULAR, "name": "Regular",
                "emailVerified": True, "twoFactorEnabled": False, "userEnabled": True,
                "premium": False,
            },
        ]

    def _fake_admin_raw(self, calls, users=None):
        users = self._users() if users is None else users

        def fake(method, path, payload=None, retry=True):
            calls.append((method, path, payload))
            if method == "GET" and path == "/admin/users":
                return _FakeResp(200, users)
            if method == "GET" and path == "/admin/users/overview":
                return _FakeResp(200, text="")
            return _FakeResp(200, {})

        return fake

    def test_env_order_assigns_primary_and_ordinary_roles(self):
        self.assertEqual(app_module.admin_role(PRIMARY), "primary")
        self.assertEqual(app_module.admin_role(SECOND), "admin")
        self.assertEqual(app_module.admin_role(REGULAR), "")

        primary = self._login_as(PRIMARY)
        self.assertEqual(primary.get("/vw-admin/api/me").get_json()["role"], "primary")
        ordinary = self._login_as(SECOND, "203.0.113.71")
        me = ordinary.get("/vw-admin/api/me").get_json()
        self.assertEqual(me["role"], "admin")
        self.assertEqual(me["email"], SECOND)

    def test_ordinary_admin_is_blocked_from_primary_only_capabilities(self):
        c = self._login_as(SECOND)
        h = {"X-VW-Admin": "1"}
        with mock.patch.object(app_module, "_admin_raw") as admin_raw, \
             mock.patch.object(app_module, "_proxy_admin") as proxy, \
             mock.patch.object(app_module.backups, "get_backup_key", return_value=None):
            # 禁止删除用户 / 组织 / 备份历史
            self.assertEqual(c.post(f"/vw-admin/api/users/{REGULAR_ID}/delete", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post(f"/vw-admin/api/orgs/{ORG_ID}/delete", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/backups/runs/1/delete", json={}, headers=h).status_code, 403)
            # 禁止修改加密策略、生成/查看/导出恢复密钥
            self.assertEqual(c.post("/vw-admin/api/backups/encryption", json={"passphrase": "new-passphrase"}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/backups/encryption/generate", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/backups/encryption/reveal", json={}, headers=h).status_code, 403)
            self.assertEqual(c.get("/vw-admin/api/backups/encryption/export").status_code, 403)
            # 可查看加密是否开启（仅布尔状态）
            r = c.get("/vw-admin/api/backups/encryption")
            self.assertEqual(r.status_code, 200)
            self.assertIs(r.get_json()["configured"], False)
            # 官方 /admin/* 兼容入口不可访问，根路径仍跳回自建后台
            self.assertEqual(c.get("/admin/config").status_code, 403)
            self.assertEqual(c.post("/admin/test", data="x", headers={"Origin": "http://localhost"}).status_code, 403)
            self.assertEqual(c.get("/admin").status_code, 302)
            proxy.assert_not_called()
            admin_raw.assert_not_called()

    def test_ordinary_admin_can_use_settings_and_backup_operations(self):
        c = self._login_as(SECOND)
        h = {"X-VW-Admin": "1"}
        with mock.patch.object(app_module.backups, "save_destination", return_value={"id": 7, "name": "d1"}) as save_dest, \
             mock.patch.object(app_module.backups, "run_backup", return_value={"id": 9, "backup_type": "full", "status": "success"}) as run_backup:
            r = c.post("/vw-admin/api/backups/destinations", json={"name": "d1", "type": "local", "config": {"directory": "/backups"}}, headers=h)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertEqual(r.get_json()["destination"]["id"], 7)
            save_dest.assert_called_once()

            r = c.post("/vw-admin/api/backups/run", json={"backup_type": "full", "targets": [7]}, headers=h)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertEqual(r.get_json()["run"]["id"], 9)
            run_backup.assert_called_once()

        with mock.patch.object(app_module, "_admin_raw", return_value=_FakeResp(200, {})) as admin_raw:
            r = c.post("/vw-admin/api/settings/reset", json={"confirm": "DELETE"}, headers=h)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            admin_raw.assert_called_once_with("POST", "/admin/config/delete", {})

    def test_ordinary_admin_cannot_touch_primary_account(self):
        c = self._login_as(SECOND)
        h = {"X-VW-Admin": "1"}
        calls = []
        with mock.patch.object(app_module, "_admin_raw", side_effect=self._fake_admin_raw(calls)):
            r = c.post(f"/vw-admin/api/users/{PRIMARY_ID}/disable", json={}, headers=h)
            self.assertEqual(r.status_code, 403)
            self.assertNotIn(("POST", f"/admin/users/{PRIMARY_ID}/disable", {}), calls)

            r = c.post(
                "/vw-admin/api/users/org-type",
                json={"user_uuid": PRIMARY_ID, "org_uuid": ORG_ID, "user_type": "1"},
                headers=h,
            )
            self.assertEqual(r.status_code, 403)
            self.assertNotIn(("POST", "/admin/users/org_type", {
                "user_uuid": PRIMARY_ID, "org_uuid": ORG_ID, "user_type": "1",
            }), calls)

            r = c.post(f"/vw-admin/api/users/{REGULAR_ID}/disable", json={}, headers=h)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertIn(("POST", f"/admin/users/{REGULAR_ID}/disable", {}), calls)

    def test_ordinary_user_list_hides_delete_and_primary_actions(self):
        c = self._login_as(SECOND)
        calls = []
        with mock.patch.object(app_module, "_admin_raw", side_effect=self._fake_admin_raw(calls)):
            r = c.get("/vw-admin/api/users")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        users = {u["email"]: u for u in r.get_json()["users"]}
        self.assertEqual(users[PRIMARY]["admin_role"], "primary")
        self.assertTrue(users[PRIMARY]["protected"])
        self.assertEqual(users[PRIMARY]["actions"], [])
        self.assertEqual(users[REGULAR]["admin_role"], "")
        self.assertFalse(users[REGULAR]["protected"])
        self.assertNotIn("delete", users[REGULAR]["actions"])
        self.assertIn("disable", users[REGULAR]["actions"])

    def test_primary_admin_keeps_full_actions_but_cannot_delete_self(self):
        c = self._login_as(PRIMARY)
        h = {"X-VW-Admin": "1"}
        calls = []
        with mock.patch.object(app_module, "_admin_raw", side_effect=self._fake_admin_raw(calls)):
            r = c.get("/vw-admin/api/users")
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            users = {u["email"]: u for u in r.get_json()["users"]}
            self.assertEqual(users[PRIMARY]["admin_role"], "primary")
            self.assertFalse(users[PRIMARY]["protected"])
            self.assertNotIn("delete", users[PRIMARY]["actions"])
            self.assertEqual(users[REGULAR]["admin_role"], "")
            self.assertIn("delete", users[REGULAR]["actions"])

            before = len(calls)
            r = c.post(f"/vw-admin/api/users/{PRIMARY_ID}/delete", json={}, headers=h)
            self.assertEqual(r.status_code, 403)
            self.assertNotIn(("POST", f"/admin/users/{PRIMARY_ID}/delete", {}), calls[before:])

            r = c.post(f"/vw-admin/api/users/{REGULAR_ID}/delete", json={}, headers=h)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertIn(("POST", f"/admin/users/{REGULAR_ID}/delete", {}), calls[before:])

    def test_primary_admin_can_still_use_official_proxy(self):
        c = self._login_as(PRIMARY)
        with mock.patch.object(app_module, "_proxy_admin", return_value=app_module.Response("ok", status=200)) as proxy:
            r = c.get("/admin/config")
        self.assertEqual(r.status_code, 200)
        proxy.assert_called_once_with("config")


if __name__ == "__main__":
    unittest.main()