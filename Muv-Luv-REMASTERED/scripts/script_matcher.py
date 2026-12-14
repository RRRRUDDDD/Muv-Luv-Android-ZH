"""Script matcher and text converter: aligns PC MUV-LUV1.1 cnpack translations to Android .egpack files.

Matching strategy:
  1. Each PC `txt\\NN.tbl` stores 16-byte records starting at byte offset 8:
       (key0, h1, h2, 0) where h1 = djb2_zero(original_jp_cp932_bytes).
     Android `.egpack` Japanese lines differ from PC rUGP strings only in:
       - control escapes: \\w -> \\x03, \\p -> \\x01, \\n -> \\n
       - dialogue speaker prefix: PC prepends `【Speaker】` inside the string,
         whereas Android stores speakers separately in `__speakers__.egpack`.
  2. File-level mapping (101 Android story .egpack <-> 101 PC story txt\\NN):
     Unique-hash voting maps 100/101 files unambiguously; the single remaining
     unmatched story file is paired with the remaining story script of matching size.
  3. Line-level alignment inside each file:
     - Exact cryptographic hash anchors (h1 match, plus exact control-code
       variants for \\f / \\k) form a dense monotonic skeleton via Longest
       Increasing Subsequence (LIS), naturally jumping over H-scenes removed
       from the all-ages Android REMASTERED edition.
     - Unique hash hits dropped by LIS due to a tiny local line-order swap
       within a small window are rescued only when unique and unused.
     - In unequal-length gaps, multi-candidate hash hits are accepted only when
       all candidates produce the exact same cleaned Chinese line.
     - Any remaining non-\\f story rows (such as 81B ending monologue, empty-JP
       English lines, or all-ages rewritten lines) are filled from the curated
       supplemental translation table `extra_zh_补丁.json` keyed by row ID.
"""

from __future__ import annotations

import bisect
import html
import json
import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .cnpack import CnPack, _djb2_h2, _djb2_zero
from .egpack import EgPackFile, KEY_EN, KEY_ID, KEY_JP, parse_egpack

EXTRA_ZH_PATH = Path(__file__).resolve().with_name("extra_zh_补丁.json")

# Top recurring JP speaker names for fast prefix hash probing
DEFAULT_JP_SPEAKERS: Tuple[str, ...] = (
    "武", "純夏", "冥夜", "千鶴", "慧", "壬姫", "尊人", "美琴",
    "夕呼", "麻理茉", "霞", "真那", "巽", "雪乃", "美凪", "茜",
    "鎧衣", "珠瀬", "榊", "彩峰", "御剣", "鑑", "白銀",
    "女子生徒", "男子生徒", "生徒", "先生", "店員", "兵士", "オペレーター",
)

