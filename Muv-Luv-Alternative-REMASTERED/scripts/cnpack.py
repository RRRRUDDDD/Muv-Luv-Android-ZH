"""Pure-Python unpacker and decryptor for MUV-LUV Alternative 1.8 PC Chinese patch (`cnpack`).

Archive format (reverse-engineered from `rugpHook.dll`):
  Header (40 bytes, little-endian):
    0x00  uint32  magic     0x21857507
    0x04  uint64  off_base  offset of Double-Array Trie base[] (int16[])
    0x0C  uint32  sz_base   byte length of base[] and check[]
    0x10  uint64  off_check offset of Double-Array Trie check[] (int16[])
    0x18  uint64  off_tbl   offset of 16-byte entry descriptors
    0x20  uint32  sz_tbl    byte length of entry table

  For a filename `name` (UTF-8 + NUL):
    h = djb2_zero(name.encode('utf-8') + b'\\x00')   # h = (h * 33 + b) & 0xffffffff
    entry[idx] = (off_lo ^ h, off_hi, sz_lo ^ (h << 2), sz_hi ^ (h >> 30))
    payload decryption (in-place, backwards):
      for i in range(sz - 1, 0, -1):
          buf[i] ^= buf[i - 1] ^ key4[i & 3]
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Dict, List

CNPACK_MAGIC = 0x21857507
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _djb2_zero(data: bytes) -> int:
    h = 0
    for b in data:
        h = (h * 33 + b) & 0xFFFFFFFF
    return h


def _djb2_h2(data: bytes) -> int:
    """Second 32-bit hash stored in `txt\\NN.tbl` (djb2_zero over bytes[4:])."""
    return _djb2_zero(data[4:]) if len(data) > 4 else 0


class CnPack:
    """Reader for MUV-LUV / Alternative PC patch `cnpack` archive."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._data = self.path.read_bytes()
        magic, off1, sz1, off2, off3, sz3 = struct.unpack_from("<IQIQQI", self._data, 0)
        if magic != CNPACK_MAGIC:
            raise ValueError(f"Invalid cnpack magic: {magic:#x} (expected {CNPACK_MAGIC:#x})")
        self._off_tbl = off3
        n_nodes = sz1 // 2
        base = struct.unpack_from(f"<{n_nodes}h", self._data, off1)
        check = struct.unpack_from(f"<{n_nodes}h", self._data, off2)

        self.index: Dict[str, int] = {}
        self._walk_trie(base, check, n_nodes, 0, 0, bytearray())

    def _walk_trie(
        self,
        base: tuple,
        check: tuple,
        n_nodes: int,
        state: int,
        prev_b: int,
        path: bytearray,
    ) -> None:
        b = prev_b + base[state]
        for c in range(256):
            ns = b + c
            if 0 <= ns < n_nodes and check[ns] == state:
                if c == 0:
                    name = bytes(path).decode("utf-8", "replace")
                    if name:
                        self.index[name] = base[ns]
                else:
                    path.append(c)
                    self._walk_trie(base, check, n_nodes, ns, b, path)
                    path.pop()

    def list_files(self) -> List[str]:
        return sorted(self.index.keys())

    def read_bytes(self, name: str) -> bytes:
        idx = self.index[name]
        h = _djb2_zero(name.encode("utf-8") + b"\x00")
        e0, _e1, e2, _e3 = struct.unpack_from("<IIII", self._data, self._off_tbl + idx * 16)
        off = e0 ^ h
        sz = e2 ^ ((h << 2) & 0xFFFFFFFF)
        buf = bytearray(self._data[off : off + sz])
        k4 = struct.pack("<I", h)
        for i in range(sz - 1, 0, -1):
            buf[i] ^= buf[i - 1] ^ k4[i & 3]
        return bytes(buf)

    def read_text(self, name: str, encoding: str = "gb18030") -> str:
        return self.read_bytes(name).decode(encoding, errors="replace")

    def read_lines_crlf(self, name: str, encoding: str = "gb18030") -> List[str]:
        """Split strictly on CRLF and strip stray ASCII control chars (e.g. \\n, \\r, \\x1c)."""
        raw = self.read_bytes(name)
        parts = raw.split(b"\r\n")
        if parts and parts[-1] == b"":
            parts = parts[:-1]
        return [
            _CTRL_CHAR_RE.sub("", p.decode(encoding, errors="replace"))
            for p in parts
        ]

    def read_script_texts(self) -> Dict[int, List[str]]:
        """Return {script_num: [lines]} for all `txt\\NN.txt` files."""
        out: Dict[int, List[str]] = {}
        for name in self.index:
            if name.startswith("txt\\") and name.endswith(".txt"):
                stem = name[4:-4]
                if stem.isdigit():
                    out[int(stem)] = self.read_lines_crlf(name)
        return out

    def read_names(self) -> List[str]:
        return [l for l in self.read_text("txt\\names.txt").splitlines() if l.strip()]

    def read_selections(self) -> List[str]:
        return [l for l in self.read_text("txt\\sels.txt").splitlines() if l.strip()]
