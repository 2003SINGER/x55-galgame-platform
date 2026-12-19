"""Subprocess helper for cross-process single-instance lock tests.

Not a unittest module (name starts with underscore).  All actions are local,
in-memory/simulated; no game/X55 commands are executed.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from x55platform.config import ConfigStore  # noqa: E402
from x55platform.launch import (  # noqa: E402
    AlreadyRunningError,
    LaunchManager,
    OrphanSessionError,
)
from x55platform.locking import pid_alive  # noqa: E402


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("lock_dir")
    p.add_argument("mode", choices=["hold", "try", "crash", "orphan", "race", "recover"])
    p.add_argument("--game", default="aikagi-2")
    p.add_argument("--host", default="aether")
    p.add_argument("--hold", type=float, default=1.0)
    p.add_argument("--wait-until", type=float, default=0.0)
    p.add_argument("--force", action="store_true")
    args = p.parse_args(argv)

    store = ConfigStore()
    manager = LaunchManager(store, lock_dir=args.lock_dir)

    if args.mode == "recover":
        try:
            res = manager.recover_stale_session(force=args.force)
            _print({"ok": True, "result": res})
            return 0
        except Exception as exc:
            _print({"ok": False, "error": type(exc).__name__, "message": str(exc)})
            return 4

    if args.mode == "orphan":
        payload = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(45)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        try:
            session = manager.start(args.game, args.host, payload_pid=payload.pid)
            _print(
                {
                    "ok": True,
                    "token": session.lock_token,
                    "pid": os.getpid(),
                    "payload_pid": payload.pid,
                }
            )
        except Exception as exc:
            payload.kill()
            _print({"ok": False, "error": type(exc).__name__, "message": str(exc)})
            return 5
        # Owner dies abnormally without releasing; OS lock is released, sidecar
        # and the payload child remain.  Do not let Python cleanup kill payload.
        os._exit(9)

    if args.wait_until > 0:
        # Small aligned barrier so all racers actually contend for the lock.
        while time.time() < args.wait_until:
            time.sleep(0.005)

    try:
        session = manager.start(args.game, args.host)
    except AlreadyRunningError as exc:
        _print(
            {
                "ok": False,
                "error": "AlreadyRunning",
                "message": str(exc),
                "holder": exc.holder,
                "pid": os.getpid(),
            }
        )
        return 3
    except OrphanSessionError as exc:
        _print(
            {
                "ok": False,
                "error": "OrphanSession",
                "message": str(exc),
                "holder": exc.holder,
                "pid": os.getpid(),
            }
        )
        return 6
    except Exception as exc:
        _print({"ok": False, "error": type(exc).__name__, "message": str(exc), "pid": os.getpid()})
        return 7

    _print({"ok": True, "token": session.lock_token, "pid": os.getpid(), "game_id": args.game, "host_id": args.host})
    if args.mode == "crash":
        os._exit(9)
    if args.mode in ("hold", "race"):
        time.sleep(args.hold)
        manager.finish(args.game, graceful=True)
    else:
        manager.finish(args.game, graceful=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
