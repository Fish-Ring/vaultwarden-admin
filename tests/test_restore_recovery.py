import json
import os
import shutil
import tempfile
import time
import unittest

from tests import testutil  # noqa: F401
import backup
from backup_core import base as backup_base


class RestoreRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vw-restore-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._orig = (
            backup_base.BACKUP_DATA_DIR, backup_base.CONFIG_DB, backup_base.RESTORE_DIR,
            backup_base.LOCAL_ROOT, backup_base.RESTORE_HELPER_STATE,
        )
        backup_base.BACKUP_DATA_DIR = self.tmp
        backup_base.CONFIG_DB = os.path.join(self.tmp, "backups.sqlite3")
        backup_base.RESTORE_DIR = os.path.join(self.tmp, "restore")
        backup_base.LOCAL_ROOT = os.path.join(self.tmp, "backups")
        backup_base.RESTORE_HELPER_STATE = os.path.join(self.tmp, "restore-helper", "last-result.json")
        backup.init_store()

    def tearDown(self):
        (backup_base.BACKUP_DATA_DIR, backup_base.CONFIG_DB, backup_base.RESTORE_DIR,
         backup_base.LOCAL_ROOT, backup_base.RESTORE_HELPER_STATE) = self._orig
        with backup._monitor_lock:
            backup._monitoring_restores.clear()

    def _insert_running(self):
        with backup._db() as c:
            cur = c.execute(
                "INSERT INTO restores (run_id, source, kind, created_at, file_name, staged_path, host_path, command, status) "
                "VALUES (0, 'run', 'db', ?, 'x.sqlite3', ?, ?, 'sudo vw-restore x', 'running')",
                (backup._iso(backup._now()), os.path.join(backup_base.RESTORE_DIR, "x.sqlite3"),
                 "/opt/vw-admin-gateway/data/restore/x.sqlite3"),
            )
            return int(cur.lastrowid)

    def _write_state(self, obj):
        os.makedirs(os.path.dirname(backup_base.RESTORE_HELPER_STATE), exist_ok=True)
        tmp = backup_base.RESTORE_HELPER_STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, backup_base.RESTORE_HELPER_STATE)

    def _row(self, rid):
        with backup._db() as c:
            return dict(c.execute("SELECT * FROM restores WHERE id=?", (rid,)).fetchone())

    def test_reconcile_finished_result_from_helper_state(self):
        rid = self._insert_running()
        self._write_state({
            "active": False, "restore_id": rid, "ok": True,
            "output": "恢复成功，Vaultwarden 健康检查通过。",
            "safety_path": "/root/backups/vw-restores/db-before.sqlite3",
        })
        backup.recover_stale_restores()
        row = self._row(rid)
        self.assertEqual(row["status"], "success")
        self.assertIn("恢复成功", row["output"])
        self.assertEqual(row["pre_restore_host"], "/root/backups/vw-restores/db-before.sqlite3")
        self.assertTrue(row["finished_at"])

    def test_stale_running_without_helper_state_is_failed(self):
        rid = self._insert_running()
        backup.recover_stale_restores()
        row = self._row(rid)
        self.assertEqual(row["status"], "failed")
        self.assertIn("网关重启", row["output"])
        self.assertTrue(row["finished_at"])

    def test_finished_success_is_not_overwritten(self):
        rid = self._insert_running()
        with backup._db() as c:
            c.execute("UPDATE restores SET status='success', output='done' WHERE id=?", (rid,))
        self.assertFalse(backup._apply_helper_result(rid, {"ok": False, "error": "late failure"}))
        row = self._row(rid)
        self.assertEqual(row["status"], "success")
        self.assertEqual(row["output"], "done")

    def test_active_helper_job_is_monitored_after_gateway_restart(self):
        rid = self._insert_running()
        self._write_state({"active": True, "restore_id": rid})
        backup.recover_stale_restores()
        self.assertEqual(self._row(rid)["status"], "running")
        self._write_state({
            "active": False, "restore_id": rid, "ok": True,
            "output": "恢复成功", "safety_path": "",
        })
        deadline = time.time() + 6
        while time.time() < deadline:
            if self._row(rid)["status"] == "success":
                break
            time.sleep(0.2)
        self.assertEqual(self._row(rid)["status"], "success")


if __name__ == "__main__":
    unittest.main()