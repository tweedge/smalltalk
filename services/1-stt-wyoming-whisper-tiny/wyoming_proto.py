#!/usr/bin/env python3
"""Minimal typed Wyoming protocol helpers (stdlib only).

The protocol is newline-delimited JSON event headers, an optional JSON
data block of ``data_length`` bytes, and an optional binary payload of
``payload_length`` bytes. This module implements just the subset the
smalltalk STT service and its test clients need.
"""

from __future__ import annotations

import asyncio
import json
import socket
from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = "1.0"

# Defensive bounds for client-controlled frame lengths. Real traffic is far
# smaller: info events are ~1 KiB, audio chunks ~3 KiB.
MAX_DATA_BYTES = 256 * 1024
MAX_PAYLOAD_BYTES = 16 * 1024 * 1024


def bounded_length(value: Any, name: str, max_value: int) -> int:
    """Parse a non-negative frame length and enforce an upper bound."""
    if value is None:
        return 0
    length = int(value)
    if length < 0:
        raise ValueError(f"{name} must not be negative")
    if length > max_value:
        raise ValueError(f"{name} {length} exceeds limit {max_value}")
    return length


@dataclass
class Event:
    """One Wyoming event."""

    type: str
    data: dict[str, Any] = field(default_factory=dict)
    payload: bytes | None = None


def encode_event(event: Event) -> bytes:
    """Serialize an event to Wyoming wire bytes."""
    header: dict[str, Any] = {"type": event.type, "version": PROTOCOL_VERSION}
    body = b""
    if event.data:
        body = json.dumps(event.data, ensure_ascii=False).encode("utf-8")
        header["data_length"] = len(body)
    payload = event.payload or b""
    if payload:
        header["payload_length"] = len(payload)
    line = json.dumps(header, ensure_ascii=False).encode("utf-8") + b"\n"
    return line + body + payload


def decode_event(header_line: bytes, data_bytes: bytes = b"", payload: bytes | None = None) -> Event:
    """Decode one event from its parts."""
    raw = json.loads(header_line)
    if not isinstance(raw, dict):
        raise ValueError("event header is not a JSON object")
    event_type = raw.get("type")
    if not isinstance(event_type, str) or not event_type:
        raise ValueError("event header has no type")
    data_raw = raw.get("data", {})
    data: dict[str, Any] = dict(data_raw) if isinstance(data_raw, dict) else {}
    if data_bytes:
        extra = json.loads(data_bytes)
        if isinstance(extra, dict):
            data.update(extra)
    return Event(type=event_type, data=data, payload=payload)


async def read_event(reader: asyncio.StreamReader) -> Event | None:
    """Read one event from an async stream. Returns None on EOF or bad input."""
    try:
        line = await reader.readline()
    except (ValueError, asyncio.IncompleteReadError, ConnectionError):
        # ValueError: header line exceeds asyncio's 64 KiB stream limit.
        return None
    if not line:
        return None
    try:
        raw = json.loads(line)
        if not isinstance(raw, dict):
            return None
        data_length = bounded_length(raw.get("data_length", 0), "data_length", MAX_DATA_BYTES)
        data_bytes = await reader.readexactly(data_length) if data_length > 0 else b""
        payload_length = bounded_length(
            raw.get("payload_length", 0), "payload_length", MAX_PAYLOAD_BYTES
        )
        payload = await reader.readexactly(payload_length) if payload_length > 0 else None
        return decode_event(line, data_bytes, payload)
    except (ValueError, TypeError, asyncio.IncompleteReadError, ConnectionError):
        return None


async def write_event(writer: asyncio.StreamWriter, event: Event) -> None:
    """Write one event to an async stream."""
    try:
        writer.write(encode_event(event))
        await writer.drain()
    except (ConnectionError, BrokenPipeError):
        pass


class WyomingClient:
    """Small blocking Wyoming client used by warmup, selftest, and stress tools."""

    def __init__(self, host: str, port: int, timeout: float = 60.0) -> None:
        self.sock = socket.create_connection((host, port), timeout=30)
        self.sock.settimeout(timeout)
        self._buf = bytearray()

    def close(self) -> None:
        """Close the connection."""
        self.sock.close()

    def __enter__(self) -> WyomingClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def send(self, event: Event) -> None:
        """Send an event."""
        self.sock.sendall(encode_event(event))

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("server closed connection")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv(self) -> Event:
        """Read one event."""
        while b"\n" not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("server closed connection")
            self._buf.extend(chunk)
        line, rest = bytes(self._buf).split(b"\n", 1)
        self._buf = bytearray(rest)
        try:
            header = json.loads(line)
        except ValueError as exc:
            raise ConnectionError(f"bad event header: {line[:80]!r}") from exc
        if not isinstance(header, dict):
            raise ConnectionError("bad event header")
        try:
            data_length = bounded_length(
                header.get("data_length", 0), "data_length", MAX_DATA_BYTES
            )
            data_bytes = self._read_exact(data_length) if data_length > 0 else b""
            payload_length = bounded_length(
                header.get("payload_length", 0), "payload_length", MAX_PAYLOAD_BYTES
            )
            payload = self._read_exact(payload_length) if payload_length > 0 else None
            return decode_event(line, data_bytes, payload)
        except (ValueError, TypeError) as exc:
            raise ConnectionError(f"bad event: {exc}") from exc
