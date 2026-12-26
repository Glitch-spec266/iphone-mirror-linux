"""Stdio MCP client and input/coordinate bridge for Derrors/iphone-control."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "iphone-mirror"


def agent_socket() -> Path:
    """Where the window listens for what an AI agent is doing. Only this user can reach it."""
    return Path(os.environ.get("XDG_RUNTIME_DIR") or DATA_DIR) / "iphone-mirror" / "agent.sock"


def find_program(name: str) -> str | None:
    """The build that install.sh made, else the one on this computer."""
    for own in (DATA_DIR / "bin" / name, Path.home() / ".local" / "bin" / name):
        if own.is_file() and os.access(own, os.X_OK):
            return str(own)
    return shutil.which(name)


def sanitized_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Build subprocess env with IPHONE_CONTROL_DEV_TOOLS explicitly removed."""
    env = dict(base if base is not None else os.environ)
    env.pop("IPHONE_CONTROL_DEV_TOOLS", None)
    return env


def widget_point_to_normalized(
    wx: float,
    wy: float,
    widget_w: float,
    widget_h: float,
    content_w: float,
    content_h: float,
) -> tuple[float, float] | None:
    """Convert widget coordinates inside an aspect-fit canvas into [0..1] coords."""
    if widget_w <= 0 or widget_h <= 0 or content_w <= 0 or content_h <= 0:
        return None
    scale = min(widget_w / content_w, widget_h / content_h)
    draw_w = content_w * scale
    draw_h = content_h * scale
    off_x = (widget_w - draw_w) / 2.0
    off_y = (widget_h - draw_h) / 2.0
    if wx < off_x or wy < off_y or wx > off_x + draw_w or wy > off_y + draw_h:
        return None
    return (wx - off_x) / draw_w, (wy - off_y) / draw_h


@dataclass(frozen=True)
class McpToolResult:
    text: str
    image_bytes: bytes | None = None
    image_mime: str | None = None
    raw: dict[str, Any] | None = None


