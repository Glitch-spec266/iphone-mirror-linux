"""The AI agent's pointer, drawn over the mirrored phone: it glides, clicks, holds and drags.

Scrolling looks like a mouse wheel: the pointer stays where it is and arrows fly off the way the page moves."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

ACCENT = (1.0, 0.36, 0.21)
RIPPLE = 0.5  # seconds
TRAIL = 0.35
ARROW, ARROWS_EVERY = 0.6, 0.16  # how long one flies, how often one leaves


def ease(t: float) -> float:
    return 1 - (1 - min(1.0, max(0.0, t))) ** 3


def fit(nx: float, ny: float, widget: tuple[float, float], content: tuple[float, float]) -> tuple[float, float]:
    """From 0..1 on the phone's screen to a place on the widget; the other way is widget_point_to_normalized."""
    scale = min(widget[0] / content[0], widget[1] / content[1])
    w, h = content[0] * scale, content[1] * scale
    return (widget[0] - w) / 2 + nx * w, (widget[1] - h) / 2 + ny * h


class Glide:
    """How the agent sends the pointer somewhere, for every kind of window."""

    _sock: Any
    _at: tuple[float, float]
    show: Callable[..., None]

    def glide(self, x: float, y: float) -> None:
        if not self._sock:
            return
        seconds = min(0.18, 0.08 + math.dist(self._at, (x, y)) / 5000)
        self._at = (x, y)
        self.show("move", x=x, y=y, ms=round(seconds * 1000))
        time.sleep(seconds)


class Motion:
    """Where the pointer is at a given time. Positions are 0..1 on the phone's screen, times are seconds."""

    def __init__(self) -> None:
        self.visible = False
        self.start = self.end = (0.5, 0.5)
        self.began = self.lasts = 0.0
        self.dragging = False
        self.scroll: tuple[int, int] | None = None  # which way the page moves
        self.scroll_from = self.scroll_until = 0.0
        self.held = 0.0  # until when the finger is down
        self.hold_from = 0.0
        self.ripples: list[tuple[float, tuple[float, float]]] = []
        self.trail: list[tuple[float, tuple[float, float]]] = []

    def event(self, e: dict[str, Any], now: float) -> None:
        do = e["do"]
        if do == "say":
            return
        here = self.at(now)
        if do == "leave":
            self.__init__()
            return
        self.visible = True
        self.start = self.end = here
        self.lasts = 0.0
        self.scroll_until = min(self.scroll_until, now)
        self.dragging = False
        self.held = self.hold_from = 0.0
        if do == "swipe" and not e.get("hold"):  # a drag picks something up first
            dx, dy = e["x"] - here[0], e["y"] - here[1]
            self.scroll = (-1 if dx > 0 else 1, 0) if abs(dx) > abs(dy) else (0, -1 if dy > 0 else 1)
            self.scroll_from, self.scroll_until = now, now + max(0.3, e["ms"] / 1000)
        elif do in ("move", "swipe"):
            self.end = (e["x"], e["y"])
            self.began, self.lasts = now + e.get("hold", 0) / 1000, e["ms"] / 1000
            self.dragging = do == "swipe"
            if self.dragging:
                self.ripples.append((now, here))
                self.held = self.began + self.lasts
        elif do == "tap":
            self.ripples += [(now + i * 0.12, here) for i in range(min(10, max(1, int(e.get("n", 1)))))]
            self.held = now + 0.14
        elif do == "press":
            self.hold_from, self.held = now, now + e["ms"] / 1000
        elif do == "search":
            self.scroll = (0, 1 if e.get("down", True) else -1)
            self.scroll_from, self.scroll_until = now, float("inf")

    def at(self, now: float) -> tuple[float, float]:
        t = ease((now - self.began) / self.lasts) if self.lasts else 1.0
        return tuple(a + (b - a) * t for a, b in zip(self.start, self.end))  # type: ignore[return-value]

    def down(self, now: float) -> bool:
        return now < self.held

    def arrows(self, now: float) -> list[float]:
        """How far along each flying arrow is, 0 to 1."""
        if not self.scroll:
            return []
        first = max(0, math.ceil((now - ARROW - self.scroll_from) / ARROWS_EVERY))
        ages = []
        while (left := self.scroll_from + first * ARROWS_EVERY) <= min(now, self.scroll_until):
            ages.append((now - left) / ARROW)
            first += 1
        return [a for a in ages if a < 1]

    def step(self, now: float) -> bool:
        """Keep the trail; False when nothing moves any more."""
        if self.down(now) and self.dragging:
            self.trail.append((now, self.at(now)))
        self.trail = [p for p in self.trail if now - p[0] < TRAIL]
        self.ripples = [r for r in self.ripples if now - r[0] < RIPPLE]
        return self.visible and bool(self.arrows(now) or self.trail or self.ripples or now < max(self.held, self.began + self.lasts) + 0.1)


