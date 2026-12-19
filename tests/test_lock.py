import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from x55platform.config import ConfigStore
from x55platform.launch import AlreadyRunningError, LaunchManager
from x55platform.locking import (
    CrossProcessLock,
    LockBusyError,
    OrphanSessionError,
    pid_alive,
)

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "tests" / "_lock_worker.py"


def run_worker(lock_dir, mode, *extra, timeout=30):
    cmd = [sys.executable, str(WORKER), str(lock_dir), mode, *map(str, extra)]
    p = subprocess.run(cmd, cwd=str(ROOT), text=True, capture_output=True, timeout=timeout)
    lines = [ln for ln in p.stdout.splitlines() if ln.strip()]
    data = None
    if lines:
        try:
            data = json.loads(lines[-1])
        except ValueError:
            data = None
    return p, data


def spawn_worker(lock_dir, mode, *extra):
    cmd = [sys.executable, str(WORKER), str(lock_dir), mode, *map(str, extra)]
    return subprocess.Popen(
        cmd, cwd=str(ROOT), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )


def terminate_pid(pid, timeout=5.0):
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    try:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=5)
    except Exception:
        pass
    time.sleep(0.2)
    return not pid_alive(pid)


class CrossProcessLockTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="x55-lock-")
        self.addCleanup(self._tmp.cleanup)
        self.lock_dir = self._tmp.name
        self.store = ConfigStore()
        self._managers = []
        self.addCleanup(self._close_managers)

    def _close_managers(self):
        for m in self._managers:
            try:
                m.close()
            except Exception:
                pass

    def mgr(self, store=None):
        m = LaunchManager(store or self.store, lock_dir=self.lock_dir)
        self._managers.append(m)
        return m

    def test_lock_released_on_normal_release_and_metadata_cleared(self):
        lock = CrossProcessLock(self.lock_dir)
        rec = lock.acquire("aikagi-2", "aether", "x55-run")
        self.assertTrue(lock.held)
        self.assertTrue(lock.path.exists())
        insp = lock.inspect()
        self.assertTrue(insp.active)
        self.assertIsNotNone(insp.metadata)
        self.assertEqual(insp.metadata["game_id"], "aikagi-2")
        self.assertEqual(insp.metadata["token"], rec.token)
        lock.release()
        self.assertFalse(lock.held)
        insp2 = lock.inspect()
        self.assertFalse(insp2.active)
        self.assertIsNone(insp2.metadata)
        self.assertFalse(insp2.stale)

    def test_second_holder_blocked_and_holder_metadata_reported(self):
        l1 = CrossProcessLock(self.lock_dir)
        l2 = CrossProcessLock(self.lock_dir)
        rec1 = l1.acquire("aikagi-2", "aether", "x55-run")
        with self.assertRaises(LockBusyError) as cm:
            l2.acquire("sakuranotoki", "aether", "x55-run")
        self.assertIsNotNone(cm.exception.holder)
        self.assertEqual(cm.exception.holder["game_id"], "aikagi-2")
        self.assertEqual(cm.exception.holder["token"], rec1.token)
        self.assertIn("aikagi-2", str(cm.exception))
        l1.release()
        rec2 = l2.acquire("sakuranotoki", "aether", "x55-run")
        self.assertNotEqual(rec2.token, rec1.token)
        l2.release()

    def test_stale_metadata_with_dead_pid_is_safely_replaced(self):
        lock = CrossProcessLock(self.lock_dir)
        dead_pid = 999999
        self.assertFalse(pid_alive(dead_pid))
        lock.meta_path.write_text(
            json.dumps(
                {
                    "game_id": "old-game",
                    "host_id": "aether",
                    "owner": "x55-run",
                    "pid": dead_pid,
                    "payload_pid": dead_pid,
                    "token": "old-token",
                }
            ),
            encoding="utf-8",
        )
        lock.path.write_bytes(b" ")
        insp = lock.inspect()
        self.assertFalse(insp.active)
        self.assertTrue(insp.stale)
        self.assertFalse(insp.payload_alive)
        rec = lock.acquire("aikagi-2", "aether", "x55-run")
        self.assertIsNotNone(rec.stale_cleared)
        self.assertEqual(rec.stale_cleared["game_id"], "old-game")
        self.assertEqual(lock.inspect().metadata["game_id"], "aikagi-2")
        lock.release()

    def test_parent_lock_blocks_child_and_child_reports_holder(self):
        m = self.mgr()
        s = m.start("aikagi-2", "aether")
        p, data = run_worker(self.lock_dir, "try", "--game", "sakuranotoki")
        self.assertEqual(p.returncode, 3)
        self.assertIsNotNone(data)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"], "AlreadyRunning")
        self.assertEqual(data["holder"]["game_id"], "aikagi-2")
        self.assertEqual(data["holder"]["token"], s.lock_token)
        # holder untouched
        self.assertTrue(m.active["aikagi-2"].process_alive)
        m.finish("aikagi-2")
        # after release a cross-process launcher can start
        p2, data2 = run_worker(self.lock_dir, "try", "--game", "sakuranotoki")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertTrue(data2["ok"])

    def test_live_child_lock_blocks_parent_until_child_releases(self):
        child = spawn_worker(self.lock_dir, "hold", "--hold", "0.8")
        try:
            line = child.stdout.readline()
            info = json.loads(line)
            self.assertTrue(info["ok"])
            m = self.mgr()
            with self.assertRaises(AlreadyRunningError) as cm:
                m.start("aikagi-2", "aether")
            self.assertEqual(cm.exception.holder["pid"], info["pid"])
            self.assertIn("aikagi-2", str(cm.exception))
            self.assertEqual(m.active, {})
            child.wait(timeout=15)
            self.assertEqual(child.returncode, 0, child.stderr.read() if child.stderr else "")
            # Child finished normally and released; parent can now start.
            s = m.start("aikagi-2", "aether")
            self.assertIsNotNone(s.lock_token)
            m.finish("aikagi-2")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            for stream in (child.stdout, child.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass

    def test_concurrent_racers_exactly_one_wins(self):
        n = 6
        barrier = time.time() + 1.0
        procs = [
            spawn_worker(self.lock_dir, "race", "--hold", "0.9", "--wait-until", f"{barrier:.6f}")
            for _ in range(n)
        ]
        results = []
        for p in procs:
            out, err = p.communicate(timeout=25)
            lines = [ln for ln in out.splitlines() if ln.strip()]
            data = json.loads(lines[-1]) if lines else None
            results.append((p.returncode, data))
        winners = [d for rc, d in results if d and d.get("ok")]
        losers = [d for rc, d in results if d and not d.get("ok")]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len(losers), n - 1, results)
        self.assertTrue(all(d["error"] == "AlreadyRunning" for d in losers))
        self.assertTrue(all(d["holder"]["pid"] == winners[0]["pid"] for d in losers))
        # racer released at end; lock usable again
        m = self.mgr()
        s = m.start("aikagi-2", "aether")
        self.assertIsNotNone(s.lock_token)
        m.finish("aikagi-2")

    def test_abnormal_owner_exit_releases_os_lock_and_stale_metadata_is_replaced(self):
        p, data = run_worker(self.lock_dir, "crash")
        self.assertEqual(p.returncode, 9)
        self.assertTrue(data["ok"])
        lock = CrossProcessLock(self.lock_dir)
        insp = lock.inspect()
        self.assertFalse(insp.active)
        self.assertTrue(insp.stale)
        self.assertEqual(insp.metadata["pid"], data["pid"])
        self.assertFalse(insp.payload_alive)

        m = self.mgr()
        s = m.start("aikagi-2", "aether")
        self.assertTrue(s.process_alive)
        rec = m._lock_record
        self.assertIsNotNone(rec.stale_cleared)
        self.assertEqual(rec.stale_cleared["pid"], data["pid"])
        # audit log records stale-cleared start
        start_rows = [r for r in m.audit.read() if r["event"] == "start"]
        self.assertEqual(start_rows[-1]["stale_cleared"]["pid"], data["pid"])
        m.finish("aikagi-2")

    def test_orphan_payload_blocks_auto_start_until_orphan_dead_and_recovered(self):
        p, data = run_worker(self.lock_dir, "orphan")
        self.assertEqual(p.returncode, 9)
        self.assertTrue(data["ok"])
        payload_pid = data["payload_pid"]
        try:
            self.assertTrue(pid_alive(payload_pid))
            m = self.mgr()
            insp = m.inspect_lock()
            self.assertFalse(insp.active)
            self.assertTrue(insp.stale)
            self.assertTrue(insp.payload_alive)
            with self.assertRaises(OrphanSessionError) as cm:
                m.start("aikagi-2", "aether")
            self.assertEqual(cm.exception.holder["payload_pid"], payload_pid)
            self.assertEqual(m.active, {})
            # recovery refuses while payload is alive
            rec = m.recover_stale_session()
            self.assertFalse(rec["recovered"])
            self.assertEqual(rec["reason"], "payload_still_alive")
            # force is deliberately not used automatically; kill the orphan
            self.assertTrue(terminate_pid(payload_pid))
            rec2 = m.recover_stale_session()
            self.assertTrue(rec2["recovered"])
            self.assertEqual(rec2["cleared"]["payload_pid"], payload_pid)
            s = m.start("aikagi-2", "aether")
            self.assertIsNotNone(s.lock_token)
            m.finish("aikagi-2")
        finally:
            if pid_alive(payload_pid):
                terminate_pid(payload_pid)

    def test_recover_never_steals_live_lock(self):
        m = self.mgr()
        m.start("aikagi-2", "aether")
        other = CrossProcessLock(self.lock_dir)
        with self.assertRaises(LockBusyError):
            other.recover_stale()
        p, data = run_worker(self.lock_dir, "recover")
        self.assertEqual(p.returncode, 4)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"], "LockBusyError")
        m.finish("aikagi-2")

    def test_stale_cleared_by_recover_when_payload_dead(self):
        dead_pid = 999999
        CrossProcessLock(self.lock_dir).meta_path.write_text(
            json.dumps({"game_id": "old", "pid": dead_pid, "payload_pid": dead_pid, "token": "t"}),
            encoding="utf-8",
        )
        lock = CrossProcessLock(self.lock_dir)
        rec = lock.recover_stale()
        self.assertTrue(rec["recovered"])
        self.assertFalse(lock.meta_path.exists())
        self.assertFalse(lock.inspect().stale)


if __name__ == "__main__":
    unittest.main()
