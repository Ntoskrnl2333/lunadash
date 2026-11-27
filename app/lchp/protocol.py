"""LCHP v1 wire format: TCP frames, UDP datagrams, frame types and CRC.

The application frame is deliberately transport-neutral: ``type + flags +
payload``. TCP wraps it in a length/CRC envelope; UDP wraps it in a fixed header
with sequence numbers, SACK data and optional fragmentation metadata. The mux
above the carrier only ever sees :class:`Frame` objects.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any

from .crc32c import crc32c

MAGIC = 0x4C43  # "LC"
VERSION = 1
DEFAULT_PORT = 17890
MAX_FRAME_SIZE = 64 * 1024
MAX_UDP_DATAGRAM = 1200
UDP_HEADER = struct.Struct(">HBBQ6s6sQBBBBHI")
TCP_LENGTH = struct.Struct(">I")
CRC = struct.Struct(">I")

# Handshake / connection frames.
HELLO = 0x01
AUTH = 0x02
READY = 0x03
REJECT = 0x04
DUPLICATE = 0x05

# Multiplexed stream frames.
OPEN = 0x10
OPEN_ACK = 0x11
OPEN_ERR = 0x12
DATA = 0x13
WINDOW = 0x14
FIN = 0x15
RST = 0x16
PING = 0x17
PONG = 0x18
GOAWAY = 0x19
REVERSE_DIAL = 0x1A

# UDP packet flags.
F_SYN = 0x01
F_ACK = 0x02
F_DATA = 0x04
F_FIN = 0x08
F_RST = 0x10
F_FEC = 0x20
F_FRAG = 0x40
F_ENCRYPTED = 0x80

# A UDP packet carries at most this much application-frame payload.
UDP_MAX_PAYLOAD = MAX_UDP_DATAGRAM - UDP_HEADER.size
UDP_FRAGMENT_SIZE = UDP_MAX_PAYLOAD
MAX_UDP_WINDOW = 128


class ProtocolError(Exception):
    """Malformed or unauthenticated protocol data; close the link."""


@dataclass(slots=True)
class Frame:
    type: int
    payload: bytes = b""
    flags: int = 0

    def json(self) -> Any:
        try:
            return json.loads(self.payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError("frame payload is not valid JSON") from exc


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def encode_tcp_frame(frame: Frame) -> bytes:
    body = bytes((frame.type & 0xFF, frame.flags & 0xFF)) + frame.payload
    if len(body) + CRC.size > MAX_FRAME_SIZE:
        raise ProtocolError("frame exceeds LCHP maximum size")
    crc = crc32c(body)
    return TCP_LENGTH.pack(len(body) + CRC.size) + body + CRC.pack(crc)


class TcpFrameDecoder:
    """Incremental TCP frame decoder with a bounded buffer."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[Frame]:
        self._buffer.extend(data)
        frames: list[Frame] = []
        while len(self._buffer) >= TCP_LENGTH.size:
            length = TCP_LENGTH.unpack_from(self._buffer, 0)[0]
            if length < 2 + CRC.size or length > MAX_FRAME_SIZE:
                raise ProtocolError("invalid TCP frame length")
            total = TCP_LENGTH.size + length
            if len(self._buffer) < total:
                break
            raw = bytes(self._buffer[:total])
            del self._buffer[:total]
            body = raw[TCP_LENGTH.size : TCP_LENGTH.size + length - CRC.size]
            expected = CRC.unpack_from(raw, TCP_LENGTH.size + length - CRC.size)[0]
            if crc32c(body) != expected:
                raise ProtocolError("TCP frame CRC mismatch")
            frames.append(Frame(body[0], body[2:], body[1]))
        return frames


@dataclass(slots=True)
class UdpPacket:
    conn_id: int
    seq: int = 0
    ack: int = 0
    ack_bits: int = 0
    flags: int = 0
    frame_type: int = 0
    frag_index: int = 0
    frag_count: int = 1
    payload: bytes = b""
    version: int = VERSION

    def encode(self) -> bytes:
        if len(self.payload) > UDP_MAX_PAYLOAD:
            raise ProtocolError("UDP fragment too large")
        body = UDP_HEADER.pack(
            MAGIC,
            self.version,
            self.flags & 0xFF,
            self.conn_id & 0xFFFFFFFFFFFFFFFF,
            (self.seq & 0xFFFFFFFFFFFF).to_bytes(6, "big"),
            (self.ack & 0xFFFFFFFFFFFF).to_bytes(6, "big"),
            self.ack_bits & 0xFFFFFFFFFFFFFFFF,
            self.frame_type & 0xFF,
            self.frag_index & 0xFF,
            self.frag_count & 0xFF,
            0,
            len(self.payload),
            0,
        )
        body += self.payload
        return body + CRC.pack(crc32c(body))

    @classmethod
    def decode(cls, data: bytes) -> "UdpPacket":
        if len(data) < UDP_HEADER.size + CRC.size:
            raise ProtocolError("short UDP packet")
        body = data[:-CRC.size]
        expected = CRC.unpack_from(data, len(data) - CRC.size)[0]
        if crc32c(body) != expected:
            raise ProtocolError("UDP packet CRC mismatch")
        (
            magic,
            version,
            flags,
            conn_id,
            seq_raw,
            ack_raw,
            ack_bits,
            frame_type,
            frag_index,
            frag_count,
            _reserved,
            payload_len,
            _crc_placeholder,
        ) = UDP_HEADER.unpack(body[: UDP_HEADER.size])
        if magic != MAGIC or version != VERSION:
            raise ProtocolError("bad UDP magic/version")
        if payload_len > UDP_MAX_PAYLOAD or UDP_HEADER.size + payload_len != len(body):
            raise ProtocolError("bad UDP payload length")
        return cls(
            conn_id=conn_id,
            seq=int.from_bytes(seq_raw, "big"),
            ack=int.from_bytes(ack_raw, "big"),
            ack_bits=ack_bits,
            flags=flags,
            frame_type=frame_type,
            frag_index=frag_index,
            frag_count=max(1, frag_count),
            payload=body[UDP_HEADER.size : UDP_HEADER.size + payload_len],
            version=version,
        )


def split_udp_payload(payload: bytes) -> list[bytes]:
    if not payload:
        return [b""]
    return [payload[i : i + UDP_FRAGMENT_SIZE] for i in range(0, len(payload), UDP_FRAGMENT_SIZE)]


def stream_payload(stream_id: int, data: bytes) -> bytes:
    return struct.pack(">I", stream_id & 0xFFFFFFFF) + data


def parse_stream_payload(payload: bytes) -> tuple[int, bytes]:
    if len(payload) < 4:
        raise ProtocolError("stream frame too short")
    return struct.unpack_from(">I", payload, 0)[0], payload[4:]


def window_payload(stream_id: int, credit: int) -> bytes:
    return struct.pack(">II", stream_id & 0xFFFFFFFF, max(0, int(credit)) & 0xFFFFFFFF)


def parse_window_payload(payload: bytes) -> tuple[int, int]:
    if len(payload) < 8:
        raise ProtocolError("window frame too short")
    return struct.unpack_from(">II", payload, 0)
