"""Unit tests for wire framing and helper utilities."""

from __future__ import annotations

import io
import socket
import threading

import pytest

from filelink.framing import (
    RateMeter,
    compute_file_id,
    decode_json_line,
    encode_json_line,
    human_size,
    parse_address,
    recv_into,
    recv_json,
    recv_line,
    safe_rel_path,
    send_json,
    sha256_file,
)


def _tcp_pair() -> tuple[socket.socket, socket.socket]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    t = threading.Thread(target=client.connect, args=(("127.0.0.1", port),))
    t.start()
    server_conn, _ = srv.accept()
    t.join()
    srv.close()
    return client, server_conn


def test_json_line_roundtrip_unicode() -> None:
    obj = {"t": "begin", "name": "测试设备", "path": "文档/hello.txt"}
    raw = encode_json_line(obj)
    assert raw.endswith(b"\n")
    parsed = decode_json_line(raw.decode("utf-8").rstrip("\n"))
    assert parsed == obj


def test_decode_json_line_rejects_non_object() -> None:
    with pytest.raises(ValueError):
        decode_json_line("[1, 2, 3]")


def test_recv_line_preserves_following_binary_payload() -> None:
    c, s = _tcp_pair()
    try:
        binary_tail = b"\x00\x01\x02PAYLOAD\xff\xfe"
        c.sendall(encode_json_line({"t": "file", "size": len(binary_tail)}) + binary_tail)

        msg = recv_json(s, timeout=2.0)
        assert msg == {"t": "file", "size": len(binary_tail)}

        buf = io.BytesIO()
        ok = recv_into(s, buf, len(binary_tail))
        assert ok is True
        assert buf.getvalue() == binary_tail
    finally:
        c.close()
        s.close()


def test_recv_line_eof_and_maxlen() -> None:
    c, s = _tcp_pair()
    try:
        c.close()
        assert recv_line(s, timeout=2.0) is None
    finally:
        s.close()

    c2, s2 = _tcp_pair()
    try:
        c2.sendall(b"x" * 100 + b"\n")
        with pytest.raises(ValueError):
            recv_line(s2, timeout=2.0, maxlen=32)
    finally:
        c2.close()
        s2.close()


def test_recv_into_early_eof_raises() -> None:
    c, s = _tcp_pair()
    try:
        c.sendall(b"short")
        c.close()
        buf = io.BytesIO()
        with pytest.raises(ConnectionError):
            recv_into(s, buf, 100)
    finally:
        s.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a/b/c.txt", "a/b/c.txt"),
        ("sub\\nested\\file.bin", "sub/nested/file.bin"),
        ("../../etc/passwd", "etc/passwd"),
        ("/leading/slash.txt", "leading/slash.txt"),
        ("C:\\Windows\\win.ini", "Windows/win.ini"),
        ("", None),
        ("../../../", None),
        ("  . / ..  ", None),
    ],
)
def test_safe_rel_path(raw: str, expected: str | None) -> None:
    assert safe_rel_path(raw) == expected


def test_safe_rel_path_caps_length() -> None:
    long_path = "a/" * 250 + "file.txt"
    cleaned = safe_rel_path(long_path)
    assert cleaned is not None
    assert len(cleaned) <= 400


def test_human_size() -> None:
    assert human_size(512) == "512.0 B"
    assert human_size(1536) == "1.5 KB"
    assert human_size(2 * 1024 * 1024) == "2.0 MB"


def test_parse_address() -> None:
    assert parse_address("10.0.0.5") == ("10.0.0.5", 51201)
    assert parse_address("10.0.0.5:52000") == ("10.0.0.5", 52000)
    assert parse_address("my-host", default_port=9000) == ("my-host", 9000)
    with pytest.raises(ValueError):
        parse_address("")
    with pytest.raises(ValueError):
        parse_address("10.0.0.5:notaport")
    with pytest.raises(ValueError):
        parse_address("10.0.0.5:70000")


def test_rate_meter_sliding_window() -> None:
    meter = RateMeter(window=2.0)
    assert meter.rate(now=10.0) == 0.0
    meter.add(1000, now=10.0)
    meter.add(1000, now=11.0)
    assert meter.rate(now=11.0) == pytest.approx(2000.0)
    meter.add(500, now=14.0)
    assert meter.rate(now=14.0) == pytest.approx(1000.0)
    meter.reset()
    assert meter.rate(now=14.0) == 0.0


def test_sha256_and_file_id(tmp_path) -> None:
    f = tmp_path / "sample.bin"
    f.write_bytes(b"filelink-test-data")
    digest = sha256_file(f)
    assert digest is not None and len(digest) == 64

    st = f.stat()
    fid1 = compute_file_id(f, st.st_size, st.st_mtime)
    fid2 = compute_file_id(f, st.st_size, st.st_mtime)
    assert fid1 == fid2 and len(fid1) == 20
