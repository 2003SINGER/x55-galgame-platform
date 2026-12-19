"""Cross-process single-session lock for the X55 Platform offline prototype.

One OS-level advisory lock (``msvcrt.locking`` on Windows, ``fcntl.flock`` on
POSIX) guards one active game session across independent launcher processes.
The lock is held by an open file descriptor, so the OS releases it
automatically if the owning process crashes or is killed.

Owner metadata lives in a separate, atomically replaced JSON sidecar so a
second process can always read who owns the session even while the lock byte
is held (Windows blocks reads of the locked byte region itself).  A stale
sidecar is deliberately left if the owner dies; the next acquire then checks
the recorded payload PID so a live orphan game is never silently doubled.

No third-party modules and no external commands are used.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOCK_FILENAME = "active-session.lock"
META_FILENAME = "active-session.json"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def pid_alive(pid: int | None) -> bool:
    """Best-effort pure-stdlib process liveness probe (no external command)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                # Access denied still means the PID exists; other failures mean gone.
                return ctypes.get_last_error() == 5
            try:
                code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


@dataclass(frozen=True)
class LockRecord:
    token: str
    pid: int
    payload_pid: int | None
    game_id: str
    host_id: str
    owner: str
    acquired_at: str
    lock_path: str
    stale_cleared: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "pid": self.pid,
            "payload_pid": self.payload_pid,
            "game_id": self.game_id,
            "host_id": self.host_id,
            "owner": self.owner,
            "acquired_at": self.acquired_at,
            "lock_path": self.lock_path,
        }


@dataclass(frozen=True)
class LockInspection:
    path: str
    active: bool
    metadata: dict[str, Any] | None
    holder_alive: bool | None
    payload_alive: bool | None
    stale: bool


class LockError(RuntimeError):
    pass