# Common JP -> CN speaker name pairs (derived from PC names.txt & standard character names)
BASE_SPEAKER_MAP: Dict[str, str] = {
    "白銀": "白银",
    "武": "武",
    "白銀武": "白银武",
    "鑑": "鉴",
    "純夏": "纯夏",
    "鑑純夏": "鉴纯夏",
    "御剣": "御剑",
    "冥夜": "冥夜",
    "御剣冥夜": "御剑冥夜",
    "珠瀬": "珠濑",
    "壬姫": "壬姬",
    "珠瀬壬姫": "珠濑壬姬",
    "榊": "榊",
    "千鶴": "千鹤",
    "榊千鶴": "榊千鹤",
    "彩峰": "彩峰",
    "慧": "慧",
    "彩峰慧": "彩峰慧",
    "鎧衣": "铠衣",
    "尊人": "尊人",
    "美琴": "美琴",
    "鎧衣尊人": "铠衣尊人",
    "鎧衣美琴": "铠衣美琴",
    "社": "社",
    "霞": "霞",
    "社霞": "社霞",
    "神宮司": "神宫司",
    "麻理茉": "麻理茉",
    "神宮司麻理茉": "神宫司麻理茉",
    "香月": "香月",
    "夕呼": "夕呼",
    "香月夕呼": "香月夕呼",
    "月詠": "月咏",
    "真那": "真那",
    "月詠真那": "月咏真那",
    "神代": "神代",
    "巽": "巽",
    "神代巽": "神代巽",
    "巴": "巴",
    "雪乃": "雪乃",
    "巴雪乃": "巴雪乃",
    "戎": "戎",
    "美凪": "美凪",
    "戎美凪": "戎美凪",
    "涼宮": "凉宫",
    "茜": "茜",
    "涼宮茜": "凉宫茜",
    "速瀬": "速濑",
    "水月": "水月",
    "柏木": "柏木",
    "晴子": "晴子",
    "宗像": "宗像",
    "美冴": "美冴",
    "風間": "风间",
    "祷子": "祷子",
    "涼宮遙": "凉宫遥",
    "遙": "遥",
    "女子生徒": "女学生",
    "男子生徒": "男学生",
    "女子生徒Ａ": "女学生Ａ",
    "女子生徒Ｂ": "女学生Ｂ",
    "男子生徒Ａ": "男学生Ａ",
    "男子生徒Ｂ": "男学生Ｂ",
    "衛士": "卫士",
    "兵士": "士兵",
    "オペレーター": "操作员",
    "アナウンス": "广播",
    "テレビ": "电视",
    "店員": "店员",
    "店主": "店主",
    "男": "男",
    "女": "女",
    "老人": "老人",
    "少年": "少年",
    "少女": "少女",
    "母": "母亲",
    "父": "父亲",
    "医者": "医生",
    "医師": "医生",
    "教官": "教官",
    "司令": "司令",
    "隊長": "队长",
    "隊員": "队员",
    "訓練兵": "训练兵",
    "職員": "职员",
    "整備兵": "整备兵",
    "警備兵": "警备兵",
    "警備アナウンス": "警备广播",
    "車内アナウンス": "车内广播",
    "珠瀬事務次官": "珠濑副秘书长",
    "クラスのみんな": "全班同学",
    "客": "客人",
    "みんな": "大家",
    "全員": "全员",
    "声": "声音",
    "謎の声": "神秘声音",
    "？？？": "？？？",
    # Additional speakers from __speakers__.egpack
    "おじさん": "大叔",
    "おじさん１": "大叔１",
    "おじさん２": "大叔２",
    "おばさん": "大妈",
    "おばさん１": "大妈１",
    "おばさん２": "大妈２",
    "おんなのこ": "女孩子",
    "お婆さん": "老奶奶",
    "すみか": "纯夏",
    "たける": "武",
    "まりも": "麻理茉",
    "めいや": "冥夜",
    "イエロー": "黄",
    "イヌ": "狗",
    "カスミ": "霞",
    "カップルの女": "情侣女",
    "カップルの男": "情侣男",
    "カップル女": "情侣女",
    "カップル男": "情侣男",
    "ガキ": "小鬼",
    "クラスの女子": "班里的女生",
    "クラスの女子１": "班里的女生１",
    "クラスの女子２": "班里的女生２",
    "クラスの女子３": "班里的女生３",
    "クラスの女子４": "班里的女生４",
    "クラスの男子": "班里的男生",
    "クラスの男子１": "班里的男生１",
    "クラスの男子２": "班里的男生２",
    "クラスメイト": "同学",
    "クラスメイトの女２": "女同学２",
    "クラスメイトの男女": "男女同学",
    "クラスメイトの男１": "男同学１",
    "グリーン": "绿",
    "シャベルちゃん": "沙维尔",
    "タケル": "武",
    "ナンパ男": "搭讪男",
    "ブラウン": "棕",
    "ブルー": "蓝",
    "ユウタ": "勇太",
    "レッド": "红",
    "一同": "众人",
    "主将": "队长",
    "京塚": "京冢",
    "係員": "工作人员",
    "冥夜・慧・美琴": "冥夜・慧・美琴",
    "司会": "司仪",
    "基地司令": "基地司令",
    "女の子": "女孩子",
    "女共": "女人们",
    "女子部員たち": "女社员们",
    "女子部員１": "女社员１",
    "女子部員２": "女社员２",
    "女子部員３": "女社员３",
    "女性の声": "女声",
    "女１": "女１",
    "女２": "女２",
    "女２・３": "女２・３",
    "女３": "女３",
    "委員長": "班长",
    "子供": "孩子",
    "川副": "川副",
    "巴・戎": "巴・戎",
    "師岡": "师冈",
    "師岡・川副": "师冈・川副",
    "怪人": "怪人",
    "支配人": "经理",
    "料理長": "厨师长",
    "千鶴の母": "千鹤的母亲",
    "武の母": "武的母亲",
    "武・まりも": "武・麻理茉",
    "武・冥夜": "武・冥夜",
    "武・尊人": "武・尊人",
    "武・慧": "武・慧",
    "武・美琴": "武・美琴",
    "沙霧": "沙雾",
    "犬": "狗",
    "玄丞斎": "玄丞斋",
    "玄丞斎・甚五郎": "玄丞斋・甚五郎",
    "甚五郎": "甚五郎",
    "男の子": "男孩子",
    "看護婦": "护士",
    "神代・巴": "神代・巴",
    "神代・巴・戎": "神代・巴・戎",
    "神代・巴・武": "神代・巴・武",
    "神代・戎": "神代・戎",
    "神官": "神官",
    "簀巻き": "席子卷",
    "翠子": "翠子",
    "衛兵たち": "卫兵们",
    "近所のおじさん１": "附近的大叔１",
    "近所のおばさん１": "附近的大妈１",
    "門兵１": "门兵１",
    "門兵２": "门兵２",
    "鷹嘴": "鹰嘴",
}

# Fallback EN -> ZH map for __speakers__.egpack rows where JP is empty
EN_SPEAKER_MAP: Dict[str, str] = {
    "Female Classmate": "女同学",
    "Kei": "慧",
    "Marimo": "麻理茉",
    "Voice": "声音",
}

# Empty-JP speaker rows whose corresponding empty-JP dialogues are filled in both JP/EN slots
EN_SPEAKER_SYNC_BOTH: Set[str] = {"Kei", "Marimo", "Voice"}

# Verified punctuation/typo fixes in PC cnpack source lines, keyed by Android KEY_ID
EXACT_TEXT_FIXES: Dict[str, str] = {
    "game_t17400": "「是、是吗～……诶嘿嘿……小、小武觉得呢？」\\p",
    "game_t30307": "糟糕……镇、镇静不下来了啊。\\p",
    "game_t30681": "「……所以我才说『算了』」\\p",
    "game_t31234": "「不要问我呀」\\p",
    "game_t37848": "「首先是……扔布袋」\\p",
    "game_t46756": "「帝、帝国斯卫军……（注：日语『斯衛』，跟『近衛』发音同为『ＫＯＮＯＥ』，该名词自『近衛軍』变化而来）」\\p",
}

