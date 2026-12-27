"""调度层：SQLite 租约互斥、CAS 抢占、到期计划执行与漏跑补偿。"""
import os
import socket
import threading
import time
import traceback
from datetime import datetime, timedelta
from . import base
from .base import APP_TZ, SCHED_POLL, _db, _iso, _now, _parse_iso, init_store
from .plans import compute_next_run, run_backup


_scheduler_started = False
_last_maintenance_date = None


SCHED_LEASE_TTL = int(os.environ.get("BACKUP_SCHEDULER_LEASE_TTL", "90"))


def _scheduler_owner():
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


def _acquire_scheduler_lease(owner, ttl=None):
    ttl = int(ttl or SCHED_LEASE_TTL)
    now_epoch = time.time()
    with _db() as c:
        row = c.execute("SELECT owner, expires_at FROM scheduler_leases WHERE name='scheduler'").fetchone()
        if row and row["owner"] != owner and float(row["expires_at"] or 0) > now_epoch:
            return False
        c.execute(
            """INSERT INTO scheduler_leases (name, owner, expires_at, updated_at) VALUES ('scheduler',?,?,?)
               ON CONFLICT(name) DO UPDATE SET owner=excluded.owner, expires_at=excluded.expires_at,
               updated_at=excluded.updated_at""",
            (owner, now_epoch + ttl, _iso(_now())),
        )
    return True


def _renew_scheduler_lease(owner, ttl=None):
    ttl = int(ttl or SCHED_LEASE_TTL)
    with _db() as c:
        cur = c.execute(
            "UPDATE scheduler_leases SET expires_at=?, updated_at=? WHERE name='scheduler' AND owner=?",
            (time.time() + ttl, _iso(_now()), owner),
        )
        return cur.rowcount > 0


def _release_scheduler_lease(owner):
    try:
        with _db() as c:
            c.execute("DELETE FROM scheduler_leases WHERE name='scheduler' AND owner=?", (owner,))
    except Exception:
        pass


def _plan_interval_seconds(plan):
    try:
        v = max(1, int(plan.get("interval_value") or 1))
    except Exception:
        v = 1
    unit = (plan.get("interval_unit") or "days").lower()
    mult = {"minutes": 60, "hours": 3600, "days": 86400, "weeks": 86400 * 7}.get(unit, 86400)
    return v * mult


def _claim_due_plan(plan_id, expected_next):
    """CAS 抢占到期计划：把 next_run_at 暂设为租约过期时间，崩溃后到期可自动补跑。"""
    claim_until = _iso(_now() + timedelta(seconds=max(SCHED_LEASE_TTL, 30)))
    with _db() as c:
        cur = c.execute(
            "UPDATE plans SET next_run_at=? WHERE id=? AND enabled=1 AND next_run_at=?",
            (claim_until, int(plan_id), expected_next),
        )
        return cur.rowcount > 0


def _scheduler_tick(owner):
    now = _now()
    with _db() as c:
        rows = c.execute("SELECT * FROM plans WHERE enabled=1").fetchall()
    for r in rows:
        plan = dict(r)
        if not _renew_scheduler_lease(owner):
            print("[backup] scheduler lease lost; stop this tick", flush=True)
            return
        nxt = _parse_iso(plan.get("next_run_at"))
        if nxt is not None and nxt > now:
            continue
        if not _claim_due_plan(plan["id"], plan.get("next_run_at")):
            continue
        missed = 1
        if nxt is not None and _plan_interval_seconds(plan) > 0:
            overdue = max(0.0, (now - nxt).total_seconds())
            missed = max(1, int(overdue // _plan_interval_seconds(plan)) + 1)
        if missed > 1:
            print(f"[backup] plan {plan['id']} ({plan['name']}) missed about {missed - 1} run(s); running catch-up once", flush=True)
        print(f"[backup] running scheduled plan {plan['id']} ({plan['name']})", flush=True)
        try:
            run_backup({"plan_id": plan["id"], "trigger": "schedule"})
        except Exception as e:
            print(f"[backup] scheduled plan {plan['id']} failed: {e}", flush=True)
        finally:
            try:
                next_at = _iso(compute_next_run(plan, _now()))
                with _db() as c:
                    c.execute("UPDATE plans SET next_run_at=?, updated_at=? WHERE id=?",
                              (next_at, _iso(_now()), plan["id"]))
            except Exception:
                traceback.print_exc()
        _renew_scheduler_lease(owner)


def _run_daily_maintenance():
    try:
        import security
        res = security.run_maintenance()
        if res.get("audit_deleted"):
            print(f"[maintenance] pruned {res['audit_deleted']} audit record(s)", flush=True)
    except Exception:
        traceback.print_exc()
    try:
        from . import restore
        restore._cleanup_stale_upload_sessions()
    except Exception:
        traceback.print_exc()


def _maybe_run_daily_maintenance():
    global _last_maintenance_date
    today = _now().date()
    if _last_maintenance_date == today:
        return
    _last_maintenance_date = today
    _run_daily_maintenance()


def _scheduler_loop():
    print(f"[backup] scheduler started, poll={SCHED_POLL}s tz={APP_TZ} lease_ttl={SCHED_LEASE_TTL}s", flush=True)
    owner = _scheduler_owner()
    while True:
        try:
            init_store()
            if _acquire_scheduler_lease(owner):
                try:
                    _maybe_run_daily_maintenance()
                    _scheduler_tick(owner)
                finally:
                    _release_scheduler_lease(owner)
        except Exception:
            traceback.print_exc()
        time.sleep(SCHED_POLL)


def start_scheduler():
    global _scheduler_started
    with base._scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True
    try:
        init_store()
    except Exception:
        traceback.print_exc()
    t = threading.Thread(target=_scheduler_loop, name="vw-backup-scheduler", daemon=True)
    t.start()