def make_agent_cursor(content: Callable[[], tuple[float, float]]) -> Any:
    from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

    def color(alpha: float, rgb: tuple[float, float, float] = ACCENT) -> Any:
        c = Gdk.RGBA()
        c.red, c.green, c.blue, c.alpha = *rgb, max(0.0, min(1.0, alpha))
        return c

    def lines(points: list[tuple[float, float]], close: bool = False) -> Any:
        b = Gsk.PathBuilder()
        b.move_to(*points[0])
        for p in points[1:]:
            b.line_to(*p)
        if close:
            b.close()
        return b.to_path()

    def circle(x: float, y: float, r: float) -> Any:
        b = Gsk.PathBuilder()
        b.add_circle(Graphene.Point().init(x, y), r)
        return b.to_path()

    def stroke(width: float, cap: Any = Gsk.LineCap.ROUND) -> Any:
        s = Gsk.Stroke.new(width)
        s.set_line_cap(cap)
        s.set_line_join(Gsk.LineJoin.ROUND)
        return s

    pointer = lines([(0, 0), (6.5, 20), (10.2, 11.6), (18.6, 7.9)], close=True)

    class AgentCursor(Gtk.Widget):
        __gtype_name__ = "IphoneAgentCursor"

        def __init__(self) -> None:
            super().__init__(can_target=False, hexpand=True, vexpand=True)
            self.motion = Motion()
            self._ticking = False

        def show_event(self, event: dict[str, Any]) -> None:
            if not self.get_settings().get_property("gtk-enable-animations") and event["do"] in ("move", "swipe"):
                event = {**event, "ms": 0}
            self.motion.event(event, GLib.get_monotonic_time() / 1e6)
            self.queue_draw()
            if not self._ticking:
                self._ticking = True
                self.add_tick_callback(self._tick)

        def _tick(self, *_: Any) -> bool:
            self._ticking = self.motion.step(GLib.get_monotonic_time() / 1e6)
            self.queue_draw()
            return self._ticking

        def do_snapshot(self, snapshot: Any) -> None:
            m, now = self.motion, GLib.get_monotonic_time() / 1e6
            size = (self.get_width(), self.get_height())
            if not m.visible or not all(size) or not all(content()):
                return

            def place(p: tuple[float, float]) -> tuple[float, float]:
                return fit(*p, size, content())

            for (_, a), (then, b) in zip(m.trail, m.trail[1:]):
                if a != b:
                    left = 1 - (now - then) / TRAIL
                    snapshot.append_stroke(lines([place(a), place(b)]), stroke(2 + 7 * left, Gsk.LineCap.BUTT), color(0.55 * left))
            for then, p in m.ripples:
                t = (now - then) / RIPPLE
                if t >= 0:
                    x, y = place(p)
                    snapshot.append_fill(circle(x, y, 6 + 20 * ease(t)), Gsk.FillRule.WINDING, color(0.3 * (1 - t)))
                    snapshot.append_stroke(circle(x, y, 6 + 26 * ease(t)), stroke(2.5), color(0.95 * (1 - t)))
            x, y = place(m.at(now))
            down = m.down(now)
            if down:
                snapshot.append_fill(circle(x, y, 11), Gsk.FillRule.WINDING, color(0.35))
            if m.hold_from and now < m.held:  # a hold fills up while it lasts
                snapshot.append_stroke(circle(x, y, 11 + 14 * (now - m.hold_from) / max(0.01, m.held - m.hold_from)), stroke(3), color(0.9))
            for age in m.arrows(now):
                dx, dy = m.scroll
                far = 26 + 58 * age
                cx, cy, wing = x + dx * far, y + dy * far, 9 - 3 * age
                tips = [(cx - dy * wing - dx * wing, cy - dx * wing - dy * wing), (cx, cy), (cx + dy * wing - dx * wing, cy + dx * wing - dy * wing)]
                snapshot.append_stroke(lines(tips), stroke(3.2), color((1 - age) ** 0.7))
            snapshot.save()
            snapshot.translate(Graphene.Point().init(x, y))
            grow = 1.15 if down else 1.35
            snapshot.scale(grow, grow)
            snapshot.append_stroke(pointer, stroke(6), color(0.22, (0, 0, 0)))
            snapshot.append_stroke(pointer, stroke(3.5), color(1, (1, 1, 1)))
            snapshot.append_fill(pointer, Gsk.FillRule.WINDING, color(1))
            snapshot.restore()

    return AgentCursor()