class IphoneControlMcpClient:
    """Thread-safe JSON-RPC 2.0 stdio client for `iphone-control mcp --local`."""

    def __init__(self, command: list[str] | None = None) -> None:
        if command is None:
            binary = find_program("iphone-control")
            if not binary:
                raise FileNotFoundError(
                    "iphone-control not found: run install.sh"
                )
            command = [binary, "mcp", "--local"]
        self._command = list(command)
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self._next_id = 1
        self._tool_schemas: dict[str, dict[str, Any]] = {}

    def start(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return self._tool_schemas
            self._proc = subprocess.Popen(
                self._command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=sanitized_env(),
            )
            init_resp = self._rpc_locked(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "iphone-mirror-linux", "version": "0.1.0"},
                },
            )
            self._notify_locked("notifications/initialized", {})
            tools_resp = self._rpc_locked("tools/list", {})
            self._tool_schemas = {
                t["name"]: (t.get("inputSchema") or {})
                for t in tools_resp.get("tools", [])
                if isinstance(t, dict) and t.get("name")
            }
            _ = init_resp
            return self._tool_schemas

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass

    def _send_line_locked(self, payload: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            raise RuntimeError("iphone-control MCP process is not running")
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(line)
        self._proc.stdin.flush()

    def _notify_locked(self, method: str, params: dict[str, Any]) -> None:
        self._send_line_locked({"jsonrpc": "2.0", "method": method, "params": params})

    def _rpc_locked(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        self._send_line_locked(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        )
        assert self._proc and self._proc.stdout
        while True:
            raw = self._proc.stdout.readline()
            if not raw:
                err = ""
                if self._proc.stderr:
                    err = self._proc.stderr.read().decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"iphone-control MCP closed stdout ({err or 'EOF'})")
            msg = json.loads(raw.decode("utf-8"))
            if msg.get("id") != req_id:
                continue
            if "error" in msg and msg["error"] is not None:
                raise RuntimeError(f"MCP error on {method}: {msg['error']}")
            return msg.get("result") or {}

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> McpToolResult:
        if self._proc is not None and self._proc.poll() is not None:
            self.start()  # it ended, for example because the service restarted
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                raise RuntimeError("MCP client not started")
            # An answer that never comes would block every later call: end the process, the next call starts a new one.
            stuck = threading.Timer(45, proc.kill)
            stuck.daemon = True
            stuck.start()
            try:
                res = self._rpc_locked(
                    "tools/call",
                    {"name": name, "arguments": arguments or {}},
                )
            finally:
                stuck.cancel()
        if res.get("isError"):
            texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
            raise RuntimeError("\n".join(texts).strip() or f"{name} failed")
        texts: list[str] = []
        img_bytes: bytes | None = None
        img_mime: str | None = None
        for item in res.get("content", []):
            if item.get("type") == "text":
                texts.append(str(item.get("text") or ""))
            elif item.get("type") == "image" and img_bytes is None:
                data = item.get("data")
                if isinstance(data, str) and data:
                    img_bytes = base64.b64decode(data)
                    img_mime = str(item.get("mimeType") or "image/png")
        return McpToolResult(
            text="\n".join(texts).strip(),
            image_bytes=img_bytes,
            image_mime=img_mime,
            raw=res,
        )

    def _schema_props(self, tool_name: str) -> set[str]:
        return set((self._tool_schemas.get(tool_name) or {}).get("properties", {}).keys())

    def status(self) -> McpToolResult:
        return self.call_tool("iphone_status", {})

    def screenshot(self) -> McpToolResult:
        return self.call_tool("iphone_screenshot", {})

    def tap(self, x: int, y: int) -> McpToolResult:
        return self.call_tool("iphone_tap", {"x": int(x), "y": int(y)})

    def long_press(self, x: int, y: int, seconds: float = 0.7) -> McpToolResult:
        props = self._schema_props("iphone_long_press")
        args: dict[str, Any] = {"x": int(x), "y": int(y)}
        if "duration" in props:
            args["duration"] = float(seconds)
        elif "seconds" in props:
            args["seconds"] = float(seconds)
        return self.call_tool("iphone_long_press", args)

    def swipe(
        self,
        from_x: int,
        from_y: int,
        to_x: int,
        to_y: int,
        duration: float = 0.3,
    ) -> McpToolResult:
        props = self._schema_props("iphone_swipe")
        args: dict[str, Any] = {
            "from_x": int(from_x),
            "from_y": int(from_y),
            "to_x": int(to_x),
            "to_y": int(to_y),
        }
        if not props or "duration" in props:
            args["duration"] = float(duration)
        elif "seconds" in props:
            args["seconds"] = float(duration)
        elif "duration_ms" in props:
            args["duration_ms"] = int(duration * 1000)
        return self.call_tool("iphone_swipe", args)

    def drag(self, x1: float, y1: float, x2: float, y2: float, seconds: float = 0.15) -> None:
        """A finger from one point to another, at once; the same point twice is a tap."""
        phone_op({"op": "touch", "phase": "down", "x": x1, "y": y1})
        for i in range(1, 11):
            time.sleep(seconds / 10)
            phone_op({"op": "touch", "phase": "move", "x": x1 + (x2 - x1) * i / 10, "y": y1 + (y2 - y1) * i / 10})
        phone_op({"op": "touch", "phase": "up", "x": x2, "y": y2})

    def type_text(self, text: str, submit: bool = False, replace: bool = False) -> McpToolResult:
        props = self._schema_props("iphone_type_text")
        args: dict[str, Any] = {"text": text}
        if (not props or "submit" in props) and submit:
            args["submit"] = True
        if (not props or "replace" in props) and replace:
            args["replace"] = True
        return self.call_tool("iphone_type_text", args)

    def press_button(self, button: str) -> McpToolResult:
        return self.call_tool("iphone_press_button", {"button": button})

    def launch_app(self, app: str) -> McpToolResult:
        return self.call_tool("iphone_launch_app", {"app": app})


def service_socket() -> Path:
    """Where the iphone-control service listens; the same rule as its own."""
    if own := os.environ.get("ICTL_SOCKET"):
        return Path(own)
    if runtime := os.environ.get("XDG_RUNTIME_DIR"):
        return Path(runtime) / "iphone-control" / "ctl.sock"
    if sys.platform == "linux":
        return Path(f"/run/user/{os.getuid()}/iphone-control/ctl.sock")
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "iphone-control" / "ctl.sock"


def pipe_name(path: Path) -> str:
    """On Windows the service listens on a named pipe, named after the path the socket would have."""
    return "\\\\.\\pipe\\ictl-" + hashlib.sha256(os.path.abspath(path).lower().encode()).hexdigest()


def trusted_owner(handle: int) -> bool:
    """Whether a pipe belongs to this user, Windows itself or the administrators; anyone may make a pipe of that name first."""
    import ctypes
    from ctypes import wintypes

    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    owner, descriptor, name, mine = ctypes.c_void_p(), ctypes.c_void_p(), wintypes.LPWSTR(), wintypes.BOOL()
    kernel_object, owner_only = 6, 1
    if api.GetSecurityInfo(wintypes.HANDLE(handle), kernel_object, owner_only, ctypes.byref(owner), None, None, None, ctypes.byref(descriptor)):
        return False
    try:
        if not api.ConvertSidToStringSidW(owner, ctypes.byref(name)):
            return False
        sid = name.value
        kernel.LocalFree(ctypes.cast(name, ctypes.c_void_p))
        return sid in ("S-1-5-18", "S-1-5-32-544") or bool(api.CheckTokenMembership(None, owner, ctypes.byref(mine)) and mine.value)
    finally:
        kernel.LocalFree(descriptor)


def open_pipe(name: str) -> io.FileIO:
    import _winapi
    import msvcrt

    identify_only = 0x110000  # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION: the other end can't act as this user
    until = time.monotonic() + 5
    while True:
        try:
            handle = _winapi.CreateFile(name, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0, 0, _winapi.OPEN_EXISTING, identify_only, 0)
            break
        except OSError as exc:
            if exc.winerror != _winapi.ERROR_PIPE_BUSY or time.monotonic() > until:
                raise
            time.sleep(0.02)
    if not trusted_owner(handle):
        _winapi.CloseHandle(handle)
        raise PermissionError(f"{name} belongs to another user")
    return io.FileIO(msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY), "r+")


