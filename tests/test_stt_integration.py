#!/usr/bin/env python3
"""Integration test for the whisper.cpp STT service.

Requires:
  WHISPER_SERVER_BIN  path to a built whisper-server
  WHISPER_LIB         directory containing whisper-server's shared libraries
  STT_MODEL_PATH      path to ggml-tiny.en.bin

Skipped when those are unset. Uses checked-in WAV fixtures under
tests/fixtures/ (espeak-ng speech, 16-bit mono 22050 Hz, which also checks
the adapter's resampling path).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import unittest
import wave
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parents[1] / "services" / "1-stt-wyoming-whisper-tiny"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from wyoming_proto import Event, WyomingClient  # noqa: E402

WHISPER_BIN = os.environ.get("WHISPER_SERVER_BIN", "")
WHISPER_LIB = os.environ.get("WHISPER_LIB", "")
MODEL_PATH = os.environ.get("STT_MODEL_PATH", "")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_port(host: str, port: int, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def _wav_pcm(path: Path) -> tuple[int, bytes]:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError("fixtures must be 16-bit mono wav")
        return w.getframerate(), w.readframes(w.getnframes())


@unittest.skipUnless(
    WHISPER_BIN
    and WHISPER_LIB
    and MODEL_PATH
    and os.path.exists(WHISPER_BIN)
    and os.path.isdir(WHISPER_LIB)
    and os.path.exists(MODEL_PATH),
    "set WHISPER_SERVER_BIN, WHISPER_LIB and STT_MODEL_PATH to run integration test",
)
class TestWhisperCppService(unittest.TestCase):
    """Run the real serve.sh with whisper.cpp and transcribe via Wyoming."""

    proc: subprocess.Popen[bytes] | None = None
    port: int = 0
    whisper_port: int = 0

    @classmethod
    def setUpClass(cls) -> None:
        cls.port = _free_port()
        cls.whisper_port = _free_port()
        env = dict(os.environ)
        env.update({
            "PORT": str(cls.port),
            "HOST": "127.0.0.1",
            "WHISPER_HOST": "127.0.0.1",
            "WHISPER_PORT": str(cls.whisper_port),
            "MODEL_PATH": MODEL_PATH,
            "WHISPER_BIN": WHISPER_BIN,
            "WHISPER_LIB": WHISPER_LIB,
            "LANGUAGE": "en",
            "THREADS": "2",
            "WARMUP_RUNS": "1",
            "SELF_TEST": "off",
            "PYTHON": sys.executable,
        })
        cls.proc = subprocess.Popen(
            ["bash", str(SERVICE_DIR / "serve.sh")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        if not _wait_port("127.0.0.1", cls.port, timeout=120.0):
            cls._stop_proc()
            out = b""
            if cls.proc is not None and cls.proc.stdout is not None:
                out = cls.proc.stdout.read()
            raise RuntimeError(f"service did not start: {out.decode('utf-8', 'replace')[-2000:]}")

    @classmethod
    def _stop_proc(cls) -> None:
        if cls.proc is None:
            return
        try:
            os.killpg(os.getpgid(cls.proc.pid), 15)
        except ProcessLookupError:
            pass
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(cls.proc.pid), 9)
            except ProcessLookupError:
                pass
            cls.proc.wait(timeout=5)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._stop_proc()

    def _transcribe_wav(self, path: Path) -> str:
        rate, pcm = _wav_pcm(path)
        fmt = {"rate": rate, "width": 2, "channels": 1}
        with WyomingClient("127.0.0.1", self.port, timeout=120.0) as client:
            client.send(Event(type="transcribe", data={"language": "en"}))
            client.send(Event(type="audio-start", data=fmt))
            for i in range(0, len(pcm), 3200):
                client.send(Event(type="audio-chunk", data=fmt, payload=pcm[i:i + 3200]))
            client.send(Event(type="audio-stop"))
            while True:
                try:
                    ev = client.recv()
                except (ConnectionError, EOFError):
                    return ""
                if ev.type == "transcript":
                    value = ev.data.get("text")
                    return value if isinstance(value, str) else ""
                if ev.type == "error":
                    raise AssertionError(f"error event: {ev.data}")

    def test_describe(self) -> None:
        with WyomingClient("127.0.0.1", self.port, timeout=10.0) as client:
            client.send(Event(type="describe"))
            ev = client.recv()
        self.assertEqual(ev.type, "info")
        self.assertEqual(ev.data["asr"][0]["name"], "whisper.cpp")
        self.assertEqual(ev.data["asr"][0]["models"][0]["languages"], ["en"])

    def test_transcribe_hello_world(self) -> None:
        text = self._transcribe_wav(FIXTURES / "hello_world.wav").lower()
        self.assertIn("world", text)

    def test_transcribe_sentence(self) -> None:
        text = self._transcribe_wav(FIXTURES / "kitchen_lights.wav").lower()
        self.assertIn("kitchen", text)
        self.assertIn("lights", text)

    def test_empty_audio_gives_empty_transcript(self) -> None:
        fmt = {"rate": 16000, "width": 2, "channels": 1}
        with WyomingClient("127.0.0.1", self.port, timeout=30.0) as client:
            client.send(Event(type="audio-start", data=fmt))
            client.send(Event(type="audio-stop"))
            try:
                ev = client.recv()
            except (ConnectionError, EOFError):
                self.fail("no transcript event")
        self.assertEqual(ev.type, "transcript")
        self.assertEqual(ev.data.get("text"), "")

    def test_bad_format_returns_error(self) -> None:
        with WyomingClient("127.0.0.1", self.port, timeout=10.0) as client:
            client.send(Event(type="audio-start", data={"rate": 16000, "width": 1, "channels": 1}))
            ev = client.recv()
        self.assertEqual(ev.type, "error")
        self.assertEqual(ev.data.get("code"), "unsupported-format")


if __name__ == "__main__":
    unittest.main()
