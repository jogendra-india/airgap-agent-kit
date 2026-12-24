#!/usr/bin/env python3
"""A stand-in model for the network check. It is not an AI.

It speaks the OpenAI chat API on loopback and follows a fixed script: read a
file, search the project, edit the file, run a shell command, then finish. That
makes the agent start up and use each of its main tools in seconds, on any
machine, so the check covers what the agent program does and does not depend on
what a real model happens to say.

    python3 scripted_model.py PORT WORKDIR [LOGFILE]
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def script(workdir):
    path = os.path.join(workdir, "hello.txt")
    return [
        ("read", {"filePath": path}),
        ("grep", {"pattern": "hello", "path": workdir}),
        ("glob", {"pattern": "**/*.txt", "path": workdir}),
        ("edit", {"filePath": path, "oldString": "hello", "newString": "goodbye"}),
        ("bash", {"command": "cat hello.txt", "description": "Show the file"}),
    ]


def next_message(request, steps):
    """Pick the reply for this request: the next tool call, or a closing line."""
    offered = {t["function"]["name"] for t in request.get("tools") or []}
    done = sum(len(m.get("tool_calls") or []) for m in request["messages"] if m["role"] == "assistant")
    steps = [s for s in steps if s[0] in offered]
    if done < len(steps):
        name, arguments = steps[done]
        return {"role": "assistant", "tool_calls": [{
            "index": 0, "id": "call_%d" % done, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}]}, "tool_calls"
    return {"role": "assistant", "content": "Scripted check finished."}, "stop"


def make_handler(steps, log):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._json({"status": "ok", "data": [{"id": "scripted", "object": "model"}]})

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            message, reason = next_message(request, steps)
            if log:
                with open(log, "a") as f:
                    f.write(json.dumps({"request": request, "reply": message}) + "\n")
            base = {"id": "scripted", "object": "chat.completion", "created": 0, "model": "scripted"}
            usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
            if not request.get("stream"):
                self._json({**base, "usage": usage, "choices": [
                    {"index": 0, "message": message, "finish_reason": reason}]})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            base["object"] = "chat.completion.chunk"
            for chunk in (
                {**base, "choices": [{"index": 0, "delta": message, "finish_reason": None}]},
                {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": reason}], "usage": usage},
            ):
                self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    return Handler


def main():
    port, workdir = int(sys.argv[1]), sys.argv[2]
    log = sys.argv[3] if len(sys.argv) > 3 else None
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(script(workdir), log))
    server.serve_forever()


if __name__ == "__main__":
    main()
