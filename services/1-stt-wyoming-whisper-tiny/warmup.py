#!/usr/bin/env python3
"""smalltalk STT warmup script (stdlib only, typed).

Sends real transcription requests (1 second of silence each) through the
Wyoming protocol and logs the wall-clock time for each. Ensures the model is
fully loaded and CUDA kernels are JIT-compiled before real traffic arrives.

Usage: python3 warmup.py [--host HOST] [--port PORT] [--runs N]
"""

from __future__ import annotations

import argparse
import time

from wyoming_proto import Event, WyomingClient


def _make_silence(duration_s: float = 1.0, rate: int = 16000, width: int = 2, channels: int = 1) -> bytes:
    """Generate raw PCM silence (all zeros)."""
    n_samples = int(rate * duration_s)
    return b"\x00" * (n_samples * width * channels)


def run_warmup(host: str, port: int, runs: int) -> None:
    """Send <runs> silence transcriptions and print elapsed times."""
    rate, width, channels = 16000, 2, 1
    silence = _make_silence(1.0, rate, width, channels)
    print(f"[warmup] Connecting to Wyoming server at {host}:{port}", flush=True)

    for run in range(1, runs + 1):
        fmt = {"rate": rate, "width": width, "channels": channels}
        t0 = time.perf_counter()
        transcript: str | None = None
        with WyomingClient(host, port, timeout=60.0) as client:
            client.send(Event(type="describe"))
            client.recv()  # info event
            t0 = time.perf_counter()
            client.send(Event(type="audio-start", data=fmt))
            client.send(Event(type="audio-chunk", data=fmt, payload=silence))
            client.send(Event(type="audio-stop"))
            while True:
                try:
                    ev = client.recv()
                except (ConnectionError, EOFError):
                    break
                if ev.type == "transcript":
                    value = ev.data.get("text")
                    transcript = value if isinstance(value, str) else ""
                    break
                if ev.type == "error":
                    raise RuntimeError(f"Server returned error: {ev.data}")
        if transcript is None:
            raise RuntimeError("connection closed before transcript event")
        elapsed_ms = (time.perf_counter() - t0) * 1000
        text_repr = repr(transcript) if transcript else "(empty - expected for silence)"
        print(f"[warmup] Run {run}/{runs}: {elapsed_ms:.0f} ms  transcript={text_repr}", flush=True)

    print("[warmup] Done - model is warm and ready.", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="smalltalk Wyoming STT warmup")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=10300)
    parser.add_argument("--runs", type=int, default=2)
    args = parser.parse_args()
    run_warmup(args.host, args.port, args.runs)


if __name__ == "__main__":
    main()
