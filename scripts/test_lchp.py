"""LCHP protocol, carrier, supervisor and service tests.

Run directly:
    .venv\\Scripts\\python.exe scripts/test_lchp.py
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import random
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.lchp import LocalIdentity, PeerConfig, PeerSupervisor, PeerError  # noqa: E402
from app.lchp.crc32c import crc32c  # noqa: E402
from app.lchp.protocol import (  # noqa: E402
    F_DATA,
    HELLO,
    Frame,
    json_bytes,
    ProtocolError,
    TcpFrameDecoder,
    UdpPacket,
    encode_tcp_frame,
)
from app.lchp.runtime import RdpTunnel  # noqa: E402
from app.lchp.services import FileService, file_rpc, proxy_service  # noqa: E402

PASS = 0
FAIL = 0
PSK = b"test-psk-0123456789abcdef0123456789abcdef"


def check(name: str, condition: bool, extra: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {extra}")


async def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return False


async def echo_handler(stream, metadata):
    try:
        while True:
            data = await stream.read(8192)
            if not data:
                break
            await stream.write(data)
    finally:
        with contextlib.suppress(Exception):
            await stream.close()


async def make_peers(port_a: int, port_b: int, transports: list[str], services_a=None, services_b=None):
    a = PeerSupervisor(LocalIdentity("test-a", "A", "dash"), "127.0.0.1", port_a)
    b = PeerSupervisor(LocalIdentity("test-b", "B", "conn"), "127.0.0.1", port_b)
    a.set_service_provider(services_a or (lambda conn: {"echo": echo_handler}))
    b.set_service_provider(services_b or (lambda conn: {"echo": echo_handler}))
    a.upsert_peer(
        PeerConfig(
            "test-b", "B", [f"127.0.0.1:{port_b}"], transports, PSK,
            services=["echo", "file", "rdp"], retry_interval=0.25, connect_timeout=2.0,
        )
    )
    b.upsert_peer(
        PeerConfig(
            "test-a", "A", [f"127.0.0.1:{port_a}"], transports, PSK,
            services=["echo", "file", "rdp"], retry_interval=0.25, connect_timeout=2.0,
        )
    )
    await a.start()
    await b.start()
    return a, b


async def stop_peers(*peers):
    for peer in peers:
        with contextlib.suppress(Exception):
            await peer.stop()


def test_wire() -> None:
    print("== wire format ==")
    check("CRC32C known vector", crc32c(b"123456789") == 0xE3069283, hex(crc32c(b"123456789")))
    frame = Frame(0x13, b"hello", 0)
    encoded = encode_tcp_frame(frame)
    decoder = TcpFrameDecoder()
    decoded = decoder.feed(encoded)
    check("TCP frame roundtrip", len(decoded) == 1 and decoded[0].type == 0x13 and decoded[0].payload == b"hello")
    broken = bytearray(encoded)
    broken[-1] ^= 0xFF
    try:
        TcpFrameDecoder().feed(bytes(broken))
        check("CRC rejects corruption", False)
    except ProtocolError:
        check("CRC rejects corruption", True)
    packet = UdpPacket(conn_id=123456789, seq=7, ack=3, ack_bits=0b101, frame_type=0x13, payload=b"x" * 100)
    unpacked = UdpPacket.decode(packet.encode())
    check("UDP packet roundtrip", unpacked.conn_id == 123456789 and unpacked.seq == 7 and unpacked.payload == b"x" * 100)
    try:
        corrupted = bytearray(packet.encode())
        corrupted[UdpPacket(1).encode().__len__() - 10] ^= 0x01
        UdpPacket.decode(bytes(corrupted))
        check("UDP CRC rejects corruption", False)
    except ProtocolError:
        check("UDP CRC rejects corruption", True)


async def test_tcp() -> None:
    print("== TCP carrier / mux ==")
    a, b = await make_peers(19101, 19102, ["tcp"])
    try:
        connected = await wait_until(lambda: a.is_connected("test-b") and b.is_connected("test-a"))
        check("bidirectional TCP connection", connected)
        await asyncio.sleep(0.25)
        stream = await a.open_stream("test-b", "echo", timeout=3)
        await stream.write(b"hello" * 1000)
        data = await stream.read_exact(5000, timeout=3)
        check("TCP stream echo", data == b"hello" * 1000)
        await stream.close()
        check("TCP transport selected", a.status()["peers"][0]["transport"] == "tcp")
    finally:
        await stop_peers(a, b)


async def test_udp() -> None:
    print("== UDP carrier / reliability ==")
    a, b = await make_peers(19111, 19112, ["udp"])
    try:
        connected = await wait_until(lambda: a.is_connected("test-b") and b.is_connected("test-a"))
        check("bidirectional UDP connection", connected)
        await asyncio.sleep(0.25)
        stream = await a.open_stream("test-b", "echo", timeout=3)
        payload = bytes(range(256)) * 200  # 50 KiB, many UDP fragments
        await stream.write(payload)
        data = await stream.read_exact(len(payload), timeout=8)
        check("UDP fragmented stream echo", data == payload)
        await stream.close()
        check("UDP transport selected", a.status()["peers"][0]["transport"] == "udp")
    finally:
        await stop_peers(a, b)


async def test_loss() -> None:
    print("== UDP loss / retransmit ==")
    a, b = await make_peers(19121, 19122, ["udp"])
    try:
        connected = await wait_until(lambda: a.is_connected("test-b") and b.is_connected("test-a"))
        check("lossy test connected", connected)
        await asyncio.sleep(0.25)
        rng = random.Random(2026)
        for sup in (a, b):
            endpoint = sup._udp_endpoint
            original = endpoint.send_packet

            def lossy(packet, addr, _original=original):
                if rng.random() < 0.22:
                    return
                _original(packet, addr)

            endpoint.send_packet = lossy
        stream = await a.open_stream("test-b", "echo", timeout=5)
        payload = os.urandom(32768)
        await stream.write(payload)
        data = await stream.read_exact(len(payload), timeout=15)
        check("UDP 22% loss recovery", data == payload)
        await stream.close()
    finally:
        await stop_peers(a, b)


async def test_retry() -> None:
    print("== supervisor retry / late peer ==")
    a = PeerSupervisor(LocalIdentity("retry-a", "A", "dash"), "127.0.0.1", 19131)
    a.set_service_provider(lambda conn: {"echo": echo_handler})
    a.upsert_peer(
        PeerConfig(
            "retry-b", "B", ["127.0.0.1:19132"], ["udp", "tcp"], PSK,
            services=["echo"], retry_interval=0.35, connect_timeout=1.0,
        )
    )
    await a.start()
    try:
        await asyncio.sleep(0.7)
        peer = a.status()["peers"][0]
        check("late peer is being retried", peer["state"] in {"dialing", "error", "disconnected"}, peer["state"])
        b = PeerSupervisor(LocalIdentity("retry-b", "B", "conn"), "127.0.0.1", 19132)
        b.set_service_provider(lambda conn: {"echo": echo_handler})
        b.upsert_peer(
            PeerConfig(
                "retry-a", "A", ["127.0.0.1:19131"], ["udp", "tcp"], PSK,
                services=["echo"], retry_interval=0.35, connect_timeout=1.0,
            )
        )
        await b.start()
        try:
            connected = await wait_until(lambda: a.is_connected("retry-b"), timeout=6)
            check("10s-style retry reconnects", connected)
            await asyncio.sleep(0.25)
        finally:
            await stop_peers(b)
    finally:
        await stop_peers(a)


async def test_file() -> None:
    print("== file service ==")
    tmp = tempfile.mkdtemp(prefix="lchp-file-", dir=tempfile.gettempdir())
    file_service = FileService([tmp], allow_write=True)
    a, b = await make_peers(
        19141, 19142, ["udp"],
        services_b=lambda conn: {"file": file_service.handle},
    )
    try:
        connected = await wait_until(lambda: a.is_connected("test-b"))
        check("file peer connected", connected)
        await asyncio.sleep(0.25)
        stream = await a.open_stream("test-b", "file", timeout=3)
        result = await file_rpc(stream, {"op": "write", "path": "a/b.txt", "data": "aGVsbG8="})
        check("file write", result.get("ok") is True, str(result))
        result = await file_rpc(stream, {"op": "read", "path": "a/b.txt"})
        check("file read", result.get("ok") is True and result.get("data") == "aGVsbG8=", str(result))
        result = await file_rpc(stream, {"op": "list", "path": "a"})
        check("file list", result.get("ok") is True and any(e["name"] == "b.txt" for e in result["entries"]))
        result = await file_rpc(stream, {"op": "read", "path": "../../etc/passwd"})
        check("file path escape rejected", result.get("ok") is False)
        await stream.close()
    finally:
        await stop_peers(a, b)
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


async def test_rdp_tunnel() -> None:
    print("== RDP loopback tunnel ==")

    async def echo_server(reader, writer):
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    echo = await asyncio.start_server(echo_server, "127.0.0.1", 0)
    echo_port = echo.sockets[0].getsockname()[1]
    a, b = await make_peers(
        19151, 19152, ["udp"],
        services_b=lambda conn: {"rdp": proxy_service("127.0.0.1", echo_port)},
    )
    try:
        connected = await wait_until(lambda: a.is_connected("test-b"))
        check("RDP peer connected", connected)
        await asyncio.sleep(0.25)
        stream = await a.open_stream("test-b", "rdp", {"port": echo_port}, timeout=3)
        tunnel = RdpTunnel(stream)
        await tunnel.start()
        reader, writer = await asyncio.open_connection(tunnel.host, tunnel.port)
        writer.write(b"rdp-bytes-through-lchp")
        await writer.drain()
        data = await asyncio.wait_for(reader.read(64), timeout=5)
        check("RDP tunnel byte forwarding", data == b"rdp-bytes-through-lchp", repr(data))
        writer.close()
        await tunnel.close()
    finally:
        await stop_peers(a, b)
        echo.close()
        await echo.wait_closed()


async def test_reverse_only() -> None:
    print("== reverse-only / no-public-IP peer ==")
    a = PeerSupervisor(LocalIdentity("nat-a", "A", "dash"), "127.0.0.1", 19171)
    b = PeerSupervisor(LocalIdentity("nat-b", "B", "conn"), "127.0.0.1", 19172)
    a.set_service_provider(lambda conn: {"echo": echo_handler})
    b.set_service_provider(lambda conn: {"echo": echo_handler})
    # A cannot reach B (no public IP / NAT): it only accepts B's inbound dial.
    a.upsert_peer(
        PeerConfig(
            "nat-b", "B", [], ["udp", "tcp"], PSK,
            services=["echo"], retry_interval=0.25, connect_timeout=2.0, dial=False,
        )
    )
    b.upsert_peer(
        PeerConfig(
            "nat-a", "A", ["127.0.0.1:19171"], ["udp", "tcp"], PSK,
            services=["echo"], retry_interval=0.25, connect_timeout=2.0, dial=True,
        )
    )
    await a.start()
    await b.start()
    try:
        connected = await wait_until(lambda: a.is_connected("nat-b") and b.is_connected("nat-a"))
        check("reverse-only peer connects", connected)
        await asyncio.sleep(0.25)
        stream = await a.open_stream("nat-b", "echo", timeout=3)
        await stream.write(b"reverse-ok")
        check("reverse-only stream works", await stream.read(32, timeout=3) == b"reverse-ok")
        await stream.close()
        peer = a.status()["peers"][0]
        check("reverse-only peer marks dial disabled", peer.get("dial") is False)
    finally:
        await stop_peers(a, b)


async def test_udp_admission() -> None:
    print("== UDP pre-auth admission ==")
    from app.lchp.udp import MAX_PREAUTH_LINKS, MAX_PREAUTH_PER_SOURCE, UdpEndpoint

    stop = asyncio.Event()

    async def on_new(link):
        await stop.wait()

    endpoint = UdpEndpoint(on_new)
    addr = ("127.0.0.1", 5555)
    try:
        data_only = UdpPacket(conn_id=0xAA01, flags=F_DATA, frame_type=0x13, payload=b"x")
        endpoint.datagram_received(data_only.encode(), addr)
        await asyncio.sleep(0.02)
        check("non-HELLO datagram creates no link", len(endpoint._links) == 0, str(len(endpoint._links)))

        for index in range(MAX_PREAUTH_PER_SOURCE * 4):
            hello = UdpPacket(
                conn_id=0xBB00 + index,
                flags=0,
                frame_type=HELLO,
                payload=json_bytes({"version": 1, "node_id": f"n{index}", "nonce": "deadbeef"}),
            )
            endpoint.datagram_received(hello.encode(), addr)
        await asyncio.sleep(0.1)
        admitted = len(endpoint._links)
        check(
            "per-source cap bounds admitted links",
            1 <= admitted <= MAX_PREAUTH_PER_SOURCE,
            str(admitted),
        )
        check("global cap exceeds per-source cap", MAX_PREAUTH_LINKS > MAX_PREAUTH_PER_SOURCE)

        other = UdpPacket(
            conn_id=0xCC00,
            flags=0,
            frame_type=HELLO,
            payload=json_bytes({"version": 1, "node_id": "other", "nonce": "cafebabe"}),
        )
        endpoint.datagram_received(other.encode(), ("127.0.0.2", 5555))
        await asyncio.sleep(0.1)
        check(
            "second source gets its own budget",
            len(endpoint._links) == admitted + 1,
            str(len(endpoint._links)),
        )
    finally:
        stop.set()
        await asyncio.gather(*list(endpoint._pending_new), return_exceptions=True)
        await endpoint.close()


async def test_handshake_reject() -> None:
    print("== authentication rejection ==")
    a = PeerSupervisor(LocalIdentity("bad-a", "A", "dash"), "127.0.0.1", 19161)
    b = PeerSupervisor(LocalIdentity("bad-b", "B", "conn"), "127.0.0.1", 19162)
    a.set_service_provider(lambda conn: {})
    b.set_service_provider(lambda conn: {})
    a.upsert_peer(PeerConfig("bad-b", "B", ["127.0.0.1:19162"], ["tcp"], b"wrong-psk-0000000000000000000000000", services=["echo"], retry_interval=0.3, connect_timeout=1.0))
    b.upsert_peer(PeerConfig("bad-a", "A", ["127.0.0.1:19161"], ["tcp"], PSK, services=["echo"], retry_interval=0.3, connect_timeout=1.0))
    await a.start()
    await b.start()
    try:
        await asyncio.sleep(1.2)
        check("wrong PSK rejected", not a.is_connected("bad-b") and not b.is_connected("bad-a"))
    finally:
        await stop_peers(a, b)


async def main() -> int:
    test_wire()
    await test_tcp()
    await test_udp()
    await test_udp_admission()
    await test_loss()
    await test_retry()
    await test_file()
    await test_rdp_tunnel()
    await test_reverse_only()
    await test_handshake_reject()
    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
