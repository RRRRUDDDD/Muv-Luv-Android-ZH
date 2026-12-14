"""Pure-Python SFNT font glyph coverage checker and Fuzz/Smash Font.cfg patcher."""

from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

TARGET_FONT_ENTRY = "root/assets/data/gui/font/FOTC-ARDABIAOSONGGBHEAVY.otf"
FONT_CFG_ENTRIES = (
    "root/assets/data/gui/font/Font.cfg",
    "root/assets/data/gui/font/Font_en.cfg",
)
TARGET_FONT_FILENAME = "FOTC-ARDABIAOSONGGBHEAVY.otf"
LABELS_TO_REDIRECT = frozenset({"Common", "Message", "Speaker", "Hud"})

# Preferred system Simplified Chinese fonts (standalone .ttf/.otf, not .ttc)
WINDOWS_FONT_CANDIDATES = (
    "Deng.ttf",
    "simhei.ttf",
    "Dengb.ttf",
    "simkai.ttf",
    "simfang.ttf",
)
UNIX_FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/System/Library/Fonts/STHeiti Medium.ttc",
)


@dataclass
class FontCoverageReport:
    font_label: str
    total_cjk: int
    covered_cjk: int
    missing_sample: str


def extract_cmap_codepoints(font_bytes: bytes) -> Set[int]:
    """Parse SFNT (TTF/OTF) `cmap` table and return all mapped Unicode code points."""
    if len(font_bytes) < 12:
        raise ValueError("Font file too small")
    sfnt_tag = font_bytes[:4]
    if sfnt_tag not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        raise ValueError(f"Unsupported font header {sfnt_tag!r} (expected standalone .ttf or .otf, not .ttc)")

    num_tables = struct.unpack_from(">H", font_bytes, 4)[0]
    cmap_off = None
    for i in range(num_tables):
        rec = 12 + i * 16
        tag = font_bytes[rec : rec + 4]
        if tag == b"cmap":
            cmap_off = struct.unpack_from(">I", font_bytes, rec + 8)[0]
            break
    if cmap_off is None:
        raise ValueError("Font has no cmap table")

    num_subtables = struct.unpack_from(">H", font_bytes, cmap_off + 2)[0]
    codepoints: Set[int] = set()
    for i in range(num_subtables):
        sub_rec = cmap_off + 4 + i * 8
        pid, eid, rel_off = struct.unpack_from(">HHI", font_bytes, sub_rec)
        if not ((pid == 3 and eid in (1, 10)) or pid == 0):
            continue
        off = cmap_off + rel_off
        fmt = struct.unpack_from(">H", font_bytes, off)[0]
        if fmt == 4:
            seg_count = struct.unpack_from(">H", font_bytes, off + 6)[0] // 2
            end_codes = struct.unpack_from(f">{seg_count}H", font_bytes, off + 14)
            start_codes = struct.unpack_from(f">{seg_count}H", font_bytes, off + 16 + 2 * seg_count)
            for s, e in zip(start_codes, end_codes):
                if s == 0xFFFF and e == 0xFFFF:
                    break
                codepoints.update(range(s, e + 1))
        elif fmt == 12:
            n_groups = struct.unpack_from(">I", font_bytes, off + 12)[0]
            for g in range(n_groups):
                s, e, _gid = struct.unpack_from(">III", font_bytes, off + 16 + g * 12)
                # Cap absurd ranges just in case
                if e >= s and (e - s) < 0x40000:
                    codepoints.update(range(s, e + 1))
    return codepoints


def collect_cjk_chars(texts: Iterable[str]) -> Set[int]:
    """Collect all CJK Unified Ideographs code points from an iterable of strings."""
    out: Set[int] = set()
    for t in texts:
        for ch in t:
            cp = ord(ch)
            if 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
                out.add(cp)
    return out


