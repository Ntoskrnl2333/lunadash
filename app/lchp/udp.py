"""Reliable UDP carrier for LCHP.

This is intentionally not QUIC. It implements the subset LCHP needs:

* 48-bit packet sequence numbers and a 64-bit SACK bitmap;
* selective-repeat receive buffering with in-order delivery;
* RTO retransmission, fast retransmit after duplicate ACKs and a small AIMD
  congestion window;
* MTU-sized application-frame fragmentation.

Application frames are still CRC-protected by the UDP header; the reliability
layer only guarantees delivery/order. Encryption is applied above this layer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable

from .protocol import (
    F_ACK,
    F_DATA,
    F_FRAG,
    F_RST,
    HELLO,
    MAX_UDP_WINDOW,
    Frame,
    ProtocolError,
    UdpPacket,
    split_udp_payload,
)

logger = logging.getLogger(__name__)

INITIAL_CWND = 32
MAX_CWND = 128
INITIAL_RTO = 0.25
MAX_RTO = 2.0
TICK = 0.02
FRAME_QUEUE_MAX = 512
# Pre-authentication admission limits: a link is only created from a HELLO and
# only while these budgets allow, so an unauthenticated flood cannot allocate
# unbounded links, ticker tasks or HELLO retransmissions.
MAX_PREAUTH_LINKS = 256
MAX_PREAUTH_PER_SOURCE = 8
MAX_RETRIES = 20


@dataclass(slots=True)
class _Sent:
    packet: UdpPacket
    sent_at: float
    retries: int = 0


class UdpLink:
    transport_name = "udp"

    def __init__(self, endpoint: "UdpEndpoint", addr: tuple[str, int], conn_id: int) -> None:
        self.endpoint = endpoint
        self.addr = addr
        self.conn_id = conn_id & 0xFFFFFFFFFFFFFFFF
        self.remote = f"{addr[0]}:{addr[1]}"
        self._closed = False
        self._inbox: asyncio.Queue[Frame | None] = asyncio.Queue(maxsize=FRAME_QUEUE_MAX)
        self._send_lock = asyncio.Lock()
        self._send_seq = 0
        self._unacked: dict[int, _Sent] = {}
        self._ack_received = -1
        self._dupe_acks = 0
        self._cwnd = INITIAL_CWND
        self._rto = INITIAL_RTO
        self._window_event = asyncio.Event()
        self._recv_next = 0
        self._recv_buffer: dict[int, UdpPacket] = {}
        self._frag_type = 0
        self._frag_count = 0
        self._frag_parts: list[bytes] = []
        self._ticker: asyncio.Task | None = None

    def _ensure_ticker(self) -> None:
        """Start the retransmit loop lazily; receive-only links need no timer."""
        if self._ticker is None and not self._closed:
            self._ticker = asyncio.create_task(
                self._tick_loop(), name="lchp-udp-ticker"
            )

    @property
    def closed(self) -> bool:
        return self._closed

    # -- application API ---------------------------------------------------- #

    async def send_frame(self, frame_type: int, payload: bytes = b"", flags: int = 0) -> None:
        if self._closed:
            raise ConnectionError("UDP link is closed")
        fragments = split_udp_payload(payload)
        count = len(fragments)
        async with self._send_lock:
            for index, fragment in enumerate(fragments):
                pkt_flags = F_DATA | (F_FRAG if count > 1 else 0)
                await self._send_fragment(frame_type, flags | pkt_flags, index, count, fragment)

    async def recv_frame(self, timeout: float | None = None) -> Frame:
        try:
            item = await asyncio.wait_for(self._inbox.get(), timeout) if timeout else await self._inbox.get()
        except asyncio.TimeoutError:
            raise
        if item is None:
            raise ConnectionError("UDP link closed by peer")
        return item

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self.endpoint.send_packet(
                UdpPacket(conn_id=self.conn_id, flags=F_RST, frame_type=0, payload=b""),
                self.addr,
            )
        task = self._ticker
        self._ticker = None
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        self.endpoint.remove(self)
        with contextlib.suppress(asyncio.QueueFull):
            self._inbox.put_nowait(None)
        self._window_event.set()

    # -- packet handling ---------------------------------------------------- #

    def feed_packet(self, packet: UdpPacket, addr: tuple[str, int]) -> None:
        if self._closed:
            return
        if packet.flags & F_RST:
            asyncio.create_task(self.close())
            return
        if packet.flags & F_ACK:
            self._on_ack(packet)
        if packet.flags & F_DATA:
            self._on_data(packet)

    def _on_ack(self, packet: UdpPacket) -> None:
        ack = packet.ack
        removed: list[_Sent] = []
        for seq in list(self._unacked):
            if seq < ack:
                removed.append(self._unacked.pop(seq))
        for bit in range(64):
            if packet.ack_bits & (1 << bit):
                seq = ack + bit
                if seq in self._unacked:
                    removed.append(self._unacked.pop(seq))
        now = time.monotonic()
        for sent in removed:
            sample = max(0.001, now - sent.sent_at)
            self._rto = min(MAX_RTO, max(0.05, self._rto * 0.85 + sample * 0.15))
        if ack > self._ack_received:
            self._ack_received = ack
            self._dupe_acks = 0
            self._cwnd = min(MAX_CWND, self._cwnd + 1)
        else:
            self._dupe_acks += 1
            if self._dupe_acks == 3 and self._unacked:
                # Fast retransmit the oldest outstanding packet.
                self._retransmit(min(self._unacked))
        if removed:
            self._window_event.set()

    def _on_data(self, packet: UdpPacket) -> None:
        if packet.seq < self._recv_next:
            self._send_ack()
            return
        if packet.seq >= self._recv_next + MAX_UDP_WINDOW:
            return
        self._recv_buffer[packet.seq] = packet
        while self._recv_next in self._recv_buffer:
            current = self._recv_buffer.pop(self._recv_next)
            self._deliver(current)
            self._recv_next += 1
        self._send_ack()

    def _deliver(self, packet: UdpPacket) -> None:
        if packet.frag_count <= 1:
            self._push_frame(Frame(packet.frame_type, packet.payload))
            return
        if packet.frag_index == 0:
            self._frag_type = packet.frame_type
            self._frag_count = packet.frag_count
            self._frag_parts = []
        if not self._frag_parts and packet.frag_index != 0:
            # A previous fragment was never received; wait for retransmission.
            return
        self._frag_parts.append(packet.payload)
        if packet.frag_index + 1 >= packet.frag_count:
            payload = b"".join(self._frag_parts)
            self._push_frame(Frame(self._frag_type or packet.frame_type, payload))
            self._frag_parts = []
            self._frag_count = 0

    def _push_frame(self, frame: Frame) -> None:
        try:
            self._inbox.put_nowait(frame)
        except asyncio.QueueFull:
            logger.warning("LCHP UDP receive queue full; closing link %s", self.remote)
            asyncio.create_task(self.close())

    def _send_ack(self) -> None:
        bits = 0
        for seq in self._recv_buffer:
            offset = seq - self._recv_next
            if 0 <= offset < 64:
                bits |= 1 << offset
        packet = UdpPacket(
            conn_id=self.conn_id,
            flags=F_ACK,
            ack=self._recv_next,
            ack_bits=bits,
        )
        self.endpoint.send_packet(packet, self.addr)

    # -- sender ------------------------------------------------------------- #

    async def _send_fragment(
        self, frame_type: int, flags: int, frag_index: int, frag_count: int, payload: bytes
    ) -> None:
        deadline = time.monotonic() + 8.0
        while len(self._unacked) >= self._cwnd and not self._closed:
            self._window_event.clear()
            if time.monotonic() > deadline:
                raise ConnectionError("UDP send window stalled")
            try:
                await asyncio.wait_for(self._window_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
        if self._closed:
            raise ConnectionError("UDP link is closed")
        seq = self._send_seq
        self._send_seq = (self._send_seq + 1) & 0xFFFFFFFFFFFF
        packet = UdpPacket(
            conn_id=self.conn_id,
            seq=seq,
            flags=flags,
            frame_type=frame_type,
            frag_index=frag_index,
            frag_count=frag_count,
            payload=payload,
        )
        self._ensure_ticker()
        self._unacked[seq] = _Sent(packet, time.monotonic())
        self.endpoint.send_packet(packet, self.addr)

    def _retransmit(self, seq: int) -> None:
        sent = self._unacked.get(seq)
        if sent is None:
            return
        sent.retries += 1
        sent.sent_at = time.monotonic()
        self.endpoint.send_packet(sent.packet, self.addr)

    async def _tick_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(TICK)
                now = time.monotonic()
                expired = [seq for seq, sent in self._unacked.items() if now - sent.sent_at >= self._rto]
                if expired:
                    self._cwnd = max(8, self._cwnd // 2)
                    self._rto = min(MAX_RTO, self._rto * 1.5)
                    for seq in sorted(expired)[: self._cwnd]:
                        sent = self._unacked.get(seq)
                        if sent is not None and sent.retries >= MAX_RETRIES:
                            logger.info(
                                "LCHP UDP peer %s stopped acknowledging; closing link", self.remote
                            )
                            asyncio.create_task(self.close())
                            return
                        self._retransmit(seq)
                if not self._unacked:
                    self._window_event.set()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("LCHP UDP retransmit loop failed")


class UdpEndpoint(asyncio.DatagramProtocol):
    """One shared UDP socket for all LCHP peers on this node."""

    def __init__(self, on_new_link: Callable[[UdpLink], Any] | None = None) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self._source_counts: dict[str, int] = {}
        self._links: dict[int, UdpLink] = {}
        self._on_new_link = on_new_link
        self._pending_new: set[asyncio.Task] = set()
        self.port = 0

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]
        sock = transport.get_extra_info("socket")
        if sock is not None:
            self.port = int(sock.getsockname()[1])

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            packet = UdpPacket.decode(data)
        except ProtocolError:
            return
        link = self._links.get(packet.conn_id)
        if link is not None:
            link.feed_packet(packet, addr)
            return
        if packet.flags & F_ACK:
            return
        if packet.flags & F_RST:
            return
        # Only a handshake may create a link. Anything else is either for an
        # established link (handled above) or unauthenticated noise.
        if packet.frame_type != HELLO or not self._admit(addr[0]):
            return
        link = UdpLink(self, addr, packet.conn_id)
        self._links[packet.conn_id] = link
        self._track(addr[0])
        link.feed_packet(packet, addr)
        if self._on_new_link is not None:
            task = asyncio.create_task(self._dispatch_new(link), name="lchp-udp-accept")
            self._pending_new.add(task)
            task.add_done_callback(self._pending_new.discard)

    async def _dispatch_new(self, link: UdpLink) -> None:
        try:
            await self._on_new_link(link)  # type: ignore[misc]
        except Exception:
            logger.debug("LCHP UDP inbound handler failed", exc_info=True)
            await link.close()

    def error_received(self, exc: Exception) -> None:
        logger.debug("LCHP UDP socket error: %s", exc)

    def send_packet(self, packet: UdpPacket, addr: tuple[str, int]) -> None:
        if self.transport is None:
            return
        try:
            self.transport.sendto(packet.encode(), addr)
        except Exception:
            logger.debug("LCHP UDP send failed", exc_info=True)

    def new_link(self, addr: tuple[str, int], conn_id: int) -> UdpLink:
        link = UdpLink(self, addr, conn_id)
        self._links[conn_id] = link
        self._track(addr[0])
        return link

    def _admit(self, host: str) -> bool:
        if len(self._links) >= MAX_PREAUTH_LINKS:
            return False
        return self._source_counts.get(host, 0) < MAX_PREAUTH_PER_SOURCE

    def _track(self, host: str) -> None:
        self._source_counts[host] = self._source_counts.get(host, 0) + 1

    def _untrack(self, host: str) -> None:
        remaining = self._source_counts.get(host, 0) - 1
        if remaining > 0:
            self._source_counts[host] = remaining
        else:
            self._source_counts.pop(host, None)

    def remove(self, link: UdpLink) -> None:
        self._links.pop(link.conn_id, None)
        self._untrack(link.addr[0])

    async def close(self) -> None:
        for link in list(self._links.values()):
            await link.close()
        if self.transport is not None:
            self.transport.close()
            self.transport = None


class UdpListener:
    transport_name = "udp"

    def __init__(self, endpoint: UdpEndpoint) -> None:
        self.endpoint = endpoint
        self.port = endpoint.port

    async def close(self) -> None:
        await self.endpoint.close()


async def listen_udp(
    host: str,
    port: int,
    on_new_link: Callable[[UdpLink], Any],
) -> UdpListener:
    loop = asyncio.get_running_loop()
    endpoint = UdpEndpoint(on_new_link)
    await loop.create_datagram_endpoint(lambda: endpoint, local_addr=(host, port))
    return UdpListener(endpoint)


def new_connection_id() -> int:
    return int.from_bytes(os.urandom(8), "big")
