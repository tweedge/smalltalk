#!/usr/bin/env python3
"""smalltalk STT service: Wyoming protocol (tcp/10300) over whisper.cpp.

Thin, typed, stdlib-only adapter. Accepts Wyoming transcribe/audio events,
converts incoming audio to 16 kHz mono 16-bit WAV, POSTs it to a local
whisper-server (/inference), and answers with a Transcript event.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import functools
import logging
import os
import signal
import sys
from dataclasses import dataclass
from typing import Any

from whisper_client import WhisperClient, WhisperServerError, pcm16_to_wav
from wyoming_proto import Event, read_event, write_event

LOGGER = logging.getLogger("smalltalk-stt")

TARGET_RATE = 16000
TARGET_WIDTH = 2
TARGET_CHANNELS = 1
MIN_RATE = 8000
MAX_RATE = 48000
MAX_AUDIO_SECONDS = 120.0


@dataclass(frozen=True)
class SttConfig:
    """Service configuration (built from environment in main)."""

    host: str = "0.0.0.0"
    port: int = 10300
    whisper_host: str = "127.0.0.1"
    whisper_port: int = 10301
    language: str = "en"
    beam_size: int = 5
    model_path: str = "/var/lib/smalltalk/stt/ggml-tiny.en.bin"
    model_name: str = "tiny.en"
    whisper_version: str = "1.9.6"
    initial_prompt: str = ""
    timeout: float = 120.0
    max_audio_seconds: float = MAX_AUDIO_SECONDS


def resample_pcm16_mono(pcm: bytes, src_rate: int, dst_rate: int = TARGET_RATE) -> bytes:
    """Resample 16-bit mono little-endian PCM with linear interpolation."""
    if src_rate == dst_rate or not pcm:
        return pcm
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError("sample rates must be positive")
    if len(pcm) % 2:
        pcm = pcm[:-1]
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return b""
    out_n = max(1, int(round(n * dst_rate / src_rate)))
    step = src_rate / dst_rate
    out = array.array("h", [0]) * out_n
    last = n - 1
    for j in range(out_n):
        pos = j * step
        i = int(pos)
        if i >= last:
            out[j] = samples[last]
            continue
        frac = pos - i
        s0 = samples[i]
        s1 = samples[i + 1]
        value = int(round(s0 + (s1 - s0) * frac))
        if value > 32767:
            value = 32767
        elif value < -32768:
            value = -32768
        out[j] = value
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def normalize_language(requested: str | None, default: str = "en") -> str:
    """Normalize a Wyoming language request to a whisper language code.

    whisper-server requires a code known to whisper.cpp (e.g. "en"); clients
    such as Home Assistant may send locale forms like "en-US". tiny.en is
    English-only, so any non-English request falls back to English.
    """
    if not requested:
        return default
    code = requested.strip().lower().replace("_", "-").split("-", 1)[0]
    if code != "en":
        LOGGER.warning("unsupported STT language %r for tiny.en; using en", requested)
        return "en"
    return "en"


def info_event(config: SttConfig) -> Event:
    """Build the Wyoming info response advertising the ASR program."""
    return Event(
        type="info",
        data={
            "asr": [
                {
                    "name": "whisper.cpp",
                    "description": "Whisper transcription with whisper.cpp",
                    "attribution": {
                        "name": "Georgi Gerganov",
                        "url": "https://github.com/ggml-org/whisper.cpp",
                    },
                    "installed": True,
                    "version": config.whisper_version,
                    "models": [
                        {
                            "name": config.model_name,
                            "description": config.model_name,
                            "attribution": {
                                "name": "OpenAI Whisper / whisper.cpp",
                                "url": "https://huggingface.co/ggerganov/whisper.cpp",
                            },
                            "installed": True,
                            "version": config.whisper_version,
                            "languages": [config.language],
                        }
                    ],
                    "supports_transcript_streaming": False,
                    "requires_external_vad": True,
                    "prefers_auto_gain_enabled": True,
                    "prefers_noise_reduction_enabled": True,
                }
            ],
            "tts": [],
            "handle": [],
            "intent": [],
            "wake": [],
            "mic": [],
            "snd": [],
        },
    )


class SttConnection:
    """Per-connection Wyoming event handler."""

    def __init__(
        self,
        config: SttConfig,
        whisper: WhisperClient,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.config = config
        self.whisper = whisper
        self.reader = reader
        self.writer = writer
        self.language = config.language
        self.pcm = bytearray()
        self.rate: int | None = None
        self.width: int | None = None
        self.channels: int | None = None
        self.got_audio = False
        self.failed = False

    async def send_error(self, text: str, code: str | None = None) -> None:
        data: dict[str, Any] = {"text": text}
        if code:
            data["code"] = code
        await write_event(self.writer, Event(type="error", data=data))

    def _set_format(self, data: dict[str, Any]) -> bool:
        try:
            rate = int(data.get("rate", TARGET_RATE))
            width = int(data.get("width", TARGET_WIDTH))
            channels = int(data.get("channels", TARGET_CHANNELS))
        except (TypeError, ValueError):
            return False
        if width != TARGET_WIDTH or channels != TARGET_CHANNELS:
            return False
        if not MIN_RATE <= rate <= MAX_RATE:
            return False
        if self.rate is None:
            self.rate = rate
        elif self.rate != rate:
            return False
        self.width = width
        self.channels = channels
        return True

    async def handle_audio_stop(self) -> bool:
        """Transcribe buffered audio, send Transcript (or Error), close."""
        if not self.got_audio or not self.pcm:
            LOGGER.warning("AudioStop received with no audio data")
            await write_event(self.writer, Event(type="transcript", data={"text": ""}))
            return False
        rate = self.rate or TARGET_RATE
        try:
            pcm16k = await asyncio.to_thread(
                resample_pcm16_mono, bytes(self.pcm), rate, TARGET_RATE
            )
        except ValueError as exc:
            LOGGER.error("audio conversion failed: %s", exc)
            await self.send_error(f"audio conversion failed: {exc}", "invalid-audio")
            return False
        try:
            text = await asyncio.to_thread(
                functools.partial(self.whisper.transcribe_pcm16k, pcm16k, self.language)
            )
        except (WhisperServerError, OSError) as exc:
            LOGGER.error("transcription failed: %s", exc)
            await self.send_error(str(exc), "transcription-failed")
            return False
        LOGGER.info("%s", text)
        await write_event(self.writer, Event(type="transcript", data={"text": text}))
        return False

    async def handle_event(self, event: Event) -> bool:
        """Handle one event. Returning False closes the connection."""
        if event.type == "describe":
            await write_event(self.writer, info_event(self.config))
            return True

        if event.type == "transcribe":
            lang = event.data.get("language")
            if isinstance(lang, str) and lang:
                self.language = normalize_language(lang, self.config.language)
            return True

        if event.type == "audio-start":
            if not self._set_format(event.data):
                await self.send_error("unsupported audio format (need 16-bit mono PCM)", "unsupported-format")
                return False
            return True

        if event.type == "audio-chunk":
            if not self._set_format(event.data):
                await self.send_error("unsupported audio format (need 16-bit mono PCM)", "unsupported-format")
                return False
            payload = event.payload or b""
            if payload:
                self.got_audio = True
                self.pcm.extend(payload)
                rate = self.rate or TARGET_RATE
                max_bytes = int(rate * TARGET_WIDTH * self.config.max_audio_seconds)
                if len(self.pcm) > max_bytes:
                    await self.send_error(
                        f"audio exceeds {self.config.max_audio_seconds:.0f}s limit",
                        "audio-too-long",
                    )
                    return False
            return True

        if event.type == "audio-stop":
            return await self.handle_audio_stop()

        # describe/select-program/unknown events: ignore quietly.
        return True

    async def run(self) -> None:
        """Read events until the connection closes."""
        try:
            while True:
                event = await read_event(self.reader)
                if event is None:
                    break
                if not await self.handle_event(event):
                    break
        except Exception:
            LOGGER.exception("Unhandled error in STT connection")
        finally:
            try:
                self.writer.close()
                await self.writer.wait_closed()
            except (ConnectionError, OSError):
                pass


async def serve(config: SttConfig, whisper: WhisperClient) -> None:
    """Run the Wyoming STT server until stopped."""

    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await SttConnection(config, whisper, reader, writer).run()

    server = await asyncio.start_server(on_client, config.host, config.port)
    LOGGER.info("ready - Wyoming STT on tcp://%s:%d (whisper-server %s:%d)",
                config.host, config.port, config.whisper_host, config.whisper_port)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with server:
        await stop.wait()


def config_from_env() -> SttConfig:
    """Build configuration from environment variables."""
    return SttConfig(
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "10300")),
        whisper_host=os.environ.get("WHISPER_HOST", "127.0.0.1"),
        whisper_port=int(os.environ.get("WHISPER_PORT", "10301")),
        language=os.environ.get("LANGUAGE", "en"),
        beam_size=int(os.environ.get("BEAM_SIZE", "5")),
        model_path=os.environ.get("MODEL_PATH", "/var/lib/smalltalk/stt/ggml-tiny.en.bin"),
        model_name=os.environ.get("MODEL_NAME", "tiny.en"),
        whisper_version=os.environ.get("WHISPER_VERSION", "1.9.6"),
        initial_prompt=os.environ.get("INITIAL_PROMPT", ""),
        timeout=float(os.environ.get("REQUEST_TIMEOUT", "120")),
        max_audio_seconds=float(os.environ.get("MAX_AUDIO_SECONDS", str(MAX_AUDIO_SECONDS))),
    )


def whisper_from_env(config: SttConfig) -> WhisperClient:
    """Build the whisper-server client from environment."""
    return WhisperClient(
        host=config.whisper_host,
        port=config.whisper_port,
        language=config.language,
        beam_size=config.beam_size,
        prompt=config.initial_prompt,
        timeout=config.timeout,
    )


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(description="smalltalk Wyoming STT adapter (whisper.cpp)")
    parser.add_argument("--wait-whisper", type=float, default=120.0,
                        help="seconds to wait for whisper-server /health before serving")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = config_from_env()
    whisper = whisper_from_env(config)
    LOGGER.info("model=%s language=%s beam=%d port=%d whisper=%s:%d",
                config.model_path, config.language, config.beam_size, config.port,
                config.whisper_host, config.whisper_port)
    if args.wait_whisper > 0:
        LOGGER.info("waiting for whisper-server health...")
        if not whisper.wait_ready(args.wait_whisper):
            LOGGER.error("whisper-server not healthy after %.0fs", args.wait_whisper)
            return 1
        LOGGER.info("whisper-server healthy")
    try:
        asyncio.run(serve(config, whisper))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
