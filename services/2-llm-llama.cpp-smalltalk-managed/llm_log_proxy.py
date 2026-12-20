#!/usr/bin/env python3
"""Optional request/response logger for the smalltalk LLM service.

When ``LOG_REQUESTS=on``, ``serve.sh`` runs llama-server on a localhost-only
port and starts this proxy in front of it on the public port. The proxy passes
every request through unchanged (streaming SSE included) and appends one JSON
record per chat/completion call to ``<log_dir>/requests.jsonl`` so real Home
Assistant queries can be turned into a representative battery later.

The proxy is never started when logging is off, so there is no cost to normal
serving. Records contain raw prompts and replies; keep the log directory private
and turn logging off when sampling is done.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

LOG_PATHS = frozenset({
    "/v1/chat/completions",
    "/chat/completions",
    "/v1/completions",
    "/completion",
})
HOP_BY_HOP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "accept-encoding",
})
MAX_RAW_BODY = 4 * 1024 * 1024


class RequestLog:
    """Thread-safe JSONL append log with one-file size rotation."""

    def __init__(self, path: str, max_bytes: int = 50 * 1024 * 1024) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)

    def write(self, record: dict[str, Any]) -> None:
        """Append one record; logging failures must never break a request."""
        try:
            data = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        except (TypeError, ValueError):
            return
        with self._lock:
            try:
                size = os.path.getsize(self.path)
            except OSError:
                size = 0
            if self.max_bytes > 0 and size > 0 and size + len(data) > self.max_bytes:
                try:
                    os.replace(self.path, self.path + ".1")
                except OSError:
                    pass
            try:
                with open(self.path, "ab") as f:
                    f.write(data)
            except OSError:
                pass


def parse_request(body: bytes) -> Any:
    """Return the request JSON object, or a bounded raw string if not JSON."""
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {"_raw": body[:4096].decode("utf-8", "replace")}


def summarize_response(raw: bytes, streaming: bool) -> dict[str, Any]:
    """Extract the useful response fields from an OpenAI chat/completion reply."""
    out: dict[str, Any] = {
        "content": "",
        "reasoning": "",
        "tool_calls": [],
        "finish_reason": None,
        "timings": None,
        "usage": None,
    }
    if not raw:
        return out
    text = raw[:MAX_RAW_BODY].decode("utf-8", "replace")
    if streaming:
        content: list[str] = []
        reasoning: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("timings"):
                out["timings"] = chunk["timings"]
            if chunk.get("usage"):
                out["usage"] = chunk["usage"]
            for choice in chunk.get("choices") or []:
                if not isinstance(choice, dict):
                    continue
                if choice.get("finish_reason") is not None:
                    out["finish_reason"] = choice.get("finish_reason")
                delta = choice.get("delta") or {}
                if not isinstance(delta, dict):
                    continue
                if isinstance(delta.get("content"), str):
                    content.append(delta["content"])
                if isinstance(delta.get("reasoning_content"), str):
                    reasoning.append(delta["reasoning_content"])
                for tc in delta.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    idx = int(tc.get("index", 0))
                    slot = calls.setdefault(idx, {"name": "", "args": []})
                    fn = tc.get("function") or {}
                    if isinstance(fn.get("name"), str):
                        slot["name"] += fn["name"]
                    if isinstance(fn.get("arguments"), str):
                        slot["args"].append(fn["arguments"])
        out["content"] = "".join(content)
        out["reasoning"] = "".join(reasoning)
        out["tool_calls"] = [
            {"name": v["name"], "arguments": "".join(v["args"])}
            for _, v in sorted(calls.items())
        ]
    else:
        try:
            obj = json.loads(text)
        except ValueError:
            return out
        if not isinstance(obj, dict):
            return out
        if obj.get("timings"):
            out["timings"] = obj["timings"]
        if obj.get("usage"):
            out["usage"] = obj["usage"]
        choices = obj.get("choices") or []
        if choices and isinstance(choices[0], dict):
            choice = choices[0]
            msg = choice.get("message") or {}
            if isinstance(msg, dict):
                if isinstance(msg.get("content"), str):
                    out["content"] = msg["content"]
                if isinstance(msg.get("reasoning_content"), str):
                    out["reasoning"] = msg["reasoning_content"]
                tcs = []
                for tc in msg.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") or {}
                    tcs.append({
                        "name": fn.get("name", ""),
                        "arguments": fn.get("arguments", ""),
                    })
                out["tool_calls"] = tcs
            out["finish_reason"] = choice.get("finish_reason")
            if isinstance(choice.get("text"), str):
                out["content"] = choice["text"]
    return out


class ProxyConfig:
    """Runtime configuration for the logging proxy."""

    def __init__(
        self,
        listen_host: str,
        listen_port: int,
        upstream_host: str,
        upstream_port: int,
        log_dir: str,
        max_mb: float = 50.0,
        upstream_timeout: float = 600.0,
    ) -> None:
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.log = RequestLog(
            os.path.join(log_dir, "requests.jsonl"),
            max_bytes=int(max_mb * 1024 * 1024) if max_mb > 0 else 0,
        )
        self.upstream_timeout = upstream_timeout


class LlamaLogProxyHandler(BaseHTTPRequestHandler):
    """Pass requests through to llama-server and record chat traffic."""

    protocol_version = "HTTP/1.1"
    server_version = "smalltalk-llm-log-proxy"
    config: ProxyConfig

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep proxy stdout quiet; the request log is the useful output.
        return

    def _should_log(self) -> bool:
        path = self.path.split("?", 1)[0]
        if path not in LOG_PATHS:
            return False
        if self.headers.get("X-Smalltalk-No-Log", "") == "1":
            return False
        return True

    def _read_request_body(self) -> bytes | None:
        te = self.headers.get("Transfer-Encoding", "")
        if "chunked" in te.lower():
            return None
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError:
            return None
        if length < 0 or length > MAX_RAW_BODY * 4:
            return None
        return self.rfile.read(length) if length else b""

    def _forward(self, method: str) -> None:
        started = time.monotonic()
        body = self._read_request_body()
        if body is None:
            self._send_json_error(400, "unsupported or invalid request body framing")
            return
        headers: dict[str, str] = {}
        for key, value in self.headers.items():
            if key.lower() in HOP_BY_HOP:
                continue
            headers[key] = value
        try:
            conn = http.client.HTTPConnection(
                self.config.upstream_host, self.config.upstream_port,
                timeout=self.config.upstream_timeout,
            )
            conn.request(method, self.path, body=body if body else None, headers=headers)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            self._send_json_error(502, f"upstream unreachable: {exc}")
            return

        first_byte: float | None = None
        raw_chunks: list[bytes] = []
        raw_len = 0
        content_type = resp.getheader("Content-Type")
        upstream_len = resp.getheader("Content-Length")
        chunked = upstream_len is None and resp.getheader("Transfer-Encoding") is not None
        should_log = self._should_log()
        parsed_request = parse_request(body)
        req_stream = bool(
            isinstance(parsed_request, dict) and parsed_request.get("stream") is True
        )
        stream_sent = (
            req_stream
            or (self.headers.get("Accept", "").find("text/event-stream") >= 0)
            or (content_type or "").lower().startswith("text/event-stream")
        )
        try:
            if upstream_len is not None and not chunked:
                # Fixed-length response: read it fully, log, then send, so a
                # client reading the log right after the body always sees it.
                fixed = resp.read()
                first_byte = time.monotonic() - started if fixed else None
                if should_log:
                    self.config.log.write({
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "path": self.path,
                        "status": resp.status,
                        "streaming": bool(stream_sent),
                        "duration_ms": round((time.monotonic() - started) * 1000.0, 1),
                        "first_byte_ms": round(first_byte * 1000.0, 1) if first_byte is not None else None,
                        "request": parsed_request,
                        "response": summarize_response(fixed[:MAX_RAW_BODY], bool(stream_sent)),
                    })
                self.send_response(resp.status)
                if content_type:
                    self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(fixed)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                self.wfile.write(fixed)
                self.wfile.flush()
                return
            self.send_response(resp.status)
            if content_type:
                self.send_header("Content-Type", content_type)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if first_byte is None:
                    first_byte = time.monotonic() - started
                if raw_len < MAX_RAW_BODY:
                    keep = chunk[:MAX_RAW_BODY - raw_len]
                    raw_chunks.append(keep)
                    raw_len += len(keep)
                self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
            # Log before terminating the response so a client that reads the log
            # right after receiving the body always finds the record.
            if should_log:
                self.config.log.write({
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "path": self.path,
                    "status": resp.status,
                    "streaming": bool(stream_sent),
                    "duration_ms": round((time.monotonic() - started) * 1000.0, 1),
                    "first_byte_ms": round(first_byte * 1000.0, 1) if first_byte is not None else None,
                    "request": parsed_request,
                    "response": summarize_response(b"".join(raw_chunks), bool(stream_sent)),
                })
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (OSError, http.client.HTTPException):
            self.close_connection = True
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _send_json_error(self, status: int, message: str) -> None:
        payload = json.dumps({"error": message}).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
        except OSError:
            pass
        self.close_connection = True

    def do_GET(self) -> None:
        self._forward("GET")

    def do_POST(self) -> None:
        self._forward("POST")

    def do_OPTIONS(self) -> None:
        self._forward("OPTIONS")

    def do_HEAD(self) -> None:
        self._forward("HEAD")


def create_server(config: ProxyConfig) -> ThreadingHTTPServer:
    """Create the proxy HTTP server bound to the configured address."""

    class Handler(LlamaLogProxyHandler):
        pass

    Handler.config = config
    server = ThreadingHTTPServer((config.listen_host, config.listen_port), Handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="smalltalk LLM request logging proxy")
    parser.add_argument("--listen-host", default="0.0.0.0")
    parser.add_argument("--listen-port", type=int, default=8080)
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=8081)
    parser.add_argument("--log-dir", default="/var/lib/smalltalk/llm-logs")
    parser.add_argument("--max-mb", type=float, default=50.0)
    args = parser.parse_args(argv)
    config = ProxyConfig(
        listen_host=args.listen_host,
        listen_port=args.listen_port,
        upstream_host=args.upstream_host,
        upstream_port=args.upstream_port,
        log_dir=args.log_dir,
        max_mb=args.max_mb,
    )
    server = create_server(config)

    def _stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(
        f"[llm-log-proxy] listening on {config.listen_host}:{config.listen_port} -> "
        f"{config.upstream_host}:{config.upstream_port}; log {config.log.path}",
        flush=True,
    )
    server.serve_forever()
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
