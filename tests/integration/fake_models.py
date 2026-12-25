"""A local server that plays every model: the panel, as OpenCodeReview calls it, and the judge."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override

DIVISION = "    return total(items) / len(items)"
PATH = "shop/pricing.py"
GUARD = "    if percent < 0 or percent > 100:"


def comment(content, code=DIVISION, severity="high"):
    return {
        "content": content,
        "existing_code": code,
        "category": "bug",
        "severity": severity,
        "path": PATH,
    }


def tool(name, arguments):
    function = {"name": name, "arguments": json.dumps(arguments)}
    return {"id": "call_1", "type": "function", "function": function}


class FakeModels:
    """`reviewers` maps a model to its comments, an HTTP status to fail with, or a function of the request."""

    def __init__(self, reviewers, judge):
        self.reviewers = reviewers
        self.judge = judge
        self.requests = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]

    def __enter__(self):
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_):
        self._server.shutdown()
        self._server.server_close()

    def asked(self, model):
        return [r for r in self.requests if r["body"]["model"] == model]

    def _reply(self, body):
        model = body["model"]
        if model == "lab/judge":
            return {"tool_calls": [self.judge(body)]}
        script = self.reviewers[model]
        if callable(script):
            script = script(body)
        if isinstance(script, int | dict):
            return script
        names = {t["function"]["name"] for t in body.get("tools") or []}
        if "code_comment" not in names:
            return {"content": "[]"}  # grouping and filtering steps
        if any(m["role"] == "tool" for m in body["messages"]) or not script:
            return {"tool_calls": [tool("task_done", {"state": "DONE"})]}
        return {"tool_calls": [tool("code_comment", {"comments": script})]}

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"body": body, "auth": self.headers["Authorization"]})
                reply = fake._reply(body)
                status = 200
                if not isinstance(reply, int):
                    message = {"role": "assistant", "content": None} | reply
                    reason = "tool_calls" if "tool_calls" in reply else "stop"
                    data = {
                        "id": "x",
                        "object": "chat.completion",
                        "created": 1,
                        "model": body["model"],
                        "choices": [{"index": 0, "message": message, "finish_reason": reason}],
                        "usage": {
                            "prompt_tokens": 100,
                            "completion_tokens": 10,
                            "total_tokens": 110,
                            "cost": 0.001,
                        },
                    }
                else:
                    status = reply
                    data = {"error": {"message": "unavailable"}}
                payload = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            @override
            def log_message(self, format, *args):
                pass

        return Handler
