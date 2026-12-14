"""Pure-Python parser, extractor, and repacker for Fuzz/Smash FPD v2 archives.

FPD v2 layout (big-endian):
  0x00..0x04  magic       "FPD\x00"
  0x04..0x08  version     uint32_be (2)
  0x08..0x10  count       uint64_be
  0x10..0x18  header_size uint64_be (0x38 + len(dir_blob))
  0x18..0x38  reserved    32 zero bytes
  0x38..hdr   dir_blob    XOR-scrambled with 65536-byte keystream from index 0:
                            [count * 32 bytes]: (name_off, data_off, stored_size, uncomp_size) >QQQQ
                            [remaining bytes]:  zlib-compressed NUL-terminated UTF-8 name pool
  hdr..EOF    file data   Each entry at (header_size + data_off), length stored_size,
                          XOR-scrambled with keystream starting at index 0.
                          If uncomp_size > 0, the descrambled payload is zlib-compressed.
"""

from __future__ import annotations

import hashlib
import io
import struct
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Dict, Iterable, List, Optional, Tuple

FPD_MAGIC = b"FPD\x00"
FPD_HEADER_FIXED = 0x38
FPD_CRC_SEED = 0x73FBCBBE
DEFAULT_PACK_SALT = b"11f32b0d98cfe8395fe4deeb75fff578"


class SliceFile:
    """Seekable read-only window over a parent binary file (zero-copy sub-ZIP reader)."""

    def __init__(self, f: BinaryIO, start: int, size: int) -> None:
        self._f = f
        self._start = start
        self._size = size
        self._pos = 0

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self._pos = offset
        elif whence == io.SEEK_CUR:
            self._pos += offset
        elif whence == io.SEEK_END:
            self._pos = self._size + offset
        else:
            raise ValueError(f"Unsupported whence: {whence}")
        self._pos = max(0, min(self._pos, self._size))
        return self._pos

    def tell(self) -> int:
        return self._pos

    def read(self, n: int = -1) -> bytes:
        self._f.seek(self._start + self._pos)
        if n < 0 or self._pos + n > self._size:
            n = self._size - self._pos
        if n <= 0:
            return b""
        data = self._f.read(n)
        self._pos += len(data)
        return data


def locate_apk_entry_data_range(apk_path: Path, entry_name: str) -> Tuple[int, int]:
    """Return (file_offset, size) of an uncompressed (ZIP_STORED) entry inside an APK."""
    with zipfile.ZipFile(apk_path, "r") as zf:
        info = zf.getinfo(entry_name)
        if info.compress_type != zipfile.ZIP_STORED:
            raise ValueError(f"APK entry {entry_name!r} is compressed (type={info.compress_type}); expected STORED")
        header_offset = info.header_offset
        file_size = info.file_size
    with open(apk_path, "rb") as raw:
        raw.seek(header_offset)
        lh = raw.read(30)
        if lh[:4] != b"PK\x03\x04":
            raise ValueError(f"Invalid ZIP local header at {header_offset:#x}")
        fn_len, ex_len = struct.unpack("<HH", lh[26:30])
        data_start = header_offset + 30 + fn_len + ex_len
    return data_start, file_size


