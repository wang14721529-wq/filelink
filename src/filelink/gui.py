"""Optional PyQt6 desktop application for FileLink."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import uuid
from typing import Any

from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import icon
from .discovery import Discovery, device_name, primary_ip
from .framing import DISCOVER_PORT, TRANSFER_PORT, human_size, parse_address
from .history import History
from .transfer import Receiver, Sender, collect_items

APP_NAME = "FileLink"


def _open_directory(path: str) -> None:
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def qr_pixmap(text: str, px: int = 260) -> QPixmap | None:
    """Encode ``text`` into a QR code ``QPixmap`` if ``qrcode`` is installed."""
    try:
        import qrcode  # type: ignore[import-not-found]
        from qrcode.constants import ERROR_CORRECT_L  # type: ignore[import-not-found]

        qr = qrcode.QRCode(box_size=4, border=2, error_correction=ERROR_CORRECT_L)
        qr.add_data(text)
        qr.make(fit=True)
        matrix = qr.get_matrix()
    except Exception:
        return None

    size = len(matrix)
    img = QImage(size, size, QImage.Format.Format_RGB32)
    img.fill(QColor("white"))
    for row in range(size):
        for col in range(size):
            if matrix[row][col]:
                img.setPixelColor(col, row, QColor("black"))
    return QPixmap.fromImage(img).scaled(
        px,
        px,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.FastTransformation,
    )


class Bridge(QObject):
    """Thread-safe Qt signal bridge for background network callbacks."""

    sig_state = pyqtSignal(str, str)
    sig_progress = pyqtSignal(str, int, float)
    sig_done = pyqtSignal(str, bool)
    sig_error = pyqtSignal(str, str)
    sig_peer = pyqtSignal()
    sig_recv_progress = pyqtSignal(str, int, int, float)
    sig_recv = pyqtSignal(str, str, int, bool, str)
    sig_toast = pyqtSignal(str, str)


class MainWindow(QMainWindow):
    """Desktop window with Devices, Transfers, and History tabs."""

    def __init__(
        self,
        save_dir: str | None = None,
        transfer_port: int = TRANSFER_PORT,
        discover_port: int = DISCOVER_PORT,
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — LAN File Transfer")
        self.resize(980, 660)
        self.setWindowIcon(QIcon(icon.make_pixmap(256)))

        self.transfer_port = transfer_port
        self.discover_port = discover_port
        self.save_dir = os.path.abspath(
            save_dir or os.path.join(os.path.expanduser("~"), "FileLink")
        )
        os.makedirs(self.save_dir, exist_ok=True)

        self.history = History(os.path.join(self.save_dir, ".filelink_history.json"))
        self.bridge = Bridge()
        self.senders: dict[str, Sender] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self._recv_rows: dict[str, int] = {}
        self._recv_bars: dict[str, QProgressBar] = {}
        self.recv_ok = False

        self._build_ui()
        self._start_network()
        self._wire()
        self._render_history()

    def _build_ui(self) -> None:
        tabs = QTabWidget()
        self.setCentralWidget(tabs)

        # Devices tab
        dev = QWidget()
        v = QVBoxLayout(dev)
        top = QHBoxLayout()
        self.lbl_self = QLabel()
        self.lbl_self.setStyleSheet("font-size:13px;font-weight:bold;")
        btn_qr = QPushButton("Show My QR")
        btn_qr.clicked.connect(self._show_my_qr)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._refresh_devices)
        top.addWidget(self.lbl_self, 1)
        top.addWidget(btn_qr)
        top.addWidget(btn_refresh)
        v.addLayout(top)

        self.tbl_dev = QTableWidget(0, 4)
        self.tbl_dev.setHorizontalHeaderLabels(["Device", "Address", "Type", "Last Seen"])
        self.tbl_dev.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.tbl_dev.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.tbl_dev.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        v.addWidget(self.tbl_dev, 1)

        man = QGroupBox("Manual Connect (cross-subnet / direct IP)")
        h = QHBoxLayout(man)
        self.ed_ip = QLineEdit()
        self.ed_ip.setPlaceholderText("10.0.0.20 or 10.0.0.20:51201")
        btn_add = QPushButton("Send Files to Address")
        btn_add.clicked.connect(self._manual_send)
        h.addWidget(self.ed_ip, 1)
        h.addWidget(btn_add)
        v.addWidget(man)

        send = QGroupBox("Send to Selected Device")
        h2 = QHBoxLayout(send)
        btn_files = QPushButton("Choose Files...")
        btn_files.clicked.connect(lambda: self._pick(False))
        btn_dir = QPushButton("Choose Folder...")
        btn_dir.clicked.connect(lambda: self._pick(True))
        h2.addWidget(btn_files)
        h2.addWidget(btn_dir)
        v.addWidget(send)

        box = QGroupBox("Receive Directory")
        hb = QHBoxLayout(box)
        self.lbl_save = QLabel(f"Save to: {self.save_dir}")
        btn_change = QPushButton("Change...")
        btn_change.clicked.connect(self._change_save)
        btn_open = QPushButton("Open Folder")
        btn_open.clicked.connect(self._open_save)
        hb.addWidget(self.lbl_save, 1)
        hb.addWidget(btn_change)
        hb.addWidget(btn_open)
        v.addWidget(box)
        tabs.addTab(dev, "Devices")

        # Transfers tab
        tr = QWidget()
        v2 = QVBoxLayout(tr)
        self.tbl_task = QTableWidget(0, 5)
        self.tbl_task.setHorizontalHeaderLabels(
            ["File / Target", "Progress", "Speed", "Status", "Actions"]
        )
        self.tbl_task.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.tbl_task.setColumnWidth(1, 180)
        self.tbl_task.setColumnWidth(2, 95)
        self.tbl_task.setColumnWidth(3, 130)
        self.tbl_task.setColumnWidth(4, 160)
        v2.addWidget(self.tbl_task, 1)
        hh = QHBoxLayout()
        btn_clear = QPushButton("Clear Completed")
        btn_clear.clicked.connect(self._clear_done)
        hh.addStretch(1)
        hh.addWidget(btn_clear)
        v2.addLayout(hh)
        tabs.addTab(tr, "Transfers")

        # History tab
        rec = QWidget()
        v3 = QVBoxLayout(rec)
        self.txt_hist = QTextEdit()
        self.txt_hist.setReadOnly(True)
        v3.addWidget(self.txt_hist, 1)
        hh2 = QHBoxLayout()
        btn_r = QPushButton("Refresh")
        btn_r.clicked.connect(self._render_history)
        hh2.addStretch(1)
        hh2.addWidget(btn_r)
        v3.addLayout(hh2)
        tabs.addTab(rec, "History")

        self.tabs = tabs
        self._setup_tray()

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(QIcon(icon.make_pixmap(64)), self)
        menu = QMenu()
        act_show = menu.addAction("Show Window")
        act_show.triggered.connect(self.showNormal)
        act_quit = menu.addAction("Quit")
        act_quit.triggered.connect(self._quit)
        self.tray.setContextMenu(menu)
        self.tray.show()

    def _start_network(self) -> None:
        self.disc = Discovery(
            port=self.transfer_port,
            discover_port=self.discover_port,
            on_change=lambda: self.bridge.sig_peer.emit(),
        )
        self.disc.start()

        self.recv = Receiver(
            self.save_dir,
            port=self.transfer_port,
            callbacks={
                "on_session": self._on_session,
                "on_progress": lambda fid, got, size, rate: self.bridge.sig_recv_progress.emit(
                    fid, got, size, rate
                ),
                "on_file_done": self._on_recv_file,
                "on_error": self._on_recv_error,
                "on_state": lambda s: self.bridge.sig_state.emit("recv", s),
            },
        )
        try:
            self.recv.start()
            self.recv_ok = True
        except OSError as exc:
            self.recv_ok = False
            QMessageBox.warning(
                self,
                "Listen Failed",
                f"Failed to listen on TCP port {self.transfer_port}; switching to send-only mode.\n{exc}",
            )
        self.lbl_self.setText(
            f"This device: {device_name()} ({primary_ip()})  Port {self.transfer_port}"
        )
        self._refresh_devices()

    def _wire(self) -> None:
        self.bridge.sig_peer.connect(self._refresh_devices)
        self.bridge.sig_progress.connect(self._on_progress)
        self.bridge.sig_done.connect(self._on_done)
        self.bridge.sig_error.connect(self._on_error)
        self.bridge.sig_state.connect(self._on_state)
        self.bridge.sig_recv_progress.connect(self._on_recv_progress_ui)
        self.bridge.sig_recv.connect(self._on_recv_ui)
        self.bridge.sig_toast.connect(self._toast)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._refresh_devices)
        self.timer.start(2000)

    def _refresh_devices(self) -> None:
        peers = self.disc.snapshot()
        self.tbl_dev.setRowCount(len(peers))
        for i, peer in enumerate(peers):
            self.tbl_dev.setItem(i, 0, QTableWidgetItem(peer.name))
            self.tbl_dev.setItem(i, 1, QTableWidgetItem(f"{peer.ip}:{peer.port}"))
            kind_label = {"android": "Android", "win": "Windows", "macos": "macOS"}.get(
                peer.kind, peer.kind
            )
            self.tbl_dev.setItem(i, 2, QTableWidgetItem(kind_label))
            self.tbl_dev.setItem(i, 3, QTableWidgetItem(f"{peer.age():.0f}s ago"))

    def _show_my_qr(self) -> None:
        text = f"{primary_ip()}:{self.transfer_port}"
        pix = qr_pixmap(text)
        dlg = QDialog(self)
        dlg.setWindowTitle("Scan on Another Device")
        lay = QVBoxLayout(dlg)
        if pix:
            lab = QLabel()
            lab.setPixmap(pix)
            lay.addWidget(lab, 0, Qt.AlignmentFlag.AlignCenter)
        else:
            lay.addWidget(
                QLabel('Install the "qrcode" package to render QR codes (pip install "filelink[gui]").')
            )
        lay.addWidget(QLabel(f"Address: {text}"), 0, Qt.AlignmentFlag.AlignCenter)
        dlg.exec()

    def _manual_send(self) -> None:
        txt = self.ed_ip.text().strip()
        if not txt:
            QMessageBox.information(self, "Notice", "Enter a target address first.")
            return
        try:
            host, port = parse_address(txt, default_port=self.transfer_port)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Address", str(exc))
            return
        self._pick(False, force_target=(host, port))

    def _selected_target(self) -> tuple[str, int, str] | None:
        row = self.tbl_dev.currentRow()
        if row < 0:
            return None
        addr_item = self.tbl_dev.item(row, 1)
        name_item = self.tbl_dev.item(row, 0)
        if not addr_item or not name_item:
            return None
        host, port = parse_address(addr_item.text(), default_port=self.transfer_port)
        return host, port, name_item.text()

    def _change_save(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Receive Directory", self.save_dir
        )
        if folder:
            self.save_dir = os.path.abspath(folder)
            self.lbl_save.setText(f"Save to: {self.save_dir}")
            self.recv.save_dir = self.save_dir
            self.history = History(os.path.join(self.save_dir, ".filelink_history.json"))
            self._render_history()

    def _open_save(self) -> None:
        _open_directory(self.save_dir)

    def _pick(
        self,
        is_dir: bool,
        force_target: tuple[str, int] | None = None,
    ) -> None:
        target = force_target
        if target is None:
            sel = self._selected_target()
            if not sel:
                QMessageBox.information(
                    self, "Notice", "Select a device from the list first."
                )
                return
            target = (sel[0], sel[1])
        host, port = target

        if is_dir:
            folder = QFileDialog.getExistingDirectory(self, "Choose Folder to Send")
            if not folder:
                return
            items = collect_items([folder])
            if not items:
                QMessageBox.information(self, "Notice", "Selected folder is empty.")
                return
            self._start_send(host, port, items, os.path.basename(folder))
        else:
            paths, _ = QFileDialog.getOpenFileNames(self, "Choose Files to Send")
            if not paths:
                return
            items = collect_items(paths)
            self._start_send(host, port, items, f"{len(items)} file(s)")

    def _start_send(
        self,
        host: str,
        port: int,
        items: list[tuple[str, str]],
        label: str,
    ) -> None:
        tid = uuid.uuid4().hex[:8]
        total = sum(os.path.getsize(ap) for ap, _ in items if os.path.isfile(ap))
        row = self.tbl_task.rowCount()
        self.tbl_task.insertRow(row)
        bar = QProgressBar()
        bar.setRange(0, 100)
        self.tbl_task.setItem(row, 0, QTableWidgetItem(f"{label} -> {host}"))
        self.tbl_task.setCellWidget(row, 1, bar)
        self.tbl_task.setItem(row, 2, QTableWidgetItem(""))
        self.tbl_task.setItem(row, 3, QTableWidgetItem("Preparing"))

        btn = QWidget()
        bh = QHBoxLayout(btn)
        bh.setContentsMargins(2, 2, 2, 2)
        b_pause = QPushButton("Pause")
        b_cancel = QPushButton("Cancel")
        bh.addWidget(b_pause)
        bh.addWidget(b_cancel)
        self.tbl_task.setCellWidget(row, 4, btn)

        self.tasks[tid] = {
            "row": row,
            "bar": bar,
            "total": total,
            "label": label,
            "host": host,
            "state": "running",
            "files": len(items),
        }

        sender = Sender(
            host,
            port,
            items,
            callbacks={
                "on_file_start": lambda _i, rel, _sz: self.bridge.sig_state.emit(
                    tid, f"Sending {os.path.basename(rel)}"
                ),
                "on_progress": lambda sent, size, rate: self.bridge.sig_progress.emit(
                    tid, int(sent * 100 / max(1, size)), rate
                ),
                "on_file_done": lambda _i, _ok, sha_ok, _a, _b: self.bridge.sig_done.emit(
                    tid, sha_ok
                ),
                "on_error": lambda m: self.bridge.sig_error.emit(tid, m),
                "on_state": lambda s: self.bridge.sig_state.emit(tid, s),
                "on_finish": lambda _b, _n: self.bridge.sig_state.emit(tid, "Done"),
            },
        )
        self.senders[tid] = sender
        b_pause.clicked.connect(lambda: self._pause(tid))
        b_cancel.clicked.connect(lambda: self._cancel(tid))

        threading.Thread(
            target=self._run_sender, args=(tid, sender), daemon=True
        ).start()
        self.tabs.setCurrentIndex(1)

    def _run_sender(self, tid: str, sender: Sender) -> None:
        result = sender.run()
        task = self.tasks.get(tid)
        if task and task["state"] == "running" and result.ok:
            task["state"] = "done"
            self.bridge.sig_state.emit(tid, "Done")
            self.bridge.sig_toast.emit(
                "Transfer Complete", f"{task['label']} sent to {task['host']}"
            )
            self.history.add(
                kind="send",
                target=task["host"],
                label=task["label"],
                files=task["files"],
                bytes=task["total"],
            )

    def _pause(self, tid: str) -> None:
        sender = self.senders.get(tid)
        if sender and tid in self.tasks:
            sender.pause()
            self.tasks[tid]["state"] = "paused"
            self.bridge.sig_state.emit(tid, "Paused (resumable)")

    def _cancel(self, tid: str) -> None:
        sender = self.senders.get(tid)
        if sender and tid in self.tasks:
            sender.stop()
            self.tasks[tid]["state"] = "cancelled"
            self.bridge.sig_state.emit(tid, "Cancelled")

    def _on_progress(self, tid: str, pct: int, rate: float) -> None:
        task = self.tasks.get(tid)
        if not task:
            return
        task["bar"].setValue(pct)
        self._set_cell(tid, 2, f"{human_size(rate)}/s")
        self._set_cell(tid, 3, f"{pct}%")

    def _on_done(self, tid: str, sha_ok: bool) -> None:
        self._set_cell(tid, 3, "SHA-256 OK" if sha_ok else "SHA-256 MISMATCH")

    def _on_error(self, tid: str, msg: str) -> None:
        if tid in self.tasks:
            self.tasks[tid]["state"] = "error"
            self._set_cell(tid, 3, "Error")
            QMessageBox.warning(self, "Transfer Error", msg)
        else:
            self.bridge.sig_toast.emit("Error", msg)

    def _on_state(self, tid: str, text: str) -> None:
        self._set_cell(tid, 3, text)

    def _set_cell(self, tid: str, col: int, text: str) -> None:
        task = self.tasks.get(tid)
        if task:
            self.tbl_task.setItem(task["row"], col, QTableWidgetItem(text))

    def _on_session(self, _peer: str, sender: str, items: list[dict[str, Any]]) -> None:
        self.bridge.sig_toast.emit(
            "Incoming Transfer", f"{sender} is sending {len(items)} file(s)"
        )

    def _on_recv_progress_ui(
        self, fid: str, got: int, size: int, rate: float
    ) -> None:
        row = self._recv_rows.get(fid)
        if row is None:
            row = self.tbl_task.rowCount()
            self.tbl_task.insertRow(row)
            bar = QProgressBar()
            bar.setRange(0, 100)
            self.tbl_task.setCellWidget(row, 1, bar)
            self.tbl_task.setItem(row, 0, QTableWidgetItem(f"Receiving {fid[:8]}"))
            self.tbl_task.setItem(row, 3, QTableWidgetItem("Receiving"))
            self._recv_rows[fid] = row
            self._recv_bars[fid] = bar
        self._recv_bars[fid].setValue(int(got * 100 / max(1, size)))
        self.tbl_task.setItem(row, 2, QTableWidgetItem(f"{human_size(rate)}/s"))

    def _on_recv_file(self, rel: str, size: int, ok: bool, local: str) -> None:
        self.bridge.sig_recv.emit("peer", rel, size, ok, local)

    def _on_recv_error(self, msg: str) -> None:
        self.bridge.sig_toast.emit("Receive Error", msg)

    def _on_recv_ui(
        self, who: str, rel: str, size: int, ok: bool, local: str
    ) -> None:
        self.history.add(
            kind="recv",
            target=who,
            label=rel,
            files=1,
            bytes=size,
            ok=bool(ok),
        )
        self._render_history()
        self.bridge.sig_toast.emit(
            "Received" if ok else "SHA-256 Mismatch",
            f"{rel} ({human_size(size)})\n{local}",
        )
        self._maybe_preview(local)

    def _maybe_preview(self, path: str) -> None:
        ext = os.path.splitext(path)[1].lower()
        if ext in (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"):
            self._preview_image(path)
        elif ext in (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"):
            self._preview_video(path)

    def _preview_image(self, path: str) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(os.path.basename(path))
        lay = QVBoxLayout(dlg)
        lab = QLabel()
        pix = QPixmap(path)
        if not pix.isNull():
            pix = pix.scaled(
                900,
                700,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            lab.setPixmap(pix)
        else:
            lab.setText("Unable to preview image")
        lay.addWidget(lab)
        dlg.exec()

    def _preview_video(self, path: str) -> None:
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PyQt6.QtMultimediaWidgets import QVideoWidget
        except Exception:
            QMessageBox.information(
                self,
                "Video Saved",
                f"Saved to: {path}\n(PyQt6.QtMultimedia unavailable; open with system player.)",
            )
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(os.path.basename(path))
        dlg.resize(900, 560)
        lay = QVBoxLayout(dlg)
        vw = QVideoWidget()
        lay.addWidget(vw, 1)
        player = QMediaPlayer(dlg)
        player.setAudioOutput(QAudioOutput(dlg))
        player.setVideoOutput(vw)
        player.setSource(QUrl.fromLocalFile(path))
        btn = QPushButton("Play / Pause")
        btn.clicked.connect(
            lambda: player.play()
            if player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
            else player.pause()
        )
        lay.addWidget(btn)
        dlg.finished.connect(player.stop)
        dlg.exec()

    def _render_history(self) -> None:
        lines: list[str] = []
        for row in reversed(self.history.rows):
            if row.get("kind") == "send":
                lines.append(
                    f"[SEND] {row.get('at', '')} -> {row.get('target', '?')}  "
                    f"{row.get('label', '')} ({row.get('files', 0)} file(s), "
                    f"{human_size(row.get('bytes', 0))})"
                )
            else:
                tag = "SHA-256 OK" if row.get("ok") else "SHA-256 MISMATCH"
                lines.append(
                    f"[RECV] {row.get('at', '')}  {row.get('label', '')} "
                    f"({human_size(row.get('bytes', 0))}, {tag})"
                )
        self.txt_hist.setPlainText("\n".join(lines) or "(No transfer history yet)")

    def _clear_done(self) -> None:
        for tid, task in list(self.tasks.items()):
            if task["state"] in ("done", "cancelled", "error"):
                self.tbl_task.removeRow(task["row"])
                self.tasks.pop(tid, None)

    def _toast(self, title: str, body: str) -> None:
        if hasattr(self, "tray") and self.tray.isVisible():
            self.tray.showMessage(
                title, body, QSystemTrayIcon.MessageIcon.Information, 4000
            )

    def _quit(self) -> None:
        self.disc.stop()
        self.recv.stop()
        QApplication.quit()

    def closeEvent(self, event: Any) -> None:
        self.hide()
        event.ignore()


def launch(
    save_dir: str | None = None,
    transfer_port: int = TRANSFER_PORT,
    discover_port: int = DISCOVER_PORT,
    selftest: bool = False,
) -> int:
    """Start the PyQt6 desktop application."""
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    window = MainWindow(
        save_dir=save_dir,
        transfer_port=transfer_port,
        discover_port=discover_port,
    )
    window.show()

    if selftest:
        def _finish() -> None:
            print(f"UI built: OK (device table columns: {window.tbl_dev.columnCount()})")
            print(f"Receiver listening: {'OK' if window.recv_ok else 'FAILED'}")
            print(f"Local device: {device_name()} ({primary_ip()})")
            peers = window.disc.snapshot()
            print(f"Peers discovered: {len(peers)}")
            window.disc.stop()
            window.recv.stop()
            app.quit()

        QTimer.singleShot(1500, _finish)

    return int(app.exec())
