#!/usr/bin/env python3
"""Generate shared Python/C++ input-policy vectors from the Python reference.

Outputs:
  spec/shared_vectors.json  - events + expected summary (language-neutral data)
  spec/shared_vectors.tsv   - same cases in a flat script for cpp/tests runner

Run from the project root:  python tools/generate_shared_vectors.py
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from x55platform.config import ConfigStore  # noqa: E402
from x55platform.replay import (  # noqa: E402
    Timeline,
    chord_timeline,
    horizontal_move_timeline,
    replay,
)

_store_singleton: ConfigStore | None = None


def get_store() -> ConfigStore:
    global _store_singleton
    if _store_singleton is None:
        _store_singleton = ConfigStore()
    return _store_singleton


def summary(res) -> dict[str, float]:
    adapter = res.adapter
    core = res.core
    pb = adapter.pointer_buttons()
    native = adapter.native_events()
    keys = [e for e in adapter.events if e.get("kind") == "key"]
    d = {
        "distance_screen": res.distance_screen,
        "final_screen_x": res.final_screen[0],
        "final_screen_y": res.final_screen[1],
        "cursor_visible": 1 if core.cursor_visible else 0,
        "blocked": 1 if core.blocked else 0,
        "exit_requests": len(adapter.exit_requests()),
        "exit_request_count": core.exit_request_count,
        "system_emergency": adapter.count("system_emergency"),
        "pointer_moves": adapter.count("pointer_move"),
        "pointer_down_0": sum(1 for e in pb if e["button"] == 0 and e["down"]),
        "pointer_up_0": sum(1 for e in pb if e["button"] == 0 and not e["down"]),
        "pointer_down_1": sum(1 for e in pb if e["button"] == 1 and e["down"]),
        "pointer_up_1": sum(1 for e in pb if e["button"] == 1 and not e["down"]),
        "key_down": sum(1 for e in keys if e["down"]),
        "key_up": sum(1 for e in keys if not e["down"]),
        "native_down": sum(1 for e in native if e["down"]),
        "native_up": sum(1 for e in native if not e["down"]),
        "native_events": len(native),
    }
    return d


def case(
    name: str,
    host_id: str,
    tl: Timeline,
    duration_ms: float,
    hz: float,
    *,
    stage: tuple[int, int] | None = None,
) -> dict[str, Any]:
    store = get_store()
    r = store.resolve("aikagi-2", host_id)
    if stage is not None:
        r = r.with_stage(*stage)
    res = replay(r, tl, duration_ms, hz)
    exp = summary(res)
    tol: dict[str, float] = {}
    for k, v in exp.items():
        if isinstance(v, float) and not float(v).is_integer():
            tol[k] = 0.05
        else:
            tol[k] = 0.0
    # distance and final position always need tolerance even for exact whole numbers
    tol["distance_screen"] = 0.05
    tol["final_screen_x"] = 0.05
    tol["final_screen_y"] = 0.05
    return {
        "name": name,
        "host_id": host_id,
        "stage_size": list(r.stage_size),
        "hz": hz,
        "duration_ms": duration_ms,
        "events": tl.events,
        "expected": exp,
        "tolerance": tol,
    }


def tsv_for_case(c: dict[str, Any]) -> list[str]:
    store = get_store()
    r = store.resolve("aikagi-2", c["host_id"])
    if tuple(c["stage_size"]) != r.stage_size:
        r = r.with_stage(*c["stage_size"])
    doc = r.document
    lines = [f"CASE {c['name']}"]
    lines += [
        f"MODE {doc['input_mode']}",
        f"DPAD {doc['input']['dpad_mode']}",
        f"CURSOR_HOST {1 if doc['cursor']['owner'] == 'host' else 0}",
        f"EXIT_NORMAL {1 if doc['exit'].get('normal_chord', True) else 0}",
        f"DEADZONE {doc['pointer']['deadzone']}",
        f"EXPONENT {doc['pointer']['curve_exponent']}",
        f"MAX_SPEED {doc['pointer']['max_speed_px_s']}",
        f"DPAD_RATIO {doc['pointer']['dpad_speed_ratio']}",
        f"HIDE_MS {doc['cursor']['hide_after_ms']}",
        f"HOLD_MS {doc['exit']['hold_ms']}",
        "SCREEN 1280 720",
        f"STAGE {c['stage_size'][0]} {c['stage_size'][1]}",
    ]
    for b in r.bindings:
        lines.append(f"BIND {b['source']} {b['emit']}")
    lines.append(f"HZ {c['hz']}")
    lines.append(f"DURATION {c['duration_ms']}")
    for e in c["events"]:
        kind = e["kind"]
        t = e["t_ms"]
        if kind == "axis":
            lines.append(f"AXIS {t} {e.get('lx') if e.get('lx') is not None else 0.0} {e.get('ly') if e.get('ly') is not None else 0.0}")
        elif kind == "button":
            lines.append(f"BUTTON {t} {e['source']} {1 if e['down'] else 0}")
        elif kind == "focus":
            lines.append(f"FOCUS {t} {1 if e['focused'] else 0}")
        elif kind == "connected":
            lines.append(f"CONNECTED {t} {1 if e['connected'] else 0}")
        elif kind == "suspended":
            lines.append(f"SUSPENDED {t} {1 if e['suspended'] else 0}")
        elif kind == "stage_size":
            sw, sh = e["screen"]
            tw, th = e["stage_size"]
            lines.append(f"STAGE_AT {t} {tw} {th} {sw} {sh}")
        elif kind == "window":
            sw, sh = e["screen"]
            lines.append(f"STAGE_AT {t} {c['stage_size'][0]} {c['stage_size'][1]} {sw} {sh}")
        else:
            raise ValueError(kind)
    lines.append("END")
    return lines


def build_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []

    # --- pointer curve / speeds / frame-rate independence ----------------
    for hz in (20, 30, 60, 120):
        cases.append(case(f"full_right_{hz}", "aether", horizontal_move_timeline(500, 1.0), 500, hz))
    cases.append(case("artemis_1024_full_right_60", "artemis-compat", horizontal_move_timeline(500, 1.0), 500, 60))
    cases.append(case("artemis_ultrawide_full_right_60", "artemis-compat", horizontal_move_timeline(500, 1.0), 500, 60, stage=(2560, 1080)))
    cases.append(
        case(
            "diagonal_200ms_60",
            "aether",
            Timeline().axis(0, lx=1.0, ly=1.0).axis(200, lx=0.0, ly=0.0),
            200,
            60,
        )
    )
    cases.append(case("below_deadzone_60", "aether", horizontal_move_timeline(500, 0.15), 500, 60))
    cases.append(case("half_stick_1000_60", "aether", horizontal_move_timeline(1000, 0.5), 1000, 60))

    # --- cursor auto hide -------------------------------------------------
    move_tl = Timeline().axis(0, lx=1.0).axis(500, lx=0.0)
    cases.append(case("cursor_visible_3499_60", "aether", move_tl, 3499, 60))
    cases.append(case("cursor_hidden_3500_60", "aether", move_tl, 3500, 60))

    # --- clicks / native / start guard -----------------------------------
    cases.append(
        case(
            "short_click_20hz_aether",
            "aether",
            Timeline().press(10, "a").release(30, "a"),
            100,
            20,
        )
    )
    cases.append(
        case(
            "short_click_and_back_60hz_artemis",
            "artemis-compat",
            Timeline().press(10, "a").release(30, "a").press(60, "b").release(80, "b"),
            120,
            60,
        )
    )
    cases.append(
        case(
            "native_tap_60",
            "native-pad",
            Timeline().press(10, "a").release(40, "a"),
            100,
            60,
        )
    )
    cases.append(
        case(
            "start_alone_aether_60",
            "aether",
            Timeline().press(100, "start").release(250, "start"),
            400,
            60,
        )
    )

    # --- exit chords ------------------------------------------------------
    cases.append(case("exit_chord_60", "aether", chord_timeline(100, 800), 1000, 60))
    cases.append(case("exit_chord_20hz", "aether", chord_timeline(100, 800), 1000, 20))
    cases.append(case("exit_triple_l1_60", "aether", chord_timeline(100, 800, extra_buttons=("l1",)), 1000, 60))
    cases.append(
        case(
            "start_then_select_60",
            "aether",
            Timeline().press(100, "start").press(150, "select").release(800, "select").release(800, "start"),
            1000,
            60,
        )
    )
    cases.append(case("native_exit_chord_60", "native-pad", chord_timeline(100, 800), 1000, 60))

    # --- focus / disconnect / suspend ------------------------------------
    focus_tl = (
        Timeline()
        .axis(0, lx=1.0)
        .press(10, "a").press(10, "x")
        .focus(200, False)
        .focus(300, True)
        .release(400, "a").release(400, "x").axis(400, lx=0.0)
        .axis(500, lx=1.0).axis(600, lx=0.0)
    )
    cases.append(case("focus_loss_neutral_gate_60", "aether", focus_tl, 600, 60))

    conn_tl = (
        Timeline()
        .axis(0, lx=1.0)
        .press(10, "a")
        .connected(200, False)
        .connected(300, True)
        .release(400, "a").axis(400, lx=0.0)
        .axis(500, lx=1.0).axis(600, lx=0.0)
    )
    cases.append(case("disconnect_neutral_gate_60", "aether", conn_tl, 600, 60))

    # --- dpad pointer / window resize ------------------------------------
    cases.append(
        case(
            "artemis_dpad_pointer_60",
            "artemis-compat",
            Timeline().press(0, "dpad_right").release(500, "dpad_right"),
            500,
            60,
        )
    )
    cases.append(
        case(
            "artemis_window_resize_60",
            "artemis-compat",
            Timeline().axis(0, lx=1.0).window(800, 1024, 768).axis(800, lx=0.0),
            800,
            60,
        )
    )
    return cases


if __name__ == "__main__":
    get_store()
    cases = build_cases()
    out_dir = ROOT / "spec"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_doc = {
        "vector_schema_version": 1,
        "policy_version": "x55-platform-v1.1",
        "generated_by": "tools/generate_shared_vectors.py",
        "python_reference": "x55platform/input_core.py + x55platform/viewport.py + x55platform/replay.py",
        "cpp_header": "cpp/include/x55/input_policy.hpp",
        "summary_fields": sorted(cases[0]["expected"]) if cases else [],
        "cases": cases,
    }
    (out_dir / "shared_vectors.json").write_text(
        json.dumps(json_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tsv_lines: list[str] = [
        "# X55 shared input policy vectors (generated; do not edit by hand)",
        "# Python: tests/test_cpp_parity.py; C++: cpp/tests/shared_vector_runner.cpp",
    ]
    for c in cases:
        tsv_lines += tsv_for_case(c)
    (out_dir / "shared_vectors.tsv").write_text("\n".join(tsv_lines) + "\n", encoding="utf-8")
    print(f"wrote {len(cases)} cases to spec/shared_vectors.json and .tsv")
