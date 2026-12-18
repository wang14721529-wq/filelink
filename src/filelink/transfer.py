"""Resumable chunked TCP transfer engine for FileLink protocol v1.

Protocol highlights:
- Sender streams files in 1 MiB chunks over TCP (default port 51201).
- Receiver writes incoming bytes to ``<save_dir>/.filelink/<file_id>.part`` and
  returns the current byte offset in ``go`` so interrupted transfers resume.
- Both peers compute SHA-256 independently and compare digests on completion.
- Pause disconnects cleanly without injecting control bytes into the raw stream,
  keeping ``.part`` intact for resumption.
- Cancel disconnects and opens a short out-of-band TCP connection carrying
  ``{"t": "cancel", "id": ...}`` so the receiver deletes the partial file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
import shutil
import socket
import threading
import uuid
from typing import Any, Callable, Iterable, Sequence

from .discovery import device_name
from .framing import (
    CHUNK_SIZE,
    PROTO_VERSION,
    TRANSFER_PORT,
    RateMeter,
    compute_file_id,
    recv_json,
    safe_rel_path,
    send_json,
    sha256_file,
)


@dataclass
class FileTransferResult:
    """Outcome of a single file sent in a session."""

    rel_path: str
    size: int
    offset: int
    ok: bool
    sha_ok: bool
    local_sha: str
    remote_sha: str


@dataclass
class TransferResult:
    """Aggregated outcome returned by :meth:`Sender.run`."""

    sent_bytes: int = 0
    sent_files: int = 0
    files: list[FileTransferResult] = field(default_factory=list)
    paused: bool = False
    cancelled: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return (
            self.error is None
            and not self.paused
            and not self.cancelled
            and all(f.ok and f.sha_ok for f in self.files)
        )


def collect_items(paths: Iterable[str | os.PathLike[str]]) -> list[tuple[str, str]]:
    """Expand files and directories into ``(abs_path, wire_rel_path)`` pairs."""
    collected: list[tuple[str, str]] = []
    for raw in paths:
        abs_p = os.path.abspath(os.fspath(raw))
        if os.path.isfile(abs_p):
            collected.append((abs_p, os.path.basename(abs_p)))
        elif os.path.isdir(abs_p):
            base_name = os.path.basename(abs_p.rstrip("\\/"))
            for root, _dirs, names in os.walk(abs_p):
                names.sort()
                for name in names:
                    file_path = os.path.join(root, name)
                    if os.path.isfile(file_path):
                        rel = os.path.relpath(file_path, abs_p).replace("\\", "/")
                        wire_rel = f"{base_name}/{rel}" if base_name else rel
                        collected.append((file_path, wire_rel))
        else:
            raise FileNotFoundError(f"Path not found: {raw}")
    return collected


class Sender:
    """TCP client that sends a sequence of ``(abs_path, rel_path)`` files."""

    def __init__(
        self,
        host: str,
        port: int,
        items: Sequence[tuple[str, str]],
        callbacks: dict[str, Callable[..., Any]] | None = None,
        *,
        sender_name: str | None = None,
        chunk_size: int = CHUNK_SIZE,
        connect_timeout: float = 10.0,
        io_timeout: float = 60.0,
    ) -> None:
        self.host = host
        self.port = port
        self.items = list(items)
        self.cb = callbacks or {}
        self.sender_name = sender_name or device_name()
        self.chunk_size = chunk_size
        self.connect_timeout = connect_timeout
        self.io_timeout = io_timeout
        self._stop = threading.Event()
        self._pause = threading.Event()

    def stop(self) -> None:
        """Cancel the transfer and request remote cleanup of ``.part`` files."""
        self._stop.set()

    def pause(self) -> None:
        """Pause the transfer by disconnecting while preserving ``.part`` files."""
        self._pause.set()

    def _emit(self, name: str, *args: Any) -> None:
        fn = self.cb.get(name)
        if fn:
            try:
                fn(*args)
            except Exception:
                pass

    def run(self) -> TransferResult:
        """Execute the transfer session synchronously and return a result."""
        sock: socket.socket | None = None
        result = TransferResult()
        valid_entries: list[tuple[str, str, dict[str, Any]]] = []
        try:
            for abs_path, rel in self.items:
                try:
                    st = os.stat(abs_path)
                except OSError as exc:
                    self._emit("on_error", f"Cannot read {rel}: {exc}")
                    continue
                wire_rel = rel.replace("\\", "/")
                item_meta = {
                    "id": compute_file_id(abs_path, st.st_size, st.st_mtime),
                    "path": wire_rel,
                    "size": st.st_size,
                    "mtime": int(st.st_mtime),
                }
                valid_entries.append((abs_path, wire_rel, item_meta))

            sock = socket.create_connection(
                (self.host, self.port), timeout=self.connect_timeout
            )
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(self.io_timeout)
            self._emit("on_state", "connected")

            sid = uuid.uuid4().hex[:12]
            send_json(
                sock,
                {
                    "t": "begin",
                    "v": PROTO_VERSION,
                    "sid": sid,
                    "name": self.sender_name,
                    "items": [meta for _, _, meta in valid_entries],
                },
            )
            reply = recv_json(sock, timeout=self.io_timeout)
            if not reply or reply.get("t") != "begin_ok":
                raise RuntimeError(f"Peer rejected transfer session: {reply}")

            for idx, (abs_path, rel, meta) in enumerate(valid_entries):
                if self._stop.is_set():
                    break
                size = int(meta["size"])
                self._emit("on_file_start", idx, rel, size)

                my_sha = sha256_file(
                    abs_path,
                    chunk_size=self.chunk_size,
                    stop=lambda: self._stop.is_set() or self._pause.is_set(),
                )
                if my_sha is None:
                    if self._pause.is_set():
                        result.paused = True
                        self._emit("on_state", "paused")
                        return result
                    break

                send_json(
                    sock,
                    {"t": "file", "id": meta["id"], "size": size, "sha": my_sha},
                )
                go = recv_json(sock, timeout=max(120.0, self.io_timeout))
                if not go or go.get("t") != "go":
                    raise RuntimeError(f"Peer did not send resume offset: {go}")
                offset = int(go.get("off", 0))
                if offset < 0 or offset > size:
                    offset = 0

                meter = RateMeter()
                with open(abs_path, "rb") as fh:
                    fh.seek(offset)
                    remaining = size - offset
                    sent = offset
                    while remaining > 0:
                        if self._stop.is_set():
                            break
                        if self._pause.is_set():
                            # Never write control JSON mid-stream; closing the
                            # socket preserves .part cleanly for resumption.
                            result.paused = True
                            self._emit("on_state", "paused")
                            return result
                        chunk = fh.read(min(self.chunk_size, remaining))
                        if not chunk:
                            break
                        sock.sendall(chunk)
                        remaining -= len(chunk)
                        sent += len(chunk)
                        meter.add(len(chunk))
                        self._emit("on_progress", sent, size, meter.rate())

                if self._stop.is_set():
                    break
                if remaining == 0:
                    ack = recv_json(sock, timeout=max(180.0, self.io_timeout))
                    done_ok = bool(ack and ack.get("t") == "done")
                    their_sha = str((ack or {}).get("sha", ""))
                    sha_ok = their_sha == my_sha
                    result.sent_bytes += size
                    result.sent_files += 1
                    result.files.append(
                        FileTransferResult(
                            rel_path=rel,
                            size=size,
                            offset=offset,
                            ok=done_ok,
                            sha_ok=sha_ok,
                            local_sha=my_sha,
                            remote_sha=their_sha,
                        )
                    )
                    self._emit("on_file_done", idx, done_ok, sha_ok, my_sha, their_sha)

            if self._stop.is_set():
                result.cancelled = True
            else:
                send_json(sock, {"t": "end"})
                try:
                    recv_json(sock, timeout=30.0)
                except Exception:
                    pass
                self._emit("on_finish", result.sent_bytes, result.sent_files)

        except Exception as exc:
            result.error = f"{type(exc).__name__}: {exc}"
            self._emit("on_error", result.error)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            if self._stop.is_set() and valid_entries:
                result.cancelled = True
                self._send_out_of_band_cancel([meta["id"] for _, _, meta in valid_entries])
        return result

    def _send_out_of_band_cancel(self, file_ids: Sequence[str]) -> None:
        """Notify the receiver on a fresh connection to remove ``.part`` files."""
        for fid in file_ids:
            try:
                with socket.create_connection((self.host, self.port), timeout=3.0) as s:
                    send_json(s, {"t": "cancel", "id": fid})
            except OSError:
                pass


class Receiver:
    """TCP server that accepts incoming FileLink sessions into ``save_dir``."""

    def __init__(
        self,
        save_dir: str | os.PathLike[str],
        port: int = TRANSFER_PORT,
        callbacks: dict[str, Callable[..., Any]] | None = None,
        *,
        bind_host: str = "0.0.0.0",
        io_timeout: float = 300.0,
    ) -> None:
        self.save_dir = os.fspath(save_dir)
        self.port = port
        self.bind_host = bind_host
        self.io_timeout = io_timeout
        self.cb = callbacks or {}

        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._actual_port: int = port
        self._pending_rel_map: dict[str, str] = {}
        self._pending_meta: dict[str, dict[str, Any]] = {}

    @property
    def actual_port(self) -> int:
        """Bound TCP port (useful when initialized with ``port=0``)."""
        return self._actual_port

    def start(self) -> bool:
        """Bind the listening socket and start accepting sessions."""
        os.makedirs(self.save_dir, exist_ok=True)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.bind_host, self.port))
        sock.listen(8)
        self._sock = sock
        self._actual_port = sock.getsockname()[1]
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._accept_loop, name="filelink-receiver", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop accepting new connections and close the listening socket."""
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def __enter__(self) -> Receiver:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def _emit(self, name: str, *args: Any) -> None:
        fn = self.cb.get(name)
        if fn:
            try:
                fn(*args)
            except Exception:
                pass

    def _accept_loop(self) -> None:
        sock = self._sock
        while not self._stop.is_set() and sock is not None:
            try:
                conn, addr = sock.accept()
            except OSError:
                break
            threading.Thread(
                target=self._session,
                args=(conn, addr),
                name="filelink-session",
                daemon=True,
            ).start()

    def _part_dir(self) -> str:
        return os.path.join(self.save_dir, ".filelink")

    def _part_path(self, fid: str) -> str:
        safe_fid = safe_rel_path(fid) or "unknown"
        safe_fid = safe_fid.replace("/", "_")
        return os.path.join(self._part_dir(), safe_fid + ".part")

    def _note_paths(self, items: Sequence[dict[str, Any]]) -> None:
        with self._lock:
            for item in items:
                fid = str(item.get("id", ""))
                path = item.get("path")
                if fid and isinstance(path, str):
                    self._pending_rel_map[fid] = path

    def _lookup_rel(self, fid: str) -> str | None:
        with self._lock:
            return self._pending_rel_map.get(fid)

    def _session(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        peer = addr[0]
        session_fids: list[str] = []
        session_bytes = 0
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(self.io_timeout)
            msg = recv_json(conn, timeout=60.0)
            if not msg:
                return
            if msg.get("t") == "cancel":
                self._cancel_part(str(msg.get("id", "")))
                self._emit("on_state", "Peer cancelled transfer; partial file removed")
                return
            if msg.get("t") != "begin":
                return

            items = msg.get("items") or []
            sender = str(msg.get("name", peer))
            sid = str(msg.get("sid", ""))
            self._note_paths(items)
            self._emit("on_session", peer, sender, items)
            send_json(conn, {"t": "begin_ok", "sid": sid})

            while True:
                ctrl = recv_json(conn, timeout=self.io_timeout)
                if not ctrl:
                    break
                msg_type = ctrl.get("t")
                if msg_type == "file":
                    status, received_size = self._recv_file(conn, ctrl)
                    if status is None:
                        break
                    if status:
                        fid = str(ctrl.get("id", ""))
                        session_fids.append(fid)
                        session_bytes += received_size
                elif msg_type == "pause":
                    self._emit("on_state", "Peer paused transfer")
                    break
                elif msg_type == "cancel":
                    self._cancel_part(str(ctrl.get("id", "")))
                    break
                elif msg_type == "end":
                    finalized = self._finalize(session_fids)
                    send_json(
                        conn,
                        {"t": "ended", "sent": finalized, "bytes": session_bytes},
                    )
                    self._emit("on_session_done", peer)
                    break
        except Exception as exc:
            self._emit("on_error", f"Receive error: {exc}")
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _recv_file(
        self,
        conn: socket.socket,
        ctrl: dict[str, Any],
    ) -> tuple[bool | None, int]:
        fid = str(ctrl.get("id", ""))
        size = int(ctrl.get("size", 0))
        want_sha = str(ctrl.get("sha", "") or "")
        rel = safe_rel_path(self._lookup_rel(fid))
        if not rel or size < 0:
            send_json(conn, {"t": "err", "msg": "Invalid file path or size"})
            self._emit("on_error", f"Rejected invalid file metadata for {fid}")
            return False, 0

        os.makedirs(self._part_dir(), exist_ok=True)
        part = self._part_path(fid)
        offset = os.path.getsize(part) if os.path.isfile(part) else 0
        if offset > size:
            offset = 0

        send_json(conn, {"t": "go", "off": offset})

        digest = hashlib.sha256()
        if offset > 0:
            with open(part, "rb") as fh:
                while True:
                    block = fh.read(CHUNK_SIZE)
                    if not block:
                        break
                    digest.update(block)

        meter = RateMeter()
        mode = "ab" if offset > 0 else "wb"
        try:
            with open(part, mode) as fh:
                got = offset
                while got < size:
                    want = min(65536, size - got)
                    data = conn.recv(want)
                    if not data:
                        raise ConnectionError("Sender disconnected mid-file")
                    fh.write(data)
                    digest.update(data)
                    got += len(data)
                    meter.add(len(data))
                    self._emit("on_progress", fid, got, size, meter.rate())
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            try:
                send_json(conn, {"t": "err", "msg": f"Write failed: {exc}"})
            except OSError:
                pass
            self._emit("on_error", f"Write failed (disk full?): {exc}")
            return False, 0
        except ConnectionError:
            return None, 0

        my_sha = digest.hexdigest()
        send_json(conn, {"t": "done", "id": fid, "sha": my_sha})
        meta = {
            "fid": fid,
            "rel": rel,
            "size": size,
            "sha": my_sha,
            "want": want_sha,
            "ok": (not want_sha) or (want_sha == my_sha),
        }
        with self._lock:
            self._pending_meta[fid] = meta
        return True, size

    def _finalize(self, fids: Sequence[str]) -> int:
        """Move completed ``.part`` files from this session into ``save_dir``."""
        count = 0
        save_root = os.path.abspath(self.save_dir)
        for fid in fids:
            with self._lock:
                meta = self._pending_meta.pop(fid, None)
            if not meta:
                continue
            rel = meta.get("rel")
            if not rel:
                continue
            part = self._part_path(fid)
            if not os.path.isfile(part):
                continue
            target = os.path.abspath(os.path.join(save_root, *rel.split("/")))
            if os.path.commonpath([save_root, target]) != save_root:
                self._emit("on_error", f"Blocked unsafe path: {rel}")
                continue
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if os.path.exists(target):
                    base, ext = os.path.splitext(target)
                    idx = 1
                    while os.path.exists(target):
                        target = f"{base}_{idx}{ext}"
                        idx += 1
                shutil.move(part, target)
                count += 1
                self._emit("on_file_done", rel, meta["size"], meta["ok"], target)
            except OSError as exc:
                self._emit("on_error", f"Failed to save {rel}: {exc}")
        return count

    def _cancel_part(self, fid: str) -> None:
        if not fid:
            return
        pdir = self._part_dir()
        safe_prefix = (safe_rel_path(fid) or "").replace("/", "_")
        if safe_prefix and os.path.isdir(pdir):
            for name in os.listdir(pdir):
                if name.startswith(safe_prefix):
                    try:
                        os.remove(os.path.join(pdir, name))
                    except OSError:
                        pass
        with self._lock:
            self._pending_meta.pop(fid, None)
