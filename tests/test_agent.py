"""The agent's relay and pointer, without a phone and without a window."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import socket
import sys
import tempfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_cursor import Motion, fit
from iphone_control_client import widget_point_to_normalized

loader = importlib.machinery.SourceFileLoader("iphone_agent", str(ROOT / "iphone-agent"))
agent = importlib.util.module_from_spec(importlib.util.spec_from_loader("iphone_agent", loader))
loader.exec_module(agent)

FAKE_SERVER = '''
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    p = m.get("params") or {}
    a = p.get("arguments") or {}
    if m["method"] == "tools/list":
        r = {"tools": []}
    elif p.get("name") == "iphone_list_elements":
        found = [{"type": "Button", "label": "Wi-Fi settings", "x": 0, "y": 10, "width": 100, "height": 20},
                 {"type": "Button", "label": "Wi-Fi", "x": 100, "y": 200, "width": 50, "height": 40}]
        r = {"content": [], "structuredContent": {"elements": [e for e in found if a.get("filter", "") in e["label"]]}}
    else:
        r = {"content": [{"type": "text", "text": 'Tapped Button "Far" @(30,640) 10x10 (found after 3 scrolls)'}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


@pytest.fixture
def window():
    """A window that writes down what it is shown."""
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("the Linux window")
    path, events = Path(tempfile.mkdtemp(dir="/tmp")) / "agent.sock", []  # macOS allows 104 letters, and its tmp_path has more
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()

    def serve() -> None:
        conn, _ = server.accept()
        for line in conn.makefile():
            events.append(json.loads(line))
            if events[-1]["do"] == "hello":
                conn.sendall(b'{"w": 393, "h": 852}\n')

    threading.Thread(target=serve, daemon=True).start()
    w = agent.Window(path, ["false"])
    w.events = events
    return w


def run(window, *messages: dict) -> list[dict]:
    out = io.StringIO()
    agent.Relay([sys.executable, "-c", FAKE_SERVER], window, out).run([json.dumps(m) for m in messages])
    for _ in range(50):  # the last line may still be on its way to the window
        if window._sock is None or window.events[-1]["do"] in ("rest", "tap", "swipe", "press"):
            break
        threading.Event().wait(0.02)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def call(n: int, tool: str, **args) -> dict:
    return {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": tool, "arguments": args}}


def shown(window) -> list[str]:
    return [e["do"] for e in window.events]


def test_pointer_travels_to_the_tap(window) -> None:
    answers = run(window, call(1, "iphone_tap", x=120, y=300))
    assert [a["id"] for a in answers] == [1]
    assert shown(window) == ["hello", "say", "move", "tap"]
    assert (window.events[2]["x"], window.events[2]["y"]) == (120, 300)


def test_tap_by_text_reads_nothing_extra_and_clicks_where_the_answer_says(window) -> None:
    answers = run(window, call(1, "iphone_tap", x=1, y=2), call(2, "iphone_list_elements"), call(3, "iphone_tap_element", text="Wi-Fi"))
    assert [a["id"] for a in answers] == [1, 2, 3]
    moves = [(e["x"], e["y"]) for e in window.events if e["do"] == "move"]
    assert moves == [(1, 2), (125, 220), (30, 640)]  # first where it was last seen, then where it was
    assert shown(window)[-3:] == ["rest", "move", "tap"]


def test_tap_found_by_scrolling_is_shown_where_the_answer_says(window) -> None:
    run(window, call(1, "iphone_tap_element", text="Far", scroll="down"))
    assert shown(window) == ["hello", "say", "search", "rest", "move", "tap"]
    assert (window.events[4]["x"], window.events[4]["y"]) == (30, 640)


def test_a_batch_is_one_call_and_ends_where_the_answer_says(window) -> None:
    steps = [{"tool": "iphone_tap", "x": 10, "y": 20}, {"tool": "iphone_type_text", "text": "hunter2"}]
    answers = run(window, call(1, "iphone_batch", steps=steps))
    assert [a["id"] for a in answers] == [1]
    moves = [(e["x"], e["y"]) for e in window.events if e["do"] == "move"]
    assert moves[0] == (10, 20) and moves[-1] == (30, 640)
    assert "hunter2" not in json.dumps(window.events)


def test_a_batch_waits_for_the_exact_name_after_a_page_change() -> None:
    first, second = {"tool": "iphone_tap_element", "text": "Wi-Fi"}, {"tool": "iphone_tap_element", "text": "Back", "match": "contains"}
    steps = agent.sure_steps([first, second])
    assert [x["tool"] for x in steps] == ["iphone_tap_element", "iphone_wait_for", "iphone_tap_element"]
    assert steps[0]["match"] == "exact" and steps[1]["match"] == steps[2]["match"] == "contains" and steps[1]["text"] == "Back"
    assert [x["match"] for x in agent.sure_steps([first] * 20)] == ["exact"] * 20  # no room left for waiting


def test_typed_text_and_links_are_not_shown(window) -> None:
    run(window, call(1, "iphone_type_text", text="hunter2"), call(2, "iphone_open_url", url="https://private.example"))
    assert "hunter2" not in json.dumps(window.events) and "private" not in json.dumps(window.events)


def test_a_call_stopped_before_its_turn_does_not_touch_the_phone(window) -> None:
    stop = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}}
    answers = run(window, call(1, "iphone_tap", x=1, y=2), call(2, "iphone_tap", x=300, y=700), stop)
    assert [a["id"] for a in answers] == [1]
    assert shown(window).count("tap") == 1


def test_works_without_a_window_and_with_wrong_arguments(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(agent.time, "monotonic", iter(range(0, 10_000, 10)).__next__)
    w = agent.Window(tmp_path / "none.sock", ["false"])
    assert [a["id"] for a in run(w, call(1, "iphone_tap", x=1, y=2), call(2, "iphone_tap"))] == [1, 2]


def test_an_ended_server_gives_an_error_instead_of_silence(window) -> None:
    out = io.StringIO()
    agent.Relay([sys.executable, "-c", "input()"], window, out).run([json.dumps(call(1, "iphone_screenshot"))])
    assert "error" in json.loads(out.getvalue())


def test_motion() -> None:
    m = Motion()
    m.event({"do": "move", "x": 0.2, "y": 0.8, "ms": 200}, 10.0)
    assert m.at(10.0) == (0.5, 0.5) and m.at(10.2) == pytest.approx((0.2, 0.8))
    m.event({"do": "swipe", "x": 0.2, "y": 0.4, "ms": 300}, 11.0)
    assert m.at(11.2) == pytest.approx((0.2, 0.8))  # scrolling leaves the pointer where it is
    assert m.scroll == (0, 1) and m.arrows(11.2) and not m.arrows(12.0)  # a finger that goes up shows what is further down
    m.event({"do": "swipe", "x": 0.6, "y": 0.8, "ms": 300, "hold": 700}, 12.0)
    assert m.down(12.5) and m.at(12.5) == pytest.approx((0.2, 0.8)) and m.at(13.1) == pytest.approx((0.6, 0.8))  # a drag moves it
    m.event({"do": "search", "down": False}, 14.0)
    assert m.scroll == (0, -1) and m.arrows(60.0)  # until the next event
    m.event({"do": "rest"}, 61.0)
    assert not m.step(63.0) and m.visible  # still there, but nothing is redrawn
    m.event({"do": "leave"}, 64.0)
    assert not m.visible


def test_fit_is_the_way_back_from_a_click() -> None:
    x, y = fit(0.25, 0.75, (600, 900), (1179, 2556))
    assert widget_point_to_normalized(x, y, 600, 900, 1179, 2556) == pytest.approx((0.25, 0.75))
