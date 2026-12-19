"""Aspect-preserving viewport math used by the platform input core.

Coordinates are continuous screen pixels in the 1280x720 output.  A visible
region is a closed pixel range [x, x+w-1] x [y, y+h-1].  The game/stage space
is [0, stage_w) x [0, stage_h).  For a 1024x768 stage the visible region is
x=160..1119, y=0..719 (960x720), leaving 160-pixel black bars on both sides.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Viewport:
    screen_w: int
    screen_h: int
    stage_w: int
    stage_h: int
    fit: str
    scale: float
    x: float
    y: float
    w: float
    h: float

    @classmethod
    def fit_stage(
        cls,
        stage_w: int | float,
        stage_h: int | float,
        screen_w: int = 1280,
        screen_h: int = 720,
        fit: str = "contain",
    ) -> "Viewport":
        if fit != "contain":
            raise ValueError(f"unsupported fit mode: {fit}")
        if stage_w <= 0 or stage_h <= 0 or screen_w <= 0 or screen_h <= 0:
            raise ValueError("stage and screen dimensions must be positive")
        scale = min(screen_w / float(stage_w), screen_h / float(stage_h))
        view_w = stage_w * scale
        view_h = stage_h * scale
        x = (screen_w - view_w) / 2.0
        y = (screen_h - view_h) / 2.0
        return cls(
            screen_w=int(screen_w),
            screen_h=int(screen_h),
            stage_w=stage_w,
            stage_h=stage_h,
            fit=fit,
            scale=float(scale),
            x=float(x),
            y=float(y),
            w=float(view_w),
            h=float(view_h),
        )

    # -- visible bounds -------------------------------------------------
    @property
    def left(self) -> float:
        return self.x

    @property
    def right(self) -> float:
        """Last visible screen pixel (inclusive) in the x axis."""
        return self.x + self.w - 1.0

    @property
    def top(self) -> float:
        return self.y

    @property
    def bottom(self) -> float:
        """Last visible screen pixel (inclusive) in the y axis."""
        return self.y + self.h - 1.0

    def contains_screen(self, x: float, y: float) -> bool:
        # Closed visible pixel range; this makes corner hit-testing exact and
        # mirrors the 4:3 result (160..1119, 0..719).
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def clamp_screen(self, x: float, y: float) -> tuple[float, float]:
        if x < self.left:
            x = self.left
        elif x > self.right:
            x = self.right
        if y < self.top:
            y = self.top
        elif y > self.bottom:
            y = self.bottom
        return (float(x), float(y))

    # -- coordinate conversions ----------------------------------------
    def screen_to_stage(self, x: float, y: float) -> tuple[float, float] | None:
        if not self.contains_screen(x, y):
            return None
        return ((x - self.x) / self.scale, (y - self.y) / self.scale)

    def stage_to_screen(self, sx: float, sy: float) -> tuple[float, float]:
        return (self.x + sx * self.scale, self.y + sy * self.scale)

    def stage_visible_bounds(self) -> tuple[float, float, float, float]:
        return (
            self.screen_to_stage(self.left, self.top)[0],  # type: ignore[index]
            self.screen_to_stage(self.left, self.top)[1],  # type: ignore[index]
            self.screen_to_stage(self.right, self.bottom)[0],  # type: ignore[index]
            self.screen_to_stage(self.right, self.bottom)[1],  # type: ignore[index]
        )

    def resized_window(
        self, screen_w: int, screen_h: int, fit: str | None = None
    ) -> "Viewport":
        return Viewport.fit_stage(
            self.stage_w,
            self.stage_h,
            screen_w=screen_w,
            screen_h=screen_h,
            fit=fit or self.fit,
        )

    def with_stage(self, stage_w: int | float, stage_h: int | float) -> "Viewport":
        return Viewport.fit_stage(
            stage_w,
            stage_h,
            screen_w=self.screen_w,
            screen_h=self.screen_h,
            fit=self.fit,
        )