# Normalize residual Traditional/JP kanji character names & terms from PC cnpack into Simplified Chinese
# (translator notes inside （注：...） / 【注：...】 are left intact).
NAME_SIMPLIFY_MAP: Tuple[Tuple[str, str], ...] = (
    ("白銀", "白银"),
    ("純夏", "纯夏"),
    ("御剣", "御剑"),
    ("珠瀬", "珠濑"),
    ("月詠", "月咏"),
    ("鎧衣", "铠衣"),
    ("千鶴", "千鹤"),
    ("涼宮", "凉宫"),
    ("神宮司", "神宫司"),
    ("師岡", "师冈"),
    ("师岡", "师冈"),
    ("沙霧", "沙雾"),
    ("鷹嘴", "鹰嘴"),
    ("京塚", "京冢"),
    ("玄丞斎", "玄丞斋"),
    ("築地", "筑地"),
    ("剛田", "刚田"),
    ("石沢", "石泽"),
    ("中島", "中岛"),
    ("津島", "津岛"),
    ("長谷川貴史", "长谷川贵史"),
    ("鈴木", "铃木"),
    ("渡辺恵子", "渡边惠子"),
    ("紅蓮", "红莲"),
    ("道場", "道场"),
    ("強化", "强化"),
    ("防衛陸軍", "防卫陆军"),
    ("部隊", "部队"),
    ("鑑", "鉴"),
    ("純", "纯"),
    ("銀", "银"),
    ("涼", "凉"),
    ("鎧", "铠"),
    ("霧", "雾"),
    ("鷹", "鹰"),
    ("塚", "冢"),
    ("斎", "斋"),
    ("築", "筑"),
    ("別", "别"),
    ("後", "后"),
)

_SPEAKER_PREFIX_RE = re.compile(r"^【([^】]+)】")
_PC_ESC_RE = re.compile(r"\\0[1-9]")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_TRAIL_WS_RE = re.compile(r"[ \u3000]+$")
_TRANSLATOR_NOTE_RE = re.compile(r"(（(?:译)?注：[^）]*）|【(?:译)?注：[^】]*】)")
_TRAIL_CTRL_RE = re.compile(r"((?:\\[fkpwn])+)$")
_XML_MSG_RE = re.compile(r"<message\s+([^>]+?)/?>")
_XML_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


@dataclass
class CnScriptData:
    script_num: int
    lines: List[str]
    hashes: List[int]  # h1 per line index (aligned with lines)
    hashes_h2: List[int] = field(default_factory=list)
    hash_to_lines: Dict[int, List[int]] = field(default_factory=dict)


@dataclass
class FileMatchReport:
    egpack_name: str
    cn_script_num: int
    total_rows: int
    exact_hash_rows: int
    gap_aligned_rows: int
    unmatched_rows: int


@dataclass
class MatchSummary:
    total_files: int = 0
    matched_files: int = 0
    total_story_rows: int = 0
    translated_story_rows: int = 0
    exact_hash_rows: int = 0
    gap_aligned_rows: int = 0
    speaker_rows_translated: int = 0
    speaker_rows_total: int = 0
    theater_rows_translated: int = 0
    theater_rows_total: int = 0
    reports: List[FileMatchReport] = field(default_factory=list)


def load_extra_zh(path: Optional[Path] = None) -> Dict[str, str]:
    target = path if path is not None else EXTRA_ZH_PATH
    if not target.is_file():
        return {}
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {target}")
    return {
        str(k): str(v).replace("\r\n", "\\n").replace("\n", "\\n")
        for k, v in data.items()
    }


def extract_xml_speakers(raw_xmls: Dict[str, bytes]) -> Dict[str, Dict[str, Set[str]]]:
    """Parse `scr/*.xml` `<message speaker=... text=.../>` into `{stem: {jp_text: {speakers}}}`."""
    out: Dict[str, Dict[str, Set[str]]] = {}
    for path, data in raw_xmls.items():
        if not path.endswith(".xml"):
            continue
        stem = path.rsplit("/", 1)[-1][:-4]
        text = data.decode("utf-8", errors="replace")
        t2s: Dict[str, Set[str]] = {}
        for mm in _XML_MSG_RE.finditer(text):
            attrs = dict(_XML_ATTR_RE.findall(mm.group(1)))
            msg_text = html.unescape(attrs.get("text", ""))
            if not msg_text:
                continue
            sp = html.unescape(attrs.get("speaker", ""))
            t2s.setdefault(msg_text, set()).add(sp)
        if t2s:
            out[stem] = t2s
    return out


def jp_to_pc_bytes(jp_text: str, speaker: Optional[str] = None) -> Optional[bytes]:
    """Convert an Android .egpack JP string into PC rUGP CP932 bytes for hashing.

    Android -> PC control-code bijection:
      \\p -> \\x01, \\k -> \\x02, \\w -> \\x03, \\f -> \\x05, \\n -> \\n

    When a line starts with \\f and has a speaker, PC places \\x05 BEFORE `【Speaker】`.
    """
    has_lead_f = jp_text.startswith("\\f")
    body = jp_text[2:] if has_lead_f else jp_text
    s = (
        body.replace("\\w", "\x03")
        .replace("\\p", "\x01")
        .replace("\\k", "\x02")
        .replace("\\f", "\x05")
        .replace("\\n", "\n")
    )
    if speaker:
        s = f"【{speaker}】{s}"
    if has_lead_f:
        s = "\x05" + s
    try:
        return s.encode("cp932")
    except UnicodeEncodeError:
        return None


def _normalize_cn_names(text: str) -> str:
    """Replace residual Traditional/JP kanji character names outside translator notes."""
    parts = _TRANSLATOR_NOTE_RE.split(text)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        for src, dst in NAME_SIMPLIFY_MAP:
            if src in seg:
                seg = seg.replace(src, dst)
        parts[idx] = seg
    return "".join(parts)


