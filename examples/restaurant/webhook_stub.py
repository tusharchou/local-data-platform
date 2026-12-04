"""A webhook receiver for the restaurant demos, on 127.0.0.1, that does what a Slack incoming webhook does.

Slack answers a post to an incoming webhook with the text ``ok``, and a generic webhook answers with any 2xx status.
This server answers every post with ``ok``, keeps what it was sent, and says what each post holds, so that a report
sent with ``ldp report send`` can be seen arriving, with nothing to sign up for. It uses only the standard library and
listens on 127.0.0.1, so nothing outside the machine can reach it.

Run it on its own in one terminal, and send a report to it from another::

    python examples/restaurant/webhook_stub.py
    export LDP_SLACK_WEBHOOK=http://127.0.0.1:8787/services/T0000/B0000/demo
    ldp report send ldp_demo/restaurant/reports/daily_sales.json --window 2026-07-31/2026-08-01

``run.py --layer bi`` starts one of its own, on a free port, and stops it when the walkthrough ends. A real Slack
webhook address goes in ``LDP_SLACK_WEBHOOK`` in the same way, and ``ldp`` never writes it into a file, a log or an
event.
"""

import argparse
import http.server
import json
import threading
import time
from dataclasses import dataclass
from typing import Any

HOST = "127.0.0.1"
"""The only address that the stub listens on."""

DEFAULT_PORT = 8787
"""The port of ``python webhook_stub.py``. The walkthrough asks for a free one instead."""

PATH = "/services/T0000/B0000/demo"
"""The path of the address, shaped like the path of a Slack incoming webhook. The stub accepts any path."""

REPLY = b"ok"
"""What Slack answers to a post that it accepts. ``ldp`` takes any other body from a Slack destination for an error."""

WIDTH = 100
"""How many characters of a line of a post :func:`describe` shows."""


@dataclass(frozen=True)
class Post:
    """One post that the stub got: the path it was sent to, and the JSON it holds, or its text when it is not JSON."""

    path: str
    body: Any


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= WIDTH else text[:WIDTH - 3] + "..."


def describe(post: Post) -> list[str]:
    """What a post holds, in a few lines of plain text.

    A Slack message is shown as its blocks, one line each, and the JSON of ``ldp report build --format json`` as its
    title, window and blocks. Anything else is shown as the start of its text.
    """
    body = post.body
    if isinstance(body, dict) and "ldp_report" in body:  # it has blocks too, so it is told from a Slack message first
        report = body.get("report", {})
        window = body.get("window") or {}
        return [f"the JSON of the report {report.get('identifier')}, window {window.get('start')} to "
                f"{window.get('end')}, {len(body.get('blocks', []))} blocks"]
    if isinstance(body, dict) and isinstance(body.get("blocks"), list):
        lines = [f"a Slack message of {len(body['blocks'])} blocks"]
        for block in body["blocks"]:
            kind = block.get("type", "?")
            texts = [block["text"]["text"]] if isinstance(block.get("text"), dict) else []
            texts += [field.get("text", "") for field in block.get("fields", []) if isinstance(field, dict)]
            texts += [item.get("text", "") for item in block.get("elements", []) if isinstance(item, dict)]
            lines.append(f"{kind}: {_short(' | '.join(texts))}" if texts else kind)
        return lines
    return [_short(body if isinstance(body, str) else json.dumps(body))]


class WebhookStub:
    """An HTTP server on 127.0.0.1 that answers every POST with ``ok`` and keeps what it was sent.

    Use it as a context manager. ``url`` is the address to put in the environment variable of a destination, and
    ``posts`` has every post that arrived, oldest first.
    """

    def __init__(self, port: int = 0, *, on_post: Any = None):
        """
        Args:
            port: The port to listen on. 0 asks the system for a free one.
            on_post: A function that is called with each :class:`Post` as it arrives, in the thread of the server.
        """
        self.posts: list[Post] = []
        self._lock = threading.Lock()
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(size)
                try:
                    body: Any = json.loads(raw)
                except ValueError:
                    body = raw.decode("utf-8", errors="replace")
                post = Post(self.path, body)
                with stub._lock:
                    stub.posts.append(post)
                if on_post is not None:
                    on_post(post)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(REPLY)))
                self.end_headers()
                self.wfile.write(REPLY)

            def log_message(self, *args):  # the walkthrough says what arrived, so the server stays quiet
                pass

        self._server = http.server.ThreadingHTTPServer((HOST, port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, name="webhook-stub", daemon=True)

    @property
    def url(self) -> str:
        """The address of the stub, such as ``http://127.0.0.1:8787/services/T0000/B0000/demo``."""
        return f"http://{HOST}:{self._server.server_address[1]}{PATH}"

    def start(self) -> "WebhookStub":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> "WebhookStub":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A webhook receiver on 127.0.0.1 that answers every post with ok and "
                                                 "prints what it was sent. Stop it with Ctrl-C.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="port to listen on (default: %(default)s)")
    args = parser.parse_args(argv)

    def show(post: Post) -> None:
        print(f"post to {post.path}", flush=True)
        for line in describe(post):
            print(f"  {line}", flush=True)

    try:
        stub = WebhookStub(args.port, on_post=show)
    except OSError as error:
        print(f"error: cannot listen on {HOST}:{args.port}: {error}")
        return 1
    with stub:
        # Flushed, so that a file that the output goes to has the address at once, and not when a block fills.
        print(f"listening on {stub.url}", flush=True)
        print(f"export LDP_SLACK_WEBHOOK={stub.url}", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print("stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