@contextlib.contextmanager
def service_stream(request: dict[str, Any], timeout: float | None = None) -> Iterator[tuple[dict[str, Any], Callable[[int], bytes]]]:
    """Ask the iphone-control service something: its answer, and a way to read what follows it."""
    line = (json.dumps({**request, "lang": "en"}) + "\n").encode()
    if sys.platform == "win32":
        # shortcut: no timeout on a pipe; the service answers or closes it
        with open_pipe(pipe_name(service_socket())) as pipe:
            pipe.write(line)
            reply = io.BufferedReader(pipe, 1 << 16)
            yield json.loads(reply.readline() or b"{}"), reply.read1
        return
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        sock.connect(str(service_socket()))
        sock.sendall(line)
        with sock.makefile("rb", 1 << 16) as reply:
            yield json.loads(reply.readline() or b"{}"), reply.read1


def phone_op(request: dict[str, Any]) -> dict[str, Any]:
    """One request straight to the iphone-control service, without the waiting that its MCP tools add."""
    try:
        with service_stream({**request, "cancel_on_close": True}, timeout=10) as (answer, _):
            pass
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"the phone service did not answer: {exc}") from exc
    if answer.get("kind") != "text":
        raise RuntimeError(str(answer.get("message") or "the phone did not take the touch"))
    return answer


