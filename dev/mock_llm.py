"""Tiny OpenAI-compatible mock LLM for local memory/latency tests (no API key needed).

    python3 dev/mock_llm.py 18080 /tmp/mock-requests.log

A user message containing "TOOL" gets one `terminal` tool call back; everything
else gets a fixed text reply. Point Hermes at it with HERMES_RENDER_PROVIDER=custom,
HERMES_RENDER_MODEL=mock-model, HERMES_RENDER_BASE_URL=http://host.containers.internal:18080/v1
and OPENAI_API_KEY=sk-mock.
"""

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = open(sys.argv[2] if len(sys.argv) > 2 else "/dev/null", "a")  # noqa: SIM115  (process-lifetime log)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._json(
            {
                "object": "list",
                "data": [{"id": "mock-model", "object": "model", "context_length": 128000}],
            }
        )

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(n) or b"{}")
        msgs = req.get("messages", [])
        tools = [t["function"]["name"] for t in req.get("tools", []) or []]
        LOG.write(
            f"POST {self.path} stream={req.get('stream')} msgs={len(msgs)} tools={len(tools)} last={msgs[-1]['role'] if msgs else None}\n"
        )
        LOG.flush()
        want_tool = (
            msgs
            and msgs[-1]["role"] == "user"
            and "terminal" in tools
            and "TOOL" in str(msgs[-1].get("content"))
        )
        if want_tool:
            msg = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "terminal",
                            "arguments": json.dumps(
                                {
                                    "command": "echo hello-from-tool && python3 -c 'print(sum(range(10**6)))'"
                                }
                            ),
                        },
                    }
                ],
            }
            finish = "tool_calls"
        else:
            msg = {"role": "assistant", "content": "Mock reply: all good."}
            finish = "stop"
        usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
        if req.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            delta = dict(msg)
            if "tool_calls" in delta:
                delta["tool_calls"] = [dict(delta["tool_calls"][0], index=0)]
            for d, f in ((delta, None), ({}, finish)):
                ch = {
                    "id": "x",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": "mock-model",
                    "choices": [{"index": 0, "delta": d, "finish_reason": f}],
                }
                if f:
                    ch["usage"] = usage
                self.wfile.write(f"data: {json.dumps(ch)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        else:
            self._json(
                {
                    "id": "x",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": "mock-model",
                    "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                    "usage": usage,
                }
            )


ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), H).serve_forever()
