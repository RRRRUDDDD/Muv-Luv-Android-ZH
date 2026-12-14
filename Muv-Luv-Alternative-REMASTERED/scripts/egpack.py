"""Pure-Python parser and lossless serializer for Fuzz/Smash EPK\\x00 (.egpack) localization tables."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import List, Tuple

EPK_MAGIC = b"EPK\x00"

# Known 4-byte field key hashes observed in Muv-Luv / Alternative REMASTERED localized .egpack files
KEY_ID = bytes.fromhex("506739bf")
KEY_JP = bytes.fromhex("eee0ce8e")
KEY_EN = bytes.fromhex("42c159f3")


@dataclass
class EgPackFile:
    header_flags: bytes                  # bytes 4..8 (usually b"\x03\x02@\x00")
    key_pool: bytes                      # bytes 16..marker (NUL-separated language keys)
    array_marker: bytes                  # usually b"\x1a\x00"
    rows: List[List[Tuple[bytes, str]]]  # each row is ordered list of (4-byte key_hash, utf8 string)
    tail: bytes                          # trailing closing tags (e.g. b"\x85\x85")
    inline_array_tag: bool = False       # True when count <= 15 is encoded as 0xC0 | count

    def get_field(self, row_idx: int, key_hash: bytes) -> str:
        for k, v in self.rows[row_idx]:
            if k == key_hash:
                return v
        return ""

    def set_field(self, row_idx: int, key_hash: bytes, value: str) -> bool:
        row = self.rows[row_idx]
        for i, (k, _v) in enumerate(row):
            if k == key_hash:
                row[i] = (k, value)
                return True
        return False

    def to_bytes(self) -> bytes:
        body = bytearray()
        body.extend(self.key_pool)
        body.extend(self.array_marker)
        n = len(self.rows)
        if self.inline_array_tag and n <= 0x0F:
            body.append(0xC0 | n)
        elif n <= 0xFF:
            body.append(0xA7)
            body.append(n)
        elif n <= 0xFFFF:
            body.append(0xA8)
            body.extend(struct.pack("<H", n))
        else:
            body.append(0xA9)
            body.extend(struct.pack("<I", n))
        for row in self.rows:
            body.append(0xDB)
            for k, v in row:
                body.append(0x87)
                body.extend(k)
                body.append(0xA6)
                body.extend(v.encode("utf-8"))
                body.append(0)
            body.append(0x85)
        body.extend(self.tail)
        total_size = 16 + len(body)
        hdr = EPK_MAGIC + self.header_flags + struct.pack("<Q", total_size)
        return hdr + bytes(body)


def parse_egpack(data: bytes) -> EgPackFile:
    if len(data) < 18 or data[:4] != EPK_MAGIC:
        raise ValueError(f"Not an EPK\\x00 file: {data[:8]!r}")
    header_flags = data[4:8]
    total_size = struct.unpack_from("<Q", data, 8)[0]
    if total_size != len(data):
        raise ValueError(f"EPK size mismatch: header={total_size}, actual={len(data)}")

    marker_pos = data.index(b"\x1a\x00", 16)
    key_pool = data[16:marker_pos]
    array_marker = data[marker_pos : marker_pos + 2]
    pos = marker_pos + 2

    tag = data[pos]
    pos += 1
    inline_tag = False
    if 0xC0 <= tag <= 0xCF:
        count = tag & 0x0F
        inline_tag = True
    elif tag == 0xA7:
        count = data[pos]
        pos += 1
    elif tag == 0xA8:
        count = struct.unpack_from("<H", data, pos)[0]
        pos += 2
    elif tag == 0xA9:
        count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
    else:
        raise ValueError(f"Unexpected array tag {tag:#x} at {pos - 1}")

    rows: List[List[Tuple[bytes, str]]] = []
    for _ in range(count):
        if data[pos] != 0xDB:
            raise ValueError(f"Expected dict start 0xDB at {pos}, got {data[pos]:#x}")
        pos += 1
        row: List[Tuple[bytes, str]] = []
        while data[pos] != 0x85:
            if data[pos] != 0x87:
                raise ValueError(f"Expected key tag 0x87 at {pos}, got {data[pos]:#x}")
            pos += 1
            kh = data[pos : pos + 4]
            pos += 4
            if data[pos] != 0xA6:
                raise ValueError(f"Expected str tag 0xA6 at {pos}, got {data[pos]:#x}")
            pos += 1
            end = data.index(b"\x00", pos)
            val = data[pos:end].decode("utf-8")
            pos = end + 1
            row.append((kh, val))
        pos += 1  # consume 0x85
        rows.append(row)

    tail = data[pos:]
    return EgPackFile(
        header_flags=header_flags,
        key_pool=key_pool,
        array_marker=array_marker,
        rows=rows,
        tail=tail,
        inline_array_tag=inline_tag,
    )