def takes_keys() -> bool:
    """Whether the service has live keys (iphone-control after 0.5.5); an older one can only paste text."""
    try:
        phone_op({"op": "keys", "keys": [{"key": 0}]})  # no such key: refused, and nothing is pressed
    except RuntimeError as exc:
        return "malformed request" not in str(exc)  # 0.5.5 or older, or built with the first version of our patch
    return True


# Linux key code: USB HID usage, so the phone reads the key by its own keyboard layout.
KEY_USAGES = {
    1: 0x29, 14: 0x2A, 15: 0x2B, 28: 0x28, 96: 0x28, 57: 0x2C,  # Esc, Backspace, Tab, Return, Enter, Space
    **{2 + i: 0x1E + i for i in range(10)},  # 1 to 0
    **{first + i: ord(c) - ord("a") + 4 for first, row in ((16, "qwertyuiop"), (30, "asdfghjkl"), (44, "zxcvbnm")) for i, c in enumerate(row)},
    12: 0x2D, 13: 0x2E, 26: 0x2F, 27: 0x30, 43: 0x31, 39: 0x33, 40: 0x34, 41: 0x35, 51: 0x36, 52: 0x37, 53: 0x38, 86: 0x64,  # - = [ ] \\ ; ' ` , . / <
    102: 0x4A, 104: 0x4B, 111: 0x4C, 107: 0x4D, 109: 0x4E, 106: 0x4F, 105: 0x50, 108: 0x51, 103: 0x52,  # Home PgUp Del End PgDn, arrows
}


def hardware_key(code: int, char: str, shift: bool, alt: bool, ctrl: bool) -> tuple[int, list[int]] | None:
    """A key press as (usage, modifiers) for the phone, Ctrl as Command; None if it is no key there."""
    if code not in KEY_USAGES or char > "~":
        return None
    if char.isalpha() and not ctrl:
        shift = char.isupper()  # Caps Lock
    return KEY_USAGES[code], [usage for on, usage in ((shift, 0xE1), (alt, 0xE2), (ctrl, 0xE3)) if on]


MAX_KEYS = 64  # the service takes no more in one request


