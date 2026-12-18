"""Loopback integration tests for the FileLink TCP transfer engine."""

from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path

from filelink.framing import PROTO_VERSION, recv_json, send_json, sha256_file
from filelink.transfer import Receiver, Sender


def _make_pattern_file(path: Path, size: int) -> Path:
    block = bytes(range(256)) * 256  # 64 KiB repeating pattern
    with open(path, "wb") as fh:
        remaining = size
        while remaining > 0:
            chunk = block[: min(len(block), remaining)]
            fh.write(chunk)
            remaining -= len(chunk)
    return path


def _interrupt_mid_transfer(
    host: str,
    port: int,
    file_path: Path,
    rel_path: str,
    *,
    use_pause: bool,
    stop_after_bytes: int,
) -> None:
    holder: dict[str, object] = {}

    def on_progress(sent: int, _total: int, _rate: float) -> None:
        if not holder.get("triggered") and sent >= stop_after_bytes:
            holder["triggered"] = True
            snd = holder["sender"]
            assert isinstance(snd, Sender)
            if use_pause:
                snd.pause()
            else:
                snd.stop()

    sender = Sender(
        host,
        port,
        [(str(file_path), rel_path)],
        chunk_size=64 * 1024,
        callbacks={"on_progress": on_progress},
    )
    holder["sender"] = sender
    thread = threading.Thread(target=sender.run, daemon=True)
    thread.start()
    thread.join(timeout=10.0)
    assert not thread.is_alive()


def test_loopback_multi_file_and_nested_directory_transfer(tmp_path: Path) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    (src / "nested" / "deep").mkdir(parents=True)

    text_file = src / "hello.txt"
    text_file.write_text("Hello FileLink!\n中文内容测试\n", encoding="utf-8")
    bin_file = _make_pattern_file(src / "large.bin", 3 * 1024 * 1024 + 12345)
    nested_file = src / "nested" / "deep" / "note.txt"
    nested_file.write_text("nested payload", encoding="utf-8")
    empty_file = src / "empty.dat"
    empty_file.write_bytes(b"")

    received: list[tuple[str, int, bool, str]] = []
    errors: list[str] = []
    done_evt = threading.Event()

    with Receiver(
        dst,
        port=0,
        bind_host="127.0.0.1",
        callbacks={
            "on_file_done": lambda rel, size, ok, local: received.append(
                (rel, size, ok, local)
            ),
            "on_session_done": lambda _peer: done_evt.set(),
            "on_error": lambda msg: errors.append(msg),
        },
    ) as receiver:
        items = [
            (str(text_file), "hello.txt"),
            (str(bin_file), "large.bin"),
            (str(nested_file), "nested/deep/note.txt"),
            (str(empty_file), "empty.dat"),
        ]
        result = Sender("127.0.0.1", receiver.actual_port, items).run()
        assert done_evt.wait(timeout=5.0)

    assert result.ok is True
    assert result.sent_files == 4
    assert errors == []
    assert len(received) == 4
    assert all(ok for _, _, ok, _ in received)

    assert (dst / "hello.txt").read_text(encoding="utf-8") == text_file.read_text(
        encoding="utf-8"
    )
    assert sha256_file(dst / "large.bin") == sha256_file(bin_file)
    assert (dst / "nested" / "deep" / "note.txt").read_text(
        encoding="utf-8"
    ) == "nested payload"
    assert (dst / "empty.dat").stat().st_size == 0


def test_pause_and_resume_preserves_integrity(tmp_path: Path) -> None:
    src_file = _make_pattern_file(tmp_path / "video.bin", 6 * 1024 * 1024)
    dst = tmp_path / "dst"
    done_evt = threading.Event()
    received: list[tuple[str, int, bool, str]] = []

    with Receiver(
        dst,
        port=0,
        bind_host="127.0.0.1",
        callbacks={
            "on_file_done": lambda rel, size, ok, local: received.append(
                (rel, size, ok, local)
            ),
            "on_session_done": lambda _peer: done_evt.set(),
        },
    ) as receiver:
        _interrupt_mid_transfer(
            "127.0.0.1",
            receiver.actual_port,
            src_file,
            "video.bin",
            use_pause=True,
            stop_after_bytes=512 * 1024,
        )
        time.sleep(0.2)

        part_dir = dst / ".filelink"
        parts = list(part_dir.glob("*.part"))
        assert len(parts) == 1
        assert parts[0].stat().st_size > 0
        assert not (dst / "video.bin").exists()

        resumed = Sender(
            "127.0.0.1", receiver.actual_port, [(str(src_file), "video.bin")]
        ).run()
        assert done_evt.wait(timeout=5.0)

    assert resumed.ok is True
    assert len(resumed.files) == 1
    assert resumed.files[0].offset > 0
    assert sha256_file(dst / "video.bin") == sha256_file(src_file)
    assert received[0][2] is True
    assert list((dst / ".filelink").glob("*.part")) == []