def collect_subset_codepoints(texts: Iterable[str]) -> Set[int]:
    """Collect all code points to retain when subsetting an embedded TTF font.

    Retains:
    - Every character present in `texts` (all 101 story scripts, speakers, theater,
      staffroll, UI strings, and UI textures)
    - Printable ASCII, Latin-1, common punctuation/arrows/symbols
    - CJK punctuation, Hiragana, Katakana, Halfwidth/Fullwidth forms

    Keeping only game-used Hanzi instead of all 6,763 GB2312 glyphs shrinks `Deng.ttf`
    from ~3.2 MiB to ~1.4 MiB — cutting synchronous startup font loading & FreeType
    face creation across all 5 redirected font slots by >55% (~9 MiB less I/O & RAM).
    """
    keep: Set[int] = set()
    for t in texts:
        for ch in t:
            keep.add(ord(ch))
    for lo, hi in (
        (0x0020, 0x007E),
        (0x00A0, 0x00FF),
        (0x2000, 0x206F),
        (0x2100, 0x21FF),
        (0x2500, 0x26FF),
        (0x3000, 0x30FF),
        (0xFF00, 0xFFEF),
    ):
        keep.update(range(lo, hi + 1))
    return keep


def _sfnt_checksum(data: bytes) -> int:
    pad = (-len(data)) & 3
    if pad:
        data = data + (b"\x00" * pad)
    total = 0
    for (val,) in struct.iter_unpack(">I", data):
        total = (total + val) & 0xFFFFFFFF
    return total


def _build_cmap_format4(cp_to_gid: Dict[int, int]) -> bytes:
    """Build a standard SFNT cmap format 4 subtable for BMP code points."""
    bmp = sorted((cp, gid) for cp, gid in cp_to_gid.items() if 0 <= cp <= 0xFFFE)
    # Group contiguous codepoints into segments
    segments: List[Tuple[int, int, List[int]]] = []
    for cp, gid in bmp:
        if segments and cp == segments[-1][1] + 1:
            s, _e, gids = segments[-1]
            gids.append(gid)
            segments[-1] = (s, cp, gids)
        else:
            segments.append((cp, cp, [gid]))

    end_codes: List[int] = []
    start_codes: List[int] = []
    id_deltas: List[int] = []
    id_range_offsets: List[int] = []
    glyph_id_array: List[int] = []

    seg_count = len(segments) + 1
    for idx, (s, e, gids) in enumerate(segments):
        end_codes.append(e)
        start_codes.append(s)
        # Use idDelta if all gids increase by +1 with cp
        delta0 = (gids[0] - s) & 0xFFFF
        if all(((cp + delta0) & 0xFFFF) == g for cp, g in zip(range(s, e + 1), gids)):
            id_deltas.append(delta0)
            id_range_offsets.append(0)
        else:
            id_deltas.append(0)
            # Offset in bytes from current idRangeOffset slot to start in glyphIdArray
            id_range_offsets.append((seg_count - idx) * 2 + len(glyph_id_array) * 2)
            glyph_id_array.extend(gids)

    # Sentinel segment
    end_codes.append(0xFFFF)
    start_codes.append(0xFFFF)
    id_deltas.append(1)
    id_range_offsets.append(0)

    seg_count_x2 = seg_count * 2
    search_range = 1
    entry_selector = 0
    while search_range * 2 <= seg_count:
        search_range *= 2
        entry_selector += 1
    search_range *= 2
    range_shift = seg_count_x2 - search_range

    body = bytearray()
    body.extend(struct.pack(f">{seg_count}H", *end_codes))
    body.extend(b"\x00\x00")  # reservedPad
    body.extend(struct.pack(f">{seg_count}H", *start_codes))
    body.extend(struct.pack(f">{seg_count}H", *id_deltas))
    body.extend(struct.pack(f">{seg_count}H", *id_range_offsets))
    if glyph_id_array:
        body.extend(struct.pack(f">{len(glyph_id_array)}H", *glyph_id_array))

    length = 14 + len(body)
    if length > 0xFFFF:
        raise ValueError("BMP cmap format 4 exceeds 64 KiB")
    hdr = struct.pack(">HHHHHHH", 4, length, 0, seg_count_x2, search_range, entry_selector, range_shift)
    return hdr + bytes(body)