class LiveTouch:
    """One finger on the phone that follows the pointer, and the keyboard, in the order they were used.

    Only the newest position waits to be sent, so a slow link makes the finger skip, never run behind.
    When the phone refuses touches, it is asked again by itself, less and less often: iOS can refuse for a minute or two
    after a control session closed, and every try in that time may make it longer.
    """

    WAITS = (1, 5, 20, 60, 120)
    STALE = 2.0  # a press that waited longer than this is dropped: the picture has moved on

    def __init__(self, failed: Any = None, send: Any = phone_op, recovered: Any = None) -> None:
        self._failed, self._send, self._recovered = failed, send, recovered
        self._queue: list[tuple[str, Any, Any, float]] = []
        self._cv = threading.Condition()
        self._warm = 0.0
        self._fails = 0
        self._retry_at = 0.0
        self._wanted = 0.0  # when the user last pointed at the phone
        threading.Thread(target=self._run, daemon=True).start()

    def _put(self, phase: str, x: Any, y: Any) -> None:
        with self._cv:
            if phase == "move" and self._queue and self._queue[-1][0] == "move":
                self._queue.pop()
            self._queue.append((phase, x, y, time.monotonic()))
            self._wanted = time.monotonic()
            self._cv.notify()

    def down(self, x: float, y: float) -> None:
        self._put("down", round(x, 1), round(y, 1))

    def move(self, x: float, y: float) -> None:
        self._put("move", round(x, 1), round(y, 1))

    def up(self, x: float, y: float) -> None:
        self._put("up", round(x, 1), round(y, 1))

    def key(self, usage: int, modifiers: list[int] | None = None) -> None:
        self._put("key", usage, modifiers or [])

    def warm(self) -> None:
        """Opening the touch connection takes half a second and it closes when idle: do it before the first touch."""
        self._wanted = time.monotonic()
        if self._wanted - self._warm > 20 and not self._fails:
            self._warm = self._wanted
            self._put("prepare", 0, 0)

    def _failure(self, message: str) -> None:
        # A service that is down or restarting refuses nothing: look again every second.
        wait = 1 if "did not answer" in message and "timed out" not in message else self.WAITS[min(self._fails, len(self.WAITS) - 1)]
        self._fails += 1
        self._retry_at = time.monotonic() + wait
        if self._failed:
            self._failed(f"No touch, trying again in {wait} s: {message}")

    def _worked(self) -> None:
        if self._fails and self._recovered:
            self._recovered()
        self._fails = 0

    def _run(self) -> None:
        held: tuple[float, float] | None = None
        pressed = False  # the phone has had a down and no up
        while True:
            with self._cv:
                if not self._queue:
                    self._cv.wait(0.1 if held else max(0.02, self._retry_at - time.monotonic()) if self._fails else None)
                now = time.monotonic()
                keys: list[dict[str, Any]] = []
                if self._queue:
                    phase, x, y, since = self._queue.pop(0)
                    if phase == "key":
                        keys.append({"key": x, "modifiers": y})
                    while 0 < len(keys) < MAX_KEYS and self._queue and self._queue[0][0] == "key":  # typed while the last ones were on their way
                        _, x, y, _ = self._queue.pop(0)
                        keys.append({"key": x, "modifiers": y})
                elif held:
                    phase, x, y, since = "move", *held, now  # a real finger keeps reporting while it rests: long press, app switcher
                elif self._fails and now >= self._retry_at:
                    if now - self._wanted > 180:  # nobody is there: leave the phone its microphone
                        self._retry_at = now + 5
                        continue
                    phase, x, y, since = "prepare", 0, 0, now
                else:
                    continue
            if phase == "move" and not held or phase == "up" and not pressed:
                continue  # its press failed
            if phase == "prepare" and pressed:
                continue  # already open, and it must not end the stroke
            if phase in ("down", "prepare", "key") and now < self._retry_at and self._fails:
                continue
            if phase in ("down", "prepare") and now - since > self.STALE:
                continue
            try:
                if keys:
                    self._send({"op": "keys", "keys": keys})
                else:
                    self._send({"op": "touch", "phase": phase, "x": x, "y": y})
                    held = (x, y) if phase in ("down", "move") else None
                    pressed = phase in ("down", "move")
                self._worked()
            except Exception as exc:  # whatever it is, this thread must live on: without it no touch works again
                held = None
                if phase == "up":
                    pressed = False
                self._failure(str(exc))