class LockBusyError(LockError):
    def __init__(self, message: str, holder: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.holder = holder


class OrphanSessionError(LockError):
    """Lock is free (owner died) but recorded payload process is still alive."""

    def __init__(self, message: str, holder: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.holder = holder


class CrossProcessLock:
    """RAII OS file lock + atomic JSON sidecar metadata."""

    def __init__(self, lock_dir: str | os.PathLike[str]) -> None:
        self.lock_dir = Path(lock_dir)
        self.path = self.lock_dir / LOCK_FILENAME
        self.meta_path = self.lock_dir / META_FILENAME
        self._fd: int | None = None
        self.record: LockRecord | None = None

    # -- low-level OS lock ---------------------------------------------
    def _try_os_lock(self, fd: int) -> bool:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                import msvcrt

                if os.fstat(fd).st_size == 0:
                    os.write(fd, b" ")
                    os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except OSError:
                    return False
            else:
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    return False
            return True
        except Exception:
            return False

    def _os_unlock(self, fd: int) -> None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                import msvcrt

                try:
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        except Exception:
            pass

    def _open_lock_file(self) -> int | None:
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        try:
            return os.open(str(self.path), flags, 0o600)
        except OSError:
            return None

    # -- sidecar metadata ---------------------------------------------
    def _read_meta(self, retries: int = 6) -> dict[str, Any] | None:
        for _ in range(retries):
            try:
                data = self.meta_path.read_bytes()
                if data.strip():
                    obj = json.loads(data.decode("utf-8"))
                    if isinstance(obj, dict):
                        return obj
            except FileNotFoundError:
                return None
            except (OSError, ValueError, UnicodeDecodeError):
                pass
            time.sleep(0.005)
        return None

    def _write_meta(self, meta: dict[str, Any]) -> None:
        tmp = self.lock_dir / f".active-session.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        data = (json.dumps(meta, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, self.meta_path)

    def _remove_meta(self, expected_token: str | None = None) -> None:
        try:
            if expected_token is not None:
                cur = self._read_meta(retries=1)
                if cur is not None and cur.get("token") != expected_token:
                    return
            self.meta_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    # -- public acquisition -------------------------------------------
    def acquire(
        self,
        game_id: str,
        host_id: str,
        owner: str = "x55-run",
        *,
        payload_pid: int | None = None,
    ) -> LockRecord:
        if self._fd is not None:
            raise LockError("this CrossProcessLock instance already holds a lock")
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        fd = self._open_lock_file()
        if fd is None:
            raise LockError(f"cannot open lock file: {self.path}")
        if not self._try_os_lock(fd):
            # The winner may hold the OS lock for a few milliseconds before
            # its metadata sidecar is atomically visible; retry briefly so a
            # loser can still report who won.
            holder = None
            for _ in range(20):
                holder = self._read_meta(retries=1)
                if holder is not None:
                    break
                time.sleep(0.005)
            os.close(fd)
            game = holder.get("game_id") if holder else "unknown"
            owner_txt = holder.get("owner") if holder else "unknown"
            pid = holder.get("pid") if holder else "?"
            raise LockBusyError(
                f"another X55 game session is active: game={game!r}, owner={owner_txt!r}, pid={pid}",
                holder,
            )

        # We hold the OS lock now.  Inspect a sidecar left by a dead owner.
        previous = self._read_meta()
        if previous:
            prev_payload = previous.get("payload_pid")
            if (
                isinstance(prev_payload, int)
                and prev_payload != os.getpid()
                and pid_alive(prev_payload)
            ):
                self._os_unlock(fd)
                os.close(fd)
                raise OrphanSessionError(
                    "stale session metadata shows a live payload process "
                    f"(pid={prev_payload}, previous game={previous.get('game_id')!r}); "
                    "refusing to start another game until the orphan is cleared",
                    previous,
                )
            # Previous owner died; payload is gone (or not recorded), so
            # replacing the stale metadata is safe.
            stale = previous
        else:
            stale = None

        token = uuid.uuid4().hex
        now = _utc_now()
        meta = {
            "token": token,
            "pid": os.getpid(),
            "payload_pid": payload_pid if payload_pid is not None else os.getpid(),
            "game_id": game_id,
            "host_id": host_id,
            "owner": owner,
            "acquired_at": now,
            "state": "active",
        }
        try:
            self._write_meta(meta)
        except Exception:
            self._os_unlock(fd)
            os.close(fd)
            raise
        self._fd = fd
        self.record = LockRecord(
            token=token,
            pid=os.getpid(),
            payload_pid=meta["payload_pid"],
            game_id=game_id,
            host_id=host_id,
            owner=owner,
            acquired_at=now,
            lock_path=str(self.path),
            stale_cleared=stale,
        )
        return self.record

    def release(self) -> None:
        if self._fd is None:
            return
        fd = self._fd
        token = self.record.token if self.record else None
        try:
            self._remove_meta(token)
        finally:
            self._os_unlock(fd)
            try:
                os.close(fd)
            except OSError:
                pass
            self._fd = None
            self.record = None

    # -- inspection / recovery ----------------------------------------
    def inspect(self) -> LockInspection:
        if not self.path.exists() and not self.meta_path.exists():
            return LockInspection(str(self.path), False, None, None, None, False)
        metadata = self._read_meta()
        active = False
        fd = self._open_lock_file()
        if fd is not None:
            got = self._try_os_lock(fd)
            if got:
                self._os_unlock(fd)
                active = False
            else:
                active = True
            os.close(fd)
        holder_pid = metadata.get("pid") if metadata else None
        payload_pid = metadata.get("payload_pid") if metadata else None
        return LockInspection(
            path=str(self.path),
            active=active,
            metadata=metadata,
            holder_alive=pid_alive(holder_pid) if isinstance(holder_pid, int) else None,
            payload_alive=pid_alive(payload_pid) if isinstance(payload_pid, int) else None,
            stale=bool((not active) and metadata),
        )

    def recover_stale(self, *, force: bool = False) -> dict[str, Any]:
        """Clear metadata only if no OS lock is held and payload is not alive.

        Never steals a live lock.  With ``force=True`` it can clear a stale
        record whose payload liveness cannot be established; deliberately
        opt-in and not used by automatic startup.
        """
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        fd = self._open_lock_file()
        if fd is None:
            raise LockError(f"cannot open lock file: {self.path}")
        if not self._try_os_lock(fd):
            holder = self._read_meta()
            os.close(fd)
            raise LockBusyError(
                "cannot recover: a live process currently holds the session lock", holder
            )
        try:
            previous = self._read_meta()
            if not previous:
                return {"recovered": False, "reason": "no_stale_metadata"}
            payload = previous.get("payload_pid")
            if (
                isinstance(payload, int)
                and payload != os.getpid()
                and pid_alive(payload)
                and not force
            ):
                return {
                    "recovered": False,
                    "reason": "payload_still_alive",
                    "holder": previous,
                }
            self._remove_meta(previous.get("token"))
            return {"recovered": True, "cleared": previous}
        finally:
            self._os_unlock(fd)
            os.close(fd)

    @property
    def held(self) -> bool:
        return self._fd is not None
