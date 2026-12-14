"""UI texture localization module for Muv-Luv REMASTERED (`pack00d.bin` & `pack01d.bin`).

Scans all three localized GUI texture roots:
  - `root/assets/data/gui/textures/`       (`pack00d.bin`, base ice-blue theme)
  - `root/assets/data_spec/gui/textures/`  (`pack01d.bin`, EXTRA rose-pink theme)
  - `root/assets/data_spec02/gui/textures/` (`pack01d.bin`, UNLIMITED ice-blue theme)

Renders Simplified Chinese `.webp` textures at the exact original dimensions using a local
CJK font (`Deng.ttf` / `--font`) and `ffmpeg` (zero third-party Python dependencies):
  1. Pure text / solid-background UI overlays (title buttons, headers, voice nameplates,
     controls, dialogs, manual & boot notices) with per-theme color palettes.
  2. Artwork-preserving in-place text replacement for CG Gallery character pill buttons
     (`gallery/09_chr_bt00..07`), Clear List chibi badges (`clearlist/21_ex_*` & `21_un_*`),
     and Theater opening cards (`theater/22_thumb01..03`).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

GUI_TEX_PREFIXES: Tuple[str, ...] = (
    "root/assets/data/gui/textures/",
    "root/assets/data_spec/gui/textures/",
    "root/assets/data_spec02/gui/textures/",
)
GUI_TEX_PREFIX = GUI_TEX_PREFIXES[0]

# Prefix -> visual theme name ("blue" for base/UNLIMITED, "pink" for EXTRA)
PREFIX_THEME: Dict[str, str] = {
    "root/assets/data/gui/textures/": "blue",
    "root/assets/data_spec/gui/textures/": "pink",
    "root/assets/data_spec02/gui/textures/": "blue",
}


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

# Pure text / background UI texture table (base "blue" theme style).
# Format: stem -> (lines, font_size_ratio, fg_hex, border_hex, border_w, bg_spec)
#   bg_spec: None (transparent yuva420p) | "0xEFEFEF" (opaque yuv420p) | "0x15528F@0.82" (translucent yuva420p)
ZH_TEXTURE_TEXTS: Dict[str, Tuple[List[str], float, str, str, int, Optional[str]]] = {
    # Title screen buttons (normal = ice-blue / EXTRA rose-pink, selected = warm-orange)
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
    "title/01_bt060": (["CG鉴赏"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt061": (["CG鉴赏"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt070": (["音乐鉴赏"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt071": (["音乐鉴赏"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt080": (["剧场模式"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt081": (["剧场模式"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt090": (["通关列表"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt091": (["通关列表"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_bt100": (["返回"], 0.46, "C6F4FA", "104868", 3, None),
    "title/01_bt101": (["返回"], 0.46, "FDDEC8", "9C3D12", 3, None),
    "title/01_lic000": (["Muv-Luv REMASTERED"], 0.52, "DCE6F0", "0F172A", 1, None),
    # Common & dialogs
    "common/11_back000": (["返回"], 0.48, "EDEFF4", "243447", 2, None),
    "common/d_title000": (["提示"], 0.54, "B1E4F7", "103A5C", 2, None),
    "common/d_title010": (["确认"], 0.54, "B1E4F7", "103A5C", 2, None),
    "common/next_fnt010": (["继续"], 0.54, "E7E1FD", "2B2468", 2, None),
    # ADV, Backlog, Gallery, Jukebox, Theater, Clear List & Save/Load
    "adv/scr_fnt0": (["记录"], 0.46, "B8F3F4", "104868", 2, None),
    "backlog/15_title000": (["履历确认"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "gallery/09_title000": (["CG鉴赏"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "gallery/09_thumb000": (["暂无图像"], 0.14, "80E8FE", "0B2B4B", 2, "0x15528F@0.82"),
    "Jukebox/16_title000": (["音乐鉴赏"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "theater/22_title000": (["剧场模式"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "clearlist/21_title000": (["通关列表"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "load/04_title000": (["读取存档"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "load/04_nod000": (["无存档数据"], 0.16, "80E8FE", "103A5C", 2, None),
    "save/06_title000": (["保存存档"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "save/06_thumb000": (["无存档数据"], 0.16, "80E8FE", "103A5C", 2, None),
    # Main menu (in-game overlay)
    "main/13_title000": (["主菜单"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "main/13_bt020": (["保存"], 0.42, "CFE4F8", "104868", 3, None),
    "main/13_bt021": (["保存"], 0.42, "FDDEC8", "9C3D12", 3, None),
    "main/13_bt030": (["读取"], 0.42, "CFE4F8", "104868", 3, None),
    "main/13_bt031": (["读取"], 0.42, "FDDEC8", "9C3D12", 3, None),
    "main/13_bt040": (["设定"], 0.42, "CFE4F8", "104868", 3, None),
    "main/13_bt041": (["设定"], 0.42, "FDDEC8", "9C3D12", 3, None),
    "main/13_bt050": (["返回标题"], 0.38, "CFE4F8", "104868", 3, None),
    "main/13_bt051": (["返回标题"], 0.38, "FDDEC8", "9C3D12", 3, None),
    # Option & Control screens
    "option/11_title000": (["环境设定"], 0.48, "F4FCFE", "1E3A4C", 3, None),
    "option/11_title001": (["高级设定"], 0.38, "F4FCFE", "1E3A4C", 3, None),
    # Character Voice On/Off nameplates (21 characters + ??? matching Muv-Luv order)
    "option/11_name00": (["白银武"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name01": (["鉴纯夏"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name02": (["御剑冥夜"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name03": (["珠濑壬姬"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name04": (["榊千鹤"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name05": (["彩峰慧"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name06": (["铠衣尊人"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name07": (["神宫司麻理茉"], 0.30, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name08": (["香月夕呼"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name09": (["柏木晴子"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name10": (["凉宫茜"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name11": (["月咏真那"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name12": (["神代巽"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name13": (["戎美凪"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name14": (["巴雪乃"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name15": (["珠濑玄丞斋"], 0.34, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name16": (["沙雾尚哉"], 0.36, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name17": (["社霞"], 0.38, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name18": (["京冢志津江"], 0.34, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name19": (["拉达比诺德司令"], 0.28, "F4FCFE", "1B3A5C", 2, None),
    "option/11_name20": (["其他角色"], 0.36, "F4FCFE", "1B3A5C", 2, None),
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

# CG Gallery character pill buttons (528x176): preserve left chibi art & right pastel vertical gradient.
# Format: stem -> (zh_label, base_lang, wipe_box=(x0,y0,x1,y1), sample_x, fg_hex)
GALLERY_CHAR_BUTTONS: Dict[str, Tuple[str, str, Tuple[int, int, int, int], int, str]] = {
    "gallery/09_chr_bt00": ("纯夏", "ja", (276, 60, 464, 115), 472, "FF7D5F"),
    "gallery/09_chr_bt01": ("冥夜", "ja", (276, 60, 464, 115), 472, "55438B"),
    "gallery/09_chr_bt02": ("千鹤", "ja", (276, 60, 464, 115), 472, "DD8916"),
    "gallery/09_chr_bt03": ("慧", "ja", (276, 60, 464, 115), 472, "5698C4"),
    "gallery/09_chr_bt04": ("壬姬", "ja", (299, 56, 464, 115), 472, "E78699"),
    "gallery/09_chr_bt05": ("尊人·美琴", "ja", (276, 60, 464, 115), 472, "00A184"),
    "gallery/09_chr_bt06": ("其他", "ja", (270, 56, 464, 114), 472, "7A7C7B"),
    "gallery/09_chr_bt07": ("Q版角色", "en", (289, 56, 464, 112), 472, "9E59BE"),
}

# Clear List chibi badges: preserve chibi sticker, border & checkmarks; wipe pure-white text box(es) in `_ja.webp`.
# Format: stem -> list of (box=(x0,y0,x1,y1), zh_label)
_UN_LEFT_BOX = (38, 79, 244, 112)
_UN_RIGHT_BOX = (454, 134, 626, 170)

CLEARLIST_CARDS: Dict[str, List[Tuple[Tuple[int, int, int, int], str]]] = {
    # EXTRA endings (single card)
    "clearlist/21_ex_c01_01": [((130, 140, 317, 183), "日常结局1")],
    "clearlist/21_ex_c02_01": [((56, 138, 244, 183), "日常结局2")],
    "clearlist/21_ex_chiz01": [((81, 138, 298, 185), "千鹤结局")],
    "clearlist/21_ex_kei01": [((182, 138, 354, 184), "慧结局")],
    "clearlist/21_ex_meiy01": [((240, 138, 456, 183), "冥夜结局")],
    "clearlist/21_ex_miki01": [((95, 137, 295, 183), "壬姬结局")],
    "clearlist/21_ex_sumi01": [((93, 138, 316, 183), "纯夏结局")],
    # UNLIMITED endings (dual cards: 01=both, 02=right only, 03=left only)
    "clearlist/21_un_chiz01": [(_UN_LEFT_BOX, "普通结局"), (_UN_RIGHT_BOX, "千鹤结局")],
    "clearlist/21_un_chiz02": [(_UN_RIGHT_BOX, "千鹤结局")],
    "clearlist/21_un_chiz03": [(_UN_LEFT_BOX, "普通结局")],
    "clearlist/21_un_chizu01": [(_UN_LEFT_BOX, "普通结局"), (_UN_RIGHT_BOX, "千鹤结局")],
    "clearlist/21_un_kei01": [(_UN_LEFT_BOX, "普通结局"), (_UN_RIGHT_BOX, "慧结局")],
    "clearlist/21_un_kei02": [(_UN_RIGHT_BOX, "慧结局")],
    "clearlist/21_un_kei03": [(_UN_LEFT_BOX, "普通结局")],
    "clearlist/21_un_meiy01": [(_UN_LEFT_BOX, "普通结局"), (_UN_RIGHT_BOX, "冥夜结局")],
    "clearlist/21_un_meiy02": [(_UN_RIGHT_BOX, "冥夜结局")],
    "clearlist/21_un_meiy03": [(_UN_LEFT_BOX, "普通结局")],
    "clearlist/21_un_miki01": [(_UN_LEFT_BOX, "普通结局"), (_UN_RIGHT_BOX, "壬姬结局")],
    "clearlist/21_un_miki02": [(_UN_RIGHT_BOX, "壬姬结局")],
    "clearlist/21_un_miki03": [(_UN_LEFT_BOX, "普通结局")],
    "clearlist/21_un_miko01": [(_UN_LEFT_BOX, "普通结局"), (_UN_RIGHT_BOX, "美琴结局")],
    "clearlist/21_un_miko02": [(_UN_RIGHT_BOX, "美琴结局")],
    "clearlist/21_un_miko03": [(_UN_LEFT_BOX, "普通结局")],
    "clearlist/21_un_yuko01": [(_UN_LEFT_BOX, "夕呼结局")],
}

# Theater opening video thumbnails (464x208): preserve heart-mosaic / blue-gradient card backdrop.
# Format: stem -> (lines, mode, fg_hex, border_hex, border_w)
THEATER_THUMBS: Dict[str, Tuple[List[str], str, str, str, int]] = {
    "theater/22_thumb01": (["EXTRA 片头曲", "《Muv-Luv》"], "tile_top36", "FFFFFF", "D84880", 3),
    "theater/22_thumb02": (["全新开场动画", "《LOVE STEP》"], "tile_top36", "FFFFFF", "D84880", 3),
    "theater/22_thumb03": (["UNLIMITED 片头曲", "《紫音 -sion-》"], "stretch_left", "FFFFFF", "0B3668", 2),
}


def iter_all_ui_texture_texts(
    title_link_label: str = TITLE_LINK_LABEL_PROJECT,
) -> Iterable[str]:
    """Yield every localized UI texture string so font subsetting covers 100% of glyphs."""
    for stem, (lines, _ratio, _fg, _bg_border, _bw, _bg_spec) in ZH_TEXTURE_TEXTS.items():
        yield from ([title_link_label] if stem in TITLE_LINK_BUTTON_STEMS else lines)
    for label, *_rest in GALLERY_CHAR_BUTTONS.values():
        yield label
    for slots in CLEARLIST_CARDS.values():
        for _box, label in slots:
            yield label
    for lines, *_rest in THEATER_THUMBS.values():
        yield from lines


def _themed_text_style(
    stem: str,
    theme: str,
    fg: str,
    border: str,
    border_w: int,
    bg_spec: Optional[str],
) -> Tuple[str, str, int, Optional[str]]:
    """Adapt blue-theme text palette to EXTRA rose-pink palette under `data_spec/`."""
    if theme != "pink":
        return fg, border, border_w, bg_spec

    if stem.startswith("boot/") or stem == "title/01_lic000":
        return fg, border, border_w, bg_spec
    if stem.startswith("manual/"):
        return "7A2048", "FFF5F9", border_w, bg_spec
    if stem == "gallery/09_thumb000":
        return "FFE6F0", "7D1E48", border_w, "0x9C3060@0.82"
    if stem in ("load/04_nod000", "save/06_thumb000"):
        return "FFF0F6", "9E2458", border_w, bg_spec
    if stem == "common/next_fnt010":
        return "FFE6F2", "9E2458", border_w, bg_spec
    if stem in ("common/d_title000", "common/d_title010", "common/11_back000", "adv/scr_fnt0"):
        return "FFF4F8", "B42660", border_w, bg_spec
    if fg == "FDDEC8":
        # Selected warm cream-blush state (matches EXTRA selected streak)
        return "FFF0E4", "B03828", border_w, bg_spec
    # Unselected buttons, screen headers, character voice nameplates
    return "FFFFFF", "C42666", border_w, bg_spec


def _run_ffmpeg_webp(cmd: List[str], out_webp: Path, tag: str) -> bytes:
    subprocess.run(cmd, check=True)
    data = out_webp.read_bytes()
    out_webp.unlink(missing_ok=True)
    if b"ANIM" in data[:64]:
        raise ValueError(f"Rendered animated WebP unexpectedly for {tag}")
    return data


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
    return _run_ffmpeg_webp(cmd, out_webp, tag)


def _render_gallery_char_pill(
    orig_bytes: bytes,
    label: str,
    wipe_box: Tuple[int, int, int, int],
    sample_x: int,
    fg_hex: str,
    font_path: Path,
    ffmpeg_bin: str,
    tmp_dir: Path,
    tag: str,
) -> bytes:
    """Erase text in right pill interior by stretching clean 1px gradient column, then drawtext."""
    x0, y0, x1, y1 = wipe_box
    bw, bh = x1 - x0 + 1, y1 - y0 + 1
    in_webp = tmp_dir / f"{tag}_in.webp"
    out_webp = tmp_dir / f"{tag}_out.webp"
    in_webp.write_bytes(orig_bytes)

    units = _visual_units(label)
    font_size = max(24, min(46, int((bw * 0.90) / units)))
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    font_escaped = _escape_drawtext(str(font_path))
    txt_escaped = _escape_drawtext(label)

    # Stretch a 1px-wide clean vertical gradient slice across the text box (preserves exact shading!)
    fc = (
        f"[0:v]format=rgba,split=2[base][src];"
        f"[src]crop=1:{bh}:{sample_x}:{y0},scale={bw}:{bh}:flags=neighbor[patch];"
        f"[base][patch]overlay={x0}:{y0},"
        f"drawtext=fontfile='{font_escaped}':text='{txt_escaped}':"
        f"fontsize={font_size}:fontcolor=0x{fg_hex}:bordercolor=0xFFFFFF:borderw=2:"
        f"x={cx}-text_w/2:y={cy}-text_h/2"
    )
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(in_webp),
        "-filter_complex",
        fc,
        "-c:v",
        "libwebp",
        "-pix_fmt",
        "yuva420p",
        "-frames:v",
        "1",
        "-compression_level",
        "4",
        "-q:v",
        "92",
        str(out_webp),
    ]
    try:
        return _run_ffmpeg_webp(cmd, out_webp, tag)
    finally:
        in_webp.unlink(missing_ok=True)


def _render_clearlist_card(
    orig_bytes: bytes,
    slots: List[Tuple[Tuple[int, int, int, int], str]],
    fg_hex: str,
    font_path: Path,
    ffmpeg_bin: str,
    tmp_dir: Path,
    tag: str,
) -> bytes:
    """Wipe pure-white text box(es) inside Clear List chibi badge and draw Simplified Chinese."""
    in_webp = tmp_dir / f"{tag}_in.webp"
    out_webp = tmp_dir / f"{tag}_out.webp"
    in_webp.write_bytes(orig_bytes)

    font_escaped = _escape_drawtext(str(font_path))
    filters: List[str] = ["format=rgba"]
    for (x0, y0, x1, y1), label in slots:
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        units = _visual_units(label)
        font_size = max(18, min(int(bh * 0.78), int((bw * 0.92) / units)))
        cx = (x0 + x1) // 2
        cy = (y0 + y1) // 2
        txt_escaped = _escape_drawtext(label)
        filters.append(f"drawbox=x={x0}:y={y0}:w={bw}:h={bh}:color=0xFFFFFF:t=fill")
        filters.append(
            f"drawtext=fontfile='{font_escaped}':text='{txt_escaped}':"
            f"fontsize={font_size}:fontcolor=0x{fg_hex}:"
            f"x={cx}-text_w/2:y={cy}-text_h/2"
        )

    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(in_webp),
        "-vf",
        ",".join(filters),
        "-c:v",
        "libwebp",
        "-pix_fmt",
        "yuva420p",
        "-frames:v",
        "1",
        "-compression_level",
        "4",
        "-q:v",
        "92",
        str(out_webp),
    ]
    try:
        return _run_ffmpeg_webp(cmd, out_webp, tag)
    finally:
        in_webp.unlink(missing_ok=True)


def _render_theater_thumb(
    orig_bytes: bytes,
    lines: List[str],
    bg_mode: str,
    fg_hex: str,
    border_hex: str,
    border_w: int,
    font_path: Path,
    ffmpeg_bin: str,
    tmp_dir: Path,
    tag: str,
) -> bytes:
    """Reconstruct clean card pattern/gradient from original edges and draw centered Chinese title."""
    width, height = _read_webp_dimensions(orig_bytes)
    in_webp = tmp_dir / f"{tag}_in.webp"
    out_webp = tmp_dir / f"{tag}_out.webp"
    in_webp.write_bytes(orig_bytes)

    if bg_mode == "tile_top36":
        strip_h = 36
        reps = (height + strip_h - 1) // strip_h
        labels = "".join(f"[s{i}]" for i in range(reps))
        bg_chain = (
            f"[0:v]crop={width}:{strip_h}:0:0,split={reps}{labels};"
            f"{labels}vstack=inputs={reps},crop={width}:{height}:0:0"
        )
    else:
        bg_chain = f"[0:v]crop=8:{height}:4:0,scale={width}:{height}"

    max_units = max((_visual_units(ln) for ln in lines if ln), default=1.0)
    font_size = max(20, min(36, int((width * 0.86) / max_units)))
    line_gap = max(10, int(round(font_size * 0.42)))
    total_h = len(lines) * font_size + max(0, len(lines) - 1) * line_gap
    start_y = max(8, (height - total_h) // 2)

    font_escaped = _escape_drawtext(str(font_path))
    dt_filters: List[str] = []
    for idx, line in enumerate(lines):
        if not line:
            continue
        y_pos = start_y + idx * (font_size + line_gap)
        txt_escaped = _escape_drawtext(line)
        border_part = f":bordercolor=0x{border_hex}:borderw={border_w}" if border_w > 0 else ""
        dt_filters.append(
            f"drawtext=fontfile='{font_escaped}':text='{txt_escaped}':"
            f"fontsize={font_size}:fontcolor=0x{fg_hex}{border_part}:"
            f"x=(w-text_w)/2:y={y_pos}"
        )

    fc = f"{bg_chain},{','.join(dt_filters)}"
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(in_webp),
        "-filter_complex",
        fc,
        "-c:v",
        "libwebp",
        "-pix_fmt",
        "yuv420p",
        "-frames:v",
        "1",
        "-compression_level",
        "4",
        "-q:v",
        "92",
        str(out_webp),
    ]
    try:
        return _run_ffmpeg_webp(cmd, out_webp, tag)
    finally:
        in_webp.unlink(missing_ok=True)


def build_pack_ui_replacements(
    pack_entries: Dict[str, bytes],
    font_path: Optional[Path],
    target_lang: str = "en",
    title_link_label: str = TITLE_LINK_LABEL_PROJECT,
) -> Tuple[Dict[str, bytes], dict]:
    """Generate Simplified Chinese UI `.webp` replacements across `data/`, `data_spec/`, `data_spec02/`."""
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

    # Collect unique render jobs first so we can render in parallel via ThreadPoolExecutor
    # job_key -> (kind, payload_args)
    jobs: Dict[Tuple, Tuple[str, tuple]] = {}
    targets: List[Tuple[str, Tuple]] = []

    def _register_slots(prefix: str, stem: str, job_key: Tuple) -> None:
        for slot in slots:
            slot_entry = f"{prefix}{stem}_{slot}.webp"
            if slot_entry in pack_entries:
                targets.append((slot_entry, job_key))
        zh_entry = f"{prefix}{stem}_zh.webp"
        if zh_entry in pack_entries:
            targets.append((zh_entry, job_key))

    for prefix in GUI_TEX_PREFIXES:
        theme = PREFIX_THEME[prefix]

        # 1. Pure text / solid-bg textures (render per target entry's own original dimensions)
        for stem, (lines, ratio, fg, bg_border, bw, bg_spec) in ZH_TEXTURE_TEXTS.items():
            if stem in TITLE_LINK_BUTTON_STEMS:
                lines = [title_link_label]
            t_fg, t_border, t_bw, t_bg = _themed_text_style(stem, theme, fg, bg_border, bw, bg_spec)
            target_entries = [f"{prefix}{stem}_{slot}.webp" for slot in slots]
            target_entries.append(f"{prefix}{stem}_zh.webp")
            for entry_path in target_entries:
                if entry_path not in pack_entries:
                    continue
                width, height = _read_webp_dimensions(pack_entries[entry_path])
                align = "right" if stem == "title/01_lic000" else "center"
                margin_x = 33 if stem == "title/01_lic000" else 0
                jkey = ("text", theme, stem, width, height, align, margin_x)
                if jkey not in jobs:
                    jobs[jkey] = ("text", (lines, ratio, t_fg, t_border, t_bw, t_bg, width, height, align, margin_x))
                targets.append((entry_path, jkey))

        # 2. CG Gallery chibi pill buttons
        for stem, (label, base_lang, wipe_box, sample_x, fg_hex) in GALLERY_CHAR_BUTTONS.items():
            ref_path = f"{prefix}{stem}_{base_lang}.webp"
            if ref_path not in pack_entries:
                ref_path = f"{prefix}{stem}_ja.webp"
            if ref_path not in pack_entries:
                continue
            jkey = ("pill", prefix, stem)
            if jkey not in jobs:
                jobs[jkey] = ("pill", (pack_entries[ref_path], label, wipe_box, sample_x, fg_hex))
            _register_slots(prefix, stem, jkey)

        # 3. Clear List chibi badges (EXTRA pink vs UNLIMITED cyan-blue)
        cl_fg = "E65C8E" if theme == "pink" else "389CD8"
        for stem, card_slots in CLEARLIST_CARDS.items():
            ref_path = f"{prefix}{stem}_ja.webp"
            if ref_path not in pack_entries:
                continue
            jkey = ("clearlist", prefix, stem)
            if jkey not in jobs:
                jobs[jkey] = ("clearlist", (pack_entries[ref_path], card_slots, cl_fg))
            _register_slots(prefix, stem, jkey)

        # 4. Theater opening cards (shared card artwork across data_spec & data_spec02)
        for stem, (lines, bg_mode, fg_hex, border_hex, border_w) in THEATER_THUMBS.items():
            ref_path = f"{prefix}{stem}_ja.webp"
            if ref_path not in pack_entries:
                continue
            jkey = ("theater", stem)
            if jkey not in jobs:
                jobs[jkey] = ("theater", (pack_entries[ref_path], lines, bg_mode, fg_hex, border_hex, border_w))
            _register_slots(prefix, stem, jkey)

    rendered_cache: Dict[Tuple, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="muvluv_ui_tex_") as tmp_name:
        tmp_dir = Path(tmp_name)

        def _exec_job(idx_and_item: Tuple[int, Tuple[Tuple, Tuple[str, tuple]]]) -> Tuple[Tuple, bytes]:
            idx, (jkey, (kind, args)) = idx_and_item
            tag = f"tex_{idx:03d}"
            if kind == "text":
                lines, ratio, fg, brd, bw, bg_spec, w, h, align, margin_x = args
                return jkey, _render_zh_webp(
                    lines,
                    ratio,
                    fg,
                    brd,
                    bw,
                    bg_spec,
                    w,
                    h,
                    resolved_font,
                    ffmpeg_bin,
                    tmp_dir,
                    tag,
                    align=align,
                    margin_x=margin_x,
                )
            if kind == "pill":
                orig_b, label, wipe_box, sample_x, fg_hex = args
                return jkey, _render_gallery_char_pill(
                    orig_b, label, wipe_box, sample_x, fg_hex, resolved_font, ffmpeg_bin, tmp_dir, tag
                )
            if kind == "clearlist":
                orig_b, card_slots, fg_hex = args
                return jkey, _render_clearlist_card(
                    orig_b, card_slots, fg_hex, resolved_font, ffmpeg_bin, tmp_dir, tag
                )
            if kind == "theater":
                orig_b, lines, bg_mode, fg_hex, brd_hex, bw = args
                return jkey, _render_theater_thumb(
                    orig_b, lines, bg_mode, fg_hex, brd_hex, bw, resolved_font, ffmpeg_bin, tmp_dir, tag
                )
            raise ValueError(f"Unknown UI render job kind: {kind!r}")

        max_workers = min(8, max(1, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for jkey, webp_bytes in pool.map(_exec_job, enumerate(jobs.items())):
                rendered_cache[jkey] = webp_bytes

    replacements: Dict[str, bytes] = {
        entry_path: rendered_cache[jkey] for entry_path, jkey in targets
    }

    stats = {
        "rendered_stems": len(rendered_cache),
        "replaced_entries": len(replacements),
        "font_used": str(resolved_font),
        "title_link_label": title_link_label,
    }
    return replacements, stats


# Backwards-compatible alias
build_pack00d_ui_replacements = build_pack_ui_replacements