class TwoFingerSwipe:
    """Two fingers on the trackpad become one finger on the phone, from where a thumb would start.

    A stroke stays on one axis: pages sideways, or scrolling. From the top edge, down opens Control Center on the
    right and Notification Center elsewhere, as on the phone. Inside an app iOS ignores touches from the bottom edge, so there up means home() and sideways
    switch(1) for the app before, switch(-1) for the one after.
    """

    def __init__(self, touch: Any, home: Any, switch: Any) -> None:
        self.touch, self.home, self.switch, self.on = touch, home, switch, False
        self.dx = self.dy = self.x = self.y = 0.0
        self.axis = ""

    def scroll(self, dx: float, dy: float, at: tuple[float, float], w: float, h: float) -> None:
        """The fingers moved by (dx, dy) phone points; `at` is where the pointer is on the phone."""
        if not self.on:
            self.dx, self.dy = self.dx + dx, self.dy + dy
            dx, dy = self.dx, self.dy
            bottom = at[1] > h - 34
            if max(abs(dx), abs(dy)) < (50 if bottom else 10):  # sideways and up-down arrive separately: wait until the direction is clear
                return
            self.on = True
            if bottom:
                self.axis = "done"  # one action per stroke
                if abs(dx) > abs(dy):
                    self.switch(1 if dx > 0 else -1)
                elif dy < 0:
                    self.home()
                return
            self._start(dx, dy, at, w, h)
        if self.axis == "done":
            return
        if self.axis == "x":
            self.x = min(w - 1, max(0, self.x + dx))
        else:
            self.y = min(h - 1, max(0, self.y + dy))
        if self.axis == "y" and not 40 <= self.y <= h - 40:  # out of room: lift and carry on, like a second stroke
            self.touch.up(self.x, min(h - 40, max(40, self.y)))
            self.y = h - 90 if dy < 0 else 90
            self.touch.down(self.x, self.y)
            return
        self.touch.move(self.x, self.y)

    def _start(self, dx: float, dy: float, at: tuple[float, float], w: float, h: float) -> None:
        self.x, self.y = at
        if self.y < 54 and dy > abs(dx):  # the status bar; iOS only takes these from the very edge
            self.axis, self.y = "top", 0
            self.x = w - 13 if self.x > w * 2 / 3 else min(w / 2, max(30, self.x))
        elif abs(dx) > abs(dy):  # room for a full swipe, wherever the pointer is
            self.axis, self.x = "x", w * 0.9 if dx < 0 else w * 0.1
        else:
            self.axis, self.x = "y", min(w - 30, max(30, self.x))
        if self.axis != "top":
            self.y = min(h - 90, max(90, self.y))
        self.touch.down(self.x, self.y)

    def end(self) -> None:
        if self.on and self.axis != "done":
            self.touch.up(self.x, self.y)
        self.on = False
        self.dx = self.dy = 0.0


def go_home(press_home: Any, touch: Any, w: float, h: float, pause: float = 0.012) -> None:
    """Home, also out of Notification Center: the service takes that for a system alert and does not press Home.

    A finger from the very bottom does close it, although iOS ignores the same finger inside an app.
    """
    if "system alert" not in press_home().text:
        return
    touch.down(w / 2, h)
    for step in range(1, 16):
        time.sleep(pause)
        touch.move(w / 2, h - step * h * 0.04)
    touch.up(w / 2, h * 0.4)


class RecentApps:
    """The order the phone's apps were used in, for swiping between them."""

    def __init__(self) -> None:
        self.apps: list[str] = []
        self.at = 0
        self.home = True

    def seen(self, app: str | None) -> None:
        self.home = not app or app == "com.apple.springboard"
        if self.home or not app or (self.apps and self.apps[self.at] == app):
            return
        self.apps = [app] + [a for a in self.apps if a != app]
        self.at = 0

    def step(self, by: int) -> str | None:
        """The app that is `by` places older. From the Home Screen the last one comes back, as on the phone."""
        to = self.at if self.home else self.at + by
        if not 0 <= to < len(self.apps):
            return None
        self.at = to
        return self.apps[to]


