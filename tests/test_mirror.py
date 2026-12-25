"""Tests that need no phone: python3 -m pytest"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import iphone_control_client as ic


def test_coordinate_mapping_and_aspect_fit() -> None:
    # Exact center of a 430x900 widget holding a 1179x2556 screen
    norm = ic.widget_point_to_normalized(215.0, 450.0, 430.0, 900.0, 1179.0, 2556.0)
    assert norm is not None
    assert norm == pytest.approx((0.5, 0.5))

    # Outside letterbox margins returns None
    assert ic.widget_point_to_normalized(2.0, 450.0, 600.0, 900.0, 1179.0, 2556.0) is None


def test_env_sanitization_strips_dev_tools() -> None:
    env = ic.sanitized_env({"PATH": "/usr/bin", "IPHONE_CONTROL_DEV_TOOLS": "1"})
    assert "IPHONE_CONTROL_DEV_TOOLS" not in env
    assert env["PATH"] == "/usr/bin"


def test_mcp_client_stdio_roundtrip(tmp_path: Path) -> None:
    fake_mcp = tmp_path / "fake_mcp.py"
    fake_mcp.write_text(
        """
import json, os, sys
for line in sys.stdin:
    req = json.loads(line)
    m = req.get("method")
    rid = req.get("id")
    if rid is None:
        continue
    if m == "initialize":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05"}}
    elif m == "tools/list":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {
            "tools": [
                {"name": "iphone_tap", "inputSchema": {"properties": {"x": {}, "y": {}}}},
                {"name": "iphone_swipe", "inputSchema": {"properties": {"from_x": {}, "from_y": {}, "to_x": {}, "to_y": {}, "duration": {}}}}
            ]
        }}
    elif m == "tools/call":
        name = req["params"]["name"]
        args = req["params"]["arguments"]
        assert "IPHONE_CONTROL_DEV_TOOLS" not in os.environ
        resp = {"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": json.dumps({"tool": name, "args": args})}]
        }}
    else:
        resp = {"jsonrpc": "2.0", "id": rid, "result": {}}
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
""",
        encoding="utf-8",
    )
    os.environ["IPHONE_CONTROL_DEV_TOOLS"] = "1"
    try:
        client = ic.IphoneControlMcpClient([sys.executable, str(fake_mcp)])
        schemas = client.start()
        assert "iphone_tap" in schemas
        res = client.tap(120, 340)
        payload = json.loads(res.text)
        assert payload == {"tool": "iphone_tap", "args": {"x": 120, "y": 340}}

        swipe_res = client.swipe(100, 500, 100, 200, 0.25)
        assert json.loads(swipe_res.text)["args"]["duration"] == 0.25
        client.close()
    finally:
        os.environ.pop("IPHONE_CONTROL_DEV_TOOLS", None)


def test_mirror_uxplay_pin_command_and_indicator(tmp_path: Path) -> None:
    import importlib.machinery
    import importlib.util

    mirror_path = ROOT / "iphone-mirror"
    loader = importlib.machinery.SourceFileLoader("iphone_mirror", str(mirror_path))
    spec = importlib.util.spec_from_loader("iphone_mirror", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)

    pin = mod.generate_airplay_pin()
    assert len(pin) == 4 and pin.isdigit() and 1000 <= int(pin) <= 9999
    cmd = mod.build_uxplay_command("/usr/bin/uxplay", "Linux 1a2b3c", 51234, pin)
    assert "-pin" in cmd
    assert cmd[cmd.index("-pin") + 1] == pin
    assert "-reg" in cmd and "-key" in cmd  # a phone that gave the PIN once is remembered
    assert cmd[cmd.index("-vsync") + 1] == "no"  # else Bluetooth headphones stay silent
    assert "● Mirroring" in mirror_path.read_text(encoding="utf-8")

    kept = tmp_path / "data" / "uxplay.pin"
    first = mod.airplay_pin(kept)
    assert mod.airplay_pin(kept) == first and kept.stat().st_mode & 0o777 == 0o600
    assert mod.receiver_name(tmp_path / "a") != mod.receiver_name(tmp_path / "b")  # not guessable
    kept.write_text("junk")
    assert re.fullmatch(r"[1-9]\d{3}", mod.airplay_pin(kept))


class FakePhone:
    """A phone whose Control Center opens, lists the receiver, and asks for its PIN."""

    def __init__(self, locked: int = 0, drops: int = 0, refuse: int = 0) -> None:
        self.locked, self.drops, self.refuse = locked, drops, refuse
        self.where, self.typed, self.mirroring = "app", [], False

    def status(self) -> ic.McpToolResult:
        self.locked -= 1
        return ic.McpToolResult(f"Locked: {'locked' if self.locked >= 0 else 'unlocked'}\nScreen: 393x852 points")

    def drag(self, x1: float, y1: float, x2: float, y2: float, seconds: float = 0) -> None:
        if (x1, y1) == (238, 595):
            self.where = "list"
        elif (x1, y1) == (150, 540):
            self.where = "failed" if self.refuse else "pin"
            self.refuse = max(0, self.refuse - 1)
        elif (x1, y1) == (x2, y2):
            self.where = {"list": "cc", "cc": "app"}.get(self.where, self.where)
        else:
            assert y1 == 0  # anything lower does not open Control Center
            self.where = "cc"

    def call_tool(self, name: str, args: dict) -> ic.McpToolResult:
        if self.drops:
            self.drops -= 1
            raise RuntimeError("The connection changed; observe the screen again")
        if name == "iphone_type_text":
            self.typed.append(args["text"])
        elif name == "iphone_tap_element":
            if args["text"] == "OK":
                self.mirroring = self.where == "pin"
                self.where = "list"
        if name == "iphone_wait_for":
            return ic.McpToolResult({"Screen Mirroring": 'Button "Screen Mirroring" @(238,595) 68x68'}.get(args["text"], 'Button "Linux 1a2b3c" @(150,540) 250x42'))
        text = {"app": 'Icon "Claude"', "cc": 'Button "Power"', "list": 'Button "LG TV" @(150,480) 250x42\nButton "Linux 1a2b3c" @(150,540) 250x42',
                "pin": 'StaticText "Enter the password for “Linux 1a2b3c”"\nSecureTextField "password"', "failed": 'StaticText "Unable to Connect"'}[self.where]
        return ic.McpToolResult(text)


@pytest.mark.parametrize("trouble", [{}, {"locked": 2}, {"drops": 2}, {"refuse": 1}])
def test_start_mirroring_needs_nothing_from_the_user(trouble: dict) -> None:
    phone, said = FakePhone(**trouble), []
    ic.start_mirroring(phone, "Linux 1a2b3c", "4821", lambda: phone.mirroring, said.append, lambda: False, pause=0)
    assert phone.mirroring and phone.typed == ["4821"]
    assert phone.where == "app"  # Control Center is closed again
    assert ("Unlock your iPhone to connect" in said) == ("locked" in trouble)


def test_start_mirroring_gives_up_and_says_so() -> None:
    phone = FakePhone(refuse=9)
    with pytest.raises(RuntimeError):
        ic.start_mirroring(phone, "Linux 1a2b3c", "4821", lambda: phone.mirroring, lambda _: None, lambda: False, pause=0)
    assert phone.where == "app"


@pytest.mark.parametrize("extra", ['\nButton "Linux 1a2b3c" @(150,600) 250x42', '\nButton "Linux 1a2b3c" @(9,9) x" @(150,600) 250x42'])
def test_start_mirroring_never_sends_the_screen_to_a_look_alike(extra: str) -> None:
    class Copied(FakePhone):
        def drag(self, x1: float, y1: float, x2: float, y2: float, seconds: float = 0) -> None:
            assert (x1, y1) != (150, 540), "picked one of two"
            super().drag(x1, y1, x2, y2, seconds)

        def call_tool(self, name: str, args: dict) -> ic.McpToolResult:
            res = super().call_tool(name, args)
            return ic.McpToolResult(res.text + extra) if self.where == "list" else res

    phone = Copied()
    with pytest.raises(RuntimeError, match="two screens"):
        ic.start_mirroring(phone, "Linux 1a2b3c", "4821", lambda: False, lambda _: None, lambda: False, pause=0)
    assert not phone.typed


class Finger:
    def __init__(self) -> None:
        self.log: list[tuple[str, float, float]] = []

    def __getattr__(self, phase: str):
        return lambda x, y: self.log.append((phase, x, y))


def stroke(at: tuple[float, float], *moves: tuple[float, float]) -> tuple[list[tuple[str, float, float]], list]:
    finger, did = Finger(), []
    swipe = ic.TwoFingerSwipe(finger, lambda: did.append("home"), did.append)
    for dx, dy in moves:
        swipe.scroll(dx, dy, at, 393, 852)
    swipe.end()
    return finger.log, did


def test_two_fingers_make_one_finger_on_the_phone() -> None:
    left, _ = stroke((200, 400), *[(0, 3), (-20, 0)] * 15)
    assert left[0][0] == "down" and left[-1][0] == "up"
    assert left[0][1] - left[-1][1] > 393 * 0.7 and {y for _, _, y in left} == {400}  # a full page, dead level
    right, _ = stroke((380, 400), *[(20, 0)] * 15)
    assert right[-1][1] - right[0][1] > 393 * 0.7
    assert stroke((370, 10), *[(0, 30)] * 8)[0][0][1:] == (380, 0)  # Control Center
    assert stroke((60, 45), *[(0, 30)] * 8)[0][0][1:] == (60, 0)  # Notification Center
    assert stroke((250, 10), *[(0, 30)] * 8)[0][0][1:] == (196.5, 0)
    search, _ = stroke((200, 400), *[(0, 30)] * 8)
    assert search[0] == ("down", 200, 400) and search[-1][2] > 600 and len([p for p in search if p[0] == "down"]) == 1  # Search
    long, did = stroke((200, 400), *[(0, -40)] * 30)
    assert all(40 <= y <= 812 for _, _, y in long) and sum(p == "down" for p, *_ in long) > 1  # never touches an edge by accident
    assert not did
    assert stroke((200, 400), (1, 1)) == ([], [])  # resting fingers do nothing


def test_the_bottom_edge_goes_home_and_switches_apps() -> None:
    assert stroke((200, 852), *[(0, -20)] * 20) == ([], ["home"])  # once per stroke, and no touch
    assert stroke((200, 852), *[(20, 0)] * 20) == ([], [1])
    assert stroke((200, 852), *[(-20, 0)] * 20) == ([], [-1])


def test_home_also_leaves_notification_center() -> None:
    finger, said = Finger(), "Pressed home"
    ic.go_home(lambda: ic.McpToolResult(text=said), finger, 393, 852, 0)
    assert finger.log == []
    said = "a system alert is on screen: “Wed Dec 23”, pressing Home would have no effect, not pressed"
    ic.go_home(lambda: ic.McpToolResult(text=said), finger, 393, 852, 0)
    assert finger.log[0] == ("down", 196.5, 852) and finger.log[-1][0] == "up" and finger.log[-1][2] < 400


def test_recent_apps_go_back_and_forth() -> None:
    recent = ic.RecentApps()
    for app in ("a", "com.apple.springboard", "b", "c"):
        recent.seen(app)
    assert [recent.step(1), recent.step(1), recent.step(1)] == ["b", "a", None]
    recent.seen("a")
    assert recent.step(-1) == "b"
    recent.seen("d")
    assert recent.apps == ["d", "c", "b", "a"]
    recent.seen("com.apple.springboard")
    assert recent.step(1) == "d"


def test_live_touch_never_runs_behind() -> None:
    sent, slow = [], threading.Event()

    def send(request: dict) -> None:
        sent.append((request["phase"], request["x"]))
        slow.wait(0.05)

    touch = ic.LiveTouch(send=send)
    touch.down(0, 0)
    for x in range(1, 500):
        touch.move(x, 0)
    touch.up(500, 0)
    time.sleep(0.3)
    assert sent[0] == ("down", 0) and sent[-1] == ("up", 500) and len(sent) <= 4


def test_live_touch_drops_the_moves_of_a_press_that_failed() -> None:
    sent, said = [], []

    def send(request: dict) -> None:
        sent.append(request["phase"])
        if request["phase"] == "down":
            raise RuntimeError("Connection changed; touch down again")

    touch = ic.LiveTouch(said.append, send)
    touch.down(1, 1)
    time.sleep(0.05)
    touch.move(2, 2)
    touch.up(3, 3)
    time.sleep(0.05)
    assert sent == ["down"] and "touch down again" in said[0]


def test_live_touch_comes_back_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ic.LiveTouch, "WAITS", (0.1, 0.2))
    sent, said, back = [], [], threading.Event()

    def send(request: dict) -> None:
        sent.append(request["phase"])
        if len(sent) < 3:
            raise (RuntimeError("refused") if len(sent) == 1 else ValueError("odd"))

    touch = ic.LiveTouch(said.append, send, back.set)
    touch.warm()
    time.sleep(0.03)
    touch.down(1, 1)  # while it waits, a press must not ask the phone again
    touch.up(1, 1)
    assert back.wait(2)
    assert sent == ["prepare"] * 3 and len(said) == 2
    touch.down(1, 1)
    touch.up(1, 1)
    time.sleep(0.1)
    assert sent[3:] == ["down", "up"]


def test_opening_the_connection_never_ends_a_stroke() -> None:
    sent = []
    touch = ic.LiveTouch(send=lambda request: sent.append(request["phase"]))
    touch.down(1, 1)
    time.sleep(0.03)
    touch.warm()  # the pointer moves during a drag too
    time.sleep(0.03)
    touch.move(2, 2)
    touch.up(3, 3)
    time.sleep(0.05)
    assert sent == ["down", "move", "up"]


def test_live_touch_drops_a_press_that_waited_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ic.LiveTouch, "STALE", 0.05)
    sent = []

    def send(request: dict) -> None:
        sent.append(request["phase"])
        time.sleep(0.2 if len(sent) == 1 else 0)

    touch = ic.LiveTouch(send=send)
    touch.warm()
    time.sleep(0.02)
    touch.down(1, 1)
    touch.up(1, 1)
    time.sleep(0.3)
    assert sent == ["prepare"]
    touch.down(2, 2)
    touch.up(2, 2)
    time.sleep(0.1)
    assert sent[1:] == ["down", "up"]


def test_typing_is_sent_in_order_with_touches_and_never_loses_a_letter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ic, "MAX_KEYS", 15)
    sent = []

    def send(request: dict) -> None:
        sent.append(request.get("keys") or request["phase"])
        time.sleep(0.05)

    touch = ic.LiveTouch(send=send)
    touch.down(1, 1)
    touch.up(1, 1)
    for usage in range(4, 24):
        touch.key(usage, [0xE1] if usage == 4 else None)
    time.sleep(0.4)
    assert sent[:2] == ["down", "up"] and len(sent) <= 5  # letters that waited go together
    assert max(len(keys) for keys in sent[2:]) == 15  # but no more than the service takes
    assert [key for keys in sent[2:] for key in keys] == [{"key": 4, "modifiers": [0xE1]}] + [{"key": usage, "modifiers": []} for usage in range(5, 24)]


def test_a_key_does_not_lift_the_finger() -> None:
    sent = []
    touch = ic.LiveTouch(send=lambda request: sent.append(request.get("keys") or request["phase"]))
    touch.down(1, 1)
    time.sleep(0.03)
    touch.key(4)
    time.sleep(0.03)
    touch.move(2, 2)
    touch.up(3, 3)
    time.sleep(0.05)
    assert sent == ["down", [{"key": 4, "modifiers": []}], "move", "up"]


def test_keys_are_not_saved_up_while_the_phone_refuses() -> None:
    sent = []

    def send(request: dict) -> None:
        sent.append(request)
        raise RuntimeError("refused")

    touch = ic.LiveTouch(send=send)
    touch.key(4)
    time.sleep(0.05)
    touch.key(5)
    time.sleep(0.05)
    assert len(sent) == 1


@pytest.mark.parametrize("evdev, char, held, key", [
    (30, "a", (), (0x04, [])),
    (30, "A", ("shift",), (0x04, [0xE1])),
    (30, "A", (), (0x04, [0xE1])),  # Caps Lock
    (3, "@", ("shift",), (0x1F, [0xE1])),
    (14, "", (), (0x2A, [])),
    (105, "", ("alt",), (0x50, [0xE2])),
    (30, "a", ("ctrl",), (0x04, [0xE3])),
    (44, "Z", ("ctrl", "shift"), (0x1D, [0xE1, 0xE3])),  # redo
    (18, "é", (), None),
    (42, "", ("shift",), None),
])
def test_keys_become_the_phone_s_hardware_keys(evdev: int, char: str, held: tuple, key: tuple | None) -> None:
    assert ic.hardware_key(evdev, char, *(name in held for name in ("shift", "alt", "ctrl"))) == key


@pytest.mark.parametrize("answer, takes", [
    ("malformed request: unknown variant `keys`, expected one of `status`", False),
    ("malformed request: invalid type: map, expected a tuple of size 2", False),  # the first version of the patch
    ("key must be a HID keyboard usage from 4 to 231", True),
])
def test_a_service_without_live_keys_is_noticed(monkeypatch: pytest.MonkeyPatch, answer: str, takes: bool) -> None:
    def refuse(request: dict) -> dict:
        raise RuntimeError(answer)

    monkeypatch.setattr(ic, "phone_op", refuse)
    assert ic.takes_keys() is takes