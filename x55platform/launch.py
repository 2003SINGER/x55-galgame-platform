"""Offline launch-management prototype.

No real process is started.  The manager models three ownership cases required
by platform-plan.md and makes the decision explicit so it can be unit-tested:

* lifecycle == runemu          -> ROCKNIX already owns launch/slice/kill/perf;
                               this platform must not start x55-run nor
                               re-register exit.
* lifecycle == existing_service -> a service/unit already exists (probe must
                               see it); platform does not create a second
                               manager.  Input policy can still adapt native
                               gamepad input.
* lifecycle == x55_run        -> platform's wrapper owns a bare launch; it
                               joins games.slice and registers kill data when
                               those ROCKNIX capabilities are available, and
                               keeps the adapter SELECT+START path as fallback
                               when the system hotkey is not verified.

The "capabilities" object is a deterministic probe stand-in.  It records what
a later on-device read-only audit would report; the prototype never invokes
systemctl, swaymsg or any subprocess.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .audit import AuditLog
from .config import ConfigError, ConfigStore, ResolvedConfig
from .locking import (
    CrossProcessLock,
    LockBusyError,
    LockInspection,
    LockRecord,
    OrphanSessionError,
    pid_alive,
)


class LaunchError(RuntimeError):
    pass


class AlreadyRunningError(LaunchError):
    def __init__(self, message: str, holder: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.holder = holder


class ManagementUnavailableError(LaunchError):
    pass


@dataclass(frozen=True)
class SystemCapabilities:
    """Read-only probe result for the offline prototype.

    `existing_services` is the set of unit names a real audit would discover.
    No executable paths/commands are represented here: the manager only
    decides ownership and capability registration, never launches anything.
    """

    runemu_available: bool = True
    games_slice_available: bool = True
    input_sense_available: bool = True
    existing_services: frozenset[str] = frozenset()

    def with_services(self, *units: str) -> "SystemCapabilities":
        return SystemCapabilities(
            runemu_available=self.runemu_available,
            games_slice_available=self.games_slice_available,
            input_sense_available=self.input_sense_available,
            existing_services=self.existing_services | frozenset(units),
        )


@dataclass(frozen=True)
class LaunchPlan:
    game_id: str
    host_id: str
    lifecycle: str
    management_owner: str
    use_x55_run: bool
    joins_games_slice: bool | None
    registers_kill_data: bool
    system_hotkey_available: bool
    adapter_normal_exit_required: bool
    fallback_adapter_exit: bool
    save_root: str | None
    save_root_actual: str | None = None
    save_root_verified: bool = False
    warnings: tuple[str, ...] = ()

    def summary(self) -> dict[str, Any]:
        return {
            "game_id": self.game_id,
            "host_id": self.host_id,
            "lifecycle": self.lifecycle,
            "management_owner": self.management_owner,
            "use_x55_run": self.use_x55_run,
            "joins_games_slice": self.joins_games_slice,
            "registers_kill_data": self.registers_kill_data,
            "system_hotkey_available": self.system_hotkey_available,
            "adapter_normal_exit_required": self.adapter_normal_exit_required,
            "fallback_adapter_exit": self.fallback_adapter_exit,
            "save_root": self.save_root,
            "save_root_actual": self.save_root_actual,
            "save_root_verified": self.save_root_verified,
            "warnings": list(self.warnings),
        }


@dataclass
class SimulatedSession:
    plan: LaunchPlan
    resolved: ResolvedConfig
    process_alive: bool = True
    exit_requested: bool = False
    exit_reason: str | None = None
    exit_code: int | None = None
    external: bool = False
    lock_token: str | None = None
    payload_pid: int | None = None
    lock_path: str | None = None


class LaunchManager:
    def __init__(
        self,
        store: ConfigStore,
        capabilities: SystemCapabilities | None = None,
        *,
        lock_dir: str | os.PathLike[str] | None = None,
        log_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self.store = store
        self.capabilities = capabilities or SystemCapabilities()
        default_state = Path(__file__).resolve().parent.parent / ".state"
        env_state = os.environ.get("X55_PLATFORM_STATE_DIR")
        self.lock_dir = Path(lock_dir) if lock_dir is not None else Path(env_state or default_state)
        self.log_path = (
            Path(log_path) if log_path is not None else self.lock_dir / "events.jsonl"
        )
        self.active: dict[str, SimulatedSession] = {}
        self._lock = CrossProcessLock(self.lock_dir)
        self._lock_record: LockRecord | None = None
        self.audit = AuditLog(self.log_path)
        # Observable simulated system state:
        self.focus = "es"
        self.governor = "ondemand"
        self.kill_data_name: str | None = None
        self.slice_members: set[str] = set()
        self.external_exit_requests: list[tuple[str, str]] = []
        self.history: list[dict[str, Any]] = []

    # -- planning -------------------------------------------------------
    def plan(self, game_id: str, host_id: str | None = None) -> LaunchPlan:
        r = self.store.resolve(game_id, host_id)
        caps = self.capabilities
        warnings: list[str] = []
        if r.lifecycle == "runemu":
            if not caps.runemu_available:
                raise ManagementUnavailableError(
                    f"{r.game_id}/{r.host_id}: runemu lifecycle declared but ROCKNIX runemu probe is unavailable"
                )
            if not caps.games_slice_available:
                warnings.append("games.slice not detected; runemu is expected to create it")
            if not caps.input_sense_available:
                warnings.append("input_sense/global hotkey not detected; existing runemu exit path must be kept")
            return LaunchPlan(
                game_id=r.game_id,
                host_id=r.host_id,
                lifecycle=r.lifecycle,
                management_owner="rocknix:runemu",
                use_x55_run=False,
                joins_games_slice=caps.games_slice_available,
                registers_kill_data=False,  # runemu's set_kill owns this
                system_hotkey_available=caps.input_sense_available,
                adapter_normal_exit_required=False,
                fallback_adapter_exit=False,
                save_root=r.save_root,
                save_root_actual=r.save_root_actual,
                save_root_verified=r.save_root_verified,
                warnings=tuple(warnings),
            )

        if r.lifecycle == "existing_service":
            unit = r.service_unit
            if unit is None or unit not in caps.existing_services:
                raise ManagementUnavailableError(
                    f"{r.game_id}/{r.host_id}: existing_service {unit!r} not detected; "
                    "refusing to create a duplicate manager"
                )
            return LaunchPlan(
                game_id=r.game_id,
                host_id=r.host_id,
                lifecycle=r.lifecycle,
                management_owner=f"existing_service:{unit}",
                use_x55_run=False,
                joins_games_slice=None,  # independent unit; audit must determine slice
                registers_kill_data=False,
                system_hotkey_available=caps.input_sense_available,
                adapter_normal_exit_required=True,
                fallback_adapter_exit=False,
                save_root=r.save_root,
                save_root_actual=r.save_root_actual,
                save_root_verified=r.save_root_verified,
                warnings=(
                    "existing systemd service may not be inside games.slice; audit cgroup before claiming suspend coverage",
                ),
            )

        # x55_run (bare launch)
        warnings = []
        if not caps.games_slice_available:
            warnings.append("games.slice not available: x55-run cannot join it")
        if not caps.input_sense_available:
            warnings.append("input_sense not available: keep adapter SELECT+START fallback exit")
        return LaunchPlan(
            game_id=r.game_id,
            host_id=r.host_id,
            lifecycle=r.lifecycle,
            management_owner="x55-run",
            use_x55_run=True,
            joins_games_slice=caps.games_slice_available,
            registers_kill_data=caps.input_sense_available,
            system_hotkey_available=caps.input_sense_available,
            adapter_normal_exit_required=True,
            fallback_adapter_exit=not caps.input_sense_available,
            save_root=r.save_root,
            save_root_actual=r.save_root_actual,
            save_root_verified=r.save_root_verified,
            warnings=tuple(warnings),
        )

    # -- start / exit / finish -----------------------------------------
    def start(
        self,
        game_id: str,
        host_id: str | None = None,
        *,
        save_write: bool = False,
        payload_pid: int | None = None,
    ) -> SimulatedSession:
        r = self.store.resolve(game_id, host_id)
        if self.active:
            running = ", ".join(sorted(self.active))
            self.audit.emit(
                "start_rejected", game_id=game_id, host_id=r.host_id, reason="already_active_in_manager",
                holder=running,
            )
            raise AlreadyRunningError(
                f"game(s) already running: {running}; refusing to start {game_id!r} "
                "as a second instance or kill the existing unsaved session"
            )
        if save_write:
            # Refuse before any state mutation if save path is unknown.
            # v1.1: declared save_root alone is not write clearance; the engine
            # actual path must have been observed and must agree.
            r.require_verified_save_root()
        plan = self.plan(game_id, r.host_id)
        # Cross-process single-instance lock.  This must be acquired before any
        # in-memory state changes; a crash later releases the OS lock while
        # leaving stale metadata for orphan detection on the next attempt.
        try:
            record = self._lock.acquire(
                game_id,
                r.host_id,
                plan.management_owner,
                payload_pid=os.getpid() if payload_pid is None else int(payload_pid),
            )
        except LockBusyError as exc:
            self.audit.emit(
                "start_rejected", game_id=game_id, host_id=r.host_id, reason="lock_busy",
                holder=exc.holder,
            )
            raise AlreadyRunningError(str(exc), holder=exc.holder) from exc
        except OrphanSessionError as exc:
            self.audit.emit(
                "start_rejected", game_id=game_id, host_id=r.host_id, reason="orphan_payload_alive",
                holder=exc.holder,
            )
            raise
        self._lock_record = record
        session = SimulatedSession(
            plan=plan,
            resolved=r,
            process_alive=True,
            external=not plan.use_x55_run,
            lock_token=record.token,
            payload_pid=record.payload_pid,
            lock_path=record.lock_path,
        )
        try:
            self.active[game_id] = session
            if plan.use_x55_run:
                self.governor = "performance"
                self.focus = "game"
                if plan.joins_games_slice:
                    self.slice_members.add(game_id)
                if plan.registers_kill_data:
                    self.kill_data_name = f"game:{game_id}"
            else:
                # External manager remains the owner; the platform does not add
                # a second scope, kill registration, or performance toggle.
                pass
            self.history.append(
                {"event": "start", "game_id": game_id, "host_id": r.host_id, "owner": plan.management_owner}
            )
            self.audit.emit(
                "start", game_id=game_id, host_id=r.host_id, owner=plan.management_owner,
                lifecycle=plan.lifecycle, lock_token=record.token, payload_pid=record.payload_pid,
                stale_cleared=record.stale_cleared,
            )
            return session
        except Exception:
            self.active.pop(game_id, None)
            self._lock.release()
            self._lock_record = None
            raise

    def request_exit(self, game_id: str, reason: str = "normal_chord") -> SimulatedSession:
        if game_id not in self.active:
            raise LaunchError(f"no active session for {game_id!r}")
        s = self.active[game_id]
        s.exit_requested = True
        s.exit_reason = reason
        if s.plan.use_x55_run:
            # Simulated graceful request; actual wait/graceful timeout would be
            # performed by the future x55-run wrapper.  Keep session alive
            # until finish() models the process actually exiting.
            s.process_alive = False
        else:
            self.external_exit_requests.append((game_id, reason))
        self.history.append({"event": "exit_request", "game_id": game_id, "reason": reason})
        self.audit.emit(
            "exit_request", game_id=game_id, reason=reason, owner=s.plan.management_owner,
            use_x55_run=s.plan.use_x55_run,
        )
        return s

    def finish(self, game_id: str, *, graceful: bool = True, exit_code: int | None = None) -> dict[str, Any]:
        if game_id not in self.active:
            raise LaunchError(f"no active session for {game_id!r}")
        s = self.active.pop(game_id)
        result: dict[str, Any] = {
            "game_id": game_id,
            "host_id": s.resolved.host_id,
            "owner": s.plan.management_owner,
            "graceful": bool(graceful),
            "normal_exit_requested": s.exit_requested,
            "exit_reason": s.exit_reason,
        }
        if s.plan.use_x55_run:
            if graceful:
                s.process_alive = False
                s.exit_code = 0 if exit_code is None else exit_code
            else:
                s.process_alive = False
                s.exit_code = 137 if exit_code is None else exit_code
            self.slice_members.discard(game_id)
            if self.kill_data_name == f"game:{game_id}":
                self.kill_data_name = None
            self.governor = "ondemand"
            self.focus = "es"
            result["exit_code"] = s.exit_code
            result["governor_restored"] = "ondemand"
            result["focus_restored"] = "es"
        else:
            # External manager owns cleanup; platform only returns to ES view.
            self.focus = "es"
            result["external_manager_cleanup"] = True
        try:
            self._lock.release()
            self._lock_record = None
        finally:
            self.audit.emit(
                "finish", game_id=game_id, host_id=s.resolved.host_id,
                graceful=bool(graceful), exit_code=result.get("exit_code"),
                governor=self.governor, focus=self.focus, owner=s.plan.management_owner,
            )
        self.history.append({"event": "finish", "game_id": game_id, "graceful": graceful})
        return result

    def stop(self, game_id: str, *, graceful: bool = True) -> dict[str, Any]:
        return self.finish(game_id, graceful=graceful)

    # -- lock inspection / stale recovery -------------------------------
    def inspect_lock(self) -> LockInspection:
        return self._lock.inspect()

    def recover_stale_session(self, *, force: bool = False) -> dict[str, Any]:
        if self.active:
            raise LaunchError("cannot recover stale state while this manager has an active session")
        result = self._lock.recover_stale(force=force)
        self.audit.emit("recover_stale", **result)
        return result

    def close(self) -> None:
        """Release all local sessions (test/cleanup helper; no external commands)."""
        for game_id in list(self.active):
            self.finish(game_id, graceful=False)