def start_mirroring(phone: Any, receiver: str, pin: str, showing: Any, say: Any, stopped: Any, pause: float = 1.0, tries: int = 3) -> None:
    """Make the phone mirror itself to `receiver`: Control Center, Screen Mirroring, the receiver, and its PIN the first time.

    showing() is true once video arrives, say(text) shows progress, stopped() is true when the window is gone.
    """

    def call(tool: str, args: dict[str, Any]) -> McpToolResult:
        # The link to the phone drops for a second when mirroring starts; these errors mean that nothing was done.
        for left in (2, 1, 0):
            try:
                return phone.call_tool(tool, args)
            except RuntimeError as exc:
                if not left or stopped() or not re.search(r"not sent|connection changed|connection closed|socket io|touch down again", str(exc)):
                    raise
                time.sleep(pause * 1.5)
        raise AssertionError

    picked = False

    def screen() -> str:
        return call("iphone_list_elements", {}).text

    def tap(found: str) -> None:
        """Press what iphone_wait_for found, at once: iphone_tap_element first waits for the screen to rest, up to 4 s."""
        at = re.search(r"@\((\d+),(\d+)\)", found)
        if not at:
            raise RuntimeError(f"no position in: {found}")
        x, y = int(at[1]), int(at[2])
        phone.drag(x, y, x, y, 0.05)

    def attempt(w: int, h: int) -> None:
        nonlocal picked
        # Only a swipe that starts at the very edge opens Control Center.
        for left in (2, 1, 0):  # the first one is lost while the phone is still unlocking
            phone.drag(w - 13, 0, w - 13, round(h * 0.35))
            try:
                button = call("iphone_wait_for", {"text": "Screen Mirroring", "timeout": 3 if left else 12}).text
                break
            except RuntimeError:
                if not left or stopped():
                    raise
        tap(button)
        try:
            call("iphone_wait_for", {"text": receiver, "timeout": 8})
        except RuntimeError:
            call("iphone_tap_element", {"text": "Screen Mirroring"})
            call("iphone_wait_for", {"text": receiver, "timeout": 15})
        # Checked and tapped from one look: the list moves when another screen (a TV) joins it.
        rows = [line for line in screen().splitlines() if receiver in line]
        if len(rows) > 1:
            raise RuntimeError(f"two screens nearby are called {receiver}")  # one of them is not ours
        if not rows or not re.match(rf'Button "{re.escape(receiver)}" @\(\d+,\d+\) \d+x\d+$', rows[0]):
            raise RuntimeError(f"{receiver} is not in the list")
        picked = True
        tap(rows[0])
        typed, deadline = False, time.monotonic() + 30
        while not showing() and not stopped():
            try:
                seen = screen()
            except RuntimeError:
                seen = ""  # the link drops for a moment when mirroring starts; starting over would cost half a minute
            if "Unable to Connect" in seen or time.monotonic() > deadline:
                raise RuntimeError("the phone could not connect")
            if not typed and "SecureTextField" in seen and f"“{receiver}”" in seen:
                call("iphone_type_text", {"text": pin, "secret": True})
                call("iphone_tap_element", {"text": "OK"})
                typed = True
            time.sleep(pause / 2)

    def leave_control_center(w: int, h: int) -> None:
        for _ in range(2 if showing() else 0):  # the list, then Control Center; looking first takes seconds
            phone.drag(w // 2, h - 14, w // 2, h - 14)
            time.sleep(pause / 2)
        for _ in range(5):
            seen = screen()
            if "Unable to Connect" in seen:
                call("iphone_tap_element", {"text": "OK"})
            elif "SecureTextField" in seen:
                call("iphone_tap_element", {"text": "Cancel"})
            elif picked and not showing() and 'Button "Stop Mirroring"' in seen:
                call("iphone_tap_element", {"text": "Stop Mirroring"})  # the picture is going somewhere else
            elif 'Button "Stop Mirroring"' in seen or f'Button "{receiver}' in seen or 'Button "Power"' in seen:
                phone.drag(w // 2, h - 14, w // 2, h - 14)  # the empty edge closes the list, then Control Center
            else:
                return
            time.sleep(pause / 2)

    for left in reversed(range(tries)):
        while "Locked: locked" in phone.status().text:
            if stopped():
                return
            say("Unlock your iPhone to connect")
            time.sleep(pause)
        say("Connecting to your iPhone…")
        w, h = parse_dimensions_from_text(phone.status().text) or (393, 852)
        try:
            attempt(w, h)
            leave_control_center(w, h)
            return
        except RuntimeError:
            if showing() or stopped():
                return
            time.sleep(pause * 2)
            try:
                leave_control_center(w, h)
            except RuntimeError:
                pass
            if not left:
                raise


def parse_dimensions_from_text(text: str) -> tuple[int, int] | None:
    """Extract WxH dimensions if iphone_status/screenshot reports them in text."""
    m = re.search(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", text)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))