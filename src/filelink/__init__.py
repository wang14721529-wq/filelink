"""FileLink — LAN file transfer with UDP discovery and resumable TCP streams."""

from __future__ import annotations

from .discovery import (
    Discovery,
    Peer,
    broadcast_targets,
    device_id,
    device_kind,
    device_name,
    local_ips,
    primary_ip,
)
from .framing import (
    BEACON_INTERVAL,
    CHUNK_SIZE,
    DISCOVER_PORT,
    PEER_TTL,
    PROTO_VERSION,
    TRANSFER_PORT,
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
from .history import History
from .transfer import FileTransferResult, Receiver, Sender, TransferResult, collect_items

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "BEACON_INTERVAL",
    "CHUNK_SIZE",
    "DISCOVER_PORT",
    "PEER_TTL",
    "PROTO_VERSION",
    "TRANSFER_PORT",
    "Discovery",
    "FileTransferResult",
    "History",
    "Peer",
    "RateMeter",
    "Receiver",
    "Sender",
    "TransferResult",
    "broadcast_targets",
    "collect_items",
    "compute_file_id",
    "decode_json_line",
    "device_id",
    "device_kind",
    "device_name",
    "encode_json_line",
    "human_size",
    "local_ips",
    "parse_address",
    "primary_ip",
    "recv_into",
    "recv_json",
    "recv_line",
    "safe_rel_path",
    "send_json",
    "sha256_file",
]
