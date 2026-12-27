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

    def test_ordinary_admin_is_blocked_from_sensitive_backup_and_config(self):
        c = self._login_as(SECOND)
        h = {"X-VW-Admin": "1"}
        with mock.patch.object(app_module, "_admin_raw") as admin_raw, \
             mock.patch.object(app_module, "_proxy_admin") as proxy, \
             mock.patch.object(app_module.backups, "get_backup_key", return_value=None):
            # 禁止查看 / 下载备份、存储目标、计划、恢复、通知与加密配置
            for method, path in (
                ("get", "/vw-admin/api/backups/destinations"),
                ("post", "/vw-admin/api/backups/destinations/test"),
                ("get", "/vw-admin/api/backups/plans"),
                ("get", "/vw-admin/api/backups/restores"),
                ("get", "/vw-admin/api/backups/notify"),
                ("get", "/vw-admin/api/backups/encryption"),
                ("get", "/vw-admin/api/backups/runs/1/download"),
            ):
                r = c.post(path, json={}, headers=h) if method == "post" else c.get(path, headers=h)
                self.assertEqual(r.status_code, 403, f"{method} {path} -> {r.status_code}")
            for path in (
                "/vw-admin/api/backups/run",
                "/vw-admin/api/backups/import",
                "/vw-admin/api/backups/import/chunk/init",
                "/vw-admin/api/backups/notify/test",
                "/vw-admin/api/backups/restores/1/run",
            ):
                r = c.post(path, json={}, headers=h)
                self.assertEqual(r.status_code, 403, f"post {path} -> {r.status_code}")
            # 禁止删除用户 / 组织 / 备份历史，修改加密策略与恢复密钥
            self.assertEqual(c.post(f"/vw-admin/api/users/{REGULAR_ID}/delete", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post(f"/vw-admin/api/orgs/{ORG_ID}/delete", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/backups/runs/1/delete", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/backups/encryption", json={"passphrase": "new-passphrase"}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/backups/encryption/generate", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/backups/encryption/reveal", json={}, headers=h).status_code, 403)
            self.assertEqual(c.get("/vw-admin/api/backups/encryption/export").status_code, 403)
            # 禁止官方数据库备份和会泄露原始配置的诊断支持导出
            self.assertEqual(c.post("/vw-admin/api/settings/backup", json={}, headers=h).status_code, 403)
            self.assertEqual(c.get("/vw-admin/api/diagnostics/support").status_code, 403)
            # 仅主管理员可查看 / 修改审计日志清理设置
            self.assertEqual(c.get("/vw-admin/api/audit/settings").status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/audit/settings", json={}, headers=h).status_code, 403)
            self.assertEqual(c.post("/vw-admin/api/audit/settings/reset", json={}, headers=h).status_code, 403)
            # 官方 /admin/* 兼容入口不可访问，根路径仍跳回自建后台
            self.assertEqual(c.get("/admin/config").status_code, 403)
            self.assertEqual(c.post("/admin/test", data="x", headers={"Origin": "http://localhost"}).status_code, 403)
            self.assertEqual(c.get("/admin").status_code, 302)
            proxy.assert_not_called()
            admin_raw.assert_not_called()

    def test_primary_admin_can_use_settings_and_backup_operations(self):
        c = self._login_as(PRIMARY)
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

    def test_ordinary_admin_reads_only_sanitized_backup_history(self):
        sample = {
            "id": 9, "plan_id": 1, "plan_name": "每日自动备份", "trigger": "schedule",
            "backup_type": "full", "created_at": "2026-12-27T16:51:21+08:00",
            "file_name": "vaultwarden-full-20261227-165100.tar.gz.enc",
            "size_bytes": 71471, "sha256": "sensitive-sha256", "encrypted": True,
            "status": "partial", "error": "infini-cloud.net: 远端错误", "duration_ms": 1200,
            "destinations": [
                {"destination_id": 3, "name": "infini-cloud.net", "status": "failed", "remote_path": "/secret/a", "error": "fail"},
                {"destination_id": 1, "name": "本地备份", "status": "success", "remote_path": "/backups/a", "error": ""},
                {"destination_id": 4, "name": "坚果云", "status": "pruned", "remote_path": "", "error": ""},
            ],
            "meta": {"attachments_files": 2}, "pruned": False,
        }
        ordinary = self._login_as(SECOND)
        with mock.patch.object(app_module.backups, "list_runs", return_value=[sample]):
            r = ordinary.get("/vw-admin/api/backups/runs")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        row = r.get_json()["runs"][0]
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["plan_name"], "每日自动备份")
        self.assertEqual(row["dest_total"], 3)
        self.assertEqual(row["dest_ok"], 1)
        self.assertEqual(row["dest_failed"], 1)
        for key in ("destinations", "error", "sha256", "meta"):
            self.assertNotIn(key, row)

        primary = self._login_as(PRIMARY)
        with mock.patch.object(app_module.backups, "list_runs", return_value=[sample]):
            r = primary.get("/vw-admin/api/backups/runs")
        self.assertEqual(r.status_code, 200)
        full = r.get_json()["runs"][0]
        self.assertIn("destinations", full)
        self.assertIn("error", full)
        self.assertEqual(full["sha256"], "sensitive-sha256")

    def test_ordinary_settings_response_hides_readonly_environment(self):
        with mock.patch.object(app_module, "_admin_raw", return_value=_FakeResp(200, text="")), \
             mock.patch.object(app_module, "parse_settings", side_effect=lambda html: {"groups": [
                 {"id": "settings", "fields": [{"name": "domain"}]},
                 {"id": "readonly", "fields": [{"name": "database_url"}, {"name": "data_folder"}]},
             ]}):
            ordinary = self._login_as(SECOND)
            r = ordinary.get("/vw-admin/api/settings")
            self.assertEqual(r.status_code, 200)
            self.assertEqual([g["id"] for g in r.get_json()["data"]["groups"]], ["settings"])

            primary = self._login_as(PRIMARY)
            r = primary.get("/vw-admin/api/settings")
            self.assertEqual(r.status_code, 200)
            self.assertEqual([g["id"] for g in r.get_json()["data"]["groups"]], ["settings", "readonly"])

    def test_primary_admin_can_backup_database_and_generate_support_info(self):
        c = self._login_as(PRIMARY)
        h = {"X-VW-Admin": "1"}
        with mock.patch.object(app_module, "_admin_raw", return_value=_FakeResp(200, {})) as admin_raw:
            r = c.post("/vw-admin/api/settings/backup", json={}, headers=h)
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            admin_raw.assert_called_once_with("POST", "/admin/config/backup_db", {})
        with mock.patch.object(app_module, "_admin_raw", return_value=_FakeResp(200, {"admin_token": "masked-in-test"})) as admin_raw:
            r = c.get("/vw-admin/api/diagnostics/support")
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertEqual(r.get_json()["data"]["admin_token"], "masked-in-test")
            admin_raw.assert_called_once_with("GET", "/admin/diagnostics/config")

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

    def test_primary_admin_can_customize_audit_retention_settings(self):
        c = self._login_as(PRIMARY)
        h = {"X-VW-Admin": "1"}
        r = c.get("/vw-admin/api/audit/settings")
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        cfg = r.get_json()["settings"]
        self.assertFalse(cfg["customized"])
        self.assertEqual(cfg["retention_days"], security.AUDIT_RETENTION_DAYS)

        payload = {"retention_days": 45, "max_rows": 5000, "export_before_prune": False, "export_keep_days": 12}
        r = c.post("/vw-admin/api/audit/settings", json=payload, headers=h)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        saved = r.get_json()["settings"]
        self.assertTrue(saved["customized"])
        for k, v in payload.items():
            self.assertEqual(saved[k], v)
        got = c.get("/vw-admin/api/audit/settings").get_json()["settings"]
        self.assertEqual(got["retention_days"], 45)
        self.assertEqual(got["max_rows"], 5000)
        self.assertFalse(got["export_before_prune"])
        self.assertEqual(got["export_keep_days"], 12)

        r = c.post("/vw-admin/api/audit/settings", json={
            "retention_days": 0, "max_rows": 0, "export_before_prune": True, "export_keep_days": 30,
        }, headers=h)
        self.assertEqual(r.status_code, 400)
        self.assertIn("不能同时为 0", r.get_json()["error"])

        r = c.post("/vw-admin/api/audit/settings/reset", json={}, headers=h)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        reset = r.get_json()["settings"]
        self.assertFalse(reset["customized"])
        self.assertEqual(reset["retention_days"], security.AUDIT_RETENTION_DAYS)
        self.assertEqual(reset["max_rows"], security.AUDIT_MAX_ROWS)

        actions = [row["action"] for row in security.list_audit(limit=100)["rows"]]
        self.assertIn("audit.settings.save", actions)
        self.assertIn("audit.settings.reset", actions)

    def test_primary_admin_can_still_use_official_proxy(self):
        c = self._login_as(PRIMARY)
        with mock.patch.object(app_module, "_proxy_admin", return_value=app_module.Response("ok", status=200)) as proxy:
            r = c.get("/admin/config")
        self.assertEqual(r.status_code, 200)
        proxy.assert_called_once_with("config")


if __name__ == "__main__":
    unittest.main()