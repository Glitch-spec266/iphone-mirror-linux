"""The mirror window for macOS and Windows: a page on this computer with the phone's own video and the agent's pointer.

iphone-control hands out that video itself, over the cable or Wi-Fi, so there is no AirPlay here. It is for watching only.
"""

from __future__ import annotations

import atexit
import http.server
import json
import queue
import secrets
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

from agent_cursor import Glide
from iphone_control_client import parse_dimensions_from_text, phone_op, service_stream

PAGE = Path(__file__).resolve().parent / "web_window.html"
MAC_BROWSERS = ("Google Chrome", "Microsoft Edge", "Brave Browser")


def open_page(url: str) -> None:
    """A bare window where a browser can make one, behind what the user is doing where the system allows it."""
    size = "--window-size=420,900"
    if sys.platform == "darwin":
        for name in MAC_BROWSERS:
            if any((folder / f"{name}.app").exists() for folder in (Path("/Applications"), Path.home() / "Applications")):
                subprocess.run(["open", "-g", "-na", name, "--args", f"--app={url}", size], check=False)
                return
        subprocess.run(["open", "-g", url], check=False)
    elif sys.platform == "win32":
        subprocess.run(["cmd", "/c", "start", "", "msedge", f"--app={url}", size], check=False)
    elif chrome := next(filter(None, map(shutil.which, ("google-chrome", "chromium", "brave", "brave-origin"))), None):
        subprocess.Popen([chrome, f"--app={url}", size], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        webbrowser.open(url)


class WebWindow(Glide):
    """Stands in for the Linux window. Showing something must never stop the agent."""

    def __init__(self, launch: Any = open_page) -> None:
        self.launch = launch
        self.size: tuple[float, float] = (393, 852)
        self.url = ""
        self._at = (200.0, 400.0)
        self._pages: list[queue.Queue[dict[str, Any]]] = []
        self._opened = False

    @property
    def _sock(self) -> bool:
        """Whether someone sees it: a page comes here once it has a picture."""
        return bool(self._pages)

    def open(self) -> None:
        if self._opened:
            return
        self._opened = True  # once: when the user closes it, it stays closed
        try:
            self.size = parse_dimensions_from_text(str(phone_op({"op": "status"}).get("text"))) or self.size
        except RuntimeError:
            pass
        self.serve()
        # Other users of this computer can read a command line, so the browser gets a file that only this user can open.
        handle, name = tempfile.mkstemp(prefix="iphone-", suffix=".html")
        self._link = Path(name)
        atexit.register(self._link.unlink, missing_ok=True)
        with open(handle, "w", encoding="utf-8") as f:
            f.write(f"<!doctype html><title>iPhone</title><script>location.replace({json.dumps(self.url)})</script>")
        self.launch(self._link.as_uri())
        until = time.monotonic() + 15
        while not self._pages and time.monotonic() < until:
            time.sleep(0.1)

    def serve(self) -> None:
        # The key works once; after that the page has a cookie.
        self._key, self._pass = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        window = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                pass

            def do_GET(self) -> None:
                window._answer(self)

        class Server(http.server.ThreadingHTTPServer):
            def server_bind(self) -> None:  # the usual one looks up this computer's name, which takes seconds on a Mac
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = self.server_address[:2]

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.url = f"http://{self.host}/?{self._key}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _answer(self, req: http.server.BaseHTTPRequestHandler) -> None:
        path, _, key = req.path.partition("?")
        cookie = f"mirror{self.server.server_port}={self._pass}"
        first = path == "/" and bool(self._key) and secrets.compare_digest(key.encode(), self._key.encode())
        known = cookie in (req.headers.get("Cookie") or "").split("; ")
        if req.headers.get("Host") != self.host or not (first or known) or path not in ("/", "/video", "/events"):
            req.send_error(403)
            return
        try:
            if path == "/":
                if first:
                    self._key = ""
                    self._link.unlink(missing_ok=True)
                self._head(req, "text/html; charset=utf-8", **{
                    "Set-Cookie": f"{cookie}; HttpOnly; SameSite=Strict; Path=/",
                    "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
                })
                req.wfile.write(PAGE.read_bytes())
            elif path == "/video":
                self._video(req)
            else:
                self._events(req)
        except OSError:
            pass  # the page was closed

    def _head(self, req: http.server.BaseHTTPRequestHandler, kind: str, **more: str) -> None:
        req.send_response(200)
        for name, value in {"Content-Type": kind, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", **more}.items():
            req.send_header(name, value)
        req.end_headers()

    def _video(self, req: http.server.BaseHTTPRequestHandler) -> None:
        with service_stream({"op": "screen_stream"}) as (answer, read):
            if answer.get("kind") != "text":
                req.send_error(502)
                return
            self._head(req, "application/octet-stream", **{"X-Points": f"{self.size[0]:g}x{self.size[1]:g}"})
            while data := read(1 << 16):
                req.wfile.write(data)

    def _events(self, req: http.server.BaseHTTPRequestHandler) -> None:
        self._head(req, "text/event-stream")
        page: queue.Queue[dict[str, Any]] = queue.Queue()
        page.put({"do": "hello"})
        self._pages.append(page)
        try:
            while True:
                try:
                    line = f"data: {json.dumps(page.get(timeout=2))}\n\n"
                except queue.Empty:
                    line = ":\n\n"  # finds out that the page is gone
                req.wfile.write(line.encode())
        finally:
            self._pages.remove(page)

    def show(self, do: str, **event: Any) -> None:
        for page in list(self._pages):
            page.put({"do": do, **event})
