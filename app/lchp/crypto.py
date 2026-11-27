"""LCHP authentication and optional payload encryption.

Handshake messages are authenticated with a peer PSK using HMAC-SHA256.  The
same transcript is fed to HKDF-SHA256 to derive two AES-256-GCM keys.  After
READY every multiplexed frame payload is sealed; the frame type stays visible so
the receiver can associate the correct replay sequence and AAD.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import struct
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

from .protocol import ProtocolError

_AUTH_LABEL = b"LCHP1-AUTH\x00"
_KEY_LABEL = b"LCHP1-KEYS"
_SEQ = struct.Struct(">Q")


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def handshake_transcript(hello_a: dict[str, Any], hello_b: dict[str, Any]) -> bytes:
    """Return an order-independent transcript for the two HELLO payloads."""
    items = sorted((hello_a, hello_b), key=lambda h: str(h.get("node_id", "")))
    body = b"\x00".join(canonical_json(item) for item in items)
    return hashlib.sha256(b"LCHP1-HELLO\x00" + body).digest()


def auth_proof(psk: bytes, transcript: bytes, node_id: str) -> bytes:
    return hmac.new(psk, _AUTH_LABEL + transcript + node_id.encode("utf-8"), hashlib.sha256).digest()


def verify_proof(psk: bytes, transcript: bytes, node_id: str, proof: bytes) -> bool:
    expected = auth_proof(psk, transcript, node_id)
    return hmac.compare_digest(expected, proof)


def session_id(transcript: bytes, hello_a: dict[str, Any], hello_b: dict[str, Any]) -> str:
    nonces = "|".join(
        sorted(str(h.get("nonce", "")) for h in (hello_a, hello_b))
    ).encode("ascii")
    return hashlib.sha256(b"LCHP1-READY\x00" + transcript + nonces).hexdigest()[:32]


@dataclass(slots=True)
class SessionKeys:
    a_to_b: bytes
    b_to_a: bytes


def derive_keys(psk: bytes, transcript: bytes) -> SessionKeys:
    material = HKDF(
        algorithm=hashes.SHA256(),
        length=64,
        salt=transcript,
        info=_KEY_LABEL,
    ).derive(psk)
    return SessionKeys(material[:32], material[32:])


class ReplayWindow:
    """64-bit sliding replay window for one direction."""

    def __init__(self) -> None:
        self._max = -1
        self._bits = 0

    def check_and_mark(self, sequence: int) -> bool:
        if sequence < 0:
            return False
        if sequence > self._max:
            shift = sequence - self._max
            if shift >= 64:
                self._bits = 0
            else:
                self._bits = ((self._bits << shift) | 1) & 0xFFFFFFFFFFFFFFFF
            self._max = sequence
            return True
        offset = self._max - sequence
        if offset >= 64:
            return False
        mask = 1 << offset
        if self._bits & mask:
            return False
        self._bits |= mask
        return True


class FrameCipher:
    """Seals/opens frame payloads for one direction."""

    def __init__(self, key: bytes, direction: int) -> None:
        if len(key) != 32:
            raise ValueError("LCHP AES-256-GCM key must be 32 bytes")
        self._aead = AESGCM(key)
        self._direction = direction & 0xFF
        self._send_seq = 0
        self._replay = ReplayWindow()

    def seal(self, frame_type: int, payload: bytes) -> bytes:
        seq = self._send_seq
        self._send_seq = (self._send_seq + 1) & 0xFFFFFFFFFFFFFFFF
        nonce = self._nonce(seq)
        aad = self._aad(frame_type, seq)
        ciphertext = self._aead.encrypt(nonce, payload, aad)
        return _SEQ.pack(seq) + ciphertext

    def open(self, frame_type: int, body: bytes) -> bytes:
        if len(body) < _SEQ.size + 16:
            raise ProtocolError("encrypted frame too short")
        (seq,) = _SEQ.unpack_from(body, 0)
        if not self._replay.check_and_mark(seq):
            raise ProtocolError("replayed LCHP frame")
        try:
            return self._aead.decrypt(self._nonce(seq), body[_SEQ.size :], self._aad(frame_type, seq))
        except Exception as exc:  # cryptography raises InvalidTag
            raise ProtocolError("LCHP payload authentication failed") from exc

    def _nonce(self, seq: int) -> bytes:
        return bytes((self._direction, 0, 0, 0)) + struct.pack(">Q", seq)

    def _aad(self, frame_type: int, seq: int) -> bytes:
        return b"LCHP1\x00" + bytes((self._direction, frame_type & 0xFF)) + struct.pack(">Q", seq)


def make_nonce() -> str:
    return os.urandom(16).hex()
