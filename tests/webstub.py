"""A small web server for tests that need a real connection to something local."""

from __future__ import annotations

import http.server
import json
import socket
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field

Route = Callable[[str, str, bytes], tuple[int, bytes]]


@dataclass(frozen=True)
class StubRequest:
    method: str
    path: str
    body: bytes
    headers: Mapping[str, str]


@dataclass(frozen=True)
class StubReply:
    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)


class _QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request: object, client_address: object) -> None:
        """A client that gave up waiting is expected in these tests."""


@contextmanager
def serving_full(answer: Callable[[StubRequest], StubReply]) -> Iterator[str]:
    """Run a small local web server for one test and yield its address."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            request = StubRequest(method, self.path, self.rfile.read(length), dict(self.headers))
            reply = answer(request)
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply.body)))
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(reply.body)

        def do_GET(self) -> None:
            self._answer("GET")

        def do_POST(self) -> None:
            self._answer("POST")

        def log_message(self, format: str, *args: object) -> None:
            """Keep test output clean."""

    server = _QuietServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@contextmanager
def serving(route: Route) -> Iterator[str]:
    """The same server, for a test that only cares about method, path and body."""

    def answer(request: StubRequest) -> StubReply:
        status, body = route(request.method, request.path, request.body)
        return StubReply(status, body)

    with serving_full(answer) as address:
        yield address


def answering(reply: object, status: int = 200) -> Route:
    body = json.dumps(reply).encode()
    return lambda _method, _path, _body: (status, body)


def closed_address() -> str:
    """An address on this machine where nothing is listening."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"
