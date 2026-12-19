"""Deterministic offline input replay (standard library only).

The timeline is processed with a virtual clock.  Frame ticks advance continuous
stick movement; discrete input events are delivered at their exact timestamps,
so a 20 ms click is still seen once even when the simulated render rate is
20 Hz (50 ms frames).

Convention: at a timestamp shared by a frame tick and an input event, the
frame interval ending at that timestamp is integrated with the *old* input,
then the event is applied.  Thus an axis set at t=0 and cleared at t=500
moves for exactly 500 ms at every tested frame rate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .input_core import InputCore
from .viewport import Viewport


@dataclass
class ReplayResult:
    adapter: Any
    core: InputCore
    hz: float
    duration_ms: float
    ticks: int = 0
    initial_screen: tuple[float, float] = (0.0, 0.0)

    @property
    def final_screen(self) -> tuple[float, float]:
        return self.core.pointer

    @property
    def resolved(self) -> Any:
        return self.core.resolved

    @property
    def screen_delta(self) -> tuple[float, float]:
        return (
            self.final_screen[0] - self.initial_screen[0],
            self.final_screen[1] - self.initial_screen[1],
        )

    @property
    def distance_screen(self) -> float:
        dx, dy = self.screen_delta
        return (dx * dx + dy * dy) ** 0.5


class Timeline:
    """Small fluent builder for replay events (all times in milliseconds)."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def axis(self, t_ms: float, lx: float | None = None, ly: float | None = None) -> "Timeline":
        self.events.append({"t_ms": float(t_ms), "kind": "axis", "lx": lx, "ly": ly})
        return self

    def button(self, t_ms: float, source: str, down: bool) -> "Timeline":
        self.events.append(
            {"t_ms": float(t_ms), "kind": "button", "source": source, "down": bool(down)}
        )
        return self

    def press(self, t_ms: float, source: str) -> "Timeline":
        return self.button(t_ms, source, True)

    def release(self, t_ms: float, source: str) -> "Timeline":
        return self.button(t_ms, source, False)

    def focus(self, t_ms: float, focused: bool) -> "Timeline":
        self.events.append({"t_ms": float(t_ms), "kind": "focus", "focused": bool(focused)})
        return self

    def connected(self, t_ms: float, connected: bool) -> "Timeline":
        self.events.append(
            {"t_ms": float(t_ms), "kind": "connected", "connected": bool(connected)}
        )
        return self

    def suspended(self, t_ms: float, suspended: bool) -> "Timeline":
        self.events.append(
            {"t_ms": float(t_ms), "kind": "suspended", "suspended": bool(suspended)}
        )
        return self

    def stage(self, t_ms: float, stage_w: int, stage_h: int, screen: tuple[int, int] = (1280, 720)) -> "Timeline":
        self.events.append(
            {
                "t_ms": float(t_ms),
                "kind": "stage_size",
                "stage_size": [int(stage_w), int(stage_h)],
                "screen": [int(screen[0]), int(screen[1])],
            }
        )
        return self

    def window(self, t_ms: float, screen_w: int, screen_h: int) -> "Timeline":
        self.events.append(
            {"t_ms": float(t_ms), "kind": "window", "screen": [int(screen_w), int(screen_h)]}
        )
        return self


