"""Pure-Python decoder and re-encoder for Muv-Luv REMASTERED `uistring.epk` tables.

Reverse-engineered from `libnative-activity.so`:
  - `DatabasePackBase::loadEpk` -> `smash::fw::util::Crypt::decode` -> `purchase::Crypt::decode`
  - `purchase::BlowFish` uses a custom 5,120-byte initial state table (`datas_`) with
    big-endian uint32 load/store, 8-byte big-endian block cipher over `(len // 8) * 8`
    bytes (trailing `len % 8` bytes left untouched), and a specific 4-box S buffer
    layout (`stride = 4` uint32s).
  - Trailer is 48 bytes:
      [0x00..0x10] 16 bytes zero
      [0x10..0x14] big-endian uint32 plain_len
      [0x14..0x20] 12 bytes zero
      [0x20..0x30] MD5(ciphertext + b"8FE9D249BD2689BB4B70F5AE88A9E645")
"""

from __future__ import annotations

import hashlib
import struct
from typing import Dict, List, Tuple

EPK_CRYPT_SALT = b"8FE9D249BD2689BB4B70F5AE88A9E645"
UISTRING_KEY = b"uistring"
DATAS_OFFSET_IN_SO = 0x37CF2F4


def _load_blowfish_init_from_so(so_bytes: bytes) -> Tuple[List[int], List[List[int]]]:
    p_init = list(struct.unpack_from(">18I", so_bytes, DATAS_OFFSET_IN_SO))
    s_init = [
        list(struct.unpack_from(">256I", so_bytes, DATAS_OFFSET_IN_SO + 72 + box * 1024))
        for box in range(4)
    ]
    return p_init, s_init


