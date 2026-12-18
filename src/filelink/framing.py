"""Wire framing and utility helpers for FileLink protocol v1.

Control messages are newline-delimited UTF-8 JSON objects. File contents follow
immediately as raw byte streams of known length. Because raw bytes immediately
follow a JSON control line on the same TCP stream, ``recv_line`` reads one byte
at a time rather than buffering ahead.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import time
from typing import Any, BinaryIO, Callable

DISCOVER_PORT = 51200
TRANSFER_PORT = 51201
PROTO_VERSION = 1
CHUNK_SIZE = 1024 * 1024  # 1 MiB chunks
MAX_CONTROL_LINE = 64 * 1024
BEACON_INTERVAL = 3.0
PEER_TTL = 12.0


def encode_json_line(obj: dict[str, Any]) -> bytes:
    """Serialize a protocol control message to a UTF-8 JSON line."""
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


def decode_json_line(line: str) -> dict[str, Any]:
    """Parse a JSON control line into a dictionary."""
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("Protocol control message must be a JSON object")
    return data


def send_json(
    sock: socket.socket,
    obj: dict[str, Any],
    timeout: float | None = None,
) -> None:
    """Send a single newline-delimited JSON control message over a socket."""
    if timeout is not None:
        sock.settimeout(timeout)
    sock.sendall(encode_json_line(obj))


def recv_line(
    sock: socket.socket,
    timeout: float | None = None,
    maxlen: int = MAX_CONTROL_LINE,
) -> str | None:
    """Read one ``\\n``-terminated UTF-8 line without buffering trailing bytes.

    Returns ``None`` on clean EOF before any newline is read.
    """
    if timeout is not None:
        sock.settimeout(timeout)
    buf = bytearray()
    while True:
        ch = sock.recv(1)
        if not ch:
            return None
        if ch == b"\n":
            return buf.decode("utf-8", "replace")
        buf.extend(ch)
        if len(buf) > maxlen:
            raise ValueError(f"Control message exceeds {maxlen} bytes")


def recv_json(
    sock: socket.socket,
    timeout: float | None = None,
    maxlen: int = MAX_CONTROL_LINE,
) -> dict[str, Any] | None:
    """Read and parse one JSON control line, or ``None`` on EOF."""
    line = recv_line(sock, timeout=timeout, maxlen=maxlen)
    if line is None:
        return None
    return decode_json_line(line)


def recv_into(
    sock: socket.socket,
    fileobj: BinaryIO,
    total: int,
    on_progress: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    read_size: int = 65536,
) -> bool:
    """Stream exactly ``total`` raw bytes from ``sock`` into ``fileobj``.

    Returns ``False`` if interrupted by ``should_stop``, ``True`` when complete.
    Raises ``ConnectionError`` if the peer disconnects early.
    """
    remaining = total
    while remaining > 0:
        if should_stop and should_stop():
            return False
        want = min(read_size, remaining)
        data = sock.recv(want)
        if not data:
            raise ConnectionError(
                f"Connection closed early ({total - remaining}/{total} bytes)"
            )
        fileobj.write(data)
        remaining -= len(data)
        if on_progress:
            on_progress(total - remaining, total)
    return True


def safe_rel_path(rel: str | None) -> str | None:
    """Sanitize a wire-transmitted relative path against directory traversal.

    Normalizes path separators to ``/``, strips empty, ``.``, ``..``, and
    drive-like segments (containing ``:`` or NUL), and caps length at 400 chars.
    Returns ``None`` if no safe path components remain.
    """
    raw = (rel or "").replace("\\", "/").strip()
    parts = [
        p
        for p in raw.split("/")
        if p and p.strip() not in ("", ".", "..") and ":" not in p and "\x00" not in p
    ]
    if not parts:
        return None
    joined = "/".join(parts)
    if len(joined) > 400:
        joined = joined[-400:]
    return joined


def human_size(num_bytes: float) -> str:
    """Format a byte count into a human-readable string (e.g. ``1.5 MB``)."""
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024.0:
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} PB"


def sha256_file(
    path: str | os.PathLike[str],
    chunk_size: int = CHUNK_SIZE,
    stop: Callable[[], bool] | None = None,
    on_read: Callable[[int], None] | None = None,
) -> str | None:
    """Compute the lowercase hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            if stop and stop():
                return None
            data = fh.read(chunk_size)
            if not data:
                break
            digest.update(data)
            if on_read:
                on_read(len(data))
    return digest.hexdigest()


def compute_file_id(path: str | os.PathLike[str], size: int, mtime: float) -> str:
    """Derive a stable 20-char hex file identifier for resumable transfers."""
    raw = f"{os.path.basename(os.fspath(path))}|{size}|{int(mtime)}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:20]


def parse_address(text: str, default_port: int = TRANSFER_PORT) -> tuple[str, int]:
    """Parse ``host`` or ``host:port`` into a ``(host, port)`` tuple."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Target address cannot be empty")
    if ":" in cleaned:
        host, _, port_str = cleaned.rpartition(":")
        host = host.strip()
        if not host:
            raise ValueError(f"Invalid target address: {text!r}")
        try:
            port = int(port_str)
        except ValueError as exc:
            raise ValueError(f"Invalid port in address: {text!r}") from exc
        if not (1 <= port <= 65535):
            raise ValueError(f"Port out of range (1-65535): {port}")
        return host, port
    return cleaned, default_port


class RateMeter:
    """Sliding-window throughput estimator in bytes/second."""

    def __init__(self, window: float = 3.0) -> None:
        self.window = window
        self.samples: list[tuple[float, int]] = []

    def add(self, nbytes: int, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        self.samples.append((ts, nbytes))
        cutoff = ts - self.window
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.pop(0)

    def rate(self, now: float | None = None) -> float:
        ts = time.time() if now is None else now
        cutoff = ts - self.window
        recent = [(t, n) for t, n in self.samples if t >= cutoff]
        if not recent:
            return 0.0
        total = sum(n for _, n in recent)
        span = max(0.5, ts - recent[0][0])
        return total / span

    def reset(self) -> None:
        self.samples.clear()
