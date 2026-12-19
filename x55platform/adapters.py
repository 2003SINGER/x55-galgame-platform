"""Simulated host adapters for the X55 Platform offline prototype.

The adapters never launch real programs and never touch real devices.  They
translate the platform's host-neutral actions into the small event vocabulary
that the corresponding real host interface would receive.

Aether (internal screen pointer -> Aether engine pointer events):
    pointer_move(screen) / pointer_button(screen, button, down) / key(code, down)
    native(action, down) / exit_request(reason)

artemis-compat (internal stage pointer -> Lua ClickAt / key onpush):
    pointer_move(stage) / pointer_button(stage, button, down) / key(code, down)
    native(action, down) / exit_request(reason)

native-pad (SDL GameController / Chromium Gamepad style):
    native(action, down) / exit_request(reason); no pointer events at all.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .viewport import Viewport


Event = dict[str, Any]


class BaseSimAdapter:
    adapter_id: str = "base-sim"
    supports_host_cursor: bool = False
    # "screen" means positions passed to the real host are screen pixels;
    # "stage" means screen positions must be converted through the viewport.
    pointer_space: str = "screen"

    def __init__(self, resolved: Any) -> None:
        self.resolved = resolved
        self.doc = resolved.document
        out = self.doc["platform"]["output"]
        stage = self.doc["display"]["stage_size"]
        self.viewport = Viewport.fit_stage(
            stage[0], stage[1], out["width"], out["height"], self.doc["display"]["fit"]
        )
        self.input_mode = self.doc["input_mode"]
        self.host_id = self.doc["host_id"]
        self.events: list[Event] = []
        self.pointer_draws: int = 0
        self.host_cursor_events: list[Event] = []
        self._last_relative_screen: tuple[float, float] | None = None

    # -- view helpers -------------------------------------------------
    def target_coords(self, screen_x: float, screen_y: float) -> tuple[float, float] | None:
        if self.input_mode == "native":
            return None
        if self.pointer_space == "stage":
            return self.viewport.screen_to_stage(screen_x, screen_y)
        return (screen_x, screen_y)

    # -- host event sinks (called by InputCore) ----------------------
    def pointer_move(self, screen_x: float, screen_y: float) -> None:
        if self.input_mode == "native":
            return
        target = self.target_coords(screen_x, screen_y)
        if target is None:
            return
        self.events.append(
            {
                "kind": "pointer_move",
                "space": self.pointer_space,
                "screen": [screen_x, screen_y],
                "target": [target[0], target[1]],
            }
        )
        if self.pointer_space == "system":
            if self._last_relative_screen is None:
                dx, dy = 0.0, 0.0
            else:
                dx = screen_x - self._last_relative_screen[0]
                dy = screen_y - self._last_relative_screen[1]
            self._last_relative_screen = (screen_x, screen_y)
            if dx or dy:
                self.events.append(
                    {"kind": "system_pointer_relative", "dx": dx, "dy": dy}
                )

    def pointer_button(self, button: int, down: bool, screen_x: float, screen_y: float) -> None:
        if self.input_mode == "native":
            return
        target = self.target_coords(screen_x, screen_y)
        if target is None:
            return
        self.events.append(
            {
                "kind": "pointer_button",
                "button": button,
                "down": bool(down),
                "space": self.pointer_space,
                "screen": [screen_x, screen_y],
                "target": [target[0], target[1]],
            }
        )

    def key(self, code: int, down: bool) -> None:
        self.events.append({"kind": "key", "code": int(code), "down": bool(down)})

    def native(self, action: str, down: bool) -> None:
        self.events.append({"kind": "native", "action": action, "down": bool(down)})

    def exit_request(self, reason: str) -> None:
        self.events.append({"kind": "exit_request", "reason": reason})

    def system_emergency(self, buttons: list[str]) -> None:
        # The application does not inject anything here; it only observes that
        # the reserved ROCKNIX chord was claimed by the system owner.
        self.events.append({"kind": "system_emergency", "buttons": list(buttons)})

    # -- host cursor hooks -------------------------------------------
    def cursor_state(self, visible: bool, screen_x: float, screen_y: float) -> None:
        if self.supports_host_cursor and self.draws_host_cursor():
            self.host_cursor_events.append(
                {"visible": bool(visible), "screen": [screen_x, screen_y]}
            )

    def draws_host_cursor(self) -> bool:
        return self.doc.get("cursor", {}).get("owner") == "host"
        # Native/system-owned cursor modes are intentionally NOT drawn here.

    def mark_pointer_draw(self) -> None:
        self.pointer_draws += 1

    # -- inspection helpers ------------------------------------------
    def count(self, kind: str, **filters: Any) -> int:
        n = 0
        for ev in self.events:
            if ev["kind"] != kind:
                continue
            ok = True
            for k, v in filters.items():
                if ev.get(k) != v:
                    ok = False
                    break
            if ok:
                n += 1
        return n

    def pointer_moves(self) -> list[Event]:
        return [e for e in self.events if e["kind"] == "pointer_move"]

    def pointer_buttons(self) -> list[Event]:
        return [e for e in self.events if e["kind"] == "pointer_button"]

    def native_events(self) -> list[Event]:
        return [e for e in self.events if e["kind"] == "native"]

    def exit_requests(self) -> list[Event]:
        return [e for e in self.events if e["kind"] == "exit_request"]

    def last_pointer_target(self) -> list[float] | None:
        moves = self.pointer_moves()
        if not moves:
            return None
        return moves[-1]["target"]


class AetherSimAdapter(BaseSimAdapter):
    adapter_id = "aether-sim"
    supports_host_cursor = True
    pointer_space = "screen"


class ArtemisSimAdapter(BaseSimAdapter):
    adapter_id = "artemis-sim"
    supports_host_cursor = False
    pointer_space = "stage"


class NativePadSimAdapter(BaseSimAdapter):
    adapter_id = "native-pad-sim"
    supports_host_cursor = False
    pointer_space = "screen"

    def pointer_move(self, screen_x: float, screen_y: float) -> None:  # type: ignore[override]
        raise RuntimeError("native input_mode must never produce a pointer_move")

    def pointer_button(self, button: int, down: bool, screen_x: float, screen_y: float) -> None:  # type: ignore[override]
        raise RuntimeError("native input_mode must never produce a pointer_button")


class SystemPointerSimAdapter(BaseSimAdapter):
    """Reference for a host that consumes a system-level relative pointer.

    Not used by any shipped config yet; included so a future yuris/other host
    can reuse the same platform core and model relative cursor motion.
    """

    adapter_id = "system-pointer-sim"
    supports_host_cursor = False
    pointer_space = "system"


ADAPTER_CLASSES: dict[str, type[BaseSimAdapter]] = {
    cls.adapter_id: cls
    for cls in (
        AetherSimAdapter,
        ArtemisSimAdapter,
        NativePadSimAdapter,
        SystemPointerSimAdapter,
    )
}


def register_adapter(cls: type[BaseSimAdapter]) -> None:
    """Register a new adapter implementation without touching platform core."""
    adapter_id = getattr(cls, "adapter_id", None)
    if not isinstance(adapter_id, str) or not adapter_id:
        raise ValueError("adapter class needs a non-empty adapter_id")
    existing = ADAPTER_CLASSES.get(adapter_id)
    if existing is not None and existing is not cls:
        raise ValueError(f"adapter_id already registered: {adapter_id}")
    ADAPTER_CLASSES[adapter_id] = cls


def adapter_class(adapter_id: str) -> type[BaseSimAdapter] | None:
    return ADAPTER_CLASSES.get(adapter_id)