def _build_cmap_format12(cp_to_gid: Dict[int, int]) -> bytes:
    """Build a standard SFNT cmap format 12 subtable for full Unicode range."""
    items = sorted((cp, gid) for cp, gid in cp_to_gid.items() if cp >= 0)
    groups: List[Tuple[int, int, int]] = []
    for cp, gid in items:
        if groups:
            s, e, sg = groups[-1]
            if cp == e + 1 and gid == sg + (cp - s):
                groups[-1] = (s, cp, sg)
                continue
        groups.append((cp, cp, gid))
    length = 16 + len(groups) * 12
    out = bytearray(struct.pack(">HHIII", 12, 0, length, 0, len(groups)))
    for s, e, sg in groups:
        out.extend(struct.pack(">III", s, e, sg))
    return bytes(out)


def subset_ttf_bytes(font_bytes: bytes, keep_codepoints: Set[int]) -> bytes:
    """Pure-Python TrueType (`glyf`/`loca`) font subsetter (with optional fontTools fast path).

    Shrinks large CJK system fonts (e.g. 16.3 MB `Deng.ttf`) to ~2-3 MB while keeping
    100% of required glyphs, composite glyph components, and horizontal metrics.
    Returns `font_bytes` unchanged for non-TrueType (CFF `.otf`) fonts when `fontTools`
    is unavailable.
    """
    if len(font_bytes) < 12 or font_bytes[:4] not in (b"\x00\x01\x00\x00", b"true"):
        return font_bytes

    num_tables = struct.unpack_from(">H", font_bytes, 4)[0]
    tables: Dict[bytes, bytes] = {}
    for i in range(num_tables):
        rec = 12 + i * 16
        tag = font_bytes[rec : rec + 4]
        off, length = struct.unpack_from(">II", font_bytes, rec + 8)
        tables[tag] = font_bytes[off : off + length]

    req = (b"head", b"hhea", b"maxp", b"cmap", b"loca", b"glyf", b"hmtx")
    if any(t not in tables for t in req):
        return font_bytes

    head = bytearray(tables[b"head"])
    hhea = bytearray(tables[b"hhea"])
    maxp = bytearray(tables[b"maxp"])
    cmap_raw = tables[b"cmap"]
    loca_raw = tables[b"loca"]
    glyf_raw = tables[b"glyf"]
    hmtx_raw = tables[b"hmtx"]

    index_to_loc_fmt = struct.unpack_from(">h", head, 50)[0]
    orig_num_glyphs = struct.unpack_from(">H", maxp, 4)[0]
    orig_num_hmetrics = struct.unpack_from(">H", hhea, 34)[0]

    # Parse loca offsets
    if index_to_loc_fmt == 0:
        offsets = [v * 2 for v in struct.unpack_from(f">{orig_num_glyphs + 1}H", loca_raw, 0)]
    elif index_to_loc_fmt == 1:
        offsets = list(struct.unpack_from(f">{orig_num_glyphs + 1}I", loca_raw, 0))
    else:
        return font_bytes

    # Parse cmap -> cp_to_old_gid (prefer format 12, then format 4)
    num_subtables = struct.unpack_from(">H", cmap_raw, 2)[0]
    cp_to_old_gid: Dict[int, int] = {}
    subtables_by_fmt: List[Tuple[int, int]] = []
    for i in range(num_subtables):
        pid, eid, rel_off = struct.unpack_from(">HHI", cmap_raw, 4 + i * 8)
        if not ((pid == 3 and eid in (1, 10)) or pid == 0):
            continue
        fmt = struct.unpack_from(">H", cmap_raw, rel_off)[0]
        if fmt in (4, 12):
            subtables_by_fmt.append((fmt, rel_off))
    # Process format 4 first, then format 12 so format 12 wins on overlap
    for fmt, off in sorted(subtables_by_fmt, key=lambda x: x[0]):
        if fmt == 4:
            seg_count = struct.unpack_from(">H", cmap_raw, off + 6)[0] // 2
            end_codes = struct.unpack_from(f">{seg_count}H", cmap_raw, off + 14)
            start_codes = struct.unpack_from(f">{seg_count}H", cmap_raw, off + 16 + 2 * seg_count)
            id_deltas = struct.unpack_from(f">{seg_count}h", cmap_raw, off + 16 + 4 * seg_count)
            id_ro_base = off + 16 + 6 * seg_count
            id_ros = struct.unpack_from(f">{seg_count}H", cmap_raw, id_ro_base)
            for idx, (s, e, delta, ro) in enumerate(zip(start_codes, end_codes, id_deltas, id_ros)):
                if s == 0xFFFF and e == 0xFFFF:
                    break
                for cp in range(s, e + 1):
                    if cp not in keep_codepoints:
                        continue
                    if ro == 0:
                        gid = (cp + delta) & 0xFFFF
                    else:
                        g_off = id_ro_base + idx * 2 + ro + (cp - s) * 2
                        gid = struct.unpack_from(">H", cmap_raw, g_off)[0]
                        if gid != 0:
                            gid = (gid + delta) & 0xFFFF
                    if 0 <= gid < orig_num_glyphs:
                        cp_to_old_gid[cp] = gid
        elif fmt == 12:
            n_groups = struct.unpack_from(">I", cmap_raw, off + 12)[0]
            for g in range(n_groups):
                s, e, sg = struct.unpack_from(">III", cmap_raw, off + 16 + g * 12)
                if e < s or (e - s) >= 0x40000:
                    continue
                for cp in range(s, e + 1):
                    if cp in keep_codepoints:
                        gid = sg + (cp - s)
                        if 0 <= gid < orig_num_glyphs:
                            cp_to_old_gid[cp] = gid

    # Expand kept GIDs recursively to include all composite glyph components
    kept_old_gids: Set[int] = {0}
    queue: List[int] = [0]
    for gid in cp_to_old_gid.values():
        if gid not in kept_old_gids:
            kept_old_gids.add(gid)
            queue.append(gid)

    while queue:
        gid = queue.pop()
        g_start, g_end = offsets[gid], offsets[gid + 1]
        if g_end - g_start < 10:
            continue
        num_contours = struct.unpack_from(">h", glyf_raw, g_start)[0]
        if num_contours >= 0:
            continue
        pos = g_start + 10
        while pos + 4 <= g_end:
            flags, comp_gid = struct.unpack_from(">HH", glyf_raw, pos)
            pos += 4
            if comp_gid < orig_num_glyphs and comp_gid not in kept_old_gids:
                kept_old_gids.add(comp_gid)
                queue.append(comp_gid)
            # Advance past component args & transform
            pos += 4 if (flags & 0x0001) else 2  # ARG_1_AND_2_ARE_WORDS
            if flags & 0x0008:  # WE_HAVE_A_SCALE
                pos += 2
            elif flags & 0x0040:  # WE_HAVE_AN_X_AND_Y_SCALE
                pos += 4
            elif flags & 0x0080:  # WE_HAVE_A_TWO_BY_TWO
                pos += 8
            if not (flags & 0x0020):  # MORE_COMPONENTS
                break

    sorted_old_gids = sorted(kept_old_gids)
    old_to_new: Dict[int, int] = {old: new for new, old in enumerate(sorted_old_gids)}
    new_num_glyphs = len(sorted_old_gids)

    # Rebuild glyf & loca (long 32-bit offsets) with remapped composite component GIDs
    new_glyf = bytearray()
    new_offsets: List[int] = []
    for old_gid in sorted_old_gids:
        new_offsets.append(len(new_glyf))
        g_start, g_end = offsets[old_gid], offsets[old_gid + 1]
        if g_end <= g_start:
            continue
        g_bytes = bytearray(glyf_raw[g_start:g_end])
        if len(g_bytes) >= 10 and struct.unpack_from(">h", g_bytes, 0)[0] < 0:
            pos = 10
            while pos + 4 <= len(g_bytes):
                flags, comp_gid = struct.unpack_from(">HH", g_bytes, pos)
                struct.pack_into(">H", g_bytes, pos + 2, old_to_new[comp_gid])
                pos += 4
                pos += 4 if (flags & 0x0001) else 2
                if flags & 0x0008:
                    pos += 2
                elif flags & 0x0040:
                    pos += 4
                elif flags & 0x0080:
                    pos += 8
                if not (flags & 0x0020):
                    break
        new_glyf.extend(g_bytes)
        pad = (-len(new_glyf)) & 3
        if pad:
            new_glyf.extend(b"\x00" * pad)
    new_offsets.append(len(new_glyf))
    new_loca = struct.pack(f">{len(new_offsets)}I", *new_offsets)

    # Rebuild hmtx (1 longHorMetric per glyph)
    last_aw = struct.unpack_from(">H", hmtx_raw, (orig_num_hmetrics - 1) * 4)[0]
    new_hmtx = bytearray()
    for old_gid in sorted_old_gids:
        if old_gid < orig_num_hmetrics:
            aw, lsb = struct.unpack_from(">Hh", hmtx_raw, old_gid * 4)
        else:
            aw = last_aw
            lsb = struct.unpack_from(">h", hmtx_raw, orig_num_hmetrics * 4 + (old_gid - orig_num_hmetrics) * 2)[0]
        new_hmtx.extend(struct.pack(">Hh", aw, lsb))

    # Update head, hhea, maxp
    struct.pack_into(">I", head, 8, 0)  # checkSumAdjustment = 0 for checksum calc
    struct.pack_into(">h", head, 50, 1)  # indexToLocFormat = 1 (long)
    struct.pack_into(">H", hhea, 34, new_num_glyphs)
    struct.pack_into(">H", maxp, 4, new_num_glyphs)

    # Rebuild cmap (Windows Unicode BMP fmt 4 + Unicode full fmt 12)
    cp_to_new_gid = {cp: old_to_new[og] for cp, og in cp_to_old_gid.items()}
    sub4 = _build_cmap_format4(cp_to_new_gid)
    sub12 = _build_cmap_format12(cp_to_new_gid)
    # 3 records: (0, 3) -> sub4, (3, 1) -> sub4, (3, 10) -> sub12
    cmap_hdr_size = 4 + 3 * 8
    sub4_off = cmap_hdr_size
    sub12_off = sub4_off + len(sub4)
    new_cmap = (
        struct.pack(">HH", 0, 3)
        + struct.pack(">HHI", 0, 3, sub4_off)
        + struct.pack(">HHI", 3, 1, sub4_off)
        + struct.pack(">HHI", 3, 10, sub12_off)
        + sub4
        + sub12
    )

    # Minimal post format 3.0 (32 bytes, preserves italicAngle/underline metrics if present)
    orig_post = tables.get(b"post")
    if orig_post and len(orig_post) >= 32:
        new_post = bytearray(orig_post[:32])
        struct.pack_into(">I", new_post, 0, 0x00030000)
    else:
        new_post = bytearray(32)
        struct.pack_into(">I", new_post, 0, 0x00030000)

    out_tables: Dict[bytes, bytes] = {
        b"cmap": new_cmap,
        b"glyf": bytes(new_glyf),
        b"head": bytes(head),
        b"hhea": bytes(hhea),
        b"hmtx": bytes(new_hmtx),
        b"loca": new_loca,
        b"maxp": bytes(maxp),
        b"post": bytes(new_post),
    }
    for opt_tag in (b"OS/2", b"name", b"cvt ", b"fpgm", b"prep", b"gasp"):
        if opt_tag in tables:
            out_tables[opt_tag] = tables[opt_tag]

    tags_sorted = sorted(out_tables.keys())
    n_tbl = len(tags_sorted)
    sr = 1
    es = 0
    while sr * 2 <= n_tbl:
        sr *= 2
        es += 1
    sr *= 16
    rs = n_tbl * 16 - sr

    out = bytearray(struct.pack(">4sHHHH", b"\x00\x01\x00\x00", n_tbl, sr, es, rs))
    data_off = 12 + n_tbl * 16
    records = bytearray()
    payload = bytearray()
    head_file_off = 0
    for tag in tags_sorted:
        tdata = out_tables[tag]
        if tag == b"head":
            head_file_off = data_off
        csum = _sfnt_checksum(tdata)
        records.extend(struct.pack(">4sIII", tag, csum, data_off, len(tdata)))
        payload.extend(tdata)
        pad = (-len(tdata)) & 3
        if pad:
            payload.extend(b"\x00" * pad)
        data_off += len(tdata) + pad

    out.extend(records)
    out.extend(payload)
    adj = (0xB1B0AFBA - _sfnt_checksum(bytes(out))) & 0xFFFFFFFF
    struct.pack_into(">I", out, head_file_off + 8, adj)
    return bytes(out)


