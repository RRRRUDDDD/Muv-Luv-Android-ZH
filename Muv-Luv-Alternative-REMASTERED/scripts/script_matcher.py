"""Script matcher and text converter: aligns PC MUV-LUV Alternative 1.8 cnpack translations to Android .egpack files.

Matching strategy:
  1. Each PC `txt\\NN.tbl` stores 16-byte records starting at byte offset 8:
       (key0, h1, h2, 0) where h1 = djb2_zero(original_jp_cp932_bytes).
     `txt\\NN.txt` is split strictly on CRLF (`b"\\r\\n"`) so stray lone LF/CR characters
     inside a line (such as in `txt\\48.txt` and `txt\\58.txt`) never shift `.tbl` indices.
  2. File-level mapping (76 Android story .egpack <-> 76 PC story txt\\01..txt\\76):
     Unique-hash voting maps all 76/76 story files unambiguously.
  3. Line-level alignment inside each file:
     - Exact cryptographic hash anchors (h1 match, plus exact control-code variants)
       form a dense monotonic skeleton via Longest Increasing Subsequence (LIS).
     - Unique hash hits dropped by LIS due to a tiny local line-order swap within a
       small window are rescued only when unique and unused.
     - Any remaining non-control rows (REMASTERED added subtitles for Yuuhi's speeches,
       battle radio chatter, all-ages rewrites, and the classroom epilogue) are filled
       from the curated supplemental translation table `extra_zh_补丁.json` keyed by row ID.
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
PURE_CTRL_ROWS = frozenset({"\\f", "\\f\\n", "\\n"})

# Top recurring JP speaker names for fast prefix hash probing
DEFAULT_JP_SPEAKERS: Tuple[str, ...] = (
    "武", "純夏", "冥夜", "千鶴", "慧", "壬姫", "美琴", "尊人",
    "夕呼", "まりも", "麻理茉", "霞", "伊隅大尉", "速瀬中尉",
    "宗像中尉", "涼宮中尉", "涼宮少尉", "柏木少尉", "風間少尉",
    "月詠", "月詠中尉", "神代", "巴", "戎", "茜", "悠陽",
    "ラダビノッド司令", "ウォーケン少佐", "沙霧大尉", "ピアティフ中尉",
    "イルマ", "珠瀬事務次官", "鎧衣", "白銀", "ＨＱ",
    "オペレーター１", "オペレーター２", "オペレーター３", "オペレーター４",
)

# Comprehensive JP -> Simplified Chinese speaker name map (aligned with PC Alternative 1.8 terminology)
BASE_SPEAKER_MAP: Dict[str, str] = {
    # Main & recurring cast
    "白銀": "白银",
    "武": "武",
    "たける": "武",
    "タケル": "武",
    "白銀武": "白银武",
    "鑑": "鉴",
    "純夏": "纯夏",
    "すみか": "纯夏",
    "鑑純夏": "鉴纯夏",
    "御剣": "御剑",
    "冥夜": "冥夜",
    "めいや": "冥夜",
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
    "カスミ": "霞",
    "社霞": "社霞",
    "神宮司": "神宫司",
    "まりも": "麻理茉",
    "麻理茉": "麻理茉",
    "神宮司麻理茉": "神宫司麻理茉",
    "香月": "香月",
    "夕呼": "夕呼",
    "香月夕呼": "香月夕呼",
    "月詠": "月咏",
    "真那": "真那",
    "月詠真那": "月咏真那",
    "月詠中尉": "月咏中尉",
    "神代": "神代",
    "巽": "巽",
    "神代巽": "神代巽",
    "巴": "巴",
    "雪乃": "雪乃",
    "巴雪乃": "巴雪乃",
    "戎": "戎",
    "美凪": "美凪",
    "戎美凪": "戎美凪",
    "悠陽": "悠阳",
    "煌武院悠陽": "煌武院悠阳",
    "伊隅大尉": "伊隅上尉",
    "伊隅": "伊隅",
    "みちる": "美知留",
    "速瀬": "速濑",
    "水月": "水月",
    "速瀬中尉": "速濑中尉",
    "涼宮": "凉宫",
    "遙": "遥",
    "茜": "茜",
    "涼宮遙": "凉宫遥",
    "涼宮茜": "凉宫茜",
    "涼宮中尉": "凉宫中尉",
    "涼宮少尉": "凉宫少尉",
    "宗像": "宗像",
    "美冴": "美冴",
    "宗像中尉": "宗像中尉",
    "風間": "风间",
    "祷子": "祷子",
    "風間少尉": "风间少尉",
    "柏木": "柏木",
    "晴子": "晴子",
    "柏木少尉": "柏木少尉",
    "沙霧": "沙雾",
    "沙霧大尉": "沙雾上尉",
    "珠瀬事務次官": "珠濑副秘书长",
    "ラダビノッド司令": "拉达比诺德司令",
    "ウォーケン少佐": "沃肯少校",
    "ピアティフ中尉": "皮亚缇芙中尉",
    "イルマ": "伊露玛",
    "京塚": "京冢",
    "川副": "川副",
    "師岡": "师冈",
    "００ユニット": "00元件",
    # Rabbits & school / civilian roles
    "うささん": "小兔兔",
    "不気味なウサギ": "阴森的兔子",
    "おんなのこ": "女孩子",
    "女の子": "女孩子",
    "男の子": "男孩子",
    "男": "男",
    "女": "女",
    "アナウンサー": "播音员",
    "アナウンス": "广播",
    "屋外アナウンス": "室外广播",
    "コメンテイター": "评论员",
    "レポーター": "报道员",
    "司会者": "主持人",
    "支配人": "经理",
    "侍従長": "侍从长",
    "秘書官": "秘书官",
    "クラスのみんな": "全班同学",
    "クラスの男": "班里的男生",
    "クラスメイト１": "同学1",
    "クラスメイト２": "同学2",
    "クラスメイト３": "同学3",
    "クラスメイト４": "同学4",
    "クラスメイト５": "同学5",
    "クラスメイト６": "同学6",
    "教師１": "教师1",
    "教師２": "教师2",
    "教師３": "教师3",
    "教師４": "教师4",
    "教師５": "教师5",
    "教師６": "教师6",
    "教師７": "教师7",
    "一同": "众人",
    "全員": "全员",
    "中隊全員": "中队全员",
    "声": "声音",
    "通信": "通信",
    "？？？": "？？？",
    # Military units, pilots, operators, ships
    "オペレーター": "通信员",
    "オペレーター達": "通信员们",
    "オペレーター１": "通信员1",
    "オペレーター２": "通信员2",
    "オペレーター３": "通信员3",
    "オペレーター４": "通信员4",
    "ＨＱ": "HQ",
    "ＣＰ": "CP",
    "ＨＱオペレーター１": "HQ通信员1",
    "ＨＱオペレーター２": "HQ通信员2",
    "ＨＱオペレーター３": "HQ通信员3",
    "ＨＱオペレーター４": "HQ通信员4",
    "ＭＰ１": "MP1",
    "ＭＰ２": "MP2",
    "Ａ小隊": "A小队",
    "Ｂ小隊": "B小队",
    "Ｃ小隊": "C小队",
    "衛士": "卫士",
    "衛士１": "卫士1",
    "衛士２": "卫士2",
    "衛生兵": "卫生兵",
    "技術士官": "技术军官",
    "整備兵１": "整备兵1",
    "整備兵２": "整备兵2",
    "整備兵３": "整备兵3",
    "警備員１": "警卫1",
    "警備員２": "警卫2",
    "門兵１": "门兵1",
    "門兵２": "门兵2",
    "斯衛小隊全員": "斯卫小队全员",
    "斯衛部隊全員": "斯卫部队全员",
    "斯衛部隊指揮官": "斯卫部队指挥官",
    "クーデター軍衛士１": "政变军卫士1",
    "クーデター軍衛士２": "政变军卫士2",
    "クーデター軍衛士３": "政变军卫士3",
    "クーデター軍衛士４": "政变军卫士4",
    "クーデター軍衛士５": "政变军卫士5",
    "クーデター軍衛士６": "政变军卫士6",
    "クーデター軍衛士７": "政变军卫士7",
    "クーデター軍衛士８": "政变军卫士8",
    "国連軍兵士１": "联合国军士兵1",
    "国連軍兵士２": "联合国军士兵2",
    "国連軍兵士３": "联合国军士兵3",
    "国連軍兵士４": "联合国军士兵4",
    "国連軍兵士５": "联合国军士兵5",
    "国連軍兵士６": "联合国军士兵6",
    "国連軍兵士７": "联合国军士兵7",
    "国連軍兵士８": "联合国军士兵8",
    "国連軍士官": "联合国军军官",
    "国連軍大尉": "联合国军上尉",
    "国連軍衛士": "联合国军卫士",
    "国連軍衛士達": "联合国军卫士们",
    "国連軍衛士１": "联合国军卫士1",
    "国連軍衛士２": "联合国军卫士2",
    "国連軍衛士３": "联合国军卫士3",
    "国連軍衛士４": "联合国军卫士4",
    "国連軍衛士５": "联合国军卫士5",
    "国連軍衛士１１": "联合国军卫士11",
    "帝国軍衛士１": "帝国军卫士1",
    "帝国軍衛士２": "帝国军卫士2",
    "帝国軍衛士３": "帝国军卫士3",
    "帝国軍衛士４": "帝国军卫士4",
    "米軍衛士": "美军卫士",
    "米軍衛士たち": "美军卫士们",
    "米軍衛士１": "美军卫士1",
    "米軍衛士２": "美军卫士2",
    "米軍衛士３": "美军卫士3",
    "米軍衛士４": "美军卫士4",
    "米軍衛士５": "美军卫士5",
    "米軍衛士６": "美军卫士6",
    "米軍衛士７": "美军卫士7",
    "米軍衛士８": "美军卫士8",
    "米軍衛士９": "美军卫士9",
    "米軍衛士１０": "美军卫士10",
    "米軍衛士１１": "美军卫士11",
    "米軍衛士１２": "美军卫士12",
    "米軍衛士１３": "美军卫士13",
    "米軍衛士１４": "美军卫士14",
    "米軍衛士１５": "美军卫士15",
    "米軍衛士１６": "美军卫士16",
    "米軍衛士１７": "美军卫士17",
    "米軍衛士１８": "美军卫士18",
    "米軍衛士１９": "美军卫士19",
    # Naval vessels & operators
    "エイラート艦長": "埃拉特舰长",
    "シャイロー艦長": "夏伊洛舰长",
    "ネウストラシムイ艦長": "无畏舰长",
    "ラファイエット艦長": "拉法耶特舰长",
    "早蕨艦長": "早蕨舰长",
    "夕凪艦長": "夕凪舰长",
    "夕凪艦長・一文字": "夕凪舰长·一文字",
    "信濃艦長　安倍": "信浓舰长　安倍",
    "信濃オペレーター１": "信浓通信员1",
    "信濃オペレーター２": "信浓通信员2",
    "信濃オペレーター３": "信浓通信员3",
    "大和艦長　田所": "大和舰长　田所",
    "大和オペレーター１": "大和通信员1",
    "大和オペレーター２": "大和通信员2",
    "大和オペレーター３": "大和通信员3",
    "大隈オペレーター１": "大隈通信员1",
    "崇潮艦長　大田": "崇潮舰长　大田",
    "武蔵艦長　井口": "武藏舰长　井口",
    "最上艦長　小沢": "最上舰长　小泽",
    "最上オペレーター１": "最上通信员1",
    "最上オペレーター２": "最上通信员2",
    "最上オペレーター３": "最上通信员3",
    "最上オペレーター４": "最上通信员4",
    "最上オペレーター５": "最上通信员5",
    # TSF / Air Squadron callsigns
    "ギャンブル１": "Gamble1",
    "ギャンブル２": "Gamble2",
    "ギャンブル３": "Gamble3",
    "ギャンブル４": "Gamble4",
    "グリズリー１": "Grizzly1",
    "グリズリー２": "Grizzly2",
    "グリズリー３": "Grizzly3",
    "グリズリー４": "Grizzly4",
    "ゴースト１": "Ghost1",
    "サーカス１": "Circus1",
    "サーカス４": "Circus4",
    "ザウバー１": "Sauber1",
    "ザウバー２": "Sauber2",
    "ザウバー３": "Sauber3",
    "ジョーカー１": "Joker1",
    "スティングレイ１": "Stingray1",
    "スティングレイ隊全員": "Stingray队全员",
    "トマホーク１": "Tomahawk1",
    "トマホーク２": "Tomahawk2",
    "トマホーク３": "Tomahawk3",
    "トマホーク４": "Tomahawk4",
    "ドラゴン１": "Dragon1",
    "ハンター３": "Hunter3",
    "ハンター４": "Hunter4",
    "ハーミット１": "Hermit1",
    "ハーミット４": "Hermit4",
    "フレイム１": "Flame1",
    "ホーク１": "Hawk1",
    "ホーク２": "Hawk2",
    "ホーク３": "Hawk3",
    "ホーク４": "Hawk4",
    "ライガー１": "Liger1",
    "ライガー隊全員": "Liger队全员",
    "レザール１": "Lezard1",
    "ロータス１": "Lotus1",
    "ロータス２": "Lotus2",
    "ロータス３": "Lotus3",
    "ヴィクター１": "Victor1",
    "ヴィクター２": "Victor2",
    "ヴィクター３": "Victor3",
    "ヴィクター４": "Victor4",
}

# Fallback EN -> ZH map for __speakers__.egpack rows where JP is empty
EN_SPEAKER_MAP: Dict[str, str] = {
    "Takeru": "武",
}

# Verified punctuation/typo fixes in PC Alternative 1.8 cnpack source lines, keyed by Android KEY_ID
EXACT_TEXT_FIXES: Dict[str, str] = {
    "game_t08254": "「扯淡你也说得出口。\\n这和你的『我是从未来回来的所以要相信我』有什么区别？」\\p",
    "game_t08343": "「是……这样的么……？」\\p",
    "game_t08510": "「……让你说对不起」\\p",
    "game_t09026": "「呃……嗯……呃，那个……」\\p",
    "game_t09118": "「在喂饭……在喂饭……」\\p",
    "game_t09652": "「不不不，那个那个……门开关有点问题……」\\p",
    "game_t09657": "「大家还不排好队。教官要来了哦？」\\p",
    "game_t09796": "「那今天有信心吗？」\\p",
    "game_t09921": "「我回来了！！！　唔噢噢噢噢噢噢噢！！！」\\p",
    "game_t10145": "「是的……就是这样……」\\p",
    "game_t11369": "「就算那个时候还是不能融合，在拯救了这个世界以后，也可以慢慢地解决这个问题吧？」\\p",
    "game_t12113": "「是吗。那不就没问题了吗？」\\p",
    "game_t12387": "「到那时候，就给我证明证明你们不是吃闲饭的！！」\\p",
    "game_t12404": "「你啊……是不是不参加这次作战比较好？」\\p",
    "game_t12534": "「有多余的部队往这儿派的话，为什么不拿去镇压政变啊！」\\p",
    "game_t12538": "「BETA这种对手，并不是人类在搞内斗的情况下能战胜的吧……！」\\p",
    "game_t12540": "「还有比战胜BETA更重要的事吗？」\\p",
    "game_t12565": "「不……绝无此事……」\\p",
    "game_t12814": "「你的意思是『看这个就明白了』吗？」\\p",
    "game_t13662": "「——是，恕我无礼，此人的……」\\p",
    "game_t13802": "「但是，好像有些人无论如何都要想挑起日本内战……」\\p",
    "game_t13879": "「是晕机药。\\n因为机体会晃得很厉害……」\\p",
    "game_t13908": "「我们会继续南下，但如果这个阶段跟我们预计一样有Ｅ3存在的话——」\\p",
    "game_t14232": "「长相……还有性格……这些地方都很像……」\\p",
    "game_t17120": "「——1901呼叫20706。\\n上尉的准备已经完成。\\n开始『谒见』」\\p",
    "game_t27207": "小武，小武，小武，小武\\p",
    "game_t27210": "小武，小武，小武，小武\\p",
    "game_t27303": "「大概就跟『这个世界』的『天花板』上安装的换气扇差不多吧。而且还存在着只识别白银相关记忆的传感器」\\p",
    "game_t38216": "「——按刚才所说的步骤，我和白银回收主电脑，重启系统。」\\p",
    "game_t43305": "「我们的配置地点是，距离ＸＧ－70的地下机库运送升降机最近的第2跑道的主门前」\\p",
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
    ("悠陽", "悠阳"),
    ("速瀬", "速濑"),
    ("風間", "风间"),
    ("小沢", "小泽"),
    ("武蔵", "武藏"),
    ("是親", "是亲"),
    ("事務次官", "副秘书长"),
    ("事務", "事务"),
    ("遙", "遥"),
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
    ("閣", "阁"),
    ("毎", "每"),
    ("陽", "阳"),
    ("穂", "穗"),
    ("瀬", "濑"),
    ("沢", "泽"),
    ("風", "风"),
    ("飯", "饭"),
    ("縦", "纵"),
    ("実", "实"),
    ("諭", "谕"),
    ("弐", "贰"),
    ("鳩", "鸠"),
    ("斉", "齐"),
    ("條", "条"),
    ("級", "级"),
    ("誰", "谁"),
    ("横浜", "横滨"),
    ("白浜", "白滨"),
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
    hashes: List[int]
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
    """Convert an Android .egpack JP string into PC rUGP CP932 bytes for hashing."""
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
    if s.startswith("Tag:"):
        s = s[4:]
    elif s.startswith("Sel:"):
        s = s[4:]

    while s.startswith("\\05"):
        s = s[3:]
    while s.endswith(("\\01", "\\02", "\\03")):
        s = s[:-3]

    jp_mid = android_jp[2:] if android_jp.startswith("\\f") else android_jp
    while jp_mid.endswith(("\\n", "\\k", "\\p", "\\w")):
        jp_mid = jp_mid[:-2]
    s = s.replace("\\02", "\\k")
    if "\\k" in jp_mid:
        s = s.replace("\\01", "\\k")

    s = _PC_ESC_RE.sub("", s)

    jp_body = android_jp[2:] if android_jp.startswith("\\f") else android_jp
    if not jp_body.startswith("【"):
        s = _SPEAKER_PREFIX_RE.sub("", s, count=1)

    if android_jp.startswith("\\f") and not s.startswith("\\f"):
        s = "\\f" + s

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


class MuvLuvAltScriptMatcher:
    """Aligns PC MUV-LUV Alternative 1.8 `cnpack` scripts to Android `.egpack` tables."""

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
        if not jp or jp in PURE_CTRL_ROWS:
            return cands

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
        if cands:
            return cands

        # Exact control-code variant fallback (leading \f toggle, \k -> \p, trailing \p/\k/\w/\n variants)
        bases = [jp[2:], jp] if jp.startswith("\\f") else [jp, "\\f" + jp]
        variants: List[str] = []
        if "\\k" in jp:
            variants.append(jp.replace("\\k", "\\p"))
        for b0 in bases:
            variants.append(b0)
            for suf in ("\\p", "\\k", "\\w", "\\n", "\\n\\p"):
                variants.append(b0 + suf)
            if b0.endswith(("\\n", "\\p", "\\k")):
                stem0 = b0[:-2]
                variants.append(stem0)
                for suf in ("\\p", "\\k", "\\w", "\\n"):
                    variants.append(stem0 + suf)

        for vjp in dict.fromkeys(variants):
            if vjp == jp or not vjp:
                continue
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
            if not n.rsplit("/", 1)[-1].startswith("__")
            and n.rsplit("/", 1)[-1] not in ("theater.egpack", "99Dummy2.egpack")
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
            if snum not in used_scripts and snum != 0 and sc.lines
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
        """Align a single EgPackFile against a CnScriptData using exact hashes + curated extra ZH."""
        n_rows = len(epk.rows)
        n_lines = len(cn_script.lines)
        start_c = 1 if (n_lines > 0 and cn_script.lines[0].startswith("Tag:")) else 0

        row_cands: List[Set[int]] = []
        for r in range(n_rows):
            jp = epk.get_field(r, KEY_JP)
            known_sp = xml_speakers.get(jp) if xml_speakers else None
            row_cands.append(self._row_cn_candidates(jp, cn_script, known_sp))

        raw_anchors: List[Tuple[int, int]] = [
            (r, next(iter(cands)))
            for r, cands in enumerate(row_cands)
            if len(cands) == 1
        ]
        anchors = _longest_increasing_anchors(raw_anchors)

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

        bounds = [(-1, start_c - 1)] + anchors + [(n_rows, n_lines)]
        for (r1, c1), (r2, c2) in zip(bounds, bounds[1:]):
            for rr in range(r1 + 1, r2):
                if rr not in row_to_cn and len(row_cands[rr]) == 1:
                    cc = next(iter(row_cands[rr]))
                    if cc not in used_c and min(abs(cc - c1), abs(cc - c2)) <= 3:
                        row_to_cn[rr] = cc
                        exact_rows.add(rr)
                        used_c.add(cc)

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

        extra_rows: Set[int] = set()
        for r in range(n_rows):
            if r in result:
                continue
            jp_raw = epk.get_field(r, KEY_JP)
            if jp_raw in PURE_CTRL_ROWS:
                continue
            rid = epk.get_field(r, KEY_ID)
            if rid and rid in self.extra_zh_map:
                result[r] = self.extra_zh_map[rid]
                extra_rows.add(r)

        exact_cnt = sum(1 for r in result if r in exact_rows)
        extra_cnt = sum(1 for r in result if r in extra_rows)
        return result, exact_cnt, extra_cnt

    def translate_speakers(self, sp_epk: EgPackFile, target_keys: Sequence[bytes]) -> Tuple[int, int]:
        """Translate `__speakers__.egpack` with full coverage across single and compound speakers."""
        sorted_terms = sorted(BASE_SPEAKER_MAP.items(), key=lambda kv: -len(kv[0]))
        translated = 0
        total = len(sp_epk.rows)

        def _translate_single(token: str) -> Optional[str]:
            if token in BASE_SPEAKER_MAP:
                return BASE_SPEAKER_MAP[token]
            zh = token
            for src, dst in sorted_terms:
                if len(src) >= 2 and src in zh:
                    zh = zh.replace(src, dst)
            zh = _normalize_cn_names(zh)
            return zh if zh != token else None

        for r in range(total):
            jp = sp_epk.get_field(r, KEY_JP)
            if not jp:
                en = sp_epk.get_field(r, KEY_EN)
                if en in EN_SPEAKER_MAP:
                    zh = EN_SPEAKER_MAP[en]
                    for k in target_keys:
                        sp_epk.set_field(r, k, zh)
                    translated += 1
                continue

            if jp in BASE_SPEAKER_MAP:
                zh = BASE_SPEAKER_MAP[jp]
            elif "・" in jp:
                parts = jp.split("・")
                mapped_parts = []
                all_ok = True
                for p in parts:
                    mp = _translate_single(p)
                    if mp is None:
                        all_ok = False
                        break
                    mapped_parts.append(mp)
                zh = "・".join(mapped_parts) if all_ok else None
            else:
                zh = _translate_single(jp)

            if zh is not None:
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
        """Parse, translate, and re-serialize all localized .egpack files."""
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

            if short == "99Dummy2.egpack":
                for r in range(len(epk.rows)):
                    rid = epk.get_field(r, KEY_ID)
                    if rid in self.extra_zh_map:
                        for k in target_keys:
                            epk.set_field(r, k, self.extra_zh_map[rid])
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
                for k in target_keys:
                    val = pat_epk.get_field(r, k)
                    if not val:
                        errors.append(f"Empty speaker in {short}:{r}")
            continue

        for r in range(len(orig_epk.rows)):
            rid = orig_epk.get_field(r, KEY_ID)
            orig_jp = orig_epk.get_field(r, KEY_JP)
            for k in target_keys:
                zh = pat_epk.get_field(r, k)
                if orig_jp in PURE_CTRL_ROWS:
                    orig_slot = orig_epk.get_field(r, k)
                    if zh != orig_slot:
                        errors.append(
                            f"Pure ctrl modified in {short}:{r} ({rid}): {orig_slot!r} -> {zh!r}"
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
