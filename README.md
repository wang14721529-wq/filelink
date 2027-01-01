# filelink

[![CI](https://github.com/wang14721529-wq/filelink/actions/workflows/ci.yml/badge.svg)](https://github.com/wang14721529-wq/filelink/actions)
[![PyPI](https://img.shields.io/pypi/v/filelink.svg)](https://pypi.org/project/filelink/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**English** | [简体中文](README.zh-CN.md)

Cross-platform LAN file transfer with **UDP peer discovery** (port `51200`), **resumable chunked TCP transfers** (port `51201`), and **end-to-end SHA-256 verification**.

The core protocol and CLI use only the Python standard library; an optional PyQt6 desktop GUI is also included.

## Why

Moving large videos, photo batches, or nested folders between machines on the same Wi-Fi/LAN often fails halfway or silently produces truncated files. `filelink` implements a small, transparent protocol ([`docs/PROTOCOL.md`](docs/PROTOCOL.md)) designed for reliability:

- **1 MiB chunked TCP streaming** with sliding-window speed calculation
- **Resumable transfers** via `<save_dir>/.filelink/<file_id>.part` and offset negotiation (`go` message)
- **Out-of-band pause & cancel**: pausing disconnects cleanly without writing control JSON into the raw file byte stream; cancelling opens a separate short TCP connection to delete the `.part` file
- **End-to-end SHA-256 verification**: both sender and receiver hash independently and compare digests on completion
- **Path-traversal protection** and automatic collision renaming (`file_1.ext`, `file_2.ext`, ...)
- **Zero third-party dependencies** for the library and CLI; optional PyQt6 desktop UI with QR code sharing, system tray notifications, transfer history, and in-app image/video preview

## Requirements

- Python **3.9+**
- Optional for desktop GUI: `PyQt6>=6.5` and `qrcode>=7.4`
- Firewall rules allowing **UDP 51200** (LAN discovery) and **TCP 51201** (file transfer) when transferring across different machines

## Install

```bash
# Core library + CLI (no third-party dependencies)
pip install filelink

# With optional PyQt6 desktop GUI + QR code support
pip install "filelink[gui]"

# Or install from local source
pip install .
```

## Usage

### CLI

```bash
# 1. Start receiving files on machine A (default TCP 51201 + UDP 51200 beacon)
filelink receive --dir ./received

# 2. Discover FileLink peers on the local network from machine B (or list local LAN/VPN IPs)
filelink discover --timeout 5
filelink discover --local

# 3. Send files or entire folders to a peer (host or host:port)
filelink send 10.0.0.20 photo.jpg ./vacation_folder
filelink send 10.0.0.20:51201 movie.mp4

# 4. Run a single-session receiver on a custom port without UDP discovery
filelink receive --host 127.0.0.1 --port 51291 --dir ./out --no-discover --max-sessions 1
```

### Desktop GUI

```bash
# Requires: pip install ".[gui]"
filelink gui --dir ./received

# Verify UI construction and network bind without manual interaction
filelink gui --selftest
```

### Library API

```python
from filelink import Receiver, Sender, Discovery

with Receiver("./received", port=51201) as recv:
    result = Sender("127.0.0.1", recv.actual_port, [("local.bin", "local.bin")]).run()
    print(result.ok, result.sent_bytes)
```

## Configuration

Settings can be passed via CLI flags or environment variables:

| Environment Variable | CLI Flag | Default | Description |
| --- | --- | --- | --- |
| `FILELINK_SAVE_DIR` | `--dir` | `~/FileLink` | Directory where received files are saved |
| `FILELINK_PORT` | `--port` | `51201` | TCP port for file transfers |
| `FILELINK_DISCOVER_PORT` | `--discover-port` | `51200` | UDP port for LAN peer discovery |
| `FILELINK_NAME` | `--name` | Hostname | Device name advertised to peers |
| `FILELINK_KIND` | — | OS name (`win`/`macos`/`linux`) | Platform tag sent in discovery beacons |
| `FILELINK_ID_FILE` | — | `~/.filelink_id` | File storing the persistent 16-char peer ID |

## Limitations

- **LAN / trusted network only**: Protocol v1 runs over plaintext TCP/UDP with no TLS encryption or peer authentication. Do not expose port `51201` directly to untrusted networks.
- **Same-subnet discovery**: UDP broadcasts (`255.255.255.255` and subnet broadcast) do not cross routers or Wi-Fi AP isolation; use direct `host[:port]` addressing across subnets.
- **Video preview codec support**: In-app video preview in the PyQt6 GUI relies on `PyQt6.QtMultimedia` and system codecs; if unavailable, the GUI falls back to showing the saved file path.
- **No camera QR scanner on desktop**: The desktop GUI displays a QR code for mobile clients to scan, rather than scanning via webcam.

## Development

```bash
pip install -e .[dev]
pytest -q
```

The test suite covers framing, path sanitization, real loopback UDP discovery, multi-file/folder TCP transfers, pause & resume, out-of-band cancel, SHA-256 tamper detection, filename collision handling, and CLI end-to-end execution.

## Roadmap

Tracked in [GitHub Issues](https://github.com/wang14721529-wq/filelink/issues):

- [#1](https://github.com/wang14721529-wq/filelink/issues/1) — Opt-in v2 handshake with pairing PIN and TLS encryption for untrusted networks
- [#2](https://github.com/wang14721529-wq/filelink/issues/2) — Publish standalone Windows EXE builds on GitHub Releases via PyInstaller

## License

[MIT](LICENSE)
