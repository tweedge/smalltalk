#!/usr/bin/env python3
"""smalltalk STT end-to-end self-test (stdlib only, typed).

Generates a known utterance with espeak-ng, sends it through the Wyoming
protocol, and asserts the transcript round-trips. Exit code 0 = pass.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import wave

from wyoming_proto import Event, WyomingClient

EXPECTED_WORDS = ("kitchen", "lights")


def make_test_wav(path: str, text: str = "turn on the kitchen lights") -> float:
    """Synthesize <text> with espeak-ng into a wav. Returns seconds."""
    subprocess.run(
        ["espeak-ng", "-v", "en-us", "-s", "140", "-w", path, text],
        check=True, capture_output=True,
    )
    with wave.open(path, "rb") as w:
        return w.getnframes() / w.getframerate()


def wav_pcm(path: str) -> tuple[int, bytes]:
    """Return (sample_rate, raw 16-bit mono PCM) for a wav file."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError("want 16-bit mono wav")
        return w.getframerate(), w.readframes(w.getnframes())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=10300)
    args = ap.parse_args()

    failures: list[str] = []

    def fail(msg: str) -> None:
        failures.append(msg)
        print(f"[selftest-stt] FAIL: {msg}")

    with tempfile.TemporaryDirectory() as td:
        wav_path = os.path.join(td, "test.wav")
        dur = make_test_wav(wav_path)
        rate, pcm = wav_pcm(wav_path)
        print(f"[selftest-stt] test audio: {dur:.2f}s ({len(pcm)} bytes, {rate} Hz)")

        t0 = time.perf_counter()
        text = ""
        got_transcript = False
        fmt = {"rate": rate, "width": 2, "channels": 1}
        try:
            with WyomingClient(args.host, args.port, timeout=60.0) as client:
                client.send(Event(type="transcribe", data={"language": "en"}))
                client.send(Event(type="audio-start", data=fmt))
                for i in range(0, len(pcm), 3200):
                    client.send(Event(type="audio-chunk", data=fmt, payload=pcm[i:i + 3200]))
                client.send(Event(type="audio-stop"))

                while True:
                    try:
                        ev = client.recv()
                    except (ConnectionError, EOFError):
                        # the server closes the connection after sending Transcript
                        break
                    if ev.type == "transcript":
                        value = ev.data.get("text")
                        text += value if isinstance(value, str) else ""
                        got_transcript = True
                    elif ev.type == "error":
                        fail(f"server error: {ev.data}")
                        break
        except OSError as exc:
            fail(f"connection failed: {exc}")
        elapsed = time.perf_counter() - t0

        if not got_transcript:
            fail("no transcript event received")
        text_l = text.lower()
        print(f"[selftest-stt] transcript={text!r} ({elapsed:.2f}s)")
        if not text.strip():
            fail("empty transcript")
        missing = [w for w in EXPECTED_WORDS if w not in text_l]
        if missing:
            fail(f"expected words missing: {missing}")

    if failures:
        print(f"[selftest-stt] {len(failures)} failure(s)")
        return 1
    print("[selftest-stt] PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
