"""Pure-Python decoder and re-encoder for Muv-Luv Alternative REMASTERED `uistring.epk` tables.

Reverse-engineered from `libnative-activity.so`:
  - `DatabasePackBase::loadEpk` -> `smash::fw::util::Crypt::decode` -> `purchase::Crypt::decode`
  - `purchase::BlowFish` uses a custom 5,120-byte initial state table (`datas_`) at offset
    `0x37F1314` in Muv-Luv Alternative REMASTERED v1.2.43 `libnative-activity.so`.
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
DATAS_OFFSET_IN_SO = 0x37F1314


def _load_blowfish_init_from_so(so_bytes: bytes) -> Tuple[List[int], List[List[int]]]:
    off = DATAS_OFFSET_IN_SO
    p_init = list(struct.unpack_from(">18I", so_bytes, off))
    s_init = [
        list(struct.unpack_from(">256I", so_bytes, off + 72 + box * 1024))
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


# Complete Simplified Chinese translations for Muv-Luv Alternative REMASTERED uistring.epk
ZH_BY_LABEL: Dict[str, str] = {
    "cap_back": "返回",
    "cap_decide": "确定",
    "cap_cancel": "取消",
    "cap_sort": "排序",
    "cap_close": "关闭",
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
    # Shared legacy / Gallery labels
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
    # Alternative Episode headings
    "msg_ep00": "序幕",
    "msg_ep01": "第1章 逝去岁月的微光",
    "msg_ep02": "第2章 战士啊，切莫发问",
    "msg_ep03": "第3章 纵贯孤岛",
    "msg_ep04": "第4章 无报的荣光",
    "msg_ep05": "第5章 归途",
    "msg_ep06": "第6章 望蜀的凡间",
    "msg_ep07": "第7章 不可饶恕之人",
    "msg_ep08": "第8章 泪落之尽头",
    "msg_ep09": "第9章 无尽之战",
    "msg_ep10": "第10章 震颤的时空",
    "msg_ep11": "最终章",
    "msg_ep12": "第10章 震颤的时空",
    "msg_ep99": "片头动画",
    # Alternative Chapter titles
    "msg_ep00cp00": "明星作战",
    "msg_ep01cp00": "重演的噩梦",
    "msg_ep01cp01": "重逢",
    "msg_ep02cp00": "战斗的开端",
    "msg_ep02cp01": "美琴归队",
    "msg_ep02cp02": "基础训练",
    "msg_ep02cp03": "武的报告",
    "msg_ep02cp04": "BETA登陆新潟",
    "msg_ep03cp00": "综合战斗技术评估演习 第1日",
    "msg_ep03cp01": "综合战斗技术评估演习 第2日",
    "msg_ep03cp02": "综合战斗技术评估演习 第3日",
    "msg_ep03cp03": "综合战斗技术评估演习 第4日",
    "msg_ep04cp00": "卫士适应性评估",
    "msg_ep04cp01": "吹雪列装",
    "msg_ep04cp02": "阻止驱逐舰坠毁",
    "msg_ep04cp03": "珠濑副秘书长来访",
    "msg_ep04cp04": "新OS测试",
    "msg_ep05cp00": "传送实验开始",
    "msg_ep05cp01": "与霞同居",
    "msg_ep05cp02": "霞的真面目",
    "msg_ep05cp03": "与霞约会",
    "msg_ep06cp00": "悄然逼近的战火",
    "msg_ep06cp01": "帝都动乱",
    "msg_ep06cp02": "出击命令",
    "msg_ep06cp03": "横滨基地遭围",
    "msg_ep06cp04": "阴郁的待命",
    "msg_ep06cp05": "战场之路",
    "msg_ep06cp06": "悠阳登场",
    "msg_ep06cp07": "逼近的起义部队",
    "msg_ep06cp08": "龟石峠",
    "msg_ep06cp09": "空降强袭",
    "msg_ep06cp10": "各自的战斗",
    "msg_ep06cp11": "作战简报",
    "msg_ep06cp12": "宿命",
    "msg_ep06cp13": "终息",
    "msg_ep07cp00": "回收算式",
    "msg_ep07cp01": "第207卫士训练小队解散仪式",
    "msg_ep07cp02": "XM3实机测试",
    "msg_ep07cp03": "麻理茉之死",
    "msg_ep07cp04": "逃亡",
    "msg_ep07cp05": "紧追不舍的因果",
    "msg_ep07cp06": "征兆",
    "msg_ep07cp07": "决意",
    "msg_ep07cp08": "绝望",
    "msg_ep07cp09": "纯夏的日记",
    "msg_ep07cp10": "重返战场",
    "msg_ep08cp00": "00元件",
    "msg_ep08cp01": "配属女武神中队",
    "msg_ep08cp02": "精神错乱的纯夏",
    "msg_ep08cp03": "理论课程",
    "msg_ep08cp04": "不知火运抵",
    "msg_ep08cp05": "武的成果",
    "msg_ep09cp00": "甲21号作战发令",
    "msg_ep09cp01": "作战前夜",
    "msg_ep09cp02": "全军总攻开始",
    "msg_ep09cp03": "A-01突击",
    "msg_ep09cp04": "轨道空降部队突入",
    "msg_ep09cp05": "死守防线",
    "msg_ep09cp06": "月咏之战",
    "msg_ep09cp07": "人类的反击",
    "msg_ep09cp08": "00元件救援命令",
    "msg_ep09cp09": "柏木阵亡",
    "msg_ep09cp10": "美知留阵亡",
    "msg_ep09cp11": "战后简报",
    "msg_ep09cp12": "小队长任命",
    "msg_ep09cp13": "躲避武的纯夏",
    "msg_ep09cp14": "争执",
    "msg_ep09cp15": "交融的心",
    "msg_ep09cp16": "BETA来袭",
    "msg_ep09cp17": "未完成的王牌",
    "msg_ep09cp18": "BETA的佯攻",
    "msg_ep09cp19": "第2跑道攻防战",
    "msg_ep09cp20": "纯夏的警告",
    "msg_ep09cp21": "反应堆停机命令",
    "msg_ep09cp22": "突击前卫哨戒",
    "msg_ep09cp23": "遥阵亡",
    "msg_ep09cp24": "茜遭击落",
    "msg_ep09cp25": "反应堆爆破命令",
    "msg_ep09cp26": "90号机库激战",
    "msg_ep09cp27": "武回归α2",
    "msg_ep09cp28": "水月阵亡",
    "msg_ep09cp29": "武的梦境",
    "msg_ep09cp30": "樱花作战",
    "msg_ep09cp31": "片刻安宁",
    "msg_ep09cp32": "出击报告",
    "msg_ep10cp00": "拂晓出击",
    "msg_ep10cp01": "轨道空降",
    "msg_ep10cp02": "原始巢穴",
    "msg_ep10cp03": "作战变更",
    "msg_ep10cp04": "S-11爆破",
    "msg_ep10cp05": "千鹤·慧阵亡",
    "msg_ep10cp06": "壬姬·美琴阵亡",
    "msg_ep10cp07": "甲号目标",
    "msg_ep10cp08": "冥夜阵亡",
    "msg_ep10cp09": "揭晓的真相",
    "msg_ep10cp10": "归还",
    "msg_ep11cp00": "Muv-Luv",
    "msg_ep12cp00": "千鹤的遗书",
    "msg_ep12cp01": "慧的遗书",
    "msg_ep12cp02": "壬姬的遗书",
    "msg_ep12cp03": "美琴的遗书",
    "msg_ep99cp00": "迈向未来的咆哮",
    "msg_ep99cp01": "0-GRAVITY",
    # Save-slot scenario/date titles
    "game/scr/10月21日（日）　Ｃ専用プロローグ.xml": "序幕",
    "game/scr/10月22日（月）　バッドエンドカウンターあり.xml": "第1章 10月22日（周一）",
    "game/scr/10月24日（水）もしくは25日（木）.xml": "第1章 10月24日（周三）",
    "game/scr/10月25日（木）もしくは26日（金）.xml": "第2章 10月25日（周四）",
    "game/scr/11月01日（木）　美琴復帰　バッドエンドカウンターあり.xml": "第2章 11月01日（周四）",
    "game/scr/11月02日（金）.xml": "第2章 11月02日（周五）",
    "game/scr/11月08日（木）　バッドエンドカウンターあり.xml": "第2章 11月08日（周四）",
    "game/scr/11月11日（日）A　休日.xml": "第2章 11月11日（周日）",
    "game/scr/11月11日（日）B　総合戦闘技術評価演習　バッドエンドカウンターあり.xml": "第2章 11月11日（周日）",
    "game/scr/11月11日（日）B01.xml": "第3章 11月11日（周日）",
    "game/scr/11月11日（日）B02.xml": "第3章 11月11日（周日）",
    "game/scr/11月11日（日）B03.xml": "第3章 11月11日（周日）",
    "game/scr/11月11日（日）B04.xml": "第3章 11月11日（周日）",
    "game/scr/11月11日（日）B05.xml": "第3章 11月11日（周日）",
    "game/scr/11月11日（日）B90.xml": "第3章 11月11日（周日）",
    "game/scr/11月11日（日）C　Cパート継続条件判断.xml": "第3章 11月11日（周日）",
    "game/scr/11月21日（水）もしくは22日（木）.xml": "第4章 11月21日（周三）",
    "game/scr/11月23日（金）もしくは11月24日（土）.xml": "第4章 11月23日（周五）",
    "game/scr/11月27日（火）.xml": "第4章 11月27日（周二）",
    "game/scr/11月28日（水）　珠瀬事務次官来訪.xml": "第4章 11月28日（周三）",
    "game/scr/11月29日（木）　模擬戦.xml": "第4章 11月29日（周四）",
    "game/scr/11月30日（金）　転送実験.xml": "第5章 11月30日（周五）",
    "game/scr/12月01日（土）　A世界1、2回目.xml": "第5章 12月01日（周六）",
    "game/scr/12月02日（日）　A世界3回目.xml": "第5章 12月02日（周日）",
    "game/scr/12月02日（日）　A世界3回目_02.xml": "第5章 12月02日（周日）",
    "game/scr/12月03日（月）　霞デート.xml": "第5章 12月03日（周一）",
    "game/scr/12月04日（火）　クーデター伏線.xml": "第6章 12月04日（周二）",
    "game/scr/12月05日（水）　クーデター勃発.xml": "第6章 12月05日（周三）",
    "game/scr/12月05日（水）　クーデター勃発_02.xml": "第6章 12月05日（周三）",
    "game/scr/12月05日（水）　クーデター勃発_03.xml": "第6章 12月05日（周三）",
    "game/scr/12月06日（木）　クーデター解決.xml": "第6章 12月06日（周四）",
    "game/scr/12月06日（木）　クーデター解決02.xml": "第6章 12月06日（周四）",
    "game/scr/12月06日（木）　クーデター解決03.xml": "第6章 12月06日（周四）",
    "game/scr/12月06日（木）　クーデター解決04.xml": "第6章 12月06日（周四）",
    "game/scr/12月08日（土）　許されざる者　A世界へ.xml": "第7章 12月06日（周四）",
    "game/scr/12月09日（日）　理論回収.xml": "第7章 12月09日（周日）",
    "game/scr/12月10日（月）　演習.xml": "第7章 12月10日（周一）",
    "game/scr/12月10日（月）　演習_02.xml": "第7章 12月10日（周一）",
    "game/scr/12月10日（月）　演習_03.xml": "第7章 12月10日（周一）",
    "game/scr/12月13日（木）.xml": "平行世界 12月13日（周四）",
    "game/scr/12月14日（金）.xml": "平行世界 12月14日（周五）",
    "game/scr/12月15日（土）.xml": "平行世界 12月15日（周六）",
    "game/scr/12月16日（日）.xml": "平行世界 12月16日（周日）",
    "game/scr/12月17日（月）A.xml": "平行世界 12月17日（周一）",
    "game/scr/12月17日（月）B　涙落ちる果て　.xml": "第8章 12月17日（周一）",
    "game/scr/12月18日（火）　.xml": "第8章 12月18日（周二）",
    "game/scr/12月19日（水）.xml": "第8章 12月19日（周三）",
    "game/scr/12月20日（木）.xml": "第8章 12月20日（周四）",
    "game/scr/12月21日（金）.xml": "第8章 12月21日（周五）",
    "game/scr/12月22日（土）.xml": "第8章 12月22日（周六）",
    "game/scr/12月23日（日）終わりなき戦い　.xml": "第9章 12月22日（周六）",
    "game/scr/12月24日（月）　甲２１号作戦前夜　.xml": "第9章 12月24日（周一）",
    "game/scr/12月25日（火）　甲２１号作戦.xml": "第9章 12月25日（周二）",
    "game/scr/12月25日（火）　甲２１号作戦_02.xml": "第9章 12月25日（周二）",
    "game/scr/12月25日（火）　甲２１号作戦_03.xml": "第9章 12月25日（周二）",
    "game/scr/12月25日（火）　甲２１号作戦_04.xml": "第9章 12月25日（周二）",
    "game/scr/12月25日（火）　甲２１号作戦_05.xml": "第9章 12月25日（周二）",
    "game/scr/12月26日（水）　.xml": "第9章 12月26日（周三）",
    "game/scr/12月27日（木）.xml": "第9章 12月27日（周四）",
    "game/scr/12月28日（金）　.xml": "第9章 12月28日（周五）",
    "game/scr/12月29日（土） 基地防衛戦01.xml": "第9章 12月29日（周六）",
    "game/scr/12月29日（土） 基地防衛戦02.xml": "第9章 12月29日（周六）",
    "game/scr/12月29日（土） 基地防衛戦03.xml": "第9章 12月29日（周六）",
    "game/scr/12月29日（土） 基地防衛戦04.xml": "第9章 12月29日（周六）",
    "game/scr/12月29日（土） 基地防衛戦05.xml": "第9章 12月29日（周六）",
    "game/scr/12月29日（土） 基地防衛戦06.xml": "第9章 12月29日（周六）",
    "game/scr/12月29日（土）.xml": "第9章 12月29日（周六）",
    "game/scr/12月30日（日）.xml": "第9章 12月29日（周六）",
    "game/scr/12月31日（月）.xml": "第9章 12月29日（周六）",
    "game/scr/13月01日（火） 桜花作戦01.xml": "第10章 1月1日（周二）",
    "game/scr/13月01日（火） 桜花作戦02.xml": "第10章 1月1日（周二）",
    "game/scr/13月01日（火） 桜花作戦03.xml": "第10章 1月1日（周二）",
    "game/scr/13月01日（火） 桜花作戦04.xml": "第10章 1月1日（周二）",
    "game/scr/13月01日（火） 桜花作戦05.xml": "第10章 1月1日（周二）",
    "game/scr/13月01日（火） 桜花作戦06.xml": "第10章 1月1日（周二）",
    "game/scr/13月01日（火） 桜花作戦07.xml": "第10章 1月1日（周二）",
    "game/scr/13月02日（水）.xml": "第10章 1月2日（周三）",
    "game/scr/13月03日エピローグ.xml": "最终章 Muv-Luv",
    "game/scr/90FinallyEndingWork.xml": "最终章 Muv-Luv",
    "game/scr/10月22日（月）　バッドエンドカウンターあり.xml,0": "第1章 10月23日（周二）",
    "game/scr/10月24日（水）もしくは25日（木）.xml,0": "第1章 10月25日（周四）",
    "game/scr/10月25日（木）もしくは26日（金）.xml,0": "第2章 10月26日（周五）",
    "game/scr/10月22日（月）　バッドエンドカウンターあり.xml,1": "第1章 10月22日（周一）",
    "game/scr/10月24日（水）もしくは25日（木）.xml,1": "第1章 10月24日（周三）",
    "game/scr/10月25日（木）もしくは26日（金）.xml,1": "第2章 10月25日（周四）",
}


def build_zh_uistring_epk(
    jp_epk_bytes: bytes,
    en_epk_bytes: bytes,
    so_bytes: bytes,
) -> Tuple[bytes, dict]:
    """Decode JP `uistring.epk`, localize all UI, chapter & save-slot strings, and re-encrypt."""
    del en_epk_bytes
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
