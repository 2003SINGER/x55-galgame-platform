"""Configuration diagnostics and pre-launch checks (offline, no real commands)."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .config import ConfigError, ConfigStore, validate_store
from .launch import (
    AlreadyRunningError,
    LaunchManager,
    ManagementUnavailableError,
    SystemCapabilities,
)
from .locking import CrossProcessLock


@dataclass(frozen=True)
class Issue:
    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    hint: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _config_error_code(message: str) -> str:
    m = message.lower()
    if "schema_version" in m:
        return "E_SCHEMA_VERSION"
    if "json" in m:
        return "E_CONFIG_JSON"
    if "save_root" in m or "save path" in m:
        return "E_SAVE_PATH"
    if "duplicate" in m:
        return "E_DUPLICATE"
    if "adapter" in m:
        return "E_ADAPTER"
    if "missing" in m:
        return "E_MISSING_REFERENCE"
    if "must not define executables" in m:
        return "E_FORBIDDEN_EXECUTABLE"
    return "E_CONFIG"


def diagnose_config(
    root: str | os.PathLike[str] | None = None,
    *,
    path_resolver: Any | None = None,
) -> dict[str, Any]:
    """Load config and return structured errors/warnings without raising."""
    try:
        store = ConfigStore(root, path_resolver=path_resolver)
        summary = validate_store(store)
    except ConfigError as exc:
        msg = str(exc)
        return {
            "ok": False,
            "issues": [Issue("error", _config_error_code(msg), msg).as_dict()],
        }
    except Exception as exc:  # unexpected load failure: still diagnosable
        msg = f"{type(exc).__name__}: {exc}"
        return {"ok": False, "issues": [Issue("error", "E_CONFIG_LOAD", msg).as_dict()]}

    issues: list[Issue] = []
    if store.migrations:
        issues.append(
            Issue(
                "info",
                "I_CONFIG_MIGRATED_IN_MEMORY",
                f"{len(store.migrations)} legacy file(s) migrated in memory to schema 2",
                "Run `python -m x55platform migrate-config --source ... --output ...` to persist a v2 copy.",
            )
        )
    audit = store.path_audit()
    unverified = [r for r in audit if r["declared"] is not None and not r["verified"]]
    for row in unverified:
        issues.append(
            Issue(
                "warning",
                "W_SAVE_ACTUAL_UNVERIFIED",
                f"{row['game_id']}/{row['host_id']}: declared save_root {row['declared']!r} has no engine-confirmed save_root_actual",
                "Observe real writes on device and set save_root_actual; save-writing tests stay blocked until then.",
            )
        )
    return {
        "ok": True,
        "summary": summary,
        "save_paths": audit,
        "migrations": list(store.migrations),
        "issues": [i.as_dict() for i in issues],
    }


def preflight(
    store: ConfigStore,
    game_id: str,
    host_id: str | None = None,
    *,
    save_write: bool = False,
    capabilities: SystemCapabilities | None = None,
    lock_dir: str | os.PathLike[str] | None = None,
    lock_inspection: bool = True,
) -> dict[str, Any]:
    """Check readiness for one launch before touching any session state.

    All issues are collected deterministically; no process is started, no lock
    is acquired and no real system command is run.  The same gates are enforced
    hard by LaunchManager.start().
    """
    issues: list[Issue] = []
    try:
        r = store.resolve(game_id, host_id)
    except ConfigError as exc:
        msg = str(exc)
        return {
            "ok": False,
            "issues": [Issue("error", _config_error_code(msg), msg).as_dict()],
        }
    r = store.resolve(game_id, host_id)

    # -- config/save-path diagnostics ----------------------------------
    if r.save_root_declared is not None and not r.save_root_verified:
        if save_write:
            issues.append(
                Issue(
                    "error",
                    "E_SAVE_NOT_VERIFIED",
                    f"{r.game_id}/{r.host_id}: save_write requested but save_root_actual is not verified "
                    f"(declared={r.save_root_declared!r})",
                    "Observe the engine's real write path and set save_root_actual to a path that canonicalizes equal; "
                    "a declared path alone is not write clearance.",
                )
            )
        else:
            issues.append(
                Issue(
                    "warning",
                    "W_SAVE_ACTUAL_UNVERIFIED",
                    f"{r.game_id}/{r.host_id}: save_root is declared only; actual engine write location is unverified",
                    "Keep tests read-only until an on-device save observation fills save_root_actual.",
                )
            )
    elif r.save_root_declared is None and r.save_root_actual is None:
        sev = "error" if save_write else "warning"
        issues.append(
            Issue(
                sev,
                "E_SAVE_UNKNOWN" if save_write else "W_SAVE_UNKNOWN",
                f"{r.game_id}/{r.host_id}: save_root and save_root_actual are unknown/null",
                "Do not write saves; verify on device before setting either field.",
            )
        )
    if r.save_root_verified and r.save_root_declared is None:
        issues.append(
            Issue(
                "warning",
                "W_SAVE_DECLARED_MISSING",
                f"{r.game_id}/{r.host_id}: save_root_actual is set but declared save_root is null",
                "Set the declared path too so the config documents both locations.",
            )
        )

    # -- lifecycle/ownership plan --------------------------------------
    caps = capabilities or SystemCapabilities()
    manager = LaunchManager(store, caps, lock_dir=lock_dir)
    plan_summary: dict[str, Any] | None = None
    try:
        plan = manager.plan(r.game_id, r.host_id)
        plan_summary = plan.summary()
        for w in plan.warnings:
            issues.append(
                Issue(
                    "warning",
                    "W_LIFECYCLE_CAPABILITY",
                    f"{r.game_id}/{r.host_id}: {w}",
                    "Keep adapter exit fallback / read-only audit until capability is verified on device.",
                )
            )
    except ManagementUnavailableError as exc:
        issues.append(
            Issue(
                "error",
                "E_MANAGEMENT_UNAVAILABLE",
                str(exc),
                "Run the read-only ROCKNIX audit; do not start a duplicate manager or silently take over.",
            )
        )

    # -- cross-process lock state --------------------------------------
    lock_summary: dict[str, Any] | None = None
    if lock_inspection:
        insp = CrossProcessLock(manager.lock_dir).inspect()
        lock_summary = {
            "path": insp.path,
            "active": insp.active,
            "metadata": insp.metadata,
            "holder_alive": insp.holder_alive,
            "payload_alive": insp.payload_alive,
            "stale": insp.stale,
        }
        if insp.active:
            holder = insp.metadata or {}
            issues.append(
                Issue(
                    "error",
                    "E_ALREADY_RUNNING",
                    "a live X55 session lock is held"
                    + (
                        f": game={holder.get('game_id')!r}, owner={holder.get('owner')!r}, pid={holder.get('pid')}"
                        if holder
                        else " (metadata unavailable)"
                    ),
                    "Do not kill anything; wait for the existing session to exit or use its normal exit chord.",
                )
            )
        elif insp.stale:
            if insp.payload_alive:
                issues.append(
                    Issue(
                        "error",
                        "E_ORPHAN_PAYLOAD_ALIVE",
                        f"stale lock metadata records a live payload pid={insp.metadata.get('payload_pid')} "
                        "from a previous owner that exited; refusing automatic start",
                        "Verify/kill only that orphan game via its normal host exit, then run recover-stale-session.",
                    )
                )
            else:
                issues.append(
                    Issue(
                        "warning",
                        "W_STALE_LOCK_METADATA",
                        "stale lock metadata remains from a dead owner; payload is not alive",
                        "Next LaunchManager.start() will safely replace it; recover-stale-session can clear it explicitly.",
                    )
                )

    ok = not any(i.severity == "error" for i in issues)
    return {
        "ok": ok,
        "game_id": r.game_id,
        "host_id": r.host_id,
        "adapter_id": r.adapter_id,
        "lifecycle": r.lifecycle,
        "save_root_declared": r.save_root_declared,
        "save_root_actual": r.save_root_actual,
        "save_root_verified": r.save_root_verified,
        "save_write_requested": bool(save_write),
        "plan": plan_summary,
        "lock": lock_summary,
        "issues": [i.as_dict() for i in issues],
    }
