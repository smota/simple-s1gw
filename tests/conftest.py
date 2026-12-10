import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from simple_s1gw.config import Config, Judge
from simple_s1gw.gateway import build_server

# Response shapes recorded from System One judges (noul and choice answers).
NOUL_REPLY = {"model": "local-decider", "answers": {"tier": {"type": "noul", "noul": 0.0004}}}
CHOICE_REPLY = {
    "model": "remote-decider",
    "answers": {"kind": {"type": "choice", "choice": "docs", "confidence": 0.986, "probabilities": {"docs": 0.986}}},
}


class FakeUpstream:
    """Local System One judge with scriptable behavior."""

    def __init__(self, reply=NOUL_REPLY, status=200, delay=0.0, headers=None, raw=None):
        self.reply, self.status, self.delay = reply, status, delay
        self.headers, self.raw = headers or {}, raw
        self.calls = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.calls.append({"body": body, "auth": self.headers.get("Authorization")})
                time.sleep(outer.delay)
                if outer.raw is not None:
                    self.wfile.write(outer.raw)
                    return
                data = json.dumps(outer.reply).encode()
                try:
                    self.send_response(outer.status)
                    self.send_header("Content-Type", "application/json")
                    for k, v in outer.headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/systemone"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    made = []

    def make(**kw):
        u = FakeUpstream(**kw)
        made.append(u)
        return u

    yield make
    for u in made:
        u.close()


@pytest.fixture
def gateway(tmp_path):
    started = []

    def start(judges, aliases=None, fallback=None, **kw):
        log = str(tmp_path / "decisions.jsonl")
        config = Config(
            judges={j.name: j for j in judges},
            aliases=aliases or {},
            fallback=fallback or [j.name for j in judges],
            log_path=log,
            **kw,
        )
        server = build_server(config, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return f"http://127.0.0.1:{server.server_port}", log

    yield start
    for s in started:
        s.shutdown()
        s.server_close()


def J(name, url, **kw):
    return Judge(name=name, url=url, **kw)
