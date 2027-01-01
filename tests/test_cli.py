"""CLI, History, and optional GUI smoke tests."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

from filelink.cli import main as cli_main
from filelink.history import History
from filelink.transfer import Receiver, collect_items


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_collect_items_files_and_folders(tmp_path: Path) -> None:
    single = tmp_path / "one.txt"
    single.write_text("1", encoding="utf-8")
    folder = tmp_path / "album"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_text("a", encoding="utf-8")
    (folder / "sub" / "b.txt").write_text("b", encoding="utf-8")

    items = collect_items([single, folder])
    rels = [rel for _, rel in items]
    assert rels == ["one.txt", "album/a.txt", "album/sub/b.txt"]


def test_history_persistence_and_cap(tmp_path: Path) -> None:
    hist_path = tmp_path / "history.json"
    h = History(hist_path, max_entries=3)
    for i in range(5):
        h.add(kind="send", label=f"file_{i}", bytes=i * 10)

    reloaded = History(hist_path, max_entries=3)
    assert [r["label"] for r in reloaded.rows] == ["file_2", "file_3", "file_4"]


def test_cli_send_to_receiver(tmp_path: Path) -> None:
    src = tmp_path / "doc.txt"
    src.write_text("cli smoke payload", encoding="utf-8")
    dst = tmp_path / "out"

    with Receiver(dst, port=0, bind_host="127.0.0.1") as receiver:
        rc = cli_main(["send", f"127.0.0.1:{receiver.actual_port}", str(src)])

    assert rc == 0
    assert (dst / "doc.txt").read_text(encoding="utf-8") == "cli smoke payload"


def test_cli_receive_and_send_end_to_end(tmp_path: Path) -> None:
    src = tmp_path / "hello_cli.txt"
    src.write_text("end-to-end cli transfer", encoding="utf-8")
    dst = tmp_path / "recv_dir"
    port = _free_tcp_port()

    recv_rc: list[int] = []

    def run_recv() -> None:
        rc = cli_main(
            [
                "receive",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--dir",
                str(dst),
                "--no-discover",
                "--max-sessions",
                "1",
            ]
        )
        recv_rc.append(rc)

    t = threading.Thread(target=run_recv, daemon=True)
    t.start()

    # Wait until the port is accepting connections
    deadline = time.time() + 3.0
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                break
        except OSError:
            time.sleep(0.05)

    send_rc = cli_main(["send", f"127.0.0.1:{port}", str(src)])
    t.join(timeout=5.0)

    assert send_rc == 0
    assert recv_rc == [0]
    assert (dst / "hello_cli.txt").read_text(encoding="utf-8") == "end-to-end cli transfer"


def test_cli_error_exit_codes(tmp_path: Path) -> None:
    assert cli_main(["send", "127.0.0.1:99999", str(tmp_path)]) == 2
    assert cli_main(["send", "127.0.0.1:51201", str(tmp_path / "missing.txt")]) == 2


def test_icon_module_imports_when_pyqt6_installed() -> None:
    pytest.importorskip("PyQt6")
    from filelink import icon

    assert callable(icon.make_pixmap)


def test_cli_discover_local_json(capsys) -> None:
    import json

    assert cli_main(["discover", "--local", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload["local_ips"], list) and len(payload["local_ips"]) >= 1
    assert "255.255.255.255" in payload["broadcast_targets"]
