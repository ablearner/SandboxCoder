"""HTTP protocol fixture: real Pi SDK, deterministic local provider responses."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.fixture
def pi_provider():
    class Provider:
        def __init__(self):
            self.replies = []
            self.requests = []
            self.delay = 0
            self.status = 200
            self.usage = {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}
            self.called = threading.Event()

    provider = Provider()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            provider.requests.append(body)
            provider.called.set()
            time.sleep(provider.delay)
            try:
                if provider.status != 200:
                    self.send_response(provider.status)
                    self.end_headers()
                    self.wfile.write(b'{"error":{"message":"secret-credential"}}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                reply = provider.replies.pop(0) if provider.replies else "Done"
                if isinstance(reply, dict):
                    delta = {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_" + str(len(provider.requests)),
                                "type": "function",
                                "function": {
                                    "name": reply["tool"],
                                    "arguments": json.dumps(
                                        reply.get("args", {}), ensure_ascii=False
                                    ),
                                },
                            }
                        ],
                    }
                    reason = "tool_calls"
                else:
                    delta, reason = {"role": "assistant", "content": reply}, "stop"
                for chunk in (
                    {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                    {
                        "choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
                        "usage": provider.usage,
                    },
                ):
                    chunk.update(
                        id="test-response",
                        object="chat.completion.chunk",
                        created=1,
                        model="test-model",
                    )
                    self.wfile.write(
                        ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()
                    )
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    provider.url = f"http://127.0.0.1:{server.server_port}/v1"
    yield provider
    server.shutdown()
    server.server_close()
    thread.join(2)
