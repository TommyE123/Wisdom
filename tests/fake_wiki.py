"""A local server that plays DeepWiki, as its MCP clients see it."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override

from wisdom.deepwiki import TOOL

SCHEMA = {
    "type": "object",
    "properties": {"repoName": {"type": "string"}, "question": {"type": "string"}},
    "required": ["repoName", "question"],
}
ANSWER = "Mutmut exits with 1 when its own test run fails."


class FakeWiki:
    """Answers every question. `results` replaces a method's result with another, an HTTP status or a stall."""

    def __init__(self, *, events=False, **results):
        self.events = events
        self.results = {
            "initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                           "serverInfo": {"name": "fake", "version": "1"}},
            "tools/list": {"tools": [{"name": "read_wiki_contents", "inputSchema": SCHEMA},
                                     {"name": TOOL, "description": "Ask.", "inputSchema": SCHEMA}]},
            "tools/call": {"content": [{"type": "text", "text": ANSWER}]},
        } | {name.replace("_", "/"): result for name, result in results.items()}  # fmt: skip
        self.requests = []
        self.stopped = threading.Event()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/mcp"

    def __enter__(self):
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.stopped.set()
        self._server.shutdown()
        self._server.server_close()

    @property
    def questions(self):
        return [b["params"]["arguments"] for _, b in self.requests if b["method"] == "tools/call"]

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((dict(self.headers), body))
                result = fake.results.get(body["method"], 202 if "id" not in body else 404)
                if result == "stall":
                    fake.stopped.wait(30)
                    return
                if isinstance(result, int):
                    self._send(result, "text/plain", b"")
                    return
                answer = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
                if fake.events:
                    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/progress"})
                    stream = f": ping\r\n\r\ndata: {note}\r\n\r\nevent: message\r\ndata: {answer}\r\n\r\n"
                    self._send(200, "text/event-stream", stream.encode())
                else:
                    self._send(200, "application/json", answer.encode())

            def do_GET(self):
                self._send(405, "text/plain", b"")

            def do_DELETE(self):
                self._send(405, "text/plain", b"")

            def _send(self, status, kind, payload):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                if fake.events:  # sessions are optional too
                    self.send_header("Mcp-Session-Id", "s1")
                self.end_headers()
                self.wfile.write(payload)

            @override
            def log_message(self, format, *args):
                pass

        return Handler
