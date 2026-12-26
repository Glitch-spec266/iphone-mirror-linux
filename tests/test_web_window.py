"""The page for macOS and Windows: who may open it, and what it passes on."""
from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import iphone_control_client
import web_window


opened: list[str] = []


@pytest.fixture
def window(monkeypatch):
    @contextlib.contextmanager
    def service(request, timeout=None):
        assert request == {"op": "screen_stream"}
        yield {"kind": "text"}, io.BytesIO(b"\x00\x00\x00\x00\x02{}").read1

    monkeypatch.setattr(web_window, "service_stream", service)
    monkeypatch.setattr(web_window, "phone_op", lambda _: {"text": "Screen: 402x874 points"})
    w = web_window.WebWindow(launch=lambda url: opened.append(url))
    monkeypatch.setattr(web_window.time, "monotonic", iter(range(0, 10_000, 100)).__next__)
    w.open()
    monkeypatch.undo()
    monkeypatch.setattr(web_window, "service_stream", service)
    yield w
    w.server.shutdown()
    w.server.server_close()


def get(w, path: str, **headers: str) -> http.client.HTTPResponse:
    c = http.client.HTTPConnection(w.host, timeout=5)
    c.request("GET", path, headers=headers)
    return c.getresponse()


def enter(w) -> dict[str, str]:
    r = get(w, "/?" + w.url.partition("?")[2])
    assert r.status == 200 and b"VideoDecoder" in r.read()
    return {"Cookie": r.getheader("Set-Cookie").partition(";")[0]}


def test_only_the_first_visitor_with_the_key_gets_in(window) -> None:
    assert get(window, "/").status == get(window, "/video").status == get(window, "/?wrong").status == 403
    me = enter(window)
    assert get(window, "/?" + window.url.partition("?")[2]).status == 403  # the key works once
    assert get(window, "/", **me).status == 200
    assert get(window, "/", **me, Host="evil.example").status == 403


def test_the_key_stays_off_the_command_line(window) -> None:
    link = Path(url2pathname(urlsplit(opened[-1]).path))
    assert opened[-1].startswith("file:") and window._key not in opened[-1]
    assert window.url in link.read_text(encoding="utf-8")
    if os.name == "posix":
        assert link.stat().st_mode & 0o077 == 0
    enter(window)
    assert not link.exists()


def test_the_video_is_passed_on_with_the_size_of_the_screen(window) -> None:
    r = get(window, "/video", **enter(window))
    assert r.getheader("X-Points") == "402x874"
    assert r.read() == b"\x00\x00\x00\x00\x02{}"


def test_the_pointer_reaches_the_page_that_shows_a_picture(window) -> None:
    window.glide(1, 2)  # nobody watches: no wait, no error
    r = get(window, "/events", **enter(window))
    until = time.time() + 5
    while not window._sock and time.time() < until:
        time.sleep(0.01)
    window.glide(100, 200)
    got = [json.loads(line[6:]) for line in (r.readline() for _ in range(4)) if line.startswith(b"data")]
    assert [e["do"] for e in got] == ["hello", "move"] and (got[1]["x"], got[1]["y"]) == (100, 200)


def test_the_pipe_has_the_name_the_service_gives_it(monkeypatch) -> None:
    import hashlib

    monkeypatch.setattr(iphone_control_client.os.path, "abspath", lambda p: "C:\\Users\\Me\\ctl.sock")
    want = hashlib.sha256(rb"c:\users\me\ctl.sock").hexdigest()
    assert iphone_control_client.pipe_name(Path("x")) == "\\\\.\\pipe\\ictl-" + want


@pytest.mark.skipif(sys.platform != "win32", reason="named pipes are for Windows")
@pytest.mark.parametrize("trusted", [True, False])
def test_a_pipe_is_used_only_when_its_owner_is_trusted(monkeypatch, tmp_path: Path, trusted: bool) -> None:
    import _winapi

    monkeypatch.setenv("ICTL_SOCKET", str(tmp_path / "ctl.sock"))
    pipe = _winapi.CreateNamedPipe(iphone_control_client.pipe_name(tmp_path / "ctl.sock"), _winapi.PIPE_ACCESS_DUPLEX, 0, 1, 65536, 65536, 0, 0)
    got: list[bytes] = []

    def serve() -> None:
        with contextlib.suppress(OSError):  # a refused owner is hung up on
            _winapi.ConnectNamedPipe(pipe)
            got.append(_winapi.ReadFile(pipe, 65536)[0])
            _winapi.WriteFile(pipe, b'{"kind": "text", "text": "hi"}\nrest')

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    if trusted:  # by the real check: this process owns the pipe
        with iphone_control_client.service_stream({"op": "status"}) as (answer, read):
            assert answer == {"kind": "text", "text": "hi"} and read(100) == b"rest"
        assert json.loads(got[0]) == {"op": "status", "lang": "en"}
    else:
        monkeypatch.setattr(iphone_control_client, "trusted_owner", lambda _: False)
        with pytest.raises(PermissionError), iphone_control_client.service_stream({"op": "status"}):
            pass
        server.join(5)
        assert not got
    _winapi.CloseHandle(pipe)
