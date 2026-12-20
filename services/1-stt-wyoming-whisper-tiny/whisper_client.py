#!/usr/bin/env python3
"""Typed client for a local whisper.cpp ``whisper-server`` (stdlib only).

Builds a 16 kHz mono 16-bit WAV in memory and POSTs it to ``/inference`` as
multipart/form-data, returning the normalized transcript text.
"""

from __future__ import annotations

import http.client
import io
import json
import time
import wave
import uuid
from typing import Any


class WhisperServerError(RuntimeError):
    """Raised when whisper-server is unreachable or returns an error."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def pcm16_to_wav(pcm: bytes, rate: int = 16000) -> bytes:
    """Wrap 16-bit mono little-endian PCM in a WAV container."""
    if len(pcm) % 2:
        pcm = pcm[:-1]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def normalize_transcript(text: str) -> str:
    """Collapse whisper's segment whitespace into one clean line.

    whisper.cpp emits the synthetic token ``[BLANK_AUDIO]`` for silence or
    non-speech; the Wyoming transcript for that should be empty, matching the
    previous faster-whisper service behavior.
    """
    cleaned = text.replace("[BLANK_AUDIO]", " ")
    return " ".join(cleaned.split())


def _multipart_body(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content_type: str,
    file_bytes: bytes,
    boundary: str,
) -> bytes:
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts)


class WhisperClient:
    """HTTP client for whisper.cpp's whisper-server."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 10301,
        language: str = "en",
        beam_size: int = 5,
        prompt: str = "",
        timeout: float = 120.0,
        inference_path: str = "/inference",
    ) -> None:
        self.host = host
        self.port = port
        self.language = language
        self.beam_size = beam_size
        self.prompt = prompt
        self.timeout = timeout
        self.inference_path = inference_path

    def _connection(self, timeout: float | None = None) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(
            self.host, self.port, timeout=timeout if timeout is not None else self.timeout
        )

    def health(self) -> bool:
        """Return True when whisper-server reports status ok."""
        try:
            conn = self._connection(timeout=5.0)
            try:
                conn.request("GET", "/health")
                resp = conn.getresponse()
                body = resp.read()
            finally:
                conn.close()
        except (OSError, http.client.HTTPException):
            return False
        if resp.status != 200:
            return False
        try:
            data: Any = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            return False
        return isinstance(data, dict) and data.get("status") == "ok"

    def wait_ready(self, timeout: float = 120.0) -> bool:
        """Poll /health until ready or timeout expires."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.health():
                return True
            time.sleep(0.5)
        return False

    def transcribe_pcm16k(self, pcm: bytes, language: str | None = None) -> str:
        """Transcribe 16 kHz mono 16-bit PCM via whisper-server."""
        return self.transcribe_wav(pcm16_to_wav(pcm, 16000), language)

    def transcribe_wav(self, wav_bytes: bytes, language: str | None = None) -> str:
        """POST a WAV file to whisper-server's /inference and return text."""
        fields: dict[str, str] = {
            "response_format": "json",
            "beam_size": str(self.beam_size),
        }
        chosen_language = language or self.language
        if chosen_language:
            fields["language"] = chosen_language
        if self.prompt:
            fields["prompt"] = self.prompt
        boundary = f"----smalltalk-{uuid.uuid4().hex}"
        body = _multipart_body(fields, "file", "audio.wav", "audio/wav", wav_bytes, boundary)
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
            "Accept": "application/json",
        }
        try:
            conn = self._connection()
            try:
                conn.request("POST", self.inference_path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = resp.status
            finally:
                conn.close()
        except (OSError, http.client.HTTPException) as exc:
            raise WhisperServerError(f"whisper-server unreachable: {exc}") from exc

        text = raw.decode("utf-8", "replace")
        if status != 200:
            message = text.strip()[:500]
            try:
                parsed: Any = json.loads(text)
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                    message = parsed["error"]
            except ValueError:
                pass
            raise WhisperServerError(
                f"whisper-server returned HTTP {status}: {message or 'no body'}", status=status
            )
        try:
            data: Any = json.loads(text)
        except ValueError as exc:
            raise WhisperServerError("whisper-server returned invalid JSON") from exc
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise WhisperServerError("whisper-server response has no text field")
        return normalize_transcript(data["text"])