def test_cancel_cleans_up_partial_file(tmp_path: Path) -> None:
    src_file = _make_pattern_file(tmp_path / "cancel_me.bin", 6 * 1024 * 1024)
    dst = tmp_path / "dst"

    with Receiver(dst, port=0, bind_host="127.0.0.1") as receiver:
        _interrupt_mid_transfer(
            "127.0.0.1",
            receiver.actual_port,
            src_file,
            "cancel_me.bin",
            use_pause=False,
            stop_after_bytes=512 * 1024,
        )
        deadline = time.time() + 3.0
        part_dir = dst / ".filelink"
        while time.time() < deadline:
            if not part_dir.exists() or not list(part_dir.glob("*.part")):
                break
            time.sleep(0.05)

    assert not (dst / "cancel_me.bin").exists()
    assert not list((dst / ".filelink").glob("*.part")) if (dst / ".filelink").exists() else True


def test_sha256_detects_corrupted_partial_file(tmp_path: Path) -> None:
    src_file = _make_pattern_file(tmp_path / "check.bin", 4 * 1024 * 1024)
    dst = tmp_path / "dst"
    done_evt = threading.Event()
    received: list[tuple[str, bool]] = []

    with Receiver(
        dst,
        port=0,
        bind_host="127.0.0.1",
        callbacks={
            "on_file_done": lambda rel, _size, ok, _local: received.append((rel, ok)),
            "on_session_done": lambda _peer: done_evt.set(),
        },
    ) as receiver:
        _interrupt_mid_transfer(
            "127.0.0.1",
            receiver.actual_port,
            src_file,
            "check.bin",
            use_pause=True,
            stop_after_bytes=256 * 1024,
        )
        time.sleep(0.2)

        parts = list((dst / ".filelink").glob("*.part"))
        assert len(parts) == 1
        with open(parts[0], "r+b") as fh:
            fh.seek(0)
            fh.write(b"CORRUPTED!")

        resumed = Sender(
            "127.0.0.1", receiver.actual_port, [(str(src_file), "check.bin")]
        ).run()
        assert done_evt.wait(timeout=5.0)

    assert resumed.ok is False
    assert resumed.files[0].sha_ok is False
    assert received == [("check.bin", False)]


def test_filename_collision_auto_renames(tmp_path: Path) -> None:
    f1 = tmp_path / "dup.txt"
    f1.write_text("first", encoding="utf-8")
    dst = tmp_path / "dst"

    with Receiver(dst, port=0, bind_host="127.0.0.1") as receiver:
        r1 = Sender("127.0.0.1", receiver.actual_port, [(str(f1), "dup.txt")]).run()
        f1.write_text("second", encoding="utf-8")
        r2 = Sender("127.0.0.1", receiver.actual_port, [(str(f1), "dup.txt")]).run()

    assert r1.ok and r2.ok
    assert (dst / "dup.txt").read_text(encoding="utf-8") == "first"
    assert (dst / "dup_1.txt").read_text(encoding="utf-8") == "second"


def test_receiver_blocks_path_traversal(tmp_path: Path) -> None:
    dst = tmp_path / "sandbox"
    done_evt = threading.Event()

    with Receiver(
        dst,
        port=0,
        bind_host="127.0.0.1",
        callbacks={"on_session_done": lambda _peer: done_evt.set()},
    ) as receiver:
        payload = b"safe-inside-sandbox"
        with socket.create_connection(("127.0.0.1", receiver.actual_port), timeout=5) as s:
            send_json(
                s,
                {
                    "t": "begin",
                    "v": PROTO_VERSION,
                    "sid": "sec1",
                    "name": "attacker",
                    "items": [
                        {
                            "id": "evil1234",
                            "path": "../../escaped.txt",
                            "size": len(payload),
                            "mtime": 0,
                        }
                    ],
                },
            )
            assert recv_json(s)["t"] == "begin_ok"
            send_json(s, {"t": "file", "id": "evil1234", "size": len(payload), "sha": ""})
            go = recv_json(s)
            assert go == {"t": "go", "off": 0}
            s.sendall(payload)
            done = recv_json(s)
            assert done["t"] == "done"
            send_json(s, {"t": "end"})
            assert recv_json(s)["t"] == "ended"
        assert done_evt.wait(timeout=3.0)

    assert not (tmp_path / "escaped.txt").exists()
    assert (dst / "escaped.txt").read_bytes() == payload
