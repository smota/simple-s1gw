"""HTTP gateway: routing, fallback, decision log, stats."""

from __future__ import annotations

import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .config import Config

MAX_BODY = 4 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the key to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


class Stats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.started = time.time()
        self.requests = 0
        self.failed = 0
        self.judges: dict[str, dict] = {}

    def record(self, judge: str, ok: bool, ms: float) -> None:
        with self._lock:
            row = self.judges.setdefault(judge, {"ok": 0, "error": 0, "total_ms": 0.0, "max_ms": 0.0})
            row["ok" if ok else "error"] += 1
            row["total_ms"] += ms
            row["max_ms"] = max(row["max_ms"], ms)

    def request_done(self, ok: bool) -> None:
        with self._lock:
            self.requests += 1
            if not ok:
                self.failed += 1

    def snapshot(self) -> dict:
        with self._lock:
            judges = {}
            for name, row in self.judges.items():
                calls = row["ok"] + row["error"]
                judges[name] = {
                    "ok": row["ok"],
                    "error": row["error"],
                    "avg_ms": round(row["total_ms"] / calls, 1) if calls else 0,
                    "max_ms": round(row["max_ms"], 1),
                }
            return {
                "uptime_s": round(time.time() - self.started, 1),
                "requests": self.requests,
                "failed": self.failed,
                "judges": judges,
            }


class DecisionLog:
    def __init__(self, path: str | None, private: bool = False) -> None:
        self.path = path
        self._lock = threading.Lock()
        if path and private and os.name != "nt":
            os.close(os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600))

    def write(self, record: dict) -> None:
        if not self.path:
            return
        line = json.dumps(record, separators=(",", ":"))
        with self._lock, open(self.path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")


def call_judge(judge, payload: dict, timeout: float | None = None) -> tuple[int | None, bytes, str | None]:
    """Return (status, body, error). error is set on any failure."""
    body = dict(payload)
    body.pop("judge", None)
    body.pop("control", None)  # caller metadata: never forwarded upstream
    if judge.model:
        body["model"] = judge.model
    headers = {"Content-Type": "application/json"}
    if judge.api_key:
        headers["Authorization"] = f"Bearer {judge.api_key}"
    request = urllib.request.Request(judge.url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with _OPENER.open(request, timeout=timeout or judge.timeout_s) as response:
            data = response.read()
            return response.status, data, None
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, b"", f"HTTP {error.code}"
    except (TimeoutError, socket.timeout):
        return None, b"", "timeout"
    except http.client.HTTPException as error:
        return None, b"", f"protocol: {type(error).__name__}"
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return None, b"", "timeout"
        return None, b"", f"connection: {type(reason).__name__}"


def _short(value):
    return value[:128] if isinstance(value, str) else value


def make_handler(config: Config, stats: Stats, log: DecisionLog):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10
        server_version = f"simple-s1gw/{__version__}"

        def log_message(self, *args):  # no access log: keeps request data out of stderr
            pass

        def _send(self, status: int, body: bytes, ctype="application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: dict) -> None:
            self._send(status, json.dumps(obj).encode("utf-8"))

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._json(200, {"status": "ok", "version": __version__, "judges": sorted(config.judges)})
            elif path == "/stats":
                self._json(200, stats.snapshot())
            else:
                self._json(404, {"error": {"code": "not_found", "message": "unknown path"}})

        def do_POST(self):
            try:
                self._post()
            except Exception as error:  # last resort: report the type only
                self._json(500, {"error": {"code": "internal_error", "message": type(error).__name__}})

        def _post(self) -> None:
            if self.path.split("?", 1)[0] != "/v1/systemone":
                self._json(404, {"error": {"code": "not_found", "message": "unknown path"}})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length > MAX_BODY:
                self.close_connection = True
                self._json(413, {"error": {"code": "too_large", "message": "body too large"}})
                return
            if length <= 0:
                self._json(400, {"error": {"code": "bad_request", "message": "missing body"}})
                return
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError
            except (ValueError, RecursionError):
                self._json(400, {"error": {"code": "bad_request", "message": "body must be a JSON object"}})
                return
            control = payload.get("control")
            if control is not None and not isinstance(control, dict):
                self._json(400, {"error": {"code": "bad_request", "message": "control must be a JSON object"}})
                return
            try:
                order, _explicit = config.plan(payload)
            except TypeError:
                self._json(400, {"error": {"code": "bad_request", "message": "judge and model must be strings"}})
                return
            except KeyError:
                self._json(400, {"error": {"code": "unknown_judge", "message": "no such judge or alias"}})
                return
            self._route(payload, order)

        def _route(self, payload: dict, order: list[str]) -> None:
            started = time.perf_counter()
            path: list[str] = []
            used = None
            status = None
            result = None
            for name in order:
                remaining = config.deadline_s - (time.perf_counter() - started)
                if remaining <= 0:
                    path.append(f"{name}:skipped (deadline)")
                    break
                judge = config.judges[name]
                t0 = time.perf_counter()
                code, data, error = call_judge(judge, payload, min(judge.timeout_s, remaining))
                ms = (time.perf_counter() - t0) * 1000
                ok = error is None
                if ok:
                    try:
                        json.loads(data)
                    except (ValueError, RecursionError):
                        ok, error = False, "invalid JSON"
                stats.record(name, ok, ms)
                path.append(f"{name}:ok" if ok else f"{name}:{error}")
                status = code
                if ok:
                    used, result = name, data
                    break
                if code is not None and 400 <= code < 500 and code not in (408, 429):
                    # The request itself is wrong; another judge will not fix it.
                    break
            control = payload.get("control") or {}
            latency = round((time.perf_counter() - started) * 1000, 1)
            record = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "id": uuid.uuid4().hex[:12],
                "requested_model": _short(payload.get("model")),
                "requested_judge": _short(payload.get("judge")),
                "judge": used,
                "path": path,
                "upstream_status": status,
                "latency_ms": latency,
            }
            if isinstance(control.get("task_id"), str) and control["task_id"]:
                record["task_id"] = _short(control["task_id"])
            if config.log_text:
                record["request"] = {name: value for name, value in payload.items() if name != "control"}
            if control.get("bench") is True:
                pass  # bench traffic belongs to a result file, not the production decision log
            else:
                log.write(record)
            stats.request_done(used is not None)
            if used is not None:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(result)))
                self.send_header("X-S1GW-Judge", used)
                self.end_headers()
                self.wfile.write(result)
            else:
                self._json(502, {"error": {"code": "all_judges_failed", "message": "no judge answered", "path": path}})

    return Handler


def build_server(config: Config, host: str = "127.0.0.1", port: int = 8012) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(config, Stats(), DecisionLog(config.log_path, config.log_text)))
    server.daemon_threads = True
    return server
