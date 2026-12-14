"""UI texture localization module for Muv-Luv Alternative REMASTERED (`pack.bin`).

Scans both `root/assets/data/gui/textures/` and `root/assets/data_spec/gui/textures/`
for localized `_ja.webp`, `_en.webp`, and `_zh.webp` assets and renders clean Simplified
Chinese `.webp` textures at the exact original dimensions (preserving alpha transparency
and normal/selected states) using a local CJK font (`Deng.ttf` / `--font`) and `ffmpeg`.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

GUI_TEX_PREFIXES: Tuple[str, ...] = (
    "root/assets/data/gui/textures/",
    "root/assets/data_spec/gui/textures/",
)
GUI_TEX_PREFIX = GUI_TEX_PREFIXES[0]


def _read_webp_dimensions(data: bytes) -> Tuple[int, int]:
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("Invalid WebP container header")
    chunk = data[12:16]
    if chunk == b"VP8X":
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return (w, h)
    if chunk == b"VP8 ":
        w = struct.unpack_from("<H", data, 26)[0] & 0x3FFF
        h = struct.unpack_from("<H", data, 28)[0] & 0x3FFF
        return (w, h)
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return (w, h)
    raise ValueError(f"Unsupported WebP chunk type: {chunk!r}")


def _escape_drawtext(text: str) -> str:
    s = text.replace("\\", "\\\\")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    s = s.replace("%", "\\%")
    s = s.replace("[", "\\[")
    s = s.replace("]", "\\]")
    return s


def _visual_units(line: str) -> float:
    """Approximate visual width in CJK em units (ASCII ~0.58, CJK ~1.0)."""
    units = 0.0
    for ch in line:
        units += 0.58 if ord(ch) < 128 else 1.0
    return max(1.0, units)


TITLE_LINK_BUTTON_STEMS = ("title/01_bt040", "title/01_bt041")
TITLE_LINK_LABEL_PROJECT = "项目主页"
TITLE_LINK_LABEL_OFFICIAL = "官方网站"

# Map relative texture stem (without `_ja.webp` / `_en.webp`) to Simplified Chinese lines & style.
# Format: stem -> (lines, font_size_ratio, fg_hex, border_hex, border_w, bg_spec)
ZH_TEXTURE_TEXTS: Dict[str, Tuple[List[str], float, str, str, int, Optional[str]]] = {
    # Title screen buttons (normal = ice-blue glow, selected = warm-orange glow)
    "title/01_bt000": (["全新开始"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt001": (["全新开始"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt010": (["读取存档"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt011": (["读取存档"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt020": (["CG鉴赏"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt021": (["CG鉴赏"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt030": (["环境设定"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt031": (["环境设定"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt040": ([TITLE_LINK_LABEL_PROJECT], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt041": ([TITLE_LINK_LABEL_PROJECT], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt050": (["鉴赏模式"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt051": (["鉴赏模式"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt060": (["相册鉴赏"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt061": (["相册鉴赏"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt070": (["章节选择"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt071": (["章节选择"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt080": (["剧场模式"], 0.46, "FFD6DE", "8B1A2E", 3, None),
    "title/01_bt081": (["剧场模式"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt090": (["通关列表"], 0.46, "FFD6DE", "8B1A2E", 3, None),
    "title/01_bt091": (["通关列表"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt100": (["返回"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt101": (["返回"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_lic000": (["Muv-Luv Alternative REMASTERED"], 0.52, "DCE6F0", "0F172A", 1, None),
    # Common & dialogs
    "common/11_back000": (["返回"], 0.48, "EDEFF4", "243447", 2, None),
    "common/d_title000": (["提示"], 0.54, "B1E4F7", "103A5C", 2, None),
    "common/d_title010": (["确认"], 0.54, "B1E4F7", "103A5C", 2, None),
    "common/next_fnt010": (["继续"], 0.54, "E7E1FD", "2B2468", 2, None),
    # ADV, Backlog, Chapter, Gallery & Save/Load
    "adv/scr_fnt0": (["记录"], 0.46, "B8F3F4", "104868", 2, None),
    "backlog/15_title000": (["履历确认"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "chapter/16_title000": (["章节选择"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "gallery/09_title000": (["CG鉴赏"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "gallery/09_thumb000": (["暂无图像"], 0.14, "80E8FE", "0B2B4B", 2, "0x15528F@0.82"),
    "load/04_title000": (["读取存档"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "load/04_nod000": (["无存档数据"], 0.16, "80E8FE", "103A5C", 2, None),
    "save/06_title000": (["保存存档"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "save/06_thumb000": (["无存档数据"], 0.16, "80E8FE", "103A5C", 2, None),
    # Main menu (in-game overlay; normal = ice-blue, selected = warm-orange)
    "main/13_title000": (["主菜单"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "main/13_bt020": (["保存"], 0.42, "CFE4F8", "104868", 3, None),
    "main/13_bt021": (["保存"], 0.42, "FDDEC8", "9C3D12", 3, None),
    "main/13_bt030": (["读取"], 0.42, "CFE4F8", "104868", 3, None),
    "main/13_bt031": (["读取"], 0.42, "FDDEC8", "9C3D12", 3, None),
    "main/13_bt040": (["设定"], 0.42, "CFE4F8", "104868", 3, None),
    "main/13_bt041": (["设定"], 0.42, "FDDEC8", "9C3D12", 3, None),
    "main/13_bt050": (["返回标题"], 0.38, "CFE4F8", "104868", 3, None),
    "main/13_bt051": (["返回标题"], 0.38, "FDDEC8", "9C3D12", 3, None),
    "main/13_bt060": (["章节选择"], 0.38, "CFE4F8", "104868", 3, None),
    "main/13_bt061": (["章节选择"], 0.38, "FDDEC8", "9C3D12", 3, None),
    # Option & Control screens
    "option/11_title000": (["环境设定"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "option/11_title001": (["高级设定"], 0.38, "F4FCFE", "1E3A4C", 3, None),
    # Character Voice On/Off nameplates (30 characters + ???)
    "option/11_name00": (["白银武"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name01": (["鉴纯夏"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name02": (["御剑冥夜"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name03": (["珠濑壬姬"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name04": (["榊千鹤"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name05": (["彩峰慧"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name06": (["铠衣美琴"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name07": (["神宫司麻理茉"], 0.30, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name08": (["香月夕呼"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name09": (["社霞"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name10": (["伊隅美知留"], 0.34, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name11": (["速濑水月"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name12": (["凉宫遥"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name13": (["凉宫茜"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name14": (["宗像美冴"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name15": (["风间祷子"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name16": (["柏木晴子"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name17": (["月咏真那"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name18": (["神代巽"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name19": (["巴雪乃"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name20": (["戎美凪"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name21": (["保罗·拉达比诺德"], 0.26, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name22": (["沙雾尚哉"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name23": (["煌武院悠阳"], 0.34, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name24": (["铠衣左近"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name25": (["珠濑玄丞斋"], 0.34, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name26": (["阿尔弗雷德·沃肯"], 0.26, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name27": (["伊露玛·特斯莱夫"], 0.26, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name28": (["伊琳娜·皮亚缇芙"], 0.26, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name29": (["其他角色"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name_non": (["？？？"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "control/14_title000": (["操作控制"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "control/14_btn020": (["停止", "自动"], 0.22, "FDDEC8", "9C3D12", 2, None),
    "control/14_btn021": (["自动", "播放"], 0.22, "CDE6FA", "123B60", 2, None),
    "control/14_btn030": (["停止", "快进"], 0.22, "FDDEC8", "9C3D12", 2, None),
    "control/14_btn031": (["快进", "播放"], 0.22, "CDE6FA", "123B60", 2, None),
    "control/14_btn050": (["已读", "跳过"], 0.22, "FDDEC8", "9C3D12", 2, None),
    "control/14_btn051": (["跳过", "已读"], 0.22, "CDE6FA", "123B60", 2, None),
    # Boot notice screens (opaque light gray #EFEFEF background with dark text)
    "boot/00_note000": (
        [
            "免责声明",
            "",
            "本故事纯属虚构。作品中出现的登场人物、团体、组织与现象均为架空设定，",
            "与现实中的人物、团体及事件无任何关联。",
            "部分演出因剧情与设定需要，包含较为强烈的画面与音效表现。",
            "请保持适宜的观看距离与室内光线，连续游玩数小时请适当休息，注意身体健康。",
        ],
        0.032,
        "222222",
        "EFEFEF",
        0,
        "0xEFEFEF",
    ),
    "boot/00_v_note000": (
        [
            "免责声明",
            "",
            "本故事纯属虚构。作品中出现的登场人物、",
            "团体、组织与现象均为架空设定，",
            "与现实中的人物、团体及事件无任何关联。",
            "部分演出因剧情需要，包含较为强烈的画面与音效。",
            "请保持适宜光线，连续游玩数小时请适当休息。",
        ],
        0.028,
        "222222",
        "EFEFEF",
        0,
        "0xEFEFEF",
    ),
    # Manual screens
    "manual/12_bg000_sp": (
        [
            "触控操作说明",
            "",
            "向右向左滑动：打开履历确认",
            "向左向右滑动：打开快捷控制栏",
            "从下向上滑动：打开主菜单",
            "双击画面：显示 / 隐藏文字框",
        ],
        0.038,
        "174162",
        "F0F8FF",
        3,
        None,
    ),
    "manual/12_bg000_pc": (
        [
            "键鼠操作说明",
            "",
            "右键单击 / Esc：打开主菜单",
            "鼠标滚轮向上：打开履历确认",
            "左键单击 / 空格：推进对话",
            "H 键：显示 / 隐藏文字框",
        ],
        0.038,
        "174162",
        "F0F8FF",
        3,
        None,
    ),
    "manual/12_bg000_nx": (
        [
            "手柄操作说明",
            "",
            "十字键左 / L 键：打开履历确认",
            "十字键右 / R 键：打开快捷控制栏",
            "十字键上 / X 键：打开主菜单",
            "A 键：推进对话    B 键：显示 / 隐藏文字框",
        ],
        0.038,
        "174162",
        "F0F8FF",
        3,
        None,
    ),
}


def _render_zh_webp(
    lines: List[str],
    size_ratio: float,
    color_hex: str,
    border_hex: str,
    border_w: int,
    bg_spec: Optional[str],
    width: int,
    height: int,
    font_path: Path,
    ffmpeg_bin: str,
    tmp_dir: Path,
    tag: str,
    align: str = "center",
    margin_x: int = 0,
) -> bytes:
    """Render a Simplified Chinese `.webp` at exact `(width, height)`, preserving transparency."""
    non_empty = [ln for ln in lines if ln]
    max_units = max((_visual_units(ln) for ln in non_empty), default=1.0)
    max_font_by_w = int((width * 0.88) / max_units)
    font_size = max(12, min(int(round(height * size_ratio)), max_font_by_w))
    line_gap = max(6, int(round(font_size * 0.32)))
    total_text_h = len(lines) * font_size + max(0, len(lines) - 1) * line_gap
    start_y = max(4, (height - total_text_h) // 2)

    is_opaque = bg_spec is not None and "@" not in bg_spec
    if bg_spec is None:
        src_filter = f"color=c=black@0.0:s={width}x{height}:r=1:d=1,format=rgba"
        out_pix_fmt = "yuva420p"
    elif is_opaque:
        src_filter = f"color=c={bg_spec}:s={width}x{height}:r=1:d=1"
        out_pix_fmt = "yuv420p"
    else:
        src_filter = f"color=c={bg_spec}:s={width}x{height}:r=1:d=1,format=rgba"
        out_pix_fmt = "yuva420p"

    filters: List[str] = []
    font_escaped = _escape_drawtext(str(font_path))
    x_expr = f"w-text_w-{margin_x}" if align == "right" else "(w-text_w)/2"
    for idx, line in enumerate(lines):
        if not line:
            continue
        y_pos = start_y + idx * (font_size + line_gap)
        txt_escaped = _escape_drawtext(line)
        border_part = f":bordercolor=0x{border_hex}:borderw={border_w}" if border_w > 0 else ""
        filters.append(
            f"drawtext=fontfile='{font_escaped}':text='{txt_escaped}':"
            f"fontsize={font_size}:fontcolor=0x{color_hex}{border_part}:"
            f"x={x_expr}:y={y_pos}"
        )

    vf_expr = ",".join(filters) if filters else "null"
    out_webp = tmp_dir / f"{tag}.webp"
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        src_filter,
        "-vf",
        vf_expr,
        "-c:v",
        "libwebp",
        "-pix_fmt",
        out_pix_fmt,
        "-frames:v",
        "1",
        "-compression_level",
        "4",
        "-q:v",
        "90",
        str(out_webp),
    ]
    subprocess.run(cmd, check=True)
    data = out_webp.read_bytes()
    out_webp.unlink(missing_ok=True)
    if b"ANIM" in data[:64]:
        raise ValueError(f"Rendered animated WebP unexpectedly for {tag}")
    return data


def build_pack_ui_replacements(
    pack_entries: Dict[str, bytes],
    font_path: Optional[Path],
    target_lang: str = "en",
    title_link_label: str = TITLE_LINK_LABEL_PROJECT,
) -> Tuple[Dict[str, bytes], dict]:
    """Generate Simplified Chinese UI `.webp` replacements across both `data/` and `data_spec/`."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin is None:
        raise FileNotFoundError("`ffmpeg` not found in PATH; required for rendering UI `.webp` textures")

    resolved_font: Optional[Path] = font_path
    if resolved_font is None or not resolved_font.is_file():
        default_deng = Path(r"C:\Windows\Fonts\Deng.ttf")
        if default_deng.is_file():
            resolved_font = default_deng

    if resolved_font is None or not resolved_font.is_file():
        raise FileNotFoundError("No Simplified Chinese font available for rendering UI textures")

    slots: List[str] = []
    if target_lang in ("both", "jp"):
        slots.append("ja")
    if target_lang in ("both", "en"):
        slots.append("en")

    replacements: Dict[str, bytes] = {}
    rendered_cache: Dict[Tuple[str, int, int], bytes] = {}
    rendered_stems = 0
    missing_stems: List[str] = []

    with tempfile.TemporaryDirectory(prefix="mla_ui_tex_") as tmp_name:
        tmp_dir = Path(tmp_name)
        for prefix in GUI_TEX_PREFIXES:
            for stem, (lines, ratio, fg, bg_border, bw, bg_spec) in ZH_TEXTURE_TEXTS.items():
                if stem in TITLE_LINK_BUTTON_STEMS:
                    lines = [title_link_label]
                ref_path = f"{prefix}{stem}_ja.webp"
                if ref_path not in pack_entries:
                    ref_path = f"{prefix}{stem}_en.webp"
                if ref_path not in pack_entries:
                    continue

                width, height = _read_webp_dimensions(pack_entries[ref_path])
                align = "right" if stem == "title/01_lic000" else "center"
                margin_x = 33 if stem == "title/01_lic000" else 0
                cache_key = (stem, width, height)
                if cache_key not in rendered_cache:
                    safe_tag = f"{stem.replace('/', '_')}_{width}x{height}"
                    rendered_cache[cache_key] = _render_zh_webp(
                        lines=lines,
                        size_ratio=ratio,
                        color_hex=fg,
                        border_hex=bg_border,
                        border_w=bw,
                        bg_spec=bg_spec,
                        width=width,
                        height=height,
                        font_path=resolved_font,
                        ffmpeg_bin=ffmpeg_bin,
                        tmp_dir=tmp_dir,
                        tag=safe_tag,
                        align=align,
                        margin_x=margin_x,
                    )
                    rendered_stems += 1

                webp_bytes = rendered_cache[cache_key]
                for slot in slots:
                    slot_entry = f"{prefix}{stem}_{slot}.webp"
                    if slot_entry in pack_entries:
                        replacements[slot_entry] = webp_bytes
                zh_entry = f"{prefix}{stem}_zh.webp"
                if zh_entry in pack_entries:
                    replacements[zh_entry] = webp_bytes

        for stem in ZH_TEXTURE_TEXTS:
            if not any(
                f"{p}{stem}_ja.webp" in pack_entries or f"{p}{stem}_en.webp" in pack_entries
                for p in GUI_TEX_PREFIXES
            ):
                missing_stems.append(stem)

    stats = {
        "rendered_stems": rendered_stems,
        "replaced_entries": len(replacements),
        "missing_stems": missing_stems,
        "font_used": str(resolved_font),
        "title_link_label": title_link_label,
    }
    return replacements, stats
