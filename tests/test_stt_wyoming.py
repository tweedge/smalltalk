#!/usr/bin/env python3
"""Unit tests for the smalltalk STT service (stdlib only, typed)."""

from __future__ import annotations

import array
import asyncio
import io
import json
import math
import os
import struct
import sys
import threading
import unittest
import wave
from pathlib import Path
from typing import Any

SERVICE_DIR = Path(__file__).resolve().parents[1] / "services" / "1-stt-wyoming-whisper-tiny"
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import stt_service  # noqa: E402
import whisper_client  # noqa: E402
import wyoming_proto  # noqa: E402


class TestResample(unittest.TestCase):
    """resample_pcm16_mono covers rate conversion and validation."""

    def _sine(self, rate: int, freq: float, seconds: float) -> bytes:
        n = int(rate * seconds)
        data = b"".join(
            struct.pack("<h", int(30000 * math.sin(2 * math.pi * freq * i / rate)))
            for i in range(n)
        )
        return data

    def test_same_rate_is_passthrough(self) -> None:
        pcm = b"\x01\x00\x02\x00"
        self.assertEqual(stt_service.resample_pcm16_mono(pcm, 16000, 16000), pcm)

    def test_empty_audio(self) -> None:
        self.assertEqual(stt_service.resample_pcm16_mono(b"", 22050, 16000), b"")

    def test_rate_conversion_length_and_energy(self) -> None:
        src = self._sine(22050, 440.0, 0.25)
        out = stt_service.resample_pcm16_mono(src, 22050, 16000)
        expected = int(round(len(src) // 2 * 16000 / 22050)) * 2
        self.assertAlmostEqual(len(out), expected, delta=4)
        samples = array.array("h")
        samples.frombytes(out)
        rms = math.sqrt(sum(s * s for s in samples) / len(samples))
        self.assertGreater(rms, 15000.0)
        self.assertLess(rms, 23000.0)

    def test_odd_length_truncated(self) -> None:
        # 22050 -> 16000 takes the resampling path; a trailing odd byte is dropped.
        out = stt_service.resample_pcm16_mono(b"\x01\x00\x02", 22050, 16000)
        self.assertEqual(len(out) % 2, 0)
        self.assertGreater(len(out), 0)

    def test_invalid_rates_raise(self) -> None:
        with self.assertRaises(ValueError):
            stt_service.resample_pcm16_mono(b"\x00\x00", 0, 16000)


class TestConfigAndInfo(unittest.TestCase):
    """Configuration and the Wyoming info event."""

    def test_info_event_shape(self) -> None:
        config = stt_service.SttConfig()
        event = stt_service.info_event(config)
        self.assertEqual(event.type, "info")
        asr = event.data["asr"]
        self.assertEqual(len(asr), 1)
        program = asr[0]
        self.assertEqual(program["name"], "whisper.cpp")
        self.assertEqual(program["models"][0]["name"], "tiny.en")
        self.assertEqual(program["models"][0]["languages"], ["en"])
        self.assertFalse(program["supports_transcript_streaming"])

    def test_normalize_language(self) -> None:
        self.assertEqual(stt_service.normalize_language("en"), "en")
        self.assertEqual(stt_service.normalize_language("en-US"), "en")
        self.assertEqual(stt_service.normalize_language("en_GB"), "en")
        self.assertEqual(stt_service.normalize_language("de"), "en")
        self.assertEqual(stt_service.normalize_language(None), "en")
        self.assertEqual(stt_service.normalize_language(""), "en")

    def test_config_from_env(self) -> None:
        old = dict(os.environ)
        try:
            os.environ["PORT"] = "12345"
            os.environ["BEAM_SIZE"] = "3"
            os.environ["LANGUAGE"] = "en"
            cfg = stt_service.config_from_env()
            self.assertEqual(cfg.port, 12345)
            self.assertEqual(cfg.beam_size, 3)
            self.assertEqual(cfg.language, "en")
        finally:
            os.environ.clear()
            os.environ.update(old)


class FakeWhisperServer:
    """Minimal HTTP server that behaves like whisper-server's /inference and /health."""

    def __init__(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.requests: list[tuple[str, bytes, dict[str, str]]] = []
        self.status = 200
        self.response: bytes = json.dumps({"text": "\n hello   world \n"}).encode()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/health":
                    body = b'{"status":"ok"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                parent.requests.append((self.path, body, dict(self.headers)))
                self.send_response(parent.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(parent.response)))
                self.end_headers()
                self.wfile.write(parent.response)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> FakeWhisperServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class TestWhisperClient(unittest.TestCase):
    """whisper_client.WhisperClient against a fake server."""

    def test_normalize_transcript(self) -> None:
        self.assertEqual(
            whisper_client.normalize_transcript("\n hello   world \n"), "hello world"
        )
        self.assertEqual(whisper_client.normalize_transcript("[BLANK_AUDIO]"), "")
        self.assertEqual(
            whisper_client.normalize_transcript(" [BLANK_AUDIO]\nHello there. "), "Hello there."
        )

    def test_pcm16_to_wav(self) -> None:
        wav_bytes = whisper_client.pcm16_to_wav(b"\x00\x00" * 16000, 16000)
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            self.assertEqual(w.getframerate(), 16000)
            self.assertEqual(w.getnchannels(), 1)
            self.assertEqual(w.getsampwidth(), 2)
            self.assertEqual(w.getnframes(), 16000)

    def test_transcribe_posts_wav_and_fields(self) -> None:
        with FakeWhisperServer() as fake:
            client = whisper_client.WhisperClient(port=fake.port, language="en", beam_size=5)
            text = client.transcribe_pcm16k(b"\x01\x00" * 100)
            self.assertEqual(text, "hello world")
            self.assertEqual(len(fake.requests), 1)
            path, body, headers = fake.requests[0]
            self.assertEqual(path, "/inference")
            self.assertIn("multipart/form-data", headers.get("Content-Type", ""))
            self.assertIn(b"RIFF", body)
            self.assertIn(b'name="language"', body)
            self.assertIn(b"\r\n\r\nen\r\n", body)
            self.assertIn(b'name="beam_size"', body)
            self.assertIn(b'name="response_format"', body)

    def test_prompt_omitted_when_empty_and_sent_when_set(self) -> None:
        with FakeWhisperServer() as fake:
            whisper_client.WhisperClient(port=fake.port).transcribe_pcm16k(b"\x00\x00" * 10)
            self.assertNotIn(b'name="prompt"', fake.requests[-1][1])
        with FakeWhisperServer() as fake:
            whisper_client.WhisperClient(port=fake.port, prompt="kitchen").transcribe_pcm16k(b"\x00\x00" * 10)
            self.assertIn(b'name="prompt"', fake.requests[-1][1])

    def test_http_error_raises(self) -> None:
        with FakeWhisperServer() as fake:
            fake.status = 500
            fake.response = json.dumps({"error": "failed to process audio"}).encode()
            client = whisper_client.WhisperClient(port=fake.port)
            with self.assertRaises(whisper_client.WhisperServerError) as ctx:
                client.transcribe_pcm16k(b"\x00\x00" * 10)
            self.assertEqual(ctx.exception.status, 500)
            self.assertIn("failed to process audio", str(ctx.exception))

    def test_invalid_json_raises(self) -> None:
        with FakeWhisperServer() as fake:
            fake.response = b"not json"
            with self.assertRaises(whisper_client.WhisperServerError):
                whisper_client.WhisperClient(port=fake.port).transcribe_pcm16k(b"\x00\x00" * 10)

    def test_unreachable_raises_and_health_false(self) -> None:
        client = whisper_client.WhisperClient(port=1, timeout=0.5)
        self.assertFalse(client.health())
        with self.assertRaises(whisper_client.WhisperServerError):
            client.transcribe_pcm16k(b"\x00\x00" * 10)

    def test_malformed_http_response_is_wrapped(self) -> None:
        server = __import__("socket").socket()
        server.bind(("127.0.0.1", 0))
        server.listen(2)
        port = server.getsockname()[1]

        def serve() -> None:
            for _ in range(2):
                conn, _ = server.accept()
                conn.sendall(b"NOT HTTP AT ALL\r\n\r\n")
                conn.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        try:
            client = whisper_client.WhisperClient(port=port, timeout=3.0)
            self.assertFalse(client.health())
            with self.assertRaises(whisper_client.WhisperServerError):
                client.transcribe_pcm16k(b"\x00\x00" * 10)
        finally:
            t.join(timeout=3)
            server.close()

    def test_health_and_wait_ready(self) -> None:
        with FakeWhisperServer() as fake:
            client = whisper_client.WhisperClient(port=fake.port)
            self.assertTrue(client.health())
            self.assertTrue(client.wait_ready(timeout=1.0))


class TestWyomingProto(unittest.TestCase):
    """wyoming_proto encode/decode and stream helpers."""

    def test_encode_decode_roundtrip(self) -> None:
        event = wyoming_proto.Event(
            type="audio-chunk",
            data={"rate": 16000, "width": 2, "channels": 1},
            payload=b"\x01\x02\x03\x04",
        )
        raw = wyoming_proto.encode_event(event)
        line, rest = raw.split(b"\n", 1)
        header = json.loads(line)
        self.assertEqual(header["type"], "audio-chunk")
        self.assertEqual(header["version"], "1.0")
        data_len = header["data_length"]
        payload_len = header["payload_length"]
        data_bytes = rest[:data_len]
        payload = rest[data_len:data_len + payload_len]
        decoded = wyoming_proto.decode_event(line, data_bytes, payload)
        self.assertEqual(decoded.type, event.type)
        self.assertEqual(decoded.data, event.data)
        self.assertEqual(decoded.payload, event.payload)

    def test_decode_invalid_raises(self) -> None:
        with self.assertRaises(ValueError):
            wyoming_proto.decode_event(b'{"foo": 1}')
        with self.assertRaises(ValueError):
            wyoming_proto.decode_event(b"[]")


class TestServiceProtocol(unittest.IsolatedAsyncioTestCase):
    """End-to-end Wyoming connection handling against a fake whisper-server."""

    async def asyncSetUp(self) -> None:
        self.fake = FakeWhisperServer()
        self.fake.__enter__()
        self.config = stt_service.SttConfig(host="127.0.0.1", port=0, whisper_port=self.fake.port)
        self.whisper = whisper_client.WhisperClient(port=self.fake.port)

        async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await stt_service.SttConnection(self.config, self.whisper, reader, writer).run()

        self.server = await asyncio.start_server(on_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()
        self.fake.__exit__(None, None, None)

    async def _exchange(self, events: list[wyoming_proto.Event]) -> list[wyoming_proto.Event]:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        received: list[wyoming_proto.Event] = []
        try:
            for event in events:
                await wyoming_proto.write_event(writer, event)
            while True:
                ev = await asyncio.wait_for(wyoming_proto.read_event(reader), timeout=3.0)
                if ev is None:
                    break
                received.append(ev)
        finally:
            writer.close()
            await writer.wait_closed()
        return received

    async def test_describe_info(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            await wyoming_proto.write_event(writer, wyoming_proto.Event(type="describe"))
            ev = await asyncio.wait_for(wyoming_proto.read_event(reader), timeout=3.0)
        finally:
            writer.close()
            await writer.wait_closed()
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.type, "info")
        self.assertEqual(ev.data["asr"][0]["name"], "whisper.cpp")

    async def test_transcribe_roundtrip_16k(self) -> None:
        fmt = {"rate": 16000, "width": 2, "channels": 1}
        pcm = b"\x01\x00" * 16000
        events = await self._exchange([
            wyoming_proto.Event(type="transcribe", data={"language": "en"}),
            wyoming_proto.Event(type="audio-start", data=fmt),
            wyoming_proto.Event(type="audio-chunk", data=fmt, payload=pcm),
            wyoming_proto.Event(type="audio-stop"),
        ])
        self.assertEqual([e.type for e in events], ["transcript"])
        self.assertEqual(events[0].data["text"], "hello world")
        self.assertEqual(len(self.fake.requests), 1)

    async def test_transcribe_roundtrip_22050_resamples(self) -> None:
        fmt = {"rate": 22050, "width": 2, "channels": 1}
        pcm = b"\x01\x00" * 22050
        events = await self._exchange([
            wyoming_proto.Event(type="transcribe", data={"language": "en"}),
            wyoming_proto.Event(type="audio-start", data=fmt),
            wyoming_proto.Event(type="audio-chunk", data=fmt, payload=pcm),
            wyoming_proto.Event(type="audio-stop"),
        ])
        self.assertEqual(events[0].type, "transcript")
        # The fake got a WAV that resamples 1s at 22050 to ~1s at 16000.
        self.assertIn(b"RIFF", self.fake.requests[0][1])

    async def test_empty_audio_returns_empty_transcript(self) -> None:
        events = await self._exchange([
            wyoming_proto.Event(type="audio-start", data={"rate": 16000, "width": 2, "channels": 1}),
            wyoming_proto.Event(type="audio-stop"),
        ])
        self.assertEqual([e.type for e in events], ["transcript"])
        self.assertEqual(events[0].data["text"], "")
        self.assertEqual(self.fake.requests, [])

    async def test_absurd_rate_rejected(self) -> None:
        events = await self._exchange([
            wyoming_proto.Event(type="audio-start", data={"rate": 1, "width": 2, "channels": 1}),
        ])
        self.assertEqual([e.type for e in events], ["error"])
        self.assertEqual(events[0].data.get("code"), "unsupported-format")

    async def test_audio_too_long_errors(self) -> None:
        config = stt_service.SttConfig(
            host="127.0.0.1", port=0, whisper_port=self.fake.port, max_audio_seconds=0.001
        )

        async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await stt_service.SttConnection(config, self.whisper, reader, writer).run()

        srv = await asyncio.start_server(on_client, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            fmt = {"rate": 16000, "width": 2, "channels": 1}
            await wyoming_proto.write_event(writer, wyoming_proto.Event(type="audio-start", data=fmt))
            await wyoming_proto.write_event(
                writer, wyoming_proto.Event(type="audio-chunk", data=fmt, payload=b"\x00\x00" * 1000)
            )
            ev = await asyncio.wait_for(wyoming_proto.read_event(reader), timeout=3.0)
            writer.close()
            await writer.wait_closed()
        finally:
            srv.close()
            await srv.wait_closed()
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertEqual(ev.type, "error")
        self.assertEqual(ev.data.get("code"), "audio-too-long")

    async def test_oversized_header_line_rejected(self) -> None:
        # Feed a real StreamReader directly: an oversized header line makes
        # StreamReader.readline() raise ValueError, which read_event() must
        # swallow and turn into None (no crash, no unhandled-error log).
        reader = asyncio.StreamReader()
        reader.feed_data(b'{"type": "audio-chunk", "pad": "' + b"x" * (70 * 1024))
        reader.feed_eof()
        ev = await asyncio.wait_for(wyoming_proto.read_event(reader), timeout=3.0)
        self.assertIsNone(ev)

    async def test_oversized_frame_rejected(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            raw = json.dumps({"type": "audio-chunk", "version": "1.0", "data_length": 10**9}).encode() + b"\n"
            writer.write(raw)
            await writer.drain()
            ev = await asyncio.wait_for(wyoming_proto.read_event(reader), timeout=3.0)
        finally:
            writer.close()
            await writer.wait_closed()
        self.assertIsNone(ev)

    async def test_unsupported_format_errors(self) -> None:
        events = await self._exchange([
            wyoming_proto.Event(type="audio-start", data={"rate": 16000, "width": 1, "channels": 1}),
        ])
        self.assertEqual([e.type for e in events], ["error"])
        self.assertEqual(events[0].data.get("code"), "unsupported-format")

    async def test_whisper_error_sends_error_event(self) -> None:
        self.fake.status = 500
        self.fake.response = json.dumps({"error": "boom"}).encode()
        fmt = {"rate": 16000, "width": 2, "channels": 1}
        events = await self._exchange([
            wyoming_proto.Event(type="audio-start", data=fmt),
            wyoming_proto.Event(type="audio-chunk", data=fmt, payload=b"\x00\x00" * 100),
            wyoming_proto.Event(type="audio-stop"),
        ])
        self.assertEqual(events[0].type, "error")
        self.assertEqual(events[0].data.get("code"), "transcription-failed")
        self.assertIn("boom", events[0].data["text"])

    async def test_unknown_event_ignored(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            writer.write(wyoming_proto.encode_event(wyoming_proto.Event(type="select-program", data={"name": "x"})))
            writer.write(wyoming_proto.encode_event(wyoming_proto.Event(type="describe")))
            await writer.drain()
            ev = await asyncio.wait_for(wyoming_proto.read_event(reader), timeout=3.0)
            self.assertIsNotNone(ev)
            assert ev is not None
            self.assertEqual(ev.type, "info")
        finally:
            writer.close()
            await writer.wait_closed()

    async def test_locale_language_is_normalized(self) -> None:
        fmt = {"rate": 16000, "width": 2, "channels": 1}
        events = await self._exchange([
            wyoming_proto.Event(type="transcribe", data={"language": "en-US"}),
            wyoming_proto.Event(type="audio-start", data=fmt),
            wyoming_proto.Event(type="audio-chunk", data=fmt, payload=b"\x00\x00" * 160),
            wyoming_proto.Event(type="audio-stop"),
        ])
        self.assertEqual(events[0].type, "transcript")
        self.assertIn(b"\r\n\r\nen\r\n", self.fake.requests[0][1])

    async def test_two_sequential_connections(self) -> None:
        fmt = {"rate": 16000, "width": 2, "channels": 1}
        for _ in range(2):
            events = await self._exchange([
                wyoming_proto.Event(type="audio-start", data=fmt),
                wyoming_proto.Event(type="audio-chunk", data=fmt, payload=b"\x00\x00" * 160),
                wyoming_proto.Event(type="audio-stop"),
            ])
            self.assertEqual(events[0].type, "transcript")
        self.assertEqual(len(self.fake.requests), 2)


if __name__ == "__main__":
    unittest.main()
