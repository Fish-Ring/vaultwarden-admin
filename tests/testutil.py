"""测试公共环境：在导入 app/backup/security 之前固定临时目录与必要环境变量。"""

import atexit
import importlib.util
import os
import shutil
import tempfile

ROOT = tempfile.mkdtemp(prefix="vw-admin-tests-")
CODE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_vw_decrypt():
    spec = importlib.util.spec_from_file_location("vw_decrypt", os.path.join(CODE_DIR, "vw-decrypt.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
VW_DATA_DIR = os.path.join(ROOT, "vw-data")
GATEWAY_DATA_DIR = os.path.join(ROOT, "gateway-data")
BACKUPS_ROOT = os.path.join(ROOT, "backups")
for _p in (VW_DATA_DIR, GATEWAY_DATA_DIR, BACKUPS_ROOT):
    os.makedirs(_p, exist_ok=True)

os.environ["VW_DATA_DIR"] = VW_DATA_DIR
os.environ["BACKUP_DATA_DIR"] = GATEWAY_DATA_DIR
os.environ["BACKUPS_LOCAL_ROOT"] = BACKUPS_ROOT
os.environ["ADMIN_DB"] = os.path.join(GATEWAY_DATA_DIR, "admin.sqlite3")
os.environ["ENABLE_BACKUP_SCHEDULER"] = "0"
os.environ["SECRET_KEY"] = "unit-test-secret-key"
os.environ["ADMIN_TOKEN"] = "unit-test-admin-token"
os.environ["ADMIN_EMAIL"] = "admin@example.test"
os.environ["RESTORE_HELPER_TOKEN"] = "unit-test-helper-token"
atexit.register(shutil.rmtree, ROOT, ignore_errors=True)