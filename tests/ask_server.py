"""A local HTTP server that answers like the Messages API from a script, for the tests of the Anthropic client.

It listens on ``127.0.0.1`` only, on a port that the system picks, so a request that a test makes with the ``anthropic``
SDK goes to this process and nowhere else. It records every request it is sent, with the headers and the body as the
SDK wrote them, and it gives the answers that the test scripted, in order: a response message, or an error body with a
status. A request that arrives when no answer is left is answered with a 500 and counted in
:attr:`FakeAPI.unscripted`, which the tests assert is 0.

Nothing here is the real API. The messages that it gives are made by the same builders that the other tests of
``ldp ask`` use, written by hand from the documented shape.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Received:
    """One request that the server was sent."""

    method: str
    path: str
    headers: dict[str, str]
    raw: bytes

    @property
    def body(self) -> Any:
        return json.loads(self.raw)


@dataclass
class Answer:
    """What to send back: a status, a JSON body (or ``raw`` bytes, for a body that is not JSON) and the headers."""

    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    raw: bytes | None = None
    content_type: str = "application/json"


def message(response: dict[str, Any], *, request_id: str | None = "req_fake_001") -> Answer:
    """A 200 answer that carries ``response``, a message as the builders of ``ask_lake`` make it."""
    return Answer(200, response, {"request-id": request_id} if request_id else {})


def failure(status: int, kind: str, text: str, *, request_id: str | None = "req_fake_err", **headers: str) -> Answer:
    """An error answer in the shape of the API's: ``{"type": "error", "error": {"type": ..., "message": ...}}``."""
    headers = {**headers, **({"request-id": request_id} if request_id else {})}
    return Answer(status, {"type": "error", "error": {"type": kind, "message": text}}, headers)


class FakeAPI:
    """The server. Use it as a context manager, or call :meth:`start` and :meth:`stop`.

    Args:
        *answers: What to send back to the first request, the second, and so on.

    Attributes:
        received: Every request, in the order that it arrived.
        unscripted: How many requests came when no answer was left.
    """

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.received: list[Received] = []
        self.unscripted = 0
        self._lock = threading.Lock()
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802 - the name http.server looks for
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                headers = {key.lower(): value for key, value in self.headers.items()}
                with api._lock:
                    api.received.append(Received("POST", self.path, headers, raw))
                    answer = api.answers.pop(0) if api.answers else None
                    if answer is None:
                        api.unscripted += 1
                        answer = failure(500, "api_error", "no answer was scripted for this request")
                payload = answer.raw if answer.raw is not None else json.dumps(answer.body).encode()
                self.send_response(answer.status)
                self.send_header("Content-Type", answer.content_type)
                self.send_header("Content-Length", str(len(payload)))
                for key, value in answer.headers.items():
                    self.send_header(key.replace("_", "-"), value)
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> FakeAPI:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> FakeAPI:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
