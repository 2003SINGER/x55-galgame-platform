"""Command-line entry point for the X55 Platform v1 offline prototype.

Examples (run from D:\\desk\\X55\\x55-platform-v1):
    python -m x55platform validate
    python -m x55platform show aikagi-2 artemis-compat
    python -m x55platform replay --game aikagi-2 --host artemis-compat --hz 60
    python -m x55platform demo
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import ConfigStore, migrate_config_dir, validate_store
from .diagnostics import diagnose_config, preflight
from .launch import LaunchManager, SystemCapabilities
from .replay import horizontal_move_timeline, replay


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _summarize_resolved(r: Any) -> dict[str, Any]:
    return {
        "game_id": r.game_id,
        "host_id": r.host_id,
        "adapter_id": r.adapter_id,
        "lifecycle": r.lifecycle,
        "input_mode": r.input_mode,
        "exit_method": r.exit_method,
        "stage_size": list(r.stage_size),
        "cursor_owner": r.cursor_owner,
        "save_root": r.save_root,
        "save_root_actual": r.save_root_actual,
        "save_root_verified": r.save_root_verified,
        "bindings": r.bindings,
        "pointer": dict(r.pointer),
        "exit": dict(r.document["exit"]),
    }


def cmd_validate(args: argparse.Namespace) -> int:
    store = ConfigStore(args.config)
    summary = validate_store(store)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    store = ConfigStore(args.config)
    r = store.resolve(args.game, args.host)
    _print_json(_summarize_resolved(r))
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    store = ConfigStore(args.config)
    r = store.resolve(args.game, args.host)
    if args.stage:
        sw, sh = args.stage.lower().split("x")
        r = r.with_stage(int(sw), int(sh))
    hz = float(args.hz)
    duration = float(args.duration_ms)
    strength = float(args.strength)
    tl = horizontal_move_timeline(duration_ms=duration, strength=strength)
    result = replay(r, tl, duration, hz)
    out = {
        "game_id": r.game_id,
        "host_id": r.host_id,
        "adapter": r.adapter_id,
        "input_mode": r.input_mode,
        "stage_size": list(r.stage_size),
        "hz": hz,
        "duration_ms": duration,
        "initial_screen": list(result.initial_screen),
        "final_screen": list(result.final_screen),
        "screen_delta": list(result.screen_delta),
        "distance_screen": round(result.distance_screen, 4),
        "final_adapter_target": result.adapter.last_pointer_target(),
        "adapter_target_space": result.adapter.pointer_space,
        "pointer_moves": result.adapter.count("pointer_move"),
    }
    _print_json(out)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    store = ConfigStore(args.config)
    rows: list[dict[str, Any]] = []
    stages = [(1024, 768), (1280, 720), (1920, 1080)]
    rates = [20, 30, 60, 120]
    for host in ("aether", "artemis-compat"):
        base = store.resolve("aikagi-2", host)
        for sw, sh in stages:
            r = base.with_stage(sw, sh)
            for hz in rates:
                res = replay(r, horizontal_move_timeline(500.0, 1.0), 500.0, hz)
                stage_target = None
                if r.input_mode != "native":
                    stage_target = [
                        round(v, 3)
                        for v in r.viewport().screen_to_stage(*res.final_screen)
                    ]
                rows.append(
                    {
                        "host": host,
                        "stage": f"{sw}x{sh}",
                        "hz": hz,
                        "screen_delta": [round(v, 3) for v in res.screen_delta],
                        "distance_screen": round(res.distance_screen, 3),
                        "adapter_target": [
                            round(v, 3) for v in (res.adapter.last_pointer_target() or [])
                        ],
                        "adapter_target_space": res.adapter.pointer_space,
                        "stage_target": stage_target,
                    }
                )
    _print_json({"expected_full_stick_0.5s_screen_px": 300.0, "rows": rows})
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    store = ConfigStore(args.config)
    caps = SystemCapabilities(
        runemu_available=not args.no_runemu,
        games_slice_available=not args.no_games_slice,
        input_sense_available=not args.no_input_sense,
        existing_services=frozenset(args.existing_service or []),
    )
    manager = LaunchManager(store, caps)
    plan = manager.plan(args.game, args.host)
    _print_json(plan.summary())
    return 0


def cmd_diagnose(args: argparse.Namespace) -> int:
    result = diagnose_config(args.config)
    _print_json(result)
    return 0 if result["ok"] else 1


def cmd_paths(args: argparse.Namespace) -> int:
    store = ConfigStore(args.config)
    _print_json({"save_paths": store.path_audit()})
    return 0


def _caps_from_args(args: argparse.Namespace) -> SystemCapabilities:
    return SystemCapabilities(
        runemu_available=not getattr(args, "no_runemu", False),
        games_slice_available=not getattr(args, "no_games_slice", False),
        input_sense_available=not getattr(args, "no_input_sense", False),
        existing_services=frozenset(getattr(args, "existing_service", None) or []),
    )


def cmd_preflight(args: argparse.Namespace) -> int:
    store = ConfigStore(args.config)
    result = preflight(
        store,
        args.game,
        args.host,
        save_write=args.save_write,
        capabilities=_caps_from_args(args),
        lock_dir=args.lock_dir,
    )
    _print_json(result)
    return 0 if result["ok"] else 1


def cmd_migrate_config(args: argparse.Namespace) -> int:
    summary = migrate_config_dir(args.source, args.output, overwrite=args.overwrite)
    _print_json(summary)
    return 0


def build_parser() -> argparse.ArgumentParser:
    root = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(prog="python -m x55platform")
    p.add_argument("--config", default=None, help="config directory (default: bundled config)")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("validate", help="validate all versioned JSON config and inheritance")
    sp.set_defaults(func=cmd_validate)

    sp = sub.add_parser("show", help="show resolved defaults -> host -> game config")
    sp.add_argument("game")
    sp.add_argument("host", nargs="?")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("replay", help="replay 0.5 s full-stick horizontal movement")
    sp.add_argument("--game", default="aikagi-2")
    sp.add_argument("--host", default="aether")
    sp.add_argument("--stage", default=None, help="override stage size, e.g. 1920x1080")
    sp.add_argument("--hz", default="60")
    sp.add_argument("--duration-ms", dest="duration_ms", default="500")
    sp.add_argument("--strength", default="1.0")
    sp.set_defaults(func=cmd_replay)

    sp = sub.add_parser("demo", help="print 20/30/60/120 Hz x three-stage replay matrix")
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("plan", help="show offline launch ownership plan (no commands run)")
    sp.add_argument("game")
    sp.add_argument("host", nargs="?")
    sp.add_argument("--no-runemu", action="store_true")
    sp.add_argument("--no-games-slice", action="store_true")
    sp.add_argument("--no-input-sense", action="store_true")
    sp.add_argument("--existing-service", action="append", default=[])
    sp.set_defaults(func=cmd_plan)

    sp = sub.add_parser("diagnose", help="structured config diagnostics (JSON; non-zero if invalid)")
    sp.set_defaults(func=cmd_diagnose)

    sp = sub.add_parser("paths", help="show declared/actual save path audit")
    sp.set_defaults(func=cmd_paths)

    sp = sub.add_parser("preflight", help="pre-launch checks without starting/acquiring anything")
    sp.add_argument("game")
    sp.add_argument("host", nargs="?")
    sp.add_argument("--save-write", action="store_true")
    sp.add_argument("--lock-dir", default=None)
    sp.add_argument("--no-runemu", action="store_true")
    sp.add_argument("--no-games-slice", action="store_true")
    sp.add_argument("--no-input-sense", action="store_true")
    sp.add_argument("--existing-service", action="append", default=[])
    sp.set_defaults(func=cmd_preflight)

    sp = sub.add_parser("migrate-config", help="write a migrated schema-v2 copy (source untouched)")
    sp.add_argument("--source", required=True)
    sp.add_argument("--output", required=True)
    sp.add_argument("--overwrite", action="store_true")
    sp.set_defaults(func=cmd_migrate_config)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # CLI boundary: clear non-zero + message
        print(f"x55platform: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
