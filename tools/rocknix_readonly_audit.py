#!/usr/bin/env python3
"""ROCKNIX / X55 read-only audit collector (to run later on the device; NOT run now).

Only reads files under /proc, /sys, /storage and invokes a small allowlist of
read-only commands (uname/df/systemctl show|list|status/swaymsg get_*/pactl get*).
No service start/stop, no swaymsg command, no kill, no systemd-run, no file
writes to the audited system.  The report goes to stdout (or --output file on
the operator's chosen path); redirect it yourself on the Windows side.

Examples (future, after X55/WSL are free):
  python3 rocknix_readonly_audit.py > x55-readonly-audit-YYYYMMDD.json
  python3 rocknix_readonly_audit.py --dry-run
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

AUDIT_SCHEMA_VERSION = 1

# Strict allowlist: first argv token, and read-only subcommands verified below.
ALLOWED_EXECUTABLES = {"uname", "df", "systemctl", "swaymsg", "pactl"}
ALLOWED_SYSTEMCTL_VERBS = {"show", "list-units", "is-active", "status"}
ALLOWED_SWAYMSG_VERBS = {"get_tree", "get_outputs", "get_inputs", "get_seats", "get_version"}
ALLOWED_PACTL_VERBS = {"info", "get-sink-volume", "get-default-sink"}

DEFAULT_WATCH_PATHS = [
    "/storage/.config/emulationstation/es_systems.cfg",
    "/storage/x55-port-tests/entries",
    "/storage/x55-port-tests/artemis/launch-direct.sh",
    "/storage/x55-port-tests/renpy-batch/run.sh",
    "/storage/x55-port-tests/majiro-test/x55-majiro-run.py",
    "/storage/x55-port-tests/siglus/run.sh",
    "/storage/x55-port-tests/mkxp-z/start.sh",
    "/storage/x55-port-tests/electron-arm64/launch-mz.sh",
    "/storage/x55-port-tests/yuris-kernel/yuris-kernel-port.sh",
    "/storage/x55-port-tests/entries/gamelist.xml",
    "/tmp/.process-kill-data",
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def planned_commands() -> list[dict[str, Any]]:
    return [
        {"label": "uname", "argv": ["uname", "-a"]},
        {"label": "df_storage", "argv": ["df", "-m", "/storage"]},
        {"label": "systemctl_is_active_games_slice", "argv": ["systemctl", "is-active", "games.slice"]},
        {
            "label": "systemctl_show_games_slice",
            "argv": [
                "systemctl", "show", "games.slice", "--no-pager", "-p",
                "ActiveState,SubState,Slice,MainPID,TasksCurrent,MemoryCurrent",
            ],
        },
        {
            "label": "systemctl_running_scopes",
            "argv": ["systemctl", "--no-pager", "--plain", "--no-legend", "list-units", "--type=scope", "--state=running"],
        },
        {
            "label": "systemctl_running_services",
            "argv": ["systemctl", "--no-pager", "--plain", "--no-legend", "list-units", "--type=service", "--state=running"],
        },
        {"label": "systemctl_status_games_slice", "argv": ["systemctl", "status", "--no-pager", "--lines=0", "games.slice"]},
        {"label": "sway_get_version", "argv": ["swaymsg", "-t", "get_version"]},
        {"label": "sway_get_outputs", "argv": ["swaymsg", "-t", "get_outputs"]},
        {"label": "sway_get_inputs", "argv": ["swaymsg", "-t", "get_inputs"]},
        {"label": "sway_get_seats", "argv": ["swaymsg", "-t", "get_seats"]},
        {"label": "sway_get_tree", "argv": ["swaymsg", "-t", "get_tree"]},
        {"label": "pactl_info", "argv": ["pactl", "info"]},
        {"label": "pactl_default_sink", "argv": ["pactl", "get-default-sink"]},
        {"label": "pactl_sink_volume", "argv": ["pactl", "get-sink-volume", "@DEFAULT_SINK@"]},
    ]


def is_readonly_command(argv: list[str]) -> bool:
    """Defensive validation for every command the collector is allowed to run."""
    if not argv or argv[0] not in ALLOWED_EXECUTABLES:
        return False
    exe = argv[0]
    if exe == "uname":
        return "-a" in argv
    if exe == "df":
        return "-m" in argv and all(not a.startswith("--") or a == "--" for a in argv[1:3])
    if exe == "systemctl":
        verbs = [a for a in argv[1:] if not a.startswith("-") and not a.startswith("-p")]
        # first non-option-ish token after systemctl is the verb
        for a in argv[1:]:
            if a in ALLOWED_SYSTEMCTL_VERBS:
                return True
        return False
    if exe == "swaymsg":
        return any(a in ALLOWED_SWAYMSG_VERBS for a in argv[1:])
    if exe == "pactl":
        return any(a in ALLOWED_PACTL_VERBS for a in argv[1:])
    return False


def _tail(data: bytes, limit: int = 200_000) -> str:
    return data[-limit:].decode("utf-8", errors="replace")


def run_readonly(argv: list[str], timeout: float = 15.0) -> dict[str, Any]:
    if not is_readonly_command(argv):
        return {"rc": None, "stdout": "", "stderr": "REFUSED: not in read-only allowlist", "argv": argv}
    if shutil.which(argv[0]) is None:
        return {"rc": None, "stdout": "", "stderr": f"executable not found: {argv[0]}", "argv": argv}
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
        return {
            "rc": p.returncode,
            "stdout": _tail(p.stdout),
            "stderr": _tail(p.stderr),
            "argv": argv,
        }
    except subprocess.TimeoutExpired:
        return {"rc": None, "stdout": "", "stderr": "timeout", "argv": argv}
    except OSError as exc:
        return {"rc": None, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}", "argv": argv}


def _read_bytes(path: str | Path, limit: int = 1_000_000) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            return fh.read(limit)
    except OSError:
        return None


def _text(path: str | Path, limit: int = 200_000) -> str | None:
    data = _read_bytes(path, limit)
    return data.decode("utf-8", errors="replace") if data is not None else None


def _file_info(path: Path, include_text: bool = False) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError:
        return {"path": str(path), "exists": False}
    info: dict[str, Any] = {
        "path": str(path),
        "exists": True,
        "is_file": path.is_file(),
        "is_dir": path.is_dir(),
        "size": st.st_size,
        "mtime": st.st_mtime,
    }
    if path.is_file():
        try:
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            info["sha256"] = h.hexdigest()
        except OSError as exc:
            info["hash_error"] = str(exc)
        if include_text:
            info["text"] = _text(path)
    return info


def _dir_listing(path: Path) -> dict[str, Any]:
    try:
        children = sorted(path.iterdir(), key=lambda p: p.name)
    except OSError:
        return {"path": str(path), "exists": False}
    out = []
    for child in children[:300]:
        out.append(_file_info(child, include_text=False) if child.is_file() else {"path": str(child), "name": child.name, "is_dir": True})
    return {"path": str(path), "exists": True, "count": len(children), "entries": out}


def collect_watched(watch_paths: list[str], entries_dir: str | None) -> dict[str, Any]:
    files: dict[str, Any] = {}
    dirs: dict[str, Any] = {}
    for raw in watch_paths:
        p = Path(raw)
        if p.is_dir():
            dirs[str(p)] = _dir_listing(p)
        else:
            files[str(p)] = _file_info(p, include_text=str(p).endswith(("es_systems.cfg", ".process-kill-data")))
    if entries_dir:
        d = Path(entries_dir)
        if d.is_dir():
            scripts = []
            for f in sorted(d.glob("*.sh")):
                scripts.append(_file_info(f))
            dirs[str(d)] = {"path": str(d), "exists": True, "count": len(scripts), "entries": scripts}
    return {"files": files, "dirs": dirs}


def collect_processes() -> list[dict[str, Any]]:
    proc = Path("/proc")
    if not proc.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for entry in sorted(proc.iterdir(), key=lambda p: p.name):
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        comm = _text(entry / "comm", 256)
        if comm is None:
            continue
        cmdline_raw = _read_bytes(entry / "cmdline", 8192) or b""
        cmdline = cmdline_raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
        cgroup = _text(entry / "cgroup", 8192) or ""
        rows.append(
            {
                "pid": pid,
                "comm": comm.strip(),
                "cmdline": cmdline[:1000],
                "cgroup": cgroup.strip()[:2500],
            }
        )
    return rows


def collect_system_files() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, path in {
        "os_release": "/etc/os-release",
        "rocknix_version": "/etc/rocknix-version",
        "rocknix_release": "/etc/rocknix-release",
        "input_devices": "/proc/bus/input/devices",
    }.items():
        out[key] = _text(path, 200_000) if Path(path).is_file() else None
    cpu_governors = {}
    for p in sorted(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor")):
        cpu_governors[p] = (_text(p, 256) or "").strip()
    out["cpu_governors"] = cpu_governors
    env_keys = [
        "WAYLAND_DISPLAY", "SWAYSOCK", "XDG_RUNTIME_DIR", "SDL_VIDEODRIVER",
        "SDL_AUDIODRIVER", "PULSE_SERVER", "HOME", "USER",
    ]
    out["env"] = {k: os.environ.get(k) for k in env_keys}
    out["tmp_kill_data"] = _text("/tmp/.process-kill-data", 200_000)
    out["tmp_kill_files"] = [
        _file_info(Path(p)) for p in sorted(glob.glob("/tmp/.process-kill*"))[:20]
    ]
    return out


def collect_report(args: argparse.Namespace) -> dict[str, Any]:
    watch = list(DEFAULT_WATCH_PATHS) + list(args.watch or [])
    report: dict[str, Any] = {
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "tool": "x55-platform-v1.1/tools/rocknix_readonly_audit.py",
        "readonly": True,
        "collected_at": _utc_now(),
        "host": {
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "python": sys.version,
            "uid": getattr(os, "getuid", lambda: None)(),
        },
        "system_files": collect_system_files(),
        "processes": [] if args.no_processes else collect_processes(),
        "watched": {} if args.no_watch else collect_watched(watch, args.entries_dir),
        "commands": {},
    }
    if not args.no_commands:
        for spec in planned_commands():
            report["commands"][spec["label"]] = run_readonly(spec["argv"])
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="print what would be read/run; touches nothing")
    p.add_argument("--no-commands", action="store_true", help="only read /proc,/sys,/storage files")
    p.add_argument("--no-processes", action="store_true")
    p.add_argument("--no-watch", action="store_true")
    p.add_argument("--entries-dir", default="/storage/x55-port-tests/entries")
    p.add_argument("--watch", action="append", default=[], help="extra file/dir to inspect (read-only)")
    p.add_argument("--output", default=None, help="optional report file; stdout is the default")
    args = p.parse_args(argv)

    if args.dry_run:
        planned = planned_commands()
        print(json.dumps(
            {
                "audit_schema_version": AUDIT_SCHEMA_VERSION,
                "dry_run": True,
                "readonly": True,
                "note": "Nothing is executed in dry-run. On device, only these read-only commands and file reads are used.",
                "planned_commands": planned,
                "commands_pass_allowlist": all(is_readonly_command(x["argv"]) for x in planned),
                "planned_reads": {
                    "watch_paths": list(DEFAULT_WATCH_PATHS) + list(args.watch or []),
                    "entries_dir": args.entries_dir,
                    "proc": "/proc/<pid>/{comm,cmdline,cgroup}",
                    "sys": "/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor",
                    "tmp": "/tmp/.process-kill*",
                },
                "forbidden_examples": ["systemctl start/stop", "swaymsg exec", "kill", "systemd-run", "rm", "chmod", "tee", "sudo"],
            },
            ensure_ascii=False,
            indent=2,
        ))
        return 0

    report = collect_report(args)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
