"""CRC32C (Castagnoli) for LCHP frame integrity.

A small table-driven implementation avoids pulling in a compiled dependency just
for the eight bytes of framing overhead. Both peers use the reflected polynomial
0x82F63B78 (CRC-32C / iSCSI).
"""

from __future__ import annotations

_POLY = 0x82F63B78
_TABLE: list[int] = []


def _build_table() -> None:
    for value in range(256):
        crc = value
        for _ in range(8):
            crc = (crc >> 1) ^ _POLY if crc & 1 else crc >> 1
        _TABLE.append(crc & 0xFFFFFFFF)


_build_table()


def crc32c(data: bytes, crc: int = 0) -> int:
    """Return the CRC32C of *data*, optionally continuing from *crc*."""
    value = (crc ^ 0xFFFFFFFF) & 0xFFFFFFFF
    for byte in data:
        value = _TABLE[(value ^ byte) & 0xFF] ^ (value >> 8)
    return (value ^ 0xFFFFFFFF) & 0xFFFFFFFF