def _find_elf_section_offset(so_bytes: bytes, sec_name: bytes) -> Optional[Tuple[int, int]]:
    """Minimal ELF64 section header lookup returning (sh_offset, sh_size)."""
    if so_bytes[:4] != b"\x7fELF" or so_bytes[4] != 2:
        return None
    e_shoff = struct.unpack_from("<Q", so_bytes, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", so_bytes, 58)
    str_sh = e_shoff + e_shstrndx * e_shentsize
    str_off = struct.unpack_from("<Q", so_bytes, str_sh + 24)[0]
    for i in range(e_shnum):
        sh = e_shoff + i * e_shentsize
        sh_name = struct.unpack_from("<I", so_bytes, sh)[0]
        end = so_bytes.index(b"\x00", str_off + sh_name)
        name = so_bytes[str_off + sh_name : end]
        if name == sec_name:
            sh_offset, sh_size = struct.unpack_from("<QQ", so_bytes, sh + 24)
            return sh_offset, sh_size
    return None


def derive_scramble_table(so_bytes: bytes, salt: bytes = DEFAULT_PACK_SALT) -> bytes:
    """Derive the 65536-byte FPD XOR keystream from libnative-activity.so."""
    sec = _find_elf_section_offset(so_bytes, b".data")
    if sec is None:
        raise ValueError("Could not locate .data section in libnative-activity.so")
    data_off, data_size = sec
    if data_size < 0x10018:
        raise ValueError(f".data section too small ({data_size:#x}) for scramble table")
    tbl = bytearray(so_bytes[data_off + 0x18 : data_off + 0x10018])
    for i in range(0x1000):
        crc = zlib.crc32(struct.pack(">I", i), FPD_CRC_SEED) & 0xFFFFFFFF
        digest = hashlib.md5(salt + struct.pack(">I", crc)).digest()
        base = i * 16
        for j in range(16):
            tbl[base + j] ^= digest[j]
    return bytes(tbl)


def xor_scramble(data: bytes | bytearray, table: bytes, start_offset: int = 0) -> bytes:
    """XOR data with the 65536-byte cyclic scramble table (fast chunked implementation)."""
    n = len(data)
    if n == 0:
        return b""
    out = bytearray(n)
    tlen = len(table)
    pos = 0
    off = start_offset & 0xFFFF
    # Process in up-to-65536-byte chunks using int.from_bytes XOR for high speed in pure Python
    while pos < n:
        chunk_len = min(n - pos, tlen - off)
        d_int = int.from_bytes(data[pos : pos + chunk_len], "little")
        t_int = int.from_bytes(table[off : off + chunk_len], "little")
        out[pos : pos + chunk_len] = (d_int ^ t_int).to_bytes(chunk_len, "little")
        pos += chunk_len
        off = 0
    return bytes(out)


@dataclass
class FpdEntry:
    name: str
    data_off: int       # relative to header_size
    stored_size: int
    uncomp_size: int    # 0 if stored uncompressed


class FpdArchive:
    """Reader for an FPD v2 archive over any seekable binary stream."""

    def __init__(self, stream: BinaryIO, table: bytes) -> None:
        self.stream = stream
        self.table = table
        stream.seek(0)
        hdr = stream.read(FPD_HEADER_FIXED)
        if len(hdr) < FPD_HEADER_FIXED or hdr[:4] != FPD_MAGIC:
            raise ValueError(f"Invalid FPD header: {hdr[:16]!r}")
        self.version, self.count, self.header_size = struct.unpack_from(">IQQ", hdr, 4)
        dir_raw = stream.read(self.header_size - FPD_HEADER_FIXED)
        dir_dec = xor_scramble(dir_raw, table, 0)
        raw_entries = [
            struct.unpack_from(">QQQQ", dir_dec, i * 32) for i in range(self.count)
        ]
        name_blob = dir_dec[self.count * 32 :]
        names_raw = zlib.decompress(name_blob) if self.version > 1 else name_blob
        self.entries: List[FpdEntry] = []
        self.by_name: Dict[str, FpdEntry] = {}
        for name_off, data_off, stored_size, uncomp_size in raw_entries:
            end = names_raw.index(b"\x00", name_off)
            name = names_raw[name_off:end].decode("utf-8")
            entry = FpdEntry(name=name, data_off=data_off, stored_size=stored_size, uncomp_size=uncomp_size)
            self.entries.append(entry)
            self.by_name[name] = entry

    def read_raw_encrypted(self, entry: FpdEntry) -> bytes:
        self.stream.seek(self.header_size + entry.data_off)
        return self.stream.read(entry.stored_size)

    def read_bytes(self, name: str) -> bytes:
        entry = self.by_name[name]
        enc = self.read_raw_encrypted(entry)
        dec = xor_scramble(enc, self.table, 0)
        if entry.uncomp_size > 0:
            return zlib.decompress(dec)
        return dec

    def rebuild(
        self,
        dst_path: Path,
        replacements: Dict[str, bytes],
        *,
        compress_level: int = 6,
    ) -> Tuple[int, int]:
        """Write a rebuilt FPD v2 archive with selected entries replaced.

        Unmodified entries are copied verbatim (raw encrypted bytes) without re-decrypting.
        Returns (replaced_count, total_count).
        """
        new_entries: List[Tuple[str, bytes, int]] = []  # (name, encrypted_bytes, uncomp_size)
        replaced = 0

        # Pass 1: build name table and entry descriptors
        name_buf = bytearray()
        name_offsets: List[int] = []
        for entry in self.entries:
            name_offsets.append(len(name_buf))
            name_buf.extend(entry.name.encode("utf-8"))
            name_buf.append(0)
        # Keep trailing NUL if needed
        name_blob_comp = zlib.compress(bytes(name_buf), level=compress_level) if self.version > 1 else bytes(name_buf)
        header_size = FPD_HEADER_FIXED + len(self.entries) * 32 + len(name_blob_comp)

        # Prepare payload lengths & offsets
        entry_meta: List[Tuple[int, int, int, int]] = []
        prepared_replacements: Dict[str, Tuple[bytes, int]] = {}
        cur_data_off = 0
        for idx, entry in enumerate(self.entries):
            if entry.name in replacements:
                plain = replacements[entry.name]
                if entry.uncomp_size > 0:
                    comp = zlib.compress(plain, level=compress_level)
                    enc = xor_scramble(comp, self.table, 0)
                    usz = len(plain)
                else:
                    enc = xor_scramble(plain, self.table, 0)
                    usz = 0
                prepared_replacements[entry.name] = (enc, usz)
                csz = len(enc)
                replaced += 1
            else:
                csz = entry.stored_size
                usz = entry.uncomp_size
            entry_meta.append((name_offsets[idx], cur_data_off, csz, usz))
            cur_data_off += csz

        dir_plain = bytearray(len(self.entries) * 32 + len(name_blob_comp))
        for idx, meta in enumerate(entry_meta):
            struct.pack_into(">QQQQ", dir_plain, idx * 32, *meta)
        dir_plain[len(self.entries) * 32 :] = name_blob_comp
        dir_enc = xor_scramble(dir_plain, self.table, 0)

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        with open(dst_path, "wb") as out:
            hdr = bytearray(FPD_HEADER_FIXED)
            hdr[0:4] = FPD_MAGIC
            struct.pack_into(">IQQ", hdr, 4, self.version, len(self.entries), header_size)
            out.write(hdr)
            out.write(dir_enc)
            for entry in self.entries:
                if entry.name in prepared_replacements:
                    out.write(prepared_replacements[entry.name][0])
                else:
                    # Stream-copy in 4 MiB chunks to support multi-GB pack00d.bin
                    self.stream.seek(self.header_size + entry.data_off)
                    rem = entry.stored_size
                    while rem > 0:
                        chunk = self.stream.read(min(rem, 4 * 1024 * 1024))
                        if not chunk:
                            raise EOFError(f"Unexpected EOF copying {entry.name}")
                        out.write(chunk)
                        rem -= len(chunk)
        return replaced, len(self.entries)