def replay(
    resolved: Any,
    timeline: Iterable[Mapping[str, Any]] | Timeline,
    duration_ms: float,
    hz: float,
    *,
    adapter: Any | None = None,
) -> ReplayResult:
    """Replay a timeline against a resolved config at a simulated frame rate."""
    if hz <= 0:
        raise ValueError("hz must be positive")
    if duration_ms < 0:
        raise ValueError("duration_ms must be non-negative")
    events = list(timeline.events if isinstance(timeline, Timeline) else timeline)
    events.sort(key=lambda e: float(e["t_ms"]))
    for ev in events:
        if float(ev["t_ms"]) < 0:
            raise ValueError("timeline events must not be negative")
        if float(ev["t_ms"]) > duration_ms + 1e-9:
            raise ValueError("timeline event beyond duration")

    adapter = adapter if adapter is not None else resolved.make_adapter()
    core = InputCore(resolved, adapter)
    result = ReplayResult(
        adapter=adapter,
        core=core,
        hz=float(hz),
        duration_ms=float(duration_ms),
        initial_screen=core.pointer,
    )

    dt = 1000.0 / float(hz)
    # integer tick count; for 30 Hz 18 ticks = 600.0 ms up to float rounding.
    n_ticks = int(duration_ms / dt + 1e-9) if duration_ms > 0 else 0
    targets: dict[float, dict[str, list[dict[str, Any]]]] = {}

    def add_target(t: float) -> None:
        # key rounding avoids duplicate ticks from float 33.3333 accumulation.
        key = round(t, 9)
        targets.setdefault(key, {"events": []})

    for i in range(1, n_ticks + 1):
        add_target(i * dt)
    add_target(0.0)
    add_target(duration_ms)
    for ev in events:
        add_target(float(ev["t_ms"]))
    for ev in events:
        targets[round(float(ev["t_ms"]), 9)]["events"].append(ev)

    cur = 0.0
    tick_count = 0
    for key in sorted(targets):
        t = float(key)
        if t > cur + 1e-9:
            core.advance(t - cur)
            cur = t
        # A target that is a regular frame boundary counts as a tick.
        if t > 0 and abs((t / dt) - round(t / dt)) < 1e-6:
            tick_count += 1
        for ev in targets[key]["events"]:
            kind = ev["kind"]
            if kind == "axis":
                core.set_axes(ev.get("lx"), ev.get("ly"))
            elif kind == "button":
                if ev["down"]:
                    core.button_down(ev["source"])
                else:
                    core.button_up(ev["source"])
            elif kind == "focus":
                core.set_focus(bool(ev["focused"]))
            elif kind == "connected":
                core.set_connected(bool(ev["connected"]))
            elif kind == "suspended":
                core.set_suspended(bool(ev["suspended"]))
            elif kind == "stage_size":
                sw, sh = ev["screen"]
                tw, th = ev["stage_size"]
                core.set_viewport(Viewport.fit_stage(tw, th, sw, sh, core.doc["display"]["fit"]))
            elif kind == "window":
                sw, sh = ev["screen"]
                core.set_viewport(
                    Viewport.fit_stage(
                        core.viewport.stage_w,
                        core.viewport.stage_h,
                        sw,
                        sh,
                        core.doc["display"]["fit"],
                    )
                )
            else:
                raise ValueError(f"unknown replay event kind: {kind!r}")
    result.ticks = tick_count
    return result


# ---------------------------------------------------------------------------
# Canonical replay recipes used by docs, CLI and tests
# ---------------------------------------------------------------------------

def horizontal_move_timeline(
    duration_ms: float = 500.0,
    strength: float = 1.0,
    direction: str = "right",
    settle_ms: float = 0.0,
) -> Timeline:
    """Set an axis at t=0 and release it at duration_ms (no extra settle)."""
    lx = ly = 0.0
    if direction == "right":
        lx = strength
    elif direction == "left":
        lx = -strength
    elif direction == "down":
        ly = strength
    elif direction == "up":
        ly = -strength
    else:
        raise ValueError(direction)
    tl = Timeline().axis(0.0, lx=lx, ly=ly)
    tl.axis(duration_ms, lx=0.0, ly=0.0)
    if settle_ms:
        tl.axis(duration_ms + settle_ms, lx=0.0, ly=0.0)
    return tl


def chord_timeline(
    press_ms: float = 100.0,
    release_ms: float = 800.0,
    extra_buttons: Iterable[str] = (),
) -> Timeline:
    tl = Timeline()
    for b in ("select", "start", *extra_buttons):
        tl.press(press_ms, b)
    for b in ("select", "start", *reversed(tuple(extra_buttons))):
        tl.release(release_ms, b)
    return tl