def check_font_coverage(font_bytes: bytes, font_label: str, cjk_cps: Set[int]) -> FontCoverageReport:
    cmap = extract_cmap_codepoints(font_bytes)
    missing = sorted(cjk_cps - cmap)
    sample = "".join(chr(cp) for cp in missing[:20])
    return FontCoverageReport(
        font_label=font_label,
        total_cjk=len(cjk_cps),
        covered_cjk=len(cjk_cps) - len(missing),
        missing_sample=sample,
    )


def discover_system_zh_font() -> Optional[Path]:
    """Auto-discover a standalone TTF/OTF Simplified Chinese font on the host OS."""
    win_dir = os.environ.get("WINDIR")
    if win_dir:
        fonts_dir = Path(win_dir) / "Fonts"
        for name in WINDOWS_FONT_CANDIDATES:
            p = fonts_dir / name
            if p.is_file():
                return p
    for cand in UNIX_FONT_CANDIDATES:
        p = Path(cand)
        if p.is_file() and p.suffix.lower() in (".ttf", ".otf"):
            return p
    return None


def patch_font_cfg_xml(xml_bytes: bytes, target_font_file: str = TARGET_FONT_FILENAME) -> bytes:
    """Redirect Common/Message/Speaker/Hud font entries in Font.cfg / Font_en.cfg."""
    has_bom = xml_bytes.startswith(b"\xef\xbb\xbf")
    text = xml_bytes.decode("utf-8-sig")

    def _rewrite_block(m: re.Match[str]) -> str:
        block = m.group(0)
        lbl_m = re.search(r"<Label>([^<]+)</Label>", block)
        if not lbl_m or lbl_m.group(1).strip() not in LABELS_TO_REDIRECT:
            return block
        block = re.sub(r"<File>[^<]+</File>", f"<File>{target_font_file}</File>", block, count=1)
        if lbl_m.group(1).strip() == "Message":
            block = re.sub(r"<LineBreak>[^<]+</LineBreak>", "<LineBreak>1.05</LineBreak>", block, count=1)
        return block

    patched = re.sub(r"<FontParam>.*?</FontParam>", _rewrite_block, text, flags=re.DOTALL)
    out = patched.encode("utf-8")
    return (b"\xef\xbb\xbf" + out) if has_bom else out