def clean_cn_line(cn_line: str, android_jp: str) -> str:
    """Convert a PC cnpack line into a clean Android .egpack string."""
    s = cn_line
    # Strip PC metadata prefixes
    if s.startswith("Tag:"):
        s = s[4:]
    elif s.startswith("Sel:"):
        s = s[4:]

    # Strip leading \05 before speaker prefix removal, and trailing PC pause/page escapes
    while s.startswith("\\05"):
        s = s[3:]
    while s.endswith(("\\01", "\\02", "\\03")):
        s = s[:-3]

    # Preserve mid-line \k (\02 in PC; \01 when Android JP has mid-line \k)
    jp_mid = android_jp[2:] if android_jp.startswith("\\f") else android_jp
    while jp_mid.endswith(("\\n", "\\k", "\\p", "\\w")):
        jp_mid = jp_mid[:-2]
    s = s.replace("\\02", "\\k")
    if "\\k" in jp_mid:
        s = s.replace("\\01", "\\k")

    # Strip remaining PC numeric control escapes (\03 etc.) BEFORE stripping 【Speaker】
    s = _PC_ESC_RE.sub("", s)

    # Strip 【Speaker】 prefix unless Android JP itself starts with 【 (ignoring leading \f)
    jp_body = android_jp[2:] if android_jp.startswith("\\f") else android_jp
    if not jp_body.startswith("【"):
        s = _SPEAKER_PREFIX_RE.sub("", s, count=1)

    # Preserve leading \f control code from Android JP
    if android_jp.startswith("\\f") and not s.startswith("\\f"):
        s = "\\f" + s

    # Preserve exact trailing control suffix from Android JP (\n\k, \k, \p, \n)
    if android_jp.endswith("\\n\\k"):
        while s.endswith(("\\p", "\\k", "\\n")):
            s = s[:-2]
        if jp_mid.strip(" \u3000") and not _TRAIL_WS_RE.search(jp_mid):
            s = _TRAIL_WS_RE.sub("", s)
        s = s + "\\n\\k"
    elif android_jp.endswith("\\k"):
        while s.endswith(("\\p", "\\k")):
            s = s[:-2]
        if jp_mid.strip(" \u3000") and not _TRAIL_WS_RE.search(jp_mid):
            s = _TRAIL_WS_RE.sub("", s)
        s = s + "\\k"
    elif android_jp.endswith("\\p"):
        while s.endswith(("\\p", "\\k")):
            s = s[:-2]
        if jp_mid.strip(" \u3000") and not _TRAIL_WS_RE.search(jp_mid):
            s = _TRAIL_WS_RE.sub("", s)
        s = s + "\\p"
    elif android_jp.endswith("\\n"):
        while s.endswith(("\\p", "\\k")):
            s = s[:-2]
        if not s.endswith("\\n"):
            if jp_mid.strip(" \u3000") and not _TRAIL_WS_RE.search(jp_mid):
                s = _TRAIL_WS_RE.sub("", s)
            s = s + "\\n"
    else:
        while s.endswith(("\\p", "\\k", "\\n")):
            s = s[:-2]
        if jp_mid.strip(" \u3000") and not _TRAIL_WS_RE.search(jp_mid):
            s = _TRAIL_WS_RE.sub("", s)

    return _normalize_cn_names(s)