class PurchaseBlowfish:
    """Exact pure-Python implementation of `purchase::BlowFish` for UISTRING EPK."""

    def __init__(self, key: bytes, p_init: List[int], s_init: List[List[int]]) -> None:
        if not key:
            raise ValueError("Blowfish key must not be empty")
        self.P = list(p_init)
        self.S = [0] * (256 + 12)
        for box in range(4):
            base = box * 4
            for i in range(256):
                self.S[base + i] = s_init[box][i]

        klen = len(key)
        j = 0
        for i in range(18):
            d = 0
            for _ in range(4):
                d = ((d << 8) | key[j]) & 0xFFFFFFFF
                j = (j + 1) % klen
            self.P[i] ^= d

        l_val, r_val = 0, 0
        for i in range(0, 18, 2):
            l_val, r_val = self._encipher(l_val, r_val)
            self.P[i], self.P[i + 1] = l_val, r_val

        for box in range(4):
            base = box * 4
            for i in range(0, 256, 2):
                l_val, r_val = self._encipher(l_val, r_val)
                self.S[base + i], self.S[base + i + 1] = l_val, r_val

    def _f(self, x: int) -> int:
        a = (x >> 24) & 0xFF
        b = (x >> 16) & 0xFF
        c = (x >> 8) & 0xFF
        d = x & 0xFF
        return (
            (((self.S[a] + self.S[4 + b]) & 0xFFFFFFFF) ^ self.S[8 + c]) ^ self.S[12 + d]
        ) & 0xFFFFFFFF

    def _encipher(self, xl: int, xr: int) -> Tuple[int, int]:
        for i in range(16):
            xl ^= self.P[i]
            xr ^= self._f(xl)
            xl, xr = xr, xl
        xl, xr = xr, xl
        xr ^= self.P[16]
        xl ^= self.P[17]
        return xl, xr

    def _decipher(self, xl: int, xr: int) -> Tuple[int, int]:
        for i in range(17, 1, -1):
            xl ^= self.P[i]
            xr ^= self._f(xl)
            xl, xr = xr, xl
        xl, xr = xr, xl
        xr ^= self.P[1]
        xl ^= self.P[0]
        return xl, xr

    def _transform(self, data: bytes, decrypt: bool) -> bytes:
        out = bytearray(data)
        fn = self._decipher if decrypt else self._encipher
        n_blocks = (len(out) // 8) * 8
        for i in range(0, n_blocks, 8):
            xl, xr = struct.unpack_from(">2I", out, i)
            xl, xr = fn(xl, xr)
            struct.pack_into(">2I", out, i, xl, xr)
        return bytes(out)

    def decrypt(self, data: bytes) -> bytes:
        return self._transform(data, decrypt=True)

    def encrypt(self, data: bytes) -> bytes:
        return self._transform(data, decrypt=False)


def decode_uistring_epk(epk_bytes: bytes, so_bytes: bytes, key: bytes = UISTRING_KEY) -> str:
    if len(epk_bytes) < 48:
        raise ValueError(f"Encrypted EPK too short: {len(epk_bytes)}")
    ct = epk_bytes[:-48]
    trailer = epk_bytes[-48:]
    expected_md5 = hashlib.md5(ct + EPK_CRYPT_SALT).digest()
    if expected_md5 != trailer[32:48]:
        raise ValueError(
            f"EPK MD5 mismatch: calc={expected_md5.hex()} != file={trailer[32:48].hex()}"
        )
    plain_len = struct.unpack_from(">I", trailer, 16)[0]
    p_init, s_init = _load_blowfish_init_from_so(so_bytes)
    bf = PurchaseBlowfish(key, p_init, s_init)
    plain = bf.decrypt(ct)[:plain_len]
    return plain.decode("utf-8")


def encode_uistring_epk(text: str, so_bytes: bytes, key: bytes = UISTRING_KEY) -> bytes:
    raw = text.encode("utf-8")
    plain_len = len(raw)
    pad_len = (-plain_len) % 8
    padded = raw + (b"\x00" * pad_len)
    p_init, s_init = _load_blowfish_init_from_so(so_bytes)
    bf = PurchaseBlowfish(key, p_init, s_init)
    ct = bf.encrypt(padded)
    digest = hashlib.md5(ct + EPK_CRYPT_SALT).digest()
    trailer = (
        b"\x00" * 16
        + struct.pack(">I", plain_len)
        + b"\x00" * 12
        + digest
    )
    return ct + trailer


def parse_uistring_table(text: str) -> Tuple[str, str, List[List[str]]]:
    """Return (magic_line, header_line, rows_of_columns)."""
    lines = text.splitlines()
    if len(lines) < 2:
        raise ValueError("Invalid uistring table: fewer than 2 lines")
    magic = lines[0]
    header = lines[1]
    rows = [line.split("::") for line in lines[2:] if line.strip()]
    return magic, header, rows


def serialize_uistring_table(magic: str, header: str, rows: List[List[str]]) -> str:
    out_lines = [magic, header]
    for cols in rows:
        out_lines.append("::".join(cols))
    return "\n".join(out_lines) + "\n"


# Curated Simplified Chinese translations for UI labels, options, dialogs, and BGM titles.
# Columns in uistring DAT: [0]=id, [1]=label, [2]=string, [3]=achievement, [4]=asset, [5]=''
ZH_BY_LABEL: Dict[str, str] = {
    "cap_back": "返回",
    "cap_decide": "确定",
    "cap_cancel": "取消",
    "cap_sort": "排序",
    "cap_close": "关闭",
    # Jukebox BGM titles (31 tracks)
    "msg_juke00": "柊町 School days",
    "msg_juke01": "耀眼日常",
    "msg_juke02": "牵着手一起走吧！",
    "msg_juke03": "圣诞节",
    "msg_juke04": "喧嚣",
    "msg_juke05": "Ambush",
    "msg_juke06": "大混乱",
    "msg_juke07": "苦笑与泄气",
    "msg_juke08": "接送最快理论",
    "msg_juke09": "小公园",
    "msg_juke10": "坡道",
    "msg_juke11": "战友",
    "msg_juke12": "应当守护的世界",
    "msg_juke13": "霞",
    "msg_juke14": "黄昏",
    "msg_juke15": "雨云",
    "msg_juke16": "告白",
    "msg_juke17": "拥抱",
    "msg_juke18": "墓碑",
    "msg_juke19": "高贵之血",
    "msg_juke20": "联合国军",
    "msg_juke21": "悄然逼近的不安",
    "msg_juke22": "前哨",
    "msg_juke23": "Dogfight",
    "msg_juke24": "Revel yell!",
    "msg_juke25": "迎击",
    "msg_juke26": "咆哮之魂",
    "msg_juke27": "I will -pf version",
    "msg_juke28": "心",
    "msg_juke29": "喀嚓喀嚓！",
    "msg_juke30": "赌上骄傲",
    # System dialogs & save/load prompts
    "msg_go_title": "即将返回标题画面。\t确认继续吗？\t未保存的进度等将会丢失。",
    "msg_query_load": "读取存档并恢复游戏。\t当前进度不会被保存。\t确认继续吗？",
    "msg_query_save": "将覆盖现有存档。\t确认继续吗？",
    "msg_now_load": "正在读取…",
    "msg_now_save": "正在保存…",
    "msg_query_exit": "即将退出应用程序。\t确认继续吗？",
    "msg_reboot": "即将重新启动应用程序。\t未保存的进度等将会丢失。\t确认继续吗？",
    "msg_reboot2": "即将重新启动应用程序。\t确认继续吗？\t未保存的进度等\t将会丢失。",
    "msg_lowreso": "将以低分辨率模式启动。\t此项可在选项画面中进行更改。",
    # Option / Settings menu
    "msg_soundsec": "音量",
    "msg_master": "主音量",
    "msg_bgm": "音乐",
    "msg_voice": "语音",
    "msg_se": "游戏音效",
    "msg_menu": "菜单音效",
    "msg_cvsec": "角色语音开关",
    "msg_cvvol": "语音音量",
    "msg_cvdesc": "长按可调整音量",
    "msg_vostsec": "语音停止条件",
    "msg_vostsecm": "语音停止条件",
    "msg_vostevery": "默认",
    "msg_vostplay": "防止语音\t重叠播放",
    "msg_vostspk": "防止同一说话人\t的语音重叠播放",
    "msg_langsec": "文本",
    "msg_lang": "语言切换",
    "msg_langat": "自动",
    "msg_langja": "日语",
    "msg_langen": "简体中文",
    "msg_textspeed": "文字显示时长",
    "msg_autospeed": "自动播放文字速度",
    "msg_pagespeed": "消息等待时间",
    "msg_sample": "这是一段示例文本。\t按此字数计算，切换间隔约为图示时间。",
    "msg_sample_s": "这是示例文本。",
    "msg_viewsec": "画面",
    "msg_full": "全屏显示",
    "msg_vision2": "剧情画面显示设置",
    "msg_vision_pc": "右键拖拽移动",
    "msg_vision_sp": "双指触控＋滑动移动",
    "msg_vision_pc1": "拉伸显示\t（适配主机/显示设备）",
    "msg_vision_pc2": "固定显示\t（匹配原版游戏显示区域）",
    "msg_low": "低分辨率模式运行",
    "msg_autoskipsec": "自动播放·快进设置",
    "msg_skipstop_pc": "触控或按键时解除“快进”",
    "msg_skipstop_sp": "轻触时停止快进",
    "msg_branchstop": "出现选项时解除“快进”",
    "msg_unreadskip": "首次浏览的场景也继续“快进”",
    "msg_skipresume": "遇到未读文本时解除“快进状态”",
    "msg_autostop_pc": "触控或按键时解除“自动播放”",
    "msg_autostop_sp": "轻触解除自动播放",
    "msg_autonext_pc": "“自动播放中”触控或按键时翻页",
    "msg_autonext_sp": "自动播放中轻触翻页",
    "msg_systemsec": "系统设置",
    "msg_hidecursor": "无操作一段时间后隐藏鼠标指针",
    "msg_vorbidss": "自动模式下禁止启动屏保",
    "msg_advance": "高级设置",
    "msg_reset": "恢复默认设置",
    "msg_cfm_reset": "将各项设置恢复为默认值。\t确认继续吗？",
    "msg_manual": "操作说明",
    "msg_controller": "手柄设置",
    "msg_vibration": "震动",
    "msg_holding": "手柄握持方式",
    "msg_grip_h": "双手握持",
    "msg_grip_v": "单手握持",
    # Title / Scenario select / Gallery
    "msg_ts_g0": "Muv-Luv EXTRA",
    "msg_ts_g1": "Muv-Luv UNLIMITED",
    "msg_ts_ret": "返回",
    "msg_chk_ext": "确认开始 Muv-Luv EXTRA 吗？",
    "msg_chk_unl": "确认开始 Muv-Luv UNLIMITED 吗？",
    "msg_selsc": "请选择要开始的篇章",
    "msg_seldesc": "若您是首次游玩《Muv-Luv》，\t强烈建议从“EXTRA篇”开始体验。",
    "msg_switchpg": "切换页面",
    "msg_crate": "相册完成度",
    "msg_endlist": "结局列表",
    "msg_load_lc0": "尚未购买“Muv-Luv Unlimited”，无法读取。",
    "msg_start_lc0": "尚未购买“Muv-Luv Unlimited”，无法开始。",
    "msg_rest_no": "没有需要恢复的已购项目。",
    "msg_rest_yes": "已恢复已购项目。现已可游玩“Muv-Luv Unlimited”。",
    "msg_buy": "感谢您的购买。现已可游玩“Muv-Luv Unlimited”。",
    "msg_resbtn": "恢复购买",
}


def build_zh_uistring_epk(
    jp_epk_bytes: bytes,
    en_epk_bytes: bytes,
    so_bytes: bytes,
) -> Tuple[bytes, dict]:
    """Decode JP `uistring.epk`, localize all UI & option strings to Simplified Chinese, and re-encrypt."""
    del en_epk_bytes  # JP table is the canonical master table (preserves BGM asset paths)
    jp_text = decode_uistring_epk(jp_epk_bytes, so_bytes)

    magic, header, rows = parse_uistring_table(jp_text)
    translated_count = 0
    tracked_entries = 0
    missing_labels: List[str] = []

    for cols in rows:
        if len(cols) < 3:
            continue
        label = cols[1].strip()
        if label in ZH_BY_LABEL:
            tracked_entries += 1
            cols[2] = ZH_BY_LABEL[label]
            translated_count += 1
        elif label and cols[2].strip():
            tracked_entries += 1
            missing_labels.append(label)

    zh_text = serialize_uistring_table(magic, header, rows)
    m2, h2, r2 = parse_uistring_table(zh_text)
    assert (m2, h2, len(r2)) == (magic, header, len(rows))

    encoded = encode_uistring_epk(zh_text, so_bytes)
    decoded_back = decode_uistring_epk(encoded, so_bytes)
    assert decoded_back == zh_text, "Encoded uistring.epk failed round-trip verification"

    stats = {
        "total_rows": len(rows),
        "translated_entries": translated_count,
        "tracked_entries": tracked_entries,
        "missing_labels": missing_labels,
        "plaintext_bytes": len(zh_text.encode("utf-8")),
        "encrypted_bytes": len(encoded),
    }
    return encoded, stats


def patch_jp_uistring_lang_label(
    jp_epk_bytes: bytes,
    so_bytes: bytes,
    en_label: str = "中国語",
) -> bytes:
    """Keep Japanese `uistring.epk` intact while renaming the EN slot option to Chinese."""
    jp_text = decode_uistring_epk(jp_epk_bytes, so_bytes)
    magic, header, rows = parse_uistring_table(jp_text)
    for cols in rows:
        if len(cols) >= 3 and cols[1].strip() == "msg_langen":
            cols[2] = en_label
            break
    patched_text = serialize_uistring_table(magic, header, rows)
    encoded = encode_uistring_epk(patched_text, so_bytes)
    decoded_back = decode_uistring_epk(encoded, so_bytes)
    assert decoded_back == patched_text, "Encoded JP uistring.epk failed round-trip verification"
    return encoded