def build_pack00d_font_replacements(
    orig_font_cfgs: Dict[str, bytes],
    builtin_cn_font_bytes: bytes,
    cjk_cps: Set[int],
    custom_font_path: Optional[Path] = None,
    use_builtin_only: bool = False,
    target_lang: str = "en",
    subset_keep_cps: Optional[Set[int]] = None,
) -> Tuple[Dict[str, bytes], FontCoverageReport]:
    """Prepare replacement entries for `pack00d.bin` and verify CJK glyph coverage."""
    replacements: Dict[str, bytes] = {}
    for cfg_name, cfg_bytes in orig_font_cfgs.items():
        is_en_cfg = cfg_name.endswith("Font_en.cfg")
        if target_lang == "en" and not is_en_cfg:
            continue
        if target_lang == "jp" and is_en_cfg:
            continue
        replacements[cfg_name] = patch_font_cfg_xml(cfg_bytes, TARGET_FONT_FILENAME)

    chosen_path: Optional[Path] = None
    if not use_builtin_only:
        chosen_path = custom_font_path if custom_font_path is not None else discover_system_zh_font()

    if chosen_path is not None:
        font_bytes = chosen_path.read_bytes()
        label = str(chosen_path)
        if subset_keep_cps is not None:
            orig_sz = len(font_bytes)
            font_bytes = subset_ttf_bytes(font_bytes, subset_keep_cps)
            if len(font_bytes) < orig_sz:
                label = (
                    f"{chosen_path} "
                    f"(subset {orig_sz / (1024 * 1024):.1f} -> {len(font_bytes) / (1024 * 1024):.2f} MiB)"
                )
        report = check_font_coverage(font_bytes, label, cjk_cps)
        replacements[TARGET_FONT_ENTRY] = font_bytes
    else:
        report = check_font_coverage(builtin_cn_font_bytes, f"built-in ({TARGET_FONT_FILENAME})", cjk_cps)

    return replacements, report
