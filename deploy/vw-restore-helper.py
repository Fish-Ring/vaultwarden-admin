#!/usr/bin/env python3
"""Vaultwarden 受限恢复助手：仅监听本机 Unix Socket，校验令牌与暂存路径后调用 vw-restore。

由 systemd 以 root 运行；网关容器只通过挂载目录里的 socket 触发“执行暂存恢复”，
不向网关暴露 Docker socket，也不接受任意命令/路径。
"""

import hmac
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone

STAGE_ROOT = os.environ.get("VW_STAGE_ROOT", "/opt/vw-admin-gateway/data/restore")
SOCKET_PATH = os.environ.get("RESTORE_HELPER_SOCKET", "/opt/vw-admin-gateway/data/restore-helper/helper.sock")
STATE_PATH = os.environ.get("RESTORE_HELPER_STATE", "/opt/vw-admin-gateway/data/restore-helper/last-result.json")
SCRIPT = os.environ.get("VW_RESTORE_SCRIPT", "/usr/local/sbin/vw-restore")
RESTORE_TIMEOUT = int(os.environ.get("VW_RESTORE_TIMEOUT", "600"))
MAX_LINE = 64 * 1024
TOKEN = os.environ.get("RESTORE_HELPER_TOKEN", "").strip()
# 网关容器以非 root 的 www(1000:1000) 运行：socket/状态文件保留 root 属主、www 组可访问。
HELPER_GROUP_GID = int(os.environ.get("RESTORE_HELPER_GID", "1000"))
_restore_lock = threading.Lock()
_state_lock = threading.Lock()


def _grant_group(path, mode):
    try:
        os.chown(path, 0, HELPER_GROUP_GID)
    except OSError:
        pass
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def log(msg):
    print(msg, flush=True)


def _iso_now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _write_state(obj):
    """把当前/最近一次恢复状态写入共享目录，供网关重启后核对，避免任务永久卡在 running。"""
    with _state_lock:
        data = dict(obj or {})
        data.setdefault("restore_id", 0)
        data["updated_at"] = _iso_now()
        directory = os.path.dirname(STATE_PATH)
        os.makedirs(directory, mode=0o750, exist_ok=True)
        _grant_group(directory, 0o750)
        tmp = STATE_PATH + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            _grant_group(tmp, 0o640)
            os.replace(tmp, STATE_PATH)
        except OSError as e:
            log(f"[restore-helper] state write failed: {e}")


def _read_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _send(handler, obj):
    try:
        handler.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        handler.wfile.flush()
    except Exception:
        pass


def _validate_stage_path(path, kind):
    if not isinstance(path, str) or not path:
        return None, "缺少暂存路径"
    if kind not in ("db", "full"):
        return None, "恢复类型不正确"
    try:
        root = os.path.realpath(STAGE_ROOT)
        p = os.path.realpath(path)
    except Exception:
        return None, "路径解析失败"
    if p == root or os.path.commonpath([root, p]) != root:
        return None, "暂存路径必须在恢复暂存目录内"
    if kind == "db" and not p.endswith(".sqlite3"):
        return None, "数据库恢复文件扩展名不正确"
    if kind == "full" and not p.endswith(".tar.gz"):
        return None, "完整恢复文件扩展名不正确"
    if not os.path.isfile(p):
        return None, "暂无暂存文件或文件已被清理"
    return p, ""


def _extract_safety_path(output):
    matches = re.findall(r"(?:恢复前完整数据副本|恢复前数据库快照)：([^\r\n]+)", output or "")
    return matches[-1].strip() if matches else ""


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(MAX_LINE)
        if not line:
            return
        try:
            req = json.loads(line.decode("utf-8"))
        except Exception:
            _send(self, {"ok": False, "error": "请求格式错误"})
            return
        if not isinstance(req, dict):
            _send(self, {"ok": False, "error": "请求格式错误"})
            return
        token = str(req.get("token") or "")
        if not TOKEN or not hmac.compare_digest(token, TOKEN):
            _send(self, {"ok": False, "error": "助手令牌校验失败"})
            return
        action = req.get("action")
        if action == "ping":
            _send(self, {"ok": True, "message": "pong"})
            return
        if action == "status":
            _send(self, {"ok": True, "state": _read_state()})
            return
        if action != "restore":
            _send(self, {"ok": False, "error": "不支持的操作"})
            return
        kind = req.get("kind")
        path, err = _validate_stage_path(req.get("path"), kind)
        if err:
            _send(self, {"ok": False, "error": err})
            return
        if not _restore_lock.acquire(blocking=False):
            _send(self, {"ok": False, "error": "已有恢复任务正在执行"})
            return
        restore_id = int(req.get("restore_id") or 0)
        started_at = _iso_now()
        _write_state({"active": True, "restore_id": restore_id, "started_at": started_at})
        resp = None
        try:
            log(f"[restore-helper] start kind={kind} path={path} id={restore_id}")
            proc = subprocess.run(
                [SCRIPT, path], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, timeout=RESTORE_TIMEOUT,
            )
            output = (proc.stdout or "")[-12000:]
            ok = proc.returncode == 0
            resp = {
                "ok": ok,
                "rc": proc.returncode,
                "output": output,
                "safety_path": _extract_safety_path(output),
            }
            if not ok:
                resp["error"] = "恢复脚本执行失败"
            log(f"[restore-helper] done ok={ok} rc={proc.returncode}")
        except subprocess.TimeoutExpired:
            resp = {"ok": False, "error": f"恢复执行超过 {RESTORE_TIMEOUT} 秒，已中止等待（脚本可能仍在运行或已回滚，请检查服务状态）"}
        except Exception as e:
            traceback.print_exc()
            resp = {"ok": False, "error": f"调用恢复脚本失败：{e}"}
        finally:
            if resp is None:
                resp = {"ok": False, "error": "恢复任务异常结束"}
            state = {
                "active": False,
                "restore_id": restore_id,
                "started_at": started_at,
                "finished_at": _iso_now(),
                "ok": bool(resp.get("ok")),
                "rc": resp.get("rc"),
                "output": str(resp.get("output") or "")[-12000:],
                "error": str(resp.get("error") or ""),
                "safety_path": str(resp.get("safety_path") or ""),
            }
            _write_state(state)
            try:
                _restore_lock.release()
            except RuntimeError:
                pass
        _send(self, resp)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    if not TOKEN:
        print("RESTORE_HELPER_TOKEN 未配置，拒绝启动", file=sys.stderr, flush=True)
        sys.exit(2)
    if not os.path.isfile(SCRIPT):
        print(f"找不到恢复脚本：{SCRIPT}", file=sys.stderr, flush=True)
        sys.exit(2)
    sock_dir = os.path.dirname(SOCKET_PATH)
    os.makedirs(sock_dir, mode=0o750, exist_ok=True)
    _grant_group(sock_dir, 0o750)
    try:
        os.unlink(SOCKET_PATH)
    except FileNotFoundError:
        pass
    srv = Server(SOCKET_PATH, Handler)
    _grant_group(SOCKET_PATH, 0o660)
    log(f"[restore-helper] listening on {SOCKET_PATH}")
    srv.serve_forever()


if __name__ == "__main__":
    main()