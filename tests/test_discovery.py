"""Unit and loopback tests for UDP peer discovery."""

from __future__ import annotations

import json
import time

from filelink.discovery import Discovery, device_id, local_ips
from filelink.framing import PROTO_VERSION


def test_device_id_persists(tmp_path) -> None:
    id_file = tmp_path / "id.txt"
    first = device_id(id_file)
    second = device_id(id_file)
    assert first == second
    assert len(first) == 16


def test_handle_packet_hello_and_hi() -> None:
    disc = Discovery(
        port=51201,
        peer_id="self-id-0001",
        name="LocalPC",
        kind="win",
        exclude_local_ips=False,
    )

    hello = json.dumps(
        {
            "t": "hello",
            "v": PROTO_VERSION,
            "id": "peer-id-0002",
            "name": "Phone",
            "port": 51201,
            "kind": "android",
        }
    ).encode("utf-8")

    peer, reply = disc.handle_packet(hello, ("10.0.0.8", 51200), now=100.0)
    assert peer is not None
    assert peer.name == "Phone"
    assert peer.kind == "android"
    assert reply is not None
    reply_obj = json.loads(reply.decode("utf-8"))
    assert reply_obj["t"] == "hi"
    assert reply_obj["id"] == "self-id-0001"

    # Snapshot within TTL includes peer; past TTL hides it
    assert len(disc.snapshot(now=105.0)) == 1
    assert len(disc.snapshot(now=200.0)) == 0

    # Self packet and malformed packets are ignored
    self_pkt = json.dumps(disc.build_beacon("hello")).encode("utf-8")
    assert disc.handle_packet(self_pkt, ("10.0.0.1", 51200)) == (None, None)
    assert disc.handle_packet(b"not-json", ("10.0.0.9", 51200)) == (None, None)
    wrong_ver = json.dumps({"t": "hello", "v": 99, "id": "x"}).encode("utf-8")
    assert disc.handle_packet(wrong_ver, ("10.0.0.9", 51200)) == (None, None)


def test_loopback_udp_discovery_between_two_peers() -> None:
    peer_a = Discovery(
        port=51211,
        discover_port=0,
        bind_host="127.0.0.1",
        targets=[],
        beacon_interval=0.15,
        peer_id="peer-a-id",
        name="Peer-Alpha",
        kind="linux",
        exclude_local_ips=False,
    )
    assert peer_a.start()
    try:
        peer_b = Discovery(
            port=51212,
            discover_port=0,
            bind_host="127.0.0.1",
            targets=[("127.0.0.1", peer_a.actual_port)],
            beacon_interval=0.15,
            peer_id="peer-b-id",
            name="Peer-Beta",
            kind="win",
            exclude_local_ips=False,
        )
        assert peer_b.start()
        try:
            deadline = time.time() + 3.0
            while time.time() < deadline:
                a_seen = peer_a.snapshot()
                b_seen = peer_b.snapshot()
                if a_seen and b_seen:
                    break
                time.sleep(0.05)

            a_seen = peer_a.snapshot()
            b_seen = peer_b.snapshot()
            assert len(a_seen) == 1
            assert a_seen[0].name == "Peer-Beta"
            assert a_seen[0].port == 51212
            assert len(b_seen) == 1
            assert b_seen[0].name == "Peer-Alpha"
            assert b_seen[0].port == 51211
        finally:
            peer_b.stop()
    finally:
        peer_a.stop()


def test_local_ips_deduplicates_and_excludes_loopback() -> None:
    ips = local_ips()
    assert len(ips) >= 1
    assert len(ips) == len(set(ips))
    if ips != ["127.0.0.1"]:
        assert all(not ip.startswith("127.") for ip in ips)
