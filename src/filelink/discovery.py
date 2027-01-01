"""UDP peer discovery for FileLink protocol v1 (default UDP port 51200)."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import platform
import socket
import threading
import time
import uuid
from typing import Any, Callable, Iterable

from .framing import BEACON_INTERVAL, DISCOVER_PORT, PEER_TTL, PROTO_VERSION, TRANSFER_PORT


def local_ips() -> list[str]:
    """Return usable non-loopback local IPv4 addresses (LAN + VPN/Tailscale), falling back to loopback."""
    out: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            ip = probe.getsockname()[0]
            if ip and not ip.startswith("127."):
                out.append(ip)
    except OSError:
        pass
    try:
        hostname = socket.gethostname()
        host = socket.gethostbyname(hostname)
        if host and not host.startswith("127."):
            out.append(host)
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = str(info[4][0])
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                out.append(ip)
    except OSError:
        pass
    try:
        import psutil  # type: ignore[import-not-found]

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if getattr(addr, "family", None) == socket.AF_INET and addr.address:
                    ip = str(addr.address)
                    if not ip.startswith("127.") and not ip.startswith("169.254."):
                        out.append(ip)
    except Exception:
        pass

    seen: set[str] = set()
    unique: list[str] = []
    for ip in out:
        if ip not in seen:
            seen.add(ip)
            unique.append(ip)
    return unique or ["127.0.0.1"]


def primary_ip() -> str:
    """Return the preferred local IPv4 address."""
    return local_ips()[0]


def broadcast_targets() -> list[str]:
    """Return global broadcast plus per-interface subnet broadcast addresses."""
    targets: list[str] = ["255.255.255.255"]
    try:
        import psutil  # type: ignore[import-not-found]

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if getattr(addr, "family", None) == socket.AF_INET and addr.broadcast:
                    if addr.broadcast not in targets:
                        targets.append(addr.broadcast)
    except Exception:
        pass

    for ip in local_ips():
        parts = ip.split(".")
        if len(parts) == 4 and not ip.startswith("127."):
            guess = ".".join(parts[:3] + ["255"])
            if guess not in targets:
                targets.append(guess)
    return targets


def device_kind() -> str:
    """Return the wire platform identifier (``win``, ``macos``, ``linux``, ...)."""
    env_kind = os.environ.get("FILELINK_KIND", "").strip()
    if env_kind:
        return env_kind
    sys_name = platform.system().lower()
    if sys_name == "windows":
        return "win"
    if sys_name == "darwin":
        return "macos"
    return sys_name or "unknown"


def device_name() -> str:
    """Return the advertised device name (overridable via ``FILELINK_NAME``)."""
    env_name = os.environ.get("FILELINK_NAME", "").strip()
    if env_name:
        return env_name
    try:
        return socket.gethostname()
    except OSError:
        return "FileLink"


def device_id(id_path: str | os.PathLike[str] | None = None) -> str:
    """Return a persistent 16-char hex device identifier."""
    path = (
        os.fspath(id_path)
        if id_path is not None
        else os.environ.get(
            "FILELINK_ID_FILE",
            os.path.join(os.path.expanduser("~"), ".filelink_id"),
        )
    )
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                existing = fh.read().strip()
            if existing:
                return existing
    except OSError:
        pass

    generated = uuid.uuid4().hex[:16]
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(generated)
    except OSError:
        pass
    return generated


@dataclass(frozen=True)
class Peer:
    """A FileLink peer discovered via UDP beacons."""

    ip: str
    id: str
    name: str
    port: int
    kind: str
    seen: float

    def age(self, now: float | None = None) -> float:
        ts = time.time() if now is None else now
        return max(0.0, ts - self.seen)


class Discovery:
    """Background UDP beacon broadcaster and peer listener.

    Periodically sends ``hello`` datagrams to ``targets`` (defaulting to subnet
    broadcast addresses on ``discover_port``) and replies with a unicast ``hi``
    when receiving ``hello`` from another peer.
    """

    def __init__(
        self,
        port: int = TRANSFER_PORT,
        *,
        discover_port: int = DISCOVER_PORT,
        bind_host: str = "",
        targets: Iterable[tuple[str, int]] | None = None,
        beacon_interval: float = BEACON_INTERVAL,
        peer_ttl: float = PEER_TTL,
        peer_id: str | None = None,
        name: str | None = None,
        kind: str | None = None,
        exclude_local_ips: bool = True,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.transfer_port = port
        self.discover_port = discover_port
        self.bind_host = bind_host
        self._explicit_targets = list(targets) if targets is not None else None
        self.beacon_interval = beacon_interval
        self.peer_ttl = peer_ttl
        self.id = peer_id or device_id()
        self.name = name or device_name()
        self.kind = kind or device_kind()
        self.exclude_local_ips = exclude_local_ips
        self.on_change = on_change

        self.peers: dict[str, Peer] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._actual_port: int = discover_port

    @property
    def actual_port(self) -> int:
        """Bound UDP port (useful when initialized with ``discover_port=0``)."""
        return self._actual_port

    def start(self) -> bool:
        """Bind the UDP socket and start the background discovery thread."""
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind((self.bind_host, self.discover_port))
            sock.settimeout(0.5)
        except OSError:
            sock.close()
            return False

        self._sock = sock
        self._actual_port = sock.getsockname()[1]
        self._thread = threading.Thread(
            target=self._run, name="filelink-discovery", daemon=True
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop broadcasting and close the UDP socket."""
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

    def __enter__(self) -> Discovery:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def build_beacon(self, msg_type: str = "hello") -> dict[str, Any]:
        return {
            "t": msg_type,
            "v": PROTO_VERSION,
            "id": self.id,
            "name": self.name,
            "port": self.transfer_port,
            "kind": self.kind,
        }

    def snapshot(self, now: float | None = None) -> list[Peer]:
        """Return currently active peers (within ``peer_ttl``), sorted by name."""
        ts = time.time() if now is None else now
        own_ips = set(local_ips()) if self.exclude_local_ips else set()
        with self._lock:
            rows = [
                peer
                for peer in self.peers.values()
                if (ts - peer.seen) <= self.peer_ttl and peer.ip not in own_ips
            ]
        rows.sort(key=lambda p: (p.name.lower(), p.ip))
        return rows

    def handle_packet(
        self,
        data: bytes,
        addr: tuple[str, int],
        now: float | None = None,
    ) -> tuple[Peer | None, bytes | None]:
        """Process one received UDP datagram.

        Returns ``(peer, reply_bytes)`` where ``reply_bytes`` is a serialized
        ``hi`` packet if the incoming message was a valid ``hello``.
        """
        try:
            msg = json.loads(data.decode("utf-8", "replace"))
        except Exception:
            return None, None
        if not isinstance(msg, dict) or msg.get("v") != PROTO_VERSION:
            return None, None
        msg_type = msg.get("t")
        if msg_type not in ("hello", "hi"):
            return None, None
        peer_id = str(msg.get("id", ""))
        if peer_id == self.id:
            return None, None

        ip = addr[0]
        try:
            port = int(msg.get("port", TRANSFER_PORT))
        except (TypeError, ValueError):
            port = TRANSFER_PORT
        ts = time.time() if now is None else now
        peer = Peer(
            ip=ip,
            id=peer_id,
            name=str(msg.get("name", ip)),
            port=port,
            kind=str(msg.get("kind", "?")),
            seen=ts,
        )
        key = peer_id or f"{ip}:{port}"
        with self._lock:
            self.peers[key] = peer

        reply_bytes: bytes | None = None
        if msg_type == "hello":
            reply_bytes = json.dumps(
                self.build_beacon("hi"), ensure_ascii=False
            ).encode("utf-8")
        return peer, reply_bytes

    def _beacon_destinations(self) -> list[tuple[str, int]]:
        if self._explicit_targets is not None:
            return self._explicit_targets
        return [(ip, self.discover_port) for ip in broadcast_targets()]

    def _run(self) -> None:
        sock = self._sock
        if sock is None:
            return
        last_beacon = 0.0
        while not self._stop.is_set():
            now = time.time()
            if now - last_beacon >= self.beacon_interval:
                last_beacon = now
                payload = json.dumps(
                    self.build_beacon("hello"), ensure_ascii=False
                ).encode("utf-8")
                for target in self._beacon_destinations():
                    try:
                        sock.sendto(payload, target)
                    except OSError:
                        pass
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break

            peer, reply_bytes = self.handle_packet(data, addr)
            if peer is None:
                continue
            if reply_bytes is not None:
                reply_port = (
                    addr[1]
                    if self._explicit_targets is not None
                    else self.discover_port
                )
                try:
                    sock.sendto(reply_bytes, (addr[0], reply_port))
                except OSError:
                    pass
            if self.on_change:
                try:
                    self.on_change()
                except Exception:
                    pass
