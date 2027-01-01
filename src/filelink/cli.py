"""Command-line interface for FileLink (stdlib only)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from typing import Sequence

from . import __version__
from .discovery import Discovery, broadcast_targets, device_name, local_ips, primary_ip
from .framing import DISCOVER_PORT, TRANSFER_PORT, human_size, parse_address
from .transfer import Receiver, Sender, collect_items


def default_save_dir() -> str:
    env = os.environ.get("FILELINK_SAVE_DIR", "").strip()
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), "FileLink")


def _env_int(name: str, fallback: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return fallback
    try:
        return int(raw)
    except ValueError:
        return fallback


def _cmd_receive(args: argparse.Namespace) -> int:
    save_dir = os.path.abspath(args.dir)
    os.makedirs(save_dir, exist_ok=True)
    sessions_done = 0
    done_event = threading.Event()

    def on_session(peer: str, sender: str, items: list[dict]) -> None:
        total = sum(int(i.get("size", 0)) for i in items)
        print(
            f"[session] {sender} ({peer}) sending {len(items)} file(s), {human_size(total)}",
            flush=True,
        )

    def on_file_done(rel: str, size: int, ok: bool, local_path: str) -> None:
        status = "SHA-256 OK" if ok else "SHA-256 MISMATCH"
        print(
            f"[saved] {rel} ({human_size(size)}, {status}) -> {local_path}",
            flush=True,
        )

    def on_session_done(_peer: str) -> None:
        nonlocal sessions_done
        sessions_done += 1
        if args.max_sessions > 0 and sessions_done >= args.max_sessions:
            done_event.set()

    def on_state(text: str) -> None:
        print(f"[state] {text}", flush=True)

    def on_error(msg: str) -> None:
        print(f"[error] {msg}", file=sys.stderr, flush=True)

    receiver = Receiver(
        save_dir,
        port=args.port,
        bind_host=args.host,
        callbacks={
            "on_session": on_session,
            "on_file_done": on_file_done,
            "on_session_done": on_session_done,
            "on_state": on_state,
            "on_error": on_error,
        },
    )
    try:
        receiver.start()
    except OSError as exc:
        print(f"Failed to listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1

    discovery: Discovery | None = None
    if not args.no_discover:
        discovery = Discovery(
            port=receiver.actual_port,
            discover_port=args.discover_port,
            name=args.name or device_name(),
        )
        if not discovery.start():
            print(
                f"[warn] UDP discovery unavailable on port {args.discover_port}",
                file=sys.stderr,
                flush=True,
            )

    ips = local_ips()
    extra = f" | all IPs: {', '.join(ips)}" if len(ips) > 1 else ""
    print(
        f"Listening on {args.host}:{receiver.actual_port} "
        f"(LAN IP {ips[0]}{extra}, saving to {save_dir})",
        flush=True,
    )
    try:
        while not done_event.is_set():
            done_event.wait(timeout=0.5)
    except KeyboardInterrupt:
        print("\nStopping receiver...", flush=True)
    finally:
        if discovery is not None:
            discovery.stop()
        receiver.stop()
    return 0


def _cmd_send(args: argparse.Namespace) -> int:
    try:
        host, port = parse_address(args.target, default_port=args.port)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        items = collect_items(args.paths)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not items:
        print("Error: no files found in the given paths.", file=sys.stderr)
        return 2

    total_bytes = sum(os.path.getsize(ap) for ap, _ in items)
    print(
        f"Sending {len(items)} file(s) ({human_size(total_bytes)}) to {host}:{port}...",
        flush=True,
    )

    def on_file_start(_idx: int, rel: str, size: int) -> None:
        print(f"  -> {rel} ({human_size(size)})", flush=True)

    def on_file_done(
        _idx: int,
        ok: bool,
        sha_ok: bool,
        _local_sha: str,
        _remote_sha: str,
    ) -> None:
        status = "OK (SHA-256 verified)" if (ok and sha_ok) else "FAILED (SHA-256 mismatch)"
        print(f"     {status}", flush=True)

    def on_error(msg: str) -> None:
        print(f"Error: {msg}", file=sys.stderr, flush=True)

    sender = Sender(
        host,
        port,
        items,
        sender_name=args.name or device_name(),
        callbacks={
            "on_file_start": on_file_start,
            "on_file_done": on_file_done,
            "on_error": on_error,
        },
    )
    result = sender.run()
    if result.ok:
        print(
            f"Done: {result.sent_files} file(s), {human_size(result.sent_bytes)} transferred.",
            flush=True,
        )
        return 0
    if result.error:
        return 1
    if any(not (f.ok and f.sha_ok) for f in result.files):
        print("Transfer completed with SHA-256 verification failure.", file=sys.stderr)
        return 1
    return 1


def _cmd_discover(args: argparse.Namespace) -> int:
    if getattr(args, "local", False):
        ips = local_ips()
        bcasts = broadcast_targets()
        if args.json:
            print(json.dumps({"local_ips": ips, "broadcast_targets": bcasts}, ensure_ascii=False, indent=2))
        else:
            print("Local IPv4 addresses :", ", ".join(ips))
            print("Broadcast targets    :", ", ".join(bcasts))
        return 0

    disc = Discovery(
        port=args.port,
        discover_port=args.discover_port,
        name=args.name or device_name(),
    )
    if not disc.start():
        print(
            f"Failed to bind UDP discovery port {args.discover_port}.",
            file=sys.stderr,
        )
        return 1
    try:
        time.sleep(max(0.1, args.timeout))
        peers = disc.snapshot()
    finally:
        disc.stop()

    if args.json:
        payload = [
            {
                "name": p.name,
                "ip": p.ip,
                "port": p.port,
                "kind": p.kind,
                "id": p.id,
                "age_sec": round(p.age(), 1),
            }
            for p in peers
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not peers:
        print(f"No FileLink peers discovered within {args.timeout:.1f}s.")
        return 0

    print(f"{'NAME':<24} {'ADDRESS':<22} {'KIND':<10} {'LAST SEEN'}")
    for p in peers:
        print(f"{p.name:<24} {p.ip}:{p.port:<16} {p.kind:<10} {p.age():.0f}s ago")
    return 0


def _cmd_gui(args: argparse.Namespace) -> int:
    try:
        from . import gui
    except ImportError as exc:
        print(
            "PyQt6 is required for the desktop GUI. Install it with:\n"
            '  pip install "filelink[gui]"\n'
            f"(Original import error: {exc})",
            file=sys.stderr,
        )
        return 2

    return gui.launch(
        save_dir=args.dir,
        transfer_port=args.port,
        discover_port=args.discover_port,
        selftest=args.selftest,
    )


def build_parser() -> argparse.ArgumentParser:
    default_port = _env_int("FILELINK_PORT", TRANSFER_PORT)
    default_disc = _env_int("FILELINK_DISCOVER_PORT", DISCOVER_PORT)

    parser = argparse.ArgumentParser(
        prog="filelink",
        description=(
            "LAN file transfer with UDP discovery (51200), resumable TCP streams "
            "(51201), and SHA-256 verification."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"filelink {__version__}"
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_recv = sub.add_parser("receive", help="Listen for incoming files")
    p_recv.add_argument(
        "-d", "--dir", default=default_save_dir(), help="Directory to save received files"
    )
    p_recv.add_argument("--host", default="0.0.0.0", help="TCP bind address")
    p_recv.add_argument(
        "-p", "--port", type=int, default=default_port, help="TCP transfer port"
    )
    p_recv.add_argument(
        "--discover-port", type=int, default=default_disc, help="UDP discovery port"
    )
    p_recv.add_argument(
        "--no-discover", action="store_true", help="Disable UDP LAN discovery beacon"
    )
    p_recv.add_argument("--name", default=None, help="Advertised device name")
    p_recv.add_argument(
        "--max-sessions",
        type=int,
        default=0,
        help="Stop after N completed sessions (0 = run until Ctrl+C)",
    )
    p_recv.set_defaults(func=_cmd_receive)

    p_send = sub.add_parser("send", help="Send files or folders to a peer")
    p_send.add_argument("target", help="Target host or host:port")
    p_send.add_argument("paths", nargs="+", help="Files or directories to send")
    p_send.add_argument(
        "-p",
        "--port",
        type=int,
        default=default_port,
        help="Default TCP port when omitted from target",
    )
    p_send.add_argument("--name", default=None, help="Sender device name")
    p_send.set_defaults(func=_cmd_send)

    p_disc = sub.add_parser("discover", help="Discover FileLink peers on the LAN")
    p_disc.add_argument(
        "-t", "--timeout", type=float, default=5.0, help="Listen duration in seconds"
    )
    p_disc.add_argument(
        "-p", "--port", type=int, default=default_port, help="Advertised transfer port"
    )
    p_disc.add_argument(
        "--discover-port", type=int, default=default_disc, help="UDP discovery port"
    )
    p_disc.add_argument("--name", default=None, help="Advertised device name")
    p_disc.add_argument("--local", action="store_true", help="Print local LAN/VPN IPv4 addresses and exit")
    p_disc.add_argument("--json", action="store_true", help="Print JSON output")
    p_disc.set_defaults(func=_cmd_discover)

    p_gui = sub.add_parser("gui", help="Launch the PyQt6 desktop application")
    p_gui.add_argument(
        "-d", "--dir", default=default_save_dir(), help="Initial receive directory"
    )
    p_gui.add_argument(
        "-p", "--port", type=int, default=default_port, help="TCP transfer port"
    )
    p_gui.add_argument(
        "--discover-port", type=int, default=default_disc, help="UDP discovery port"
    )
    p_gui.add_argument(
        "--selftest",
        action="store_true",
        help="Build the UI, run discovery briefly, and exit automatically",
    )
    p_gui.set_defaults(func=_cmd_gui)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