def _longest_increasing_anchors(pairs: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """Given sorted (android_row, cn_line) candidate pairs (unique android_row),
    return the longest strictly increasing chain in both coordinates.
    """
    if not pairs:
        return []
    tails: List[int] = []
    tail_idx: List[int] = []
    prev: List[int] = [-1] * len(pairs)

    for i, (_r, c) in enumerate(pairs):
        pos = bisect.bisect_left(tails, c)
        if pos == len(tails):
            tails.append(c)
            tail_idx.append(i)
        else:
            tails[pos] = c
            tail_idx[pos] = i
        if pos > 0:
            prev[i] = tail_idx[pos - 1]

    out: List[Tuple[int, int]] = []
    k = tail_idx[-1]
    while k != -1:
        out.append(pairs[k])
        k = prev[k]
    out.reverse()
    return out


class MuvLuvScriptMatcher:
    """Aligns PC MUV-LUV1.1 `cnpack` scripts to Android Muv-Luv REMASTERED `.egpack` tables."""

    def __init__(
        self,
        cnpack: CnPack,
        extra_jp_speakers: Sequence[str] = (),
        extra_zh_map: Optional[Dict[str, str]] = None,
    ) -> None:
        self.cnpack = cnpack
        self.scripts: Dict[int, CnScriptData] = {}
        self.h1_to_scripts: Dict[int, Set[int]] = {}
        self.extra_zh_map: Dict[str, str] = (
            extra_zh_map if extra_zh_map is not None else load_extra_zh()
        )

        self._seen_sp: Set[str] = set()
        self.jp_speakers: List[str] = []
        self.add_jp_speakers(DEFAULT_JP_SPEAKERS)
        self.add_jp_speakers(extra_jp_speakers)

        self._load_cnpack()

    def add_jp_speakers(self, speakers: Sequence[str]) -> None:
        for sp in speakers:
            if sp and sp not in self._seen_sp:
                self._seen_sp.add(sp)
                self.jp_speakers.append(sp)

    def _load_cnpack(self) -> None:
        cn_speakers: List[str] = []
        for i in range(200):
            txt_name = f"txt\\{i:02d}.txt"
            tbl_name = f"txt\\{i:02d}.tbl"
            if txt_name not in self.cnpack.index or tbl_name not in self.cnpack.index:
                continue
            lines = self.cnpack.read_lines_crlf(txt_name)
            tbl = self.cnpack.read_bytes(tbl_name)
            nrec = max(0, (len(tbl) - 8) // 16)
            if len(lines) != nrec:
                raise ValueError(
                    f"cnpack line/table mismatch in {txt_name}: {len(lines)} lines vs {nrec} records"
                )
            hashes: List[int] = []
            hashes_h2: List[int] = []
            h_map: Dict[int, List[int]] = {}
            for r in range(nrec):
                _k0, h1, h2, _z0 = struct.unpack_from("<4I", tbl, 8 + r * 16)
                hashes.append(h1)
                hashes_h2.append(h2)
                if h1:
                    h_map.setdefault(h1, []).append(r)
                    self.h1_to_scripts.setdefault(h1, set()).add(i)
                cleaned_prefix = _PC_ESC_RE.sub("", lines[r])
                mm = _SPEAKER_PREFIX_RE.match(cleaned_prefix)
                if mm:
                    cn_speakers.append(mm.group(1))
            self.scripts[i] = CnScriptData(
                script_num=i,
                lines=lines,
                hashes=hashes,
                hashes_h2=hashes_h2,
                hash_to_lines=h_map,
            )
        self.add_jp_speakers(cn_speakers)

    @staticmethod
    def _match_script_lines(cn_script: CnScriptData, raw_bytes: bytes) -> List[int]:
        """Return record indices matching 64-bit `(h1, h2)` (or `h1` for `Sel:` records where `h2 == 0`)."""
        cands = cn_script.hash_to_lines.get(_djb2_zero(raw_bytes))
        if not cands:
            return []
        h2 = _djb2_h2(raw_bytes)
        return [
            c for c in cands
            if cn_script.hashes_h2[c] == h2
            or (cn_script.hashes_h2[c] == 0 and cn_script.lines[c].startswith("Sel:"))
        ]

    def _row_candidate_hashes(
        self, jp: str, known_speakers: Optional[Set[str]] = None
    ) -> List[int]:
        out: List[int] = []
        seen: Set[int] = set()
        if known_speakers:
            for sp in known_speakers:
                b = jp_to_pc_bytes(jp, sp or None)
                if b is not None:
                    h = _djb2_zero(b)
                    if h not in seen:
                        seen.add(h)
                        out.append(h)
            if out:
                return out

        b = jp_to_pc_bytes(jp)
        if b is not None:
            h = _djb2_zero(b)
            seen.add(h)
            out.append(h)
        for sp in self.jp_speakers:
            bs = jp_to_pc_bytes(jp, sp)
            if bs is not None:
                h = _djb2_zero(bs)
                if h not in seen:
                    seen.add(h)
                    out.append(h)
        return out

    def _row_cn_candidates(
        self,
        jp: str,
        cn_script: CnScriptData,
        known_speakers: Optional[Set[str]] = None,
    ) -> Set[int]:
        """Return exact hash candidate PC line indices in `cn_script` for `jp`."""
        cands: Set[int] = set()
        if known_speakers:
            for sp in known_speakers:
                b = jp_to_pc_bytes(jp, sp or None)
                if b is not None:
                    cands.update(self._match_script_lines(cn_script, b))
            if cands:
                return cands

        b = jp_to_pc_bytes(jp)
        if b is not None:
            cands.update(self._match_script_lines(cn_script, b))
        for sp in self.jp_speakers:
            bs = jp_to_pc_bytes(jp, sp)
            if bs is not None:
                cands.update(self._match_script_lines(cn_script, bs))
        if cands or not jp or jp == "\\f":
            return cands

        # Exact control-code variant fallback: toggle leading \f (\05) or map \k -> \p (\02 -> \01)
        variants: List[str] = []
        if jp.startswith("\\f"):
            variants.append(jp[2:])
        else:
            variants.append("\\f" + jp)
        if "\\k" in jp:
            variants.append(jp.replace("\\k", "\\p"))

        for vjp in variants:
            if known_speakers:
                for sp in known_speakers:
                    vb = jp_to_pc_bytes(vjp, sp or None)
                    if vb is not None:
                        cands.update(self._match_script_lines(cn_script, vb))
                if cands:
                    return cands
            vb = jp_to_pc_bytes(vjp)
            if vb is not None:
                cands.update(self._match_script_lines(cn_script, vb))
            for sp in self.jp_speakers:
                vbs = jp_to_pc_bytes(vjp, sp)
                if vbs is not None:
                    cands.update(self._match_script_lines(cn_script, vbs))
            if cands:
                return cands
        return cands

    def match_files(
        self,
        egpacks: Dict[str, EgPackFile],
        xml_speakers: Optional[Dict[str, Dict[str, Set[str]]]] = None,
    ) -> Dict[str, int]:
        """Return {egpack_name: cn_script_num} for all story .egpack files."""
        story_names = [
            n for n in sorted(egpacks)
            if not n.rsplit("/", 1)[-1].startswith("__") and n.rsplit("/", 1)[-1] != "theater.egpack"
        ]
        mapping: Dict[str, int] = {}
        used_scripts: Set[int] = set()
        low_conf: List[Tuple[str, int]] = []

        for name in story_names:
            epk = egpacks[name]
            stem = name.rsplit("/", 1)[-1][:-7]
            t2s = xml_speakers.get(stem) if xml_speakers else None
            votes: Counter[int] = Counter()
            for r in range(len(epk.rows)):
                jp = epk.get_field(r, KEY_JP)
                known_sp = t2s.get(jp) if t2s else None
                for h in self._row_candidate_hashes(jp, known_sp):
                    snums = self.h1_to_scripts.get(h)
                    if snums and len(snums) == 1:
                        votes[next(iter(snums))] += 1
                        break
            if votes:
                best_snum, cnt = votes.most_common(1)[0]
                if cnt >= 3 and best_snum not in used_scripts:
                    mapping[name] = best_snum
                    used_scripts.add(best_snum)
                else:
                    low_conf.append((name, len(epk.rows)))
            else:
                low_conf.append((name, len(epk.rows)))

        unused = [
            snum for snum, sc in sorted(self.scripts.items())
            if snum not in used_scripts and sc.lines and sc.lines[0].startswith("Tag:")
        ]
        for name, row_count in low_conf:
            best: Optional[int] = None
            best_diff = 10**9
            for snum in unused:
                sc = self.scripts[snum]
                diff = abs(row_count - (len(sc.lines) - 1))
                if diff < best_diff:
                    best_diff = diff
                    best = snum
            if best is not None and best_diff <= 2:
                mapping[name] = best
                used_scripts.add(best)
                unused.remove(best)

        return mapping

    def align_script(
        self,
        epk: EgPackFile,
        cn_script: CnScriptData,
        xml_speakers: Optional[Dict[str, Set[str]]] = None,
    ) -> Tuple[Dict[int, str], int, int]:
        """Align a single EgPackFile against a CnScriptData using exact hashes + curated extra ZH.

        Returns (row_idx -> translated_text, exact_hash_count, extra_zh_count).
        """
        n_rows = len(epk.rows)
        n_lines = len(cn_script.lines)
        start_c = 1 if (n_lines > 0 and cn_script.lines[0].startswith("Tag:")) else 0

        row_cands: List[Set[int]] = []
        for r in range(n_rows):
            jp = epk.get_field(r, KEY_JP)
            known_sp = xml_speakers.get(jp) if xml_speakers else None
            row_cands.append(self._row_cn_candidates(jp, cn_script, known_sp))

        # Pass 1: strictly unique-within-script hash anchors
        raw_anchors: List[Tuple[int, int]] = [
            (r, next(iter(cands)))
            for r, cands in enumerate(row_cands)
            if len(cands) == 1
        ]
        anchors = _longest_increasing_anchors(raw_anchors)

        # Pass 2: iteratively promote non-unique hash hits that are unique inside an anchor gap
        for _ in range(4):
            if not anchors:
                break
            anchor_set = {r for r, _ in anchors}
            extra_anchors: List[Tuple[int, int]] = []
            bounds = [(-1, start_c - 1)] + anchors + [(n_rows, n_lines)]
            for (r1, c1), (r2, c2) in zip(bounds, bounds[1:]):
                if r2 - r1 <= 1 or c2 - c1 <= 1:
                    continue
                for r in range(r1 + 1, r2):
                    if r in anchor_set or not row_cands[r]:
                        continue
                    in_range = [c for c in row_cands[r] if c1 < c < c2]
                    if len(in_range) == 1:
                        extra_anchors.append((r, in_range[0]))
            if not extra_anchors:
                break
            anchors = _longest_increasing_anchors(sorted(anchors + extra_anchors))

        row_to_cn: Dict[int, int] = {}
        exact_rows: Set[int] = set()
        used_c: Set[int] = set()
        for r, c in anchors:
            row_to_cn[r] = c
            exact_rows.add(r)
            used_c.add(c)

        # Rescue unique Pass1 hash hits dropped by LIS due to a local line swap within +/-3 lines
        bounds = [(-1, start_c - 1)] + anchors + [(n_rows, n_lines)]
        for (r1, c1), (r2, c2) in zip(bounds, bounds[1:]):
            for rr in range(r1 + 1, r2):
                if rr not in row_to_cn and len(row_cands[rr]) == 1:
                    cc = next(iter(row_cands[rr]))
                    if cc not in used_c and min(abs(cc - c1), abs(cc - c2)) <= 3:
                        row_to_cn[rr] = cc
                        exact_rows.add(rr)
                        used_c.add(cc)

        # Match remaining exact-hash rows without unverified line-number guessing
        for (r1, c1), (r2, c2) in zip(bounds, bounds[1:]):
            dr = r2 - r1 - 1
            dc = c2 - c1 - 1
            if dr <= 0 or dc <= 0:
                continue
            if dr == dc:
                for k in range(1, dr + 1):
                    rr = r1 + k
                    cc = c1 + k
                    if rr not in row_to_cn and cc in row_cands[rr] and cc not in used_c:
                        row_to_cn[rr] = cc
                        exact_rows.add(rr)
                        used_c.add(cc)
            else:
                for rr in range(r1 + 1, r2):
                    if rr in row_to_cn:
                        continue
                    valid_cs = [c for c in sorted(row_cands[rr]) if c1 < c < c2]
                    if not valid_cs:
                        continue
                    jp_raw = epk.get_field(rr, KEY_JP)
                    cleaned_opts = {
                        clean_cn_line(cn_script.lines[c], jp_raw) for c in valid_cs
                    }
                    cleaned_opts.discard("")
                    if len(cleaned_opts) == 1:
                        row_to_cn[rr] = valid_cs[0]
                        exact_rows.add(rr)

        result: Dict[int, str] = {}
        for r, c in row_to_cn.items():
            cn_raw = cn_script.lines[c]
            jp_raw = epk.get_field(r, KEY_JP)
            cleaned = clean_cn_line(cn_raw, jp_raw)
            if cleaned:
                rid = epk.get_field(r, KEY_ID)
                result[r] = EXACT_TEXT_FIXES.get(rid, cleaned)

        # Fill remaining non-\f rows from curated supplemental translation map by KEY_ID
        extra_rows: Set[int] = set()
        for r in range(n_rows):
            if r in result:
                continue
            jp_raw = epk.get_field(r, KEY_JP)
            if jp_raw == "\\f":
                continue
            rid = epk.get_field(r, KEY_ID)
            if rid and rid in self.extra_zh_map:
                result[r] = self.extra_zh_map[rid]
                extra_rows.add(r)

        exact_cnt = sum(1 for r in result if r in exact_rows)
        extra_cnt = sum(1 for r in result if r in extra_rows)
        return result, exact_cnt, extra_cnt

    def translate_theater(
        self,
        th_epk: EgPackFile,
        target_keys: Sequence[bytes],
        xml_speakers: Optional[Dict[str, Set[str]]] = None,
    ) -> Tuple[int, int]:
        """Translate `theater.egpack` by exact hash lookup across all `cnpack` scripts."""
        translated = 0
        total = len(th_epk.rows)
        for r in range(total):
            jp = th_epk.get_field(r, KEY_JP)
            if not jp:
                continue
            known_sp = xml_speakers.get(jp) if xml_speakers else None
            zh_candidates: Set[str] = set()
            sp_probe: List[Optional[str]] = (
                [sp or None for sp in known_sp] if known_sp else [None, *self.jp_speakers]
            )
            for sp in sp_probe:
                b = jp_to_pc_bytes(jp, sp)
                if b is None:
                    continue
                h1 = _djb2_zero(b)
                for snum in self.h1_to_scripts.get(h1, ()):
                    sc = self.scripts[snum]
                    for c_idx in self._match_script_lines(sc, b):
                        cleaned = clean_cn_line(sc.lines[c_idx], jp)
                        if cleaned:
                            zh_candidates.add(cleaned)
            if not zh_candidates and known_sp:
                for sp in [None, *self.jp_speakers]:
                    b = jp_to_pc_bytes(jp, sp)
                    if b is None:
                        continue
                    h1 = _djb2_zero(b)
                    for snum in self.h1_to_scripts.get(h1, ()):
                        sc = self.scripts[snum]
                        for c_idx in self._match_script_lines(sc, b):
                            cleaned = clean_cn_line(sc.lines[c_idx], jp)
                            if cleaned:
                                zh_candidates.add(cleaned)
            if len(zh_candidates) == 1:
                zh = next(iter(zh_candidates))
                for k in target_keys:
                    th_epk.set_field(r, k, zh)
                translated += 1
        return translated, total

    def translate_speakers(self, sp_epk: EgPackFile, target_keys: Sequence[bytes]) -> Tuple[int, int]:
        """Translate `__speakers__.egpack` using BASE_SPEAKER_MAP, EN_SPEAKER_MAP, and kanji fallbacks."""
        sorted_terms = sorted(BASE_SPEAKER_MAP.items(), key=lambda kv: -len(kv[0]))
        translated = 0
        total = len(sp_epk.rows)
        for r in range(total):
            jp = sp_epk.get_field(r, KEY_JP)
            if not jp:
                en = sp_epk.get_field(r, KEY_EN)
                if en in EN_SPEAKER_MAP:
                    zh = EN_SPEAKER_MAP[en]
                    if en in EN_SPEAKER_SYNC_BOTH:
                        for k in target_keys:
                            sp_epk.set_field(r, k, zh)
                    elif KEY_EN in target_keys:
                        sp_epk.set_field(r, KEY_EN, zh)
                    translated += 1
                continue
            if jp in BASE_SPEAKER_MAP:
                zh = BASE_SPEAKER_MAP[jp]
            else:
                zh = jp
                for src, dst in sorted_terms:
                    if len(src) >= 2 and src in zh:
                        zh = zh.replace(src, dst)
            if zh != jp or jp in BASE_SPEAKER_MAP:
                for k in target_keys:
                    sp_epk.set_field(r, k, zh)
                translated += 1
        return translated, total

    def patch_all_egpacks(
        self,
        raw_egpacks: Dict[str, bytes],
        *,
        raw_xmls: Optional[Dict[str, bytes]] = None,
        target_lang: str = "en",
    ) -> Tuple[Dict[str, bytes], MatchSummary]:
        """Parse, translate, and re-serialize all localized .egpack files.

        target_lang: 'both' (patch JP and EN), 'jp' (patch JP only), or 'en' (patch EN only).
        """
        if target_lang == "both":
            target_keys = (KEY_JP, KEY_EN)
        elif target_lang == "jp":
            target_keys = (KEY_JP,)
        elif target_lang == "en":
            target_keys = (KEY_EN,)
        else:
            raise ValueError(f"Unsupported target_lang: {target_lang!r}")

        parsed: Dict[str, EgPackFile] = {n: parse_egpack(b) for n, b in raw_egpacks.items()}

        for name, epk in parsed.items():
            if name.rsplit("/", 1)[-1] == "__speakers__.egpack":
                self.add_jp_speakers(
                    [epk.get_field(r, KEY_JP) for r in range(len(epk.rows))]
                )
                break

        xml_speakers = extract_xml_speakers(raw_xmls) if raw_xmls else {}
        file_map = self.match_files(parsed, xml_speakers=xml_speakers)

        summary = MatchSummary(total_files=len(file_map), matched_files=len(file_map))
        patched: Dict[str, bytes] = {}

        for name, epk in parsed.items():
            short = name.rsplit("/", 1)[-1]
            if short == "__speakers__.egpack":
                t_cnt, tot = self.translate_speakers(epk, target_keys)
                summary.speaker_rows_translated = t_cnt
                summary.speaker_rows_total = tot
                patched[name] = epk.to_bytes()
                continue

            if short == "theater.egpack":
                t_cnt, tot = self.translate_theater(
                    epk, target_keys, xml_speakers=xml_speakers.get("theater")
                )
                summary.theater_rows_translated = t_cnt
                summary.theater_rows_total = tot
                patched[name] = epk.to_bytes()
                continue

            if name not in file_map:
                continue

            snum = file_map[name]
            sc = self.scripts[snum]
            stem = short[:-7]
            row_map, exact_cnt, extra_cnt = self.align_script(
                epk, sc, xml_speakers=xml_speakers.get(stem)
            )

            for r, zh in row_map.items():
                for k in target_keys:
                    epk.set_field(r, k, zh)

            total_r = len(epk.rows)
            unmatched_r = total_r - len(row_map)
            summary.total_story_rows += total_r
            summary.translated_story_rows += len(row_map)
            summary.exact_hash_rows += exact_cnt
            summary.gap_aligned_rows += extra_cnt
            summary.reports.append(
                FileMatchReport(
                    egpack_name=short,
                    cn_script_num=snum,
                    total_rows=total_r,
                    exact_hash_rows=exact_cnt,
                    gap_aligned_rows=extra_cnt,
                    unmatched_rows=unmatched_r,
                )
            )
            patched[name] = epk.to_bytes()

        return patched, summary


def verify_patched_egpacks(
    raw_egpacks: Dict[str, bytes],
    patched_egpacks: Dict[str, bytes],
    summary: MatchSummary,
    *,
    target_lang: str = "en",
) -> None:
    """Zero-defect build-time integrity verification across all patched .egpack files."""
    errors: List[str] = []

    if summary.total_files == 0 or summary.matched_files != summary.total_files:
        errors.append(
            f"Unmatched story files: {summary.matched_files}/{summary.total_files}"
        )
    if summary.speaker_rows_translated != summary.speaker_rows_total:
        errors.append(
            f"Incomplete speaker translation: "
            f"{summary.speaker_rows_translated}/{summary.speaker_rows_total}"
        )
    if summary.theater_rows_translated != summary.theater_rows_total:
        errors.append(
            f"Incomplete theater translation: "
            f"{summary.theater_rows_translated}/{summary.theater_rows_total}"
        )

    if target_lang == "both":
        target_keys = (KEY_JP, KEY_EN)
    elif target_lang == "jp":
        target_keys = (KEY_JP,)
    elif target_lang == "en":
        target_keys = (KEY_EN,)
    else:
        raise ValueError(f"Unsupported target_lang: {target_lang!r}")

    for name, orig_bytes in sorted(raw_egpacks.items()):
        short = name.rsplit("/", 1)[-1]
        if short == "__staffroll__.egpack":
            continue
        if name not in patched_egpacks:
            errors.append(f"Missing patched egpack: {short}")
            continue

        orig_epk = parse_egpack(orig_bytes)
        pat_epk = parse_egpack(patched_egpacks[name])
        if len(orig_epk.rows) != len(pat_epk.rows):
            errors.append(
                f"Row count mismatch in {short}: {len(orig_epk.rows)} vs {len(pat_epk.rows)}"
            )
            continue

        if short == "__speakers__.egpack":
            for r in range(len(orig_epk.rows)):
                orig_jp = orig_epk.get_field(r, KEY_JP)
                orig_en = orig_epk.get_field(r, KEY_EN)
                if not orig_jp and orig_en in EN_SPEAKER_SYNC_BOTH:
                    for k in target_keys:
                        if not pat_epk.get_field(r, k):
                            errors.append(f"Empty synced speaker in {short}:{r} ({orig_en})")
            continue

        for r in range(len(orig_epk.rows)):
            rid = orig_epk.get_field(r, KEY_ID)
            orig_jp = orig_epk.get_field(r, KEY_JP)
            for k in target_keys:
                zh = pat_epk.get_field(r, k)
                if orig_jp == "\\f":
                    orig_slot = orig_epk.get_field(r, k)
                    if zh != orig_slot:
                        errors.append(
                            f"Pure \\f modified in {short}:{r} ({rid}): {orig_slot!r} -> {zh!r}"
                        )
                    continue
                if not zh or "\ufffd" in zh:
                    errors.append(f"Empty/garbled text in {short}:{r} ({rid}): {zh!r}")
                    continue
                if _CTRL_CHAR_RE.search(zh):
                    errors.append(f"Raw control char in {short}:{r} ({rid}): {zh!r}")
                if _PC_ESC_RE.search(zh) or zh.startswith(("Tag:", "Sel:")):
                    errors.append(f"PC escape/prefix leftover in {short}:{r} ({rid}): {zh!r}")

                if orig_jp:
                    if orig_jp.startswith("\\f") != zh.startswith("\\f"):
                        errors.append(f"Leading \\f mismatch in {short}:{r} ({rid})")
                    m_jp = _TRAIL_CTRL_RE.search(orig_jp)
                    m_zh = _TRAIL_CTRL_RE.search(zh)
                    jp_tail = (m_jp.group(1) if m_jp else "").replace("\\w", "")
                    zh_tail = m_zh.group(1) if m_zh else ""
                    if jp_tail != zh_tail:
                        errors.append(
                            f"Trailing ctrl mismatch in {short}:{r} ({rid}): {jp_tail!r} vs {zh_tail!r}"
                        )
                    jp_mid = _TRAIL_CTRL_RE.sub("", orig_jp[2:] if orig_jp.startswith("\\f") else orig_jp)
                    zh_mid = _TRAIL_CTRL_RE.sub("", zh[2:] if zh.startswith("\\f") else zh)
                    if jp_mid.count("\\k") != zh_mid.count("\\k") or "\\p" in zh_mid or "\\f" in zh_mid:
                        errors.append(f"Mid-line ctrl mismatch in {short}:{r} ({rid})")
                    if (
                        orig_jp.count("「") == orig_jp.count("」")
                        and orig_jp.count("『") == orig_jp.count("』")
                        and (zh.count("「") != zh.count("」") or zh.count("『") != zh.count("』"))
                    ):
                        errors.append(f"Unbalanced quotes in {short}:{r} ({rid}): {zh!r}")

                for lb, rb in (("（", "）"), ("【", "】"), ("《", "》")):
                    if zh.count(lb) != zh.count(rb):
                        errors.append(
                            f"Unbalanced brackets {lb}{rb} in {short}:{r} ({rid}): {zh!r}"
                        )

                # Ensure no un-simplified character names leak outside translator notes
                parts = _TRANSLATOR_NOTE_RE.split(zh)
                for idx in range(0, len(parts), 2):
                    for src, _dst in NAME_SIMPLIFY_MAP:
                        if src in parts[idx]:
                            errors.append(
                                f"Unsimplified name {src!r} in {short}:{r} ({rid}): {zh!r}"
                            )
                            break

    if errors:
        sample = "\n  ".join(errors[:20])
        raise ValueError(
            f"Zero-defect verification failed with {len(errors)} error(s):\n  {sample}"
        )

