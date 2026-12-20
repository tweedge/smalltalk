#!/usr/bin/env python3
"""Unit tests for the optional LLM request logging proxy (stdlib only, typed)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVICE_DIR = Path(__file__).resolve().parents[1] / "services" / "2-llm-llama.cpp-smalltalk-managed"
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import llm_log_proxy  # noqa: E402


class FakeUpstream:
    """Minimal OpenAI-compatible upstream: /health, JSON chat, SSE chat."""

    def __init__(self) -> None:
        self.received: list[tuple[str, dict[str, str], bytes]] = []
        self.preflight_headers: dict[str, str] = {}
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "content-type")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                body = json.dumps({"status": "ok"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Custom", "kept")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b""
                parent.received.append((self.path, dict(self.headers), raw))
                try:
                    req = json.loads(raw.decode())
                except ValueError:
                    req = {}
                if req.get("stream"):
                    chunks = [
                        {"choices": [{"delta": {"reasoning_content": "think "}}]},
                        {"choices": [{"delta": {"content": "Hello "}}]},
                        {"choices": [{"delta": {"content": "world"}, "finish_reason": "stop"}],
                         "timings": {"predicted_per_second": 50.0}, "usage": {"completion_tokens": 2}},
                    ]
                    payload = b"".join(
                        b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks
                    ) + b"data: [DONE]\n\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    # Real llama-server SSE is chunked (no Content-Length).
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in (payload[:20], payload[20:]):
                        self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                elif self.path.endswith("/completion"):
                    payload = json.dumps({"content": "native reply"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    obj = {
                        "choices": [{
                            "message": {
                                "content": "Paris",
                                "reasoning_content": "France capital",
                                "tool_calls": [{"function": {"name": "HassTurnOn",
                                                              "arguments": "{\"area\":\"kitchen\"}"}}],
                            },
                            "finish_reason": "stop",
                        }],
                        "timings": {"predicted_per_second": 40.0},
                        "usage": {"completion_tokens": 1},
                    }
                    payload = json.dumps(obj).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> FakeUpstream:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _log_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class TestSummarizeAndParse(unittest.TestCase):
    """Response/request parsing helpers."""

    def test_parse_request_json_and_raw(self) -> None:
        self.assertEqual(llm_log_proxy.parse_request(b'{"a": 1}'), {"a": 1})
        self.assertIsNone(llm_log_proxy.parse_request(b""))
        raw = llm_log_proxy.parse_request(b"not json")
        self.assertIsInstance(raw, dict)
        self.assertIn("_raw", raw)

    def test_parse_request_deep_nesting(self) -> None:
        deep = b"[" * 100000 + b"]" * 100000
        out = llm_log_proxy.parse_request(deep)
        self.assertIsInstance(out, dict)

    def test_summarize_json_response(self) -> None:
        obj = {
            "choices": [{"message": {
                "content": "hi", "reasoning_content": "why",
                "tool_calls": [{"function": {"name": "T", "arguments": "{}"}}],
            }, "finish_reason": "stop"}],
            "timings": {"predicted_per_second": 10.0},
            "usage": {"completion_tokens": 3},
        }
        out = llm_log_proxy.summarize_response(json.dumps(obj).encode(), False)
        self.assertEqual(out["content"], "hi")
        self.assertEqual(out["reasoning"], "why")
        self.assertEqual(out["tool_calls"], [{"name": "T", "arguments": "{}"}])
        self.assertEqual(out["finish_reason"], "stop")
        self.assertEqual(out["timings"], {"predicted_per_second": 10.0})

    def test_summarize_native_completion(self) -> None:
        out = llm_log_proxy.summarize_response(b'{"content":"native text"}', False)
        self.assertEqual(out["content"], "native text")

    def test_summarize_stream_response(self) -> None:
        raw = (
            'data: {"choices":[{"delta":{"reasoning_content":"th"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"lo","tool_calls":[{"index":0,"function":{"name":"T","arguments":"{\\"a\\":"}}]}}]}\n\n'
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"1}"}}]},"finish_reason":"stop"}],"timings":{"predicted_per_second":20.0}}\n\n'
            'data: [DONE]\n\n'
        ).encode()
        out = llm_log_proxy.summarize_response(raw, True)
        self.assertEqual(out["content"], "Hello")
        self.assertEqual(out["reasoning"], "th")
        self.assertEqual(out["tool_calls"], [{"name": "T", "arguments": '{"a":1}'}])
        self.assertEqual(out["finish_reason"], "stop")
        self.assertEqual(out["timings"], {"predicted_per_second": 20.0})

    def test_summarize_stream_legacy_completion_text(self) -> None:
        raw = b'data: {"choices":[{"text":"abc"}]}\n\ndata: [DONE]\n\n'
        out = llm_log_proxy.summarize_response(raw, True)
        self.assertEqual(out["content"], "abc")

    def test_summarize_malformed_shapes(self) -> None:
        bad_cases = [
            (b'{"choices": 5}', False),
            (b'{"choices": [{"message": {"tool_calls": "nope"}}]}', False),
            (b'{"choices": [{"message": {"tool_calls": [{"function": "x"}]}}]}', False),
            (b'{"choices": ["str"]}', False),
            (b'data: {"choices":[{"delta":{"tool_calls":[{"index":null,"function":"x"}]}}]}\n', True),
            (b'data: {"choices": 3}\n', True),
            (b'data: {"choices":[{"delta":{"tool_calls":"x"}}]}\n', True),
            (b"[]", False),
            (b"", False),
            (b"junk", False),
            (b"data: junk\n", True),
        ]
        for raw, stream in bad_cases:
            out = llm_log_proxy.summarize_response(raw, stream)
            self.assertIsInstance(out, dict)
            self.assertIn("content", out)


class TestRequestLog(unittest.TestCase):
    """JSONL append log, privacy permissions, and rotation."""

    def test_append_and_rotate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            logdir = Path(td) / "logs"
            path = logdir / "requests.jsonl"
            log = llm_log_proxy.RequestLog(str(path), max_bytes=180)
            log.write({"n": 1, "pad": "x" * 50})
            log.write({"n": 2, "pad": "x" * 50})
            self.assertEqual(len(_log_records(path)), 2)
            self.assertEqual(os.stat(logdir).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            log.write({"n": 3, "pad": "x" * 50})
            rotated = Path(str(path) + ".1")
            self.assertTrue(rotated.exists())
            self.assertEqual(os.stat(rotated).st_mode & 0o777, 0o600)
            self.assertEqual(_log_records(path)[-1]["n"], 3)
            self.assertEqual(len(_log_records(rotated)), 2)


class TestProxyPassThrough(unittest.TestCase):
    """Full HTTP pass-through with logging."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.upstream = FakeUpstream()
        self.upstream.__enter__()
        self.addCleanup(self.upstream.__exit__, None, None, None)
        self.config = llm_log_proxy.ProxyConfig(
            listen_host="127.0.0.1",
            listen_port=0,
            upstream_host="127.0.0.1",
            upstream_port=self.upstream.port,
            log_dir=self.tmp.name,
            max_mb=10,
        )
        self.server = llm_log_proxy.create_server(self.config)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _post(self, path: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> bytes:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", **(headers or {})},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            data: bytes = r.read()
            return data

    def test_health_not_logged_and_headers_forwarded(self) -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=5) as r:
            self.assertEqual(json.loads(r.read())["status"], "ok")
            self.assertEqual(r.headers.get("X-Custom"), "kept")
        self.assertEqual(_log_records(Path(self.tmp.name) / "requests.jsonl"), [])

    def test_options_preflight_headers_forwarded(self) -> None:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions",
            headers={"Origin": "http://example.invalid",
                     "Access-Control-Request-Method": "POST"},
            method="OPTIONS",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 204)
            self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")

    def test_json_chat_logged(self) -> None:
        resp = json.loads(self._post("/v1/chat/completions", {
            "model": "m", "messages": [{"role": "user", "content": "hi"}]}))
        self.assertEqual(resp["choices"][0]["message"]["content"], "Paris")
        recs = _log_records(Path(self.tmp.name) / "requests.jsonl")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["status"], 200)
        self.assertFalse(recs[0]["streaming"])
        self.assertEqual(recs[0]["request"]["model"], "m")
        self.assertEqual(recs[0]["response"]["content"], "Paris")
        self.assertEqual(recs[0]["response"]["reasoning"], "France capital")
        self.assertEqual(recs[0]["response"]["tool_calls"][0]["name"], "HassTurnOn")
        self.assertIsNotNone(recs[0]["duration_ms"])
        self.assertIsNone(recs[0]["first_byte_ms"])

    def test_stream_chat_logged_chunked_relay(self) -> None:
        raw = self._post("/v1/chat/completions", {
            "model": "m", "stream": True,
            "messages": [{"role": "user", "content": "hi"}]})
        self.assertIn(b"Hello ", raw)
        self.assertIn(b"[DONE]", raw)
        recs = _log_records(Path(self.tmp.name) / "requests.jsonl")
        self.assertEqual(len(recs), 1)
        self.assertTrue(recs[0]["streaming"])
        self.assertEqual(recs[0]["response"]["content"], "Hello world")
        self.assertEqual(recs[0]["response"]["reasoning"], "think ")
        self.assertIsNotNone(recs[0]["first_byte_ms"])

    def test_chunked_request_body_forwarded(self) -> None:
        payload = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hi"}]}).encode()
        import http.client as hc
        conn = hc.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/v1/chat/completions")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        for part in (payload[:10], payload[10:]):
            conn.send(f"{len(part):x}\r\n".encode() + part + b"\r\n")
        conn.send(b"0\r\n\r\n")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        resp.read()
        conn.close()
        self.assertEqual(self.upstream.received[-1][2], payload)
        self.assertEqual(len(_log_records(Path(self.tmp.name) / "requests.jsonl")), 1)

    def test_native_completion_logged(self) -> None:
        raw = self._post("/completion", {"prompt": "hi"})
        self.assertEqual(json.loads(raw)["content"], "native reply")
        recs = _log_records(Path(self.tmp.name) / "requests.jsonl")
        self.assertEqual(recs[-1]["response"]["content"], "native reply")

    def test_no_log_header_skips(self) -> None:
        self._post("/v1/chat/completions", {"model": "m", "messages": []},
                   headers={"X-Smalltalk-No-Log": "1"})
        self.assertEqual(_log_records(Path(self.tmp.name) / "requests.jsonl"), [])

    def test_non_chat_path_not_logged(self) -> None:
        self._post("/v1/embeddings", {"input": "x"})
        self.assertEqual(_log_records(Path(self.tmp.name) / "requests.jsonl"), [])

    def test_upstream_unreachable_502(self) -> None:
        bad = llm_log_proxy.ProxyConfig(
            listen_host="127.0.0.1", listen_port=0, upstream_host="127.0.0.1",
            upstream_port=1, log_dir=self.tmp.name, max_mb=10,
        )
        srv = llm_log_proxy.create_server(bad)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=json.dumps({"model": "m"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=10)
            self.assertEqual(ctx.exception.code, 502)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
