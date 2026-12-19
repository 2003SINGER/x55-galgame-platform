"""Host-neutral X55 input policy reference implementation.

Design goals mirrored from platform-plan.md:
* radial deadzone 0.16, normalised magnitude ** 1.35, diagonal speed capped
* 600 visible screen pixels/second; every host converts at its own boundary
* cursor auto-hide after 3 seconds (host decides who draws it; exactly one)
* SELECT+START held 0.6 s -> exactly one normal exit request
* L1+SELECT+START evidence cancels the normal request (reserved for ROCKNIX)
* no single-key leaks while a chord is being formed
* focus loss / disconnect / suspend releases every emitted key or button,
  stops all injection, and requires a neutral input before accepting again
* one physical click => exactly one pointer down/up pair; no double click
"""
from __future__ import annotations

import math
from typing import Any, Mapping


class InputCore:
    NEUTRAL_EPS = 0.02

    def __init__(self, resolved: Any, adapter: Any) -> None:
        self.resolved = resolved
        self.doc: Mapping[str, Any] = resolved.document
        self.adapter = adapter
        self.viewport = adapter.viewport
        self.time_ms = 0.0
        self.mode = self.doc["input_mode"]
        self.pointer_cfg = self.doc["pointer"]
        self.cursor_cfg = self.doc["cursor"]
        self.exit_cfg = self.doc["exit"]
        self.focus_cfg = self.doc["input"]["focus"]
        self.disconnect_cfg = self.doc["input"]["disconnect"]
        self.suspend_cfg = self.doc["input"]["suspend"]
        self.dpad_mode = self.doc["input"]["dpad_mode"]

        self.deadzone = float(self.pointer_cfg["deadzone"])
        self.exponent = float(self.pointer_cfg["curve_exponent"])
        self.max_speed = float(self.pointer_cfg["max_speed_px_s"])
        self.dpad_ratio = float(self.pointer_cfg["dpad_speed_ratio"])
        self.hide_after_ms = float(self.cursor_cfg["hide_after_ms"])
        self.exit_hold_ms = float(self.exit_cfg["hold_ms"])
        self.exit_chord = tuple(self.exit_cfg["chord"])
        self.emergency_chord = tuple(self.exit_cfg["emergency_chord"])
        self.exit_enabled = bool(self.exit_cfg.get("normal_chord", True))

        # Bindings.  `start` is handled as a guarded key: it is deferred until
        # release so a SELECT/START chord cannot leak a single START click.
        self._bindings: dict[str, dict[str, str]] = {
            b["source"]: b for b in self.doc["bindings"]
        }

        # Physical input state (kept even while blocked so neutral can be
        # observed after focus returns).
        self.axes: dict[str, float] = {"lx": 0.0, "ly": 0.0}
        self.buttons: set[str] = set()

        self.focused = True
        self.connected = True
        self.suspended = False
        self._blocked = False

        # Pointer is in *screen* coordinates.  Adapters convert it to stage
        # coordinates where necessary.
        out = self.doc["platform"]["output"]
        self.pointer_x = float(out["width"]) / 2.0
        self.pointer_y = float(out["height"]) / 2.0
        self.cursor_visible = False
        self._last_cursor_activity_ms = 0.0

        # Active emitted events, reference-counted by emit value.  This keeps
        # two different actions bound to the same native emit from duplicating
        # a press if both are held, and guarantees balanced releases.
        self._emit_refs: dict[str, int] = {}
        self._active_sources: set[str] = set()
        self._active_actions: dict[str, str] = {}

        # Exit chord / START guard state.  All times use the virtual clock.
        self._chord_started_at: float | None = None
        self._exit_fired = False
        self._exit_canceled = False
        self._emergency_seen = False
        self._start_pending = False
        self._start_guarded = False
        self._chord_guard_released = False

        # Bookkeeping for tests/observability.
        self.events: list[dict[str, Any]] = []
        self.exit_request_count = 0

    # ------------------------------------------------------------------
    # Queries
    @property
    def active(self) -> bool:
        return (
            self.focused
            and self.connected
            and not self.suspended
            and not self._blocked
        )

    @property
    def pointer(self) -> tuple[float, float]:
        return (self.pointer_x, self.pointer_y)

    @property
    def blocked(self) -> bool:
        return self._blocked

    # ------------------------------------------------------------------
    # Physical axis / buttons / focus state
    def set_axis(self, axis: str, value: float) -> None:
        if axis not in ("lx", "ly"):
            raise ValueError("axis must be 'lx' or 'ly'")
        try:
            value = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("axis value must be numeric") from exc
        if not math.isfinite(value):
            raise ValueError("axis value must be finite")
        self.axes[axis] = max(-1.0, min(1.0, value))

    def set_axes(self, lx: float | None = None, ly: float | None = None) -> None:
        if lx is not None:
            self.set_axis("lx", lx)
        if ly is not None:
            self.set_axis("ly", ly)

    def button_down(self, source: str) -> None:
        if source not in {
            "a", "b", "x", "y", "start", "select", "l1", "r1", "l2", "r2",
            "dpad_up", "dpad_down", "dpad_left", "dpad_right",
        }:
            raise ValueError(f"unknown button source: {source!r}")
        if source in self.buttons:
            return
        self.buttons.add(source)

        if source in ("select", "l1"):
            self._on_chord_button_change()
            return
        if source == "start":
            if self.active:
                self._start_pending = True
                self._start_guarded = ("select" in self.buttons) or ("l1" in self.buttons)
            else:
                self._start_pending = False
            self._on_chord_button_change()
            return

        if not self.active:
            return
        if "select" in self.buttons or "l1" in self.buttons:
            # Modifier/chord guard: never leak a normal action while SELECT or
            # the reserved L1 modifier is held.
            return
        binding = self._bindings.get(source)
        if binding is not None:
            self._active_sources.add(source)
            self._active_actions[source] = binding["emit"]
            self._emit_down(binding["emit"], binding["action"], source)

    def button_up(self, source: str) -> None:
        if source not in self.buttons:
            # Still process chord state in case it was cleared by disconnect etc.
            return
        self.buttons.discard(source)

        if source == "start":
            pending = self._start_pending
            guarded = self._start_guarded
            self._start_pending = False
            self._start_guarded = False
            # A tap of START alone is delivered on release, exactly once, and
            # only if it was never part of a guarded combo attempt.
            if pending and not guarded and not self._exit_fired and not self._exit_canceled:
                binding = self._bindings.get("start")
                if binding is not None:
                    # Complete tap: one down/up pair in the same release call.
                    self._emit_down(binding["emit"], binding["action"], "start")
                    self._emit_up(binding["emit"], "start")
            self._on_chord_button_change()
            return

        if source in ("select", "l1"):
            self._on_chord_button_change()
            return

        if source in self._active_sources:
            emit = self._active_actions.pop(source, None)
            self._active_sources.discard(source)
            if emit is not None:
                self._emit_up(emit, source)
        self._on_chord_button_change()

    # Focus / connection / suspend gates --------------------------------
    def set_focus(self, focused: bool) -> None:
        focused = bool(focused)
        if focused == self.focused:
            return
        self.focused = focused
        if not focused:
            self._release_all("focus_lost")
            if self.focus_cfg.get("require_neutral_on_refocus", True):
                self._blocked = True
        else:
            self._blocked = (
                bool(self.focus_cfg.get("require_neutral_on_refocus", True))
                and not self._is_neutral()
            )

    def set_connected(self, connected: bool) -> None:
        connected = bool(connected)
        if connected == self.connected:
            return
        self.connected = connected
        if not connected:
            self._release_all("disconnected")
            # Keep the last observed axes/buttons so a reconnect can require
            # them to be neutral before accepting input again.  A live device
            # will deliver release events after reconnecting; a test/offline
            # caller can drive them explicitly.
            self._blocked = True
        else:
            self._blocked = bool(
                self.disconnect_cfg.get("require_neutral_on_reconnect", True)
            ) and not self._is_neutral()

    def set_suspended(self, suspended: bool) -> None:
        suspended = bool(suspended)
        if suspended == self.suspended:
            return
        self.suspended = suspended
        if suspended:
            self._release_all("suspended")
            self._blocked = bool(self.suspend_cfg.get("require_neutral_on_resume", True))
        else:
            self._blocked = bool(
                self.suspend_cfg.get("require_neutral_on_resume", True)
            ) and not self._is_neutral()

    def set_viewport(self, viewport: Any) -> None:
        self.viewport = viewport
        self.adapter.viewport = viewport
        self._clamp_pointer()
        self.adapter.pointer_move(self.pointer_x, self.pointer_y)
        self.cursor_visible = True
        self._last_cursor_activity_ms = self.time_ms

    # ------------------------------------------------------------------
    # Time advancement and pointer integration
    def advance(self, dt_ms: float) -> None:
        dt_ms = float(dt_ms)
        if not math.isfinite(dt_ms) or dt_ms < 0:
            raise ValueError("dt_ms must be a finite non-negative number")
        self.time_ms += dt_ms

        if self._blocked and self._is_neutral():
            self._blocked = False

        moved = False
        if self.active and self.mode in ("internal_pointer", "system_pointer"):
            vx, vy = self._pointer_vector()
            if vx != 0.0 or vy != 0.0:
                speed = self.max_speed
                dx = vx * speed * (dt_ms / 1000.0)
                dy = vy * speed * (dt_ms / 1000.0)
                old_x, old_y = self.pointer_x, self.pointer_y
                self.pointer_x += dx
                self.pointer_y += dy
                self._clamp_pointer()
                if (self.pointer_x != old_x) or (self.pointer_y != old_y):
                    moved = True
                    self.cursor_visible = True
                    self._last_cursor_activity_ms = self.time_ms
                    self.adapter.pointer_move(self.pointer_x, self.pointer_y)

        # Exit chord timing must be evaluated after time advances.
        self._tick_exit_chord()

        # Cursor auto-hide.  Do not hide before any activity was shown.
        if (
            self.mode in ("internal_pointer", "system_pointer")
            and self.cursor_visible
            and (self.time_ms - self._last_cursor_activity_ms) >= self.hide_after_ms
        ):
            self.cursor_visible = False

        # Host cursor drawing: only an owner=='host' adapter receives drawable
        # cursor state.  No host means no double cursor.
        if self.cursor_owner_is_host:
            self.adapter.cursor_state(self.cursor_visible, self.pointer_x, self.pointer_y)

        if moved:
            self.events.append(
                {"kind": "pointer", "x": self.pointer_x, "y": self.pointer_y, "t_ms": self.time_ms}
            )

    # ------------------------------------------------------------------
    # Internal helpers
    @property
    def cursor_owner_is_host(self) -> bool:
        return self.cursor_cfg.get("owner") == "host" and self.mode != "native"

    def _is_neutral(self) -> bool:
        return (
            not self.buttons
            and abs(self.axes["lx"]) < self.NEUTRAL_EPS
            and abs(self.axes["ly"]) < self.NEUTRAL_EPS
        )

    def _pointer_vector(self) -> tuple[float, float]:
        # Analog stick: radial deadzone on the combined magnitude, then
        # normalise outside the deadzone and apply the response curve.
        lx = self.axes["lx"]
        ly = self.axes["ly"]
        mag = math.hypot(lx, ly)
        vx = vy = 0.0
        if mag >= self.deadzone and mag > 0.0:
            norm = min(1.0, (mag - self.deadzone) / (1.0 - self.deadzone))
            strength = norm ** self.exponent
            vx += (lx / mag) * strength
            vy += (ly / mag) * strength

        # D-pad is either native navigation (bindings) or fine pointer motion.
        if self.dpad_mode == "pointer" and self.mode != "native":
            dx = (1 if "dpad_right" in self.buttons else 0) - (1 if "dpad_left" in self.buttons else 0)
            dy = (1 if "dpad_down" in self.buttons else 0) - (1 if "dpad_up" in self.buttons else 0)
            if dx or dy:
                dm = math.hypot(dx, dy)
                vx += (dx / dm) * self.dpad_ratio
                vy += (dy / dm) * self.dpad_ratio

        # Cap the total vector to 1.0, so diagonal motion never exceeds the
        # 600 screen-px/s maximum and analog + D-pad cannot add past it.
        vm = math.hypot(vx, vy)
        if vm > 1.0:
            vx /= vm
            vy /= vm
        return (vx, vy)

    def _clamp_pointer(self) -> None:
        if self.mode == "native":
            return
        if self.pointer_cfg.get("clamp_to_view", True):
            self.pointer_x, self.pointer_y = self.viewport.clamp_screen(
                self.pointer_x, self.pointer_y
            )
        else:
            out = self.doc["platform"]["output"]
            self.pointer_x = max(0.0, min(float(out["width"]) - 1.0, self.pointer_x))
            self.pointer_y = max(0.0, min(float(out["height"]) - 1.0, self.pointer_y))

    def _show_cursor(self) -> None:
        if self.mode in ("internal_pointer", "system_pointer"):
            self.cursor_visible = True
            self._last_cursor_activity_ms = self.time_ms

    # -- emit synthesis -------------------------------------------------
    def _emit_down(self, emit: str, action: str, source: str) -> None:
        old = self._emit_refs.get(emit, 0)
        self._emit_refs[emit] = old + 1
        if old > 0:
            return  # same native event already down; do not duplicate
        if emit == "pointer_left":
            self._show_cursor()
            self.adapter.pointer_button(0, True, self.pointer_x, self.pointer_y)
        elif emit == "pointer_right":
            self._show_cursor()
            self.adapter.pointer_button(1, True, self.pointer_x, self.pointer_y)
        elif emit.startswith("key:"):
            self.adapter.key(int(emit.split(":", 1)[1], 16), True)
        elif emit.startswith("native:"):
            self.adapter.native(emit.split(":", 1)[1], True)

    def _emit_up(self, emit: str, source: str) -> None:
        old = self._emit_refs.get(emit, 0)
        if old <= 0:
            return
        if old > 1:
            self._emit_refs[emit] = old - 1
            return
        del self._emit_refs[emit]
        if emit == "pointer_left":
            self.adapter.pointer_button(0, False, self.pointer_x, self.pointer_y)
        elif emit == "pointer_right":
            self.adapter.pointer_button(1, False, self.pointer_x, self.pointer_y)
        elif emit.startswith("key:"):
            self.adapter.key(int(emit.split(":", 1)[1], 16), False)
        elif emit.startswith("native:"):
            self.adapter.native(emit.split(":", 1)[1], False)

    def _release_all(self, reason: str) -> None:
        # Release every currently-held synthesized event, regardless of which
        # physical source still appears held.  This is the "no stuck key"
        # guarantee on focus loss / disconnect / suspend.
        for emit in list(self._emit_refs):
            if emit == "pointer_left":
                self.adapter.pointer_button(0, False, self.pointer_x, self.pointer_y)
            elif emit == "pointer_right":
                self.adapter.pointer_button(1, False, self.pointer_x, self.pointer_y)
            elif emit.startswith("key:"):
                self.adapter.key(int(emit.split(":", 1)[1], 16), False)
            elif emit.startswith("native:"):
                self.adapter.native(emit.split(":", 1)[1], False)
        self._emit_refs.clear()
        self._active_sources.clear()
        self._active_actions.clear()
        self._start_pending = False
        self._start_guarded = False
        self._reset_exit_state()
        self.cursor_visible = False
        self.events.append({"kind": "release_all", "reason": reason, "t_ms": self.time_ms})

    # -- exit chord -----------------------------------------------------
    def _reset_exit_state(self) -> None:
        self._chord_started_at = None
        self._exit_fired = False
        self._exit_canceled = False
        self._emergency_seen = False
        self._start_guarded = False

    def _on_chord_button_change(self) -> None:
        keys = self.buttons
        chord_down = all(b in keys for b in self.exit_chord)
        emergency_down = all(b in keys for b in self.emergency_chord)

        # Any press of L1 while START is pending means the START must not leak
        # as a standalone action.
        if "l1" in keys and self._start_pending:
            self._start_guarded = True

        if emergency_down and self.active:
            if not self._emergency_seen:
                self._emergency_seen = True
                self._exit_canceled = True
                self._exit_fired = False
                self.adapter.system_emergency(list(self.emergency_chord))
                self.events.append(
                    {"kind": "system_emergency", "t_ms": self.time_ms}
                )
            return

        if chord_down and self.active:
            if self._exit_canceled:
                return
            if self._chord_started_at is None:
                self._chord_started_at = self.time_ms
        else:
            self._chord_started_at = None
            self._exit_fired = False
            if not chord_down:
                # Re-arm only after both chord buttons are gone.  Keep
                # emergency cancel latched while a chord remains held.
                if not any(b in keys for b in self.exit_chord):
                    self._exit_canceled = False
                    self._emergency_seen = False

        # While select is pressed, a START press is part of a guarded combo.
        if "start" in keys and self._start_pending:
            if "select" in keys or "l1" in keys:
                self._start_guarded = True

    def _tick_exit_chord(self) -> None:
        keys = self.buttons
        if not self.active or not self.exit_enabled:
            return
        chord_down = all(b in keys for b in self.exit_chord)
        if not chord_down or self._exit_canceled or self._exit_fired:
            return
        if self._chord_started_at is None:
            # Chord was formed while we were not active (e.g. focus).  It does
            # not count until a fresh press while active.
            return
        elapsed = self.time_ms - self._chord_started_at
        # Tolerate sub-microsecond float drift at rates such as 30 Hz.
        if elapsed + 1e-6 >= self.exit_hold_ms:
            self._exit_fired = True
            self.exit_request_count += 1
            self.adapter.exit_request("normal_chord")
            self.events.append(
                {"kind": "exit_request", "reason": "normal_chord", "t_ms": self.time_ms}
            )
