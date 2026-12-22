#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TXT → EPUB 章节转换
===================

职责单一：把纯文本按章节标题切分，并生成合规 XHTML 片段。
不依赖第三方库，被 chapflow 调用，也可单独测试。
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 编码
# ---------------------------------------------------------------------------

ENCODING_CANDIDATES = ("utf-8-sig", "utf-8", "gb18030", "big5", "utf-16", "utf-16-le", "utf-16-be")

_BINARY_HINT_BYTES = bytes(range(0, 8)) + bytes(range(14, 32))


class TxtError(ValueError):
    """TXT 处理相关的可读错误"""


def read_text_file(path: str, encoding: Optional[str] = None) -> Tuple[str, str]:
    """读取 TXT，返回 (归一化文本, 实际编码)。失败时抛出带建议的 TxtError。"""
    if not os.path.exists(path):
        raise TxtError("TXT 文件不存在：%s" % path)
    if os.path.isdir(path):
        raise TxtError("这是一个文件夹，不是 TXT 文件：%s" % path)
    size = os.path.getsize(path)
    if size == 0:
        raise TxtError("TXT 文件为空（0 字节），无法生成章节：%s" % path)

    with open(path, "rb") as f:
        raw = f.read()
    if not raw.strip():
        raise TxtError("TXT 内容为空（只有空白字符），无法生成章节：%s" % path)

    # 明显的二进制文件
    if b"\x00" in raw[:4096] and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise TxtError("文件看起来不是纯文本（包含 NUL 字节）：%s" % path)

    tried = []
    candidates = ENCODING_CANDIDATES
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        # 明确带 UTF-16 BOM：先试 utf-16（能正确吃掉 BOM），再试其余候选
        candidates = ("utf-16",) + tuple(e for e in candidates if e != "utf-16")
    order = ([encoding] if encoding else []) + [e for e in candidates if e != encoding]
    for enc in order:
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            tried.append(enc)
            continue
        # 用户显式指定的编码是「我知道这文件是什么」，不该再用启发式否掉它：
        # 含大量制表符对齐的正常表格文本会被 _looks_garbage 误判成二进制。
        if not encoding and _looks_garbage(text):
            tried.append(enc)
            continue
        return normalize_text(text), enc

    raise TxtError(
        "无法识别文本编码（已尝试：%s）。请用 --encoding 指定，例如 --encoding gbk / utf-8"
        % ", ".join(tried)
    )


def _looks_garbage(text: str) -> bool:
    sample = text[:4000]
    if not sample:
        return True
    # 私用区字符（U+E000–U+F8FF）：gb18030 误解 Big5 字节时会产生它，
    # 当作乱码信号，让检测回退到 big5；正常文本几乎不会用到私用区。
    bad = sum(1 for ch in sample
              if ch == "\ufffd"
              or (ord(ch) < 32 and ch not in "\t\n\r\f\v")
              or 0xE000 <= ord(ch) <= 0xF8FF)
    return bad / max(1, len(sample)) > 0.02


def _build_ctrl_table() -> Dict[int, None]:
    """XML 1.0 禁止的控制字符表。

    Unicode 里 category == "Cc" 的码位恰好只有两段：0x00–0x1F 与 0x7F–0x9F
    （后者即 Latin-1 控制字符，XML 1.0 同样不允许裸用）。直接按这两段建表，
    比遍历 111 万个码位调 unicodedata 快三个数量级，语义完全等价。
    保留 \t \n；\r 在前面已被归一化成 \n。
    """
    table: Dict[int, None] = {}
    for code in list(range(0x00, 0x20)) + list(range(0x7F, 0xA0)):
        if chr(code) in "\t\n":
            continue
        table[code] = None
    return table


_CTRL_TABLE: Dict[int, None] = _build_ctrl_table()


def normalize_text(text: str) -> str:
    """统一换行、去 BOM/零宽字符、去控制字符，保留正常全角空格"""
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    text = text.replace("\f", "\n").replace("\v", "\n")
    # XML 1.0 不允许的控制字符。以前是逐字符 Python 循环（8 M 字符要 1.8 秒，
    # 而这是 TXT 导入的必经路径）；改成预建翻译表，str.translate 走 C 层。
    # 只删「Cc 类且不是制表/换行」的字符：C1 区（0x80-0x9F）里被 XML 允许的
    # 部分保持原样，与逐字符判断的语义完全一致。
    text = text.translate(_CTRL_TABLE)
    # 全角空格保留在行首（用于段落判定），其它位置保留
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return text


# ---------------------------------------------------------------------------
# 标题识别
# ---------------------------------------------------------------------------

_CN_NUM = r"[零〇一二三四五六七八九十百千两0-9]{1,8}"

_HEADING_RULES: List[Tuple[int, "re.Pattern[str]"]] = [
    # (层级 1=大标题/卷, 2=章节)
    (1, re.compile(r"^第\s*" + _CN_NUM + r"\s*[卷部篇集]\s*.{0,30}$")),
    (2, re.compile(r"^第\s*" + _CN_NUM + r"\s*[章回节话]\s*.{0,30}$")),
    (2, re.compile(r"^(序章|序言|自序|楔子|引子|引言|导言|绪论|前言|后记|尾声|终章|番外篇?|附录|作者的话|内容简介|简介)\s*.{0,30}$")),
    (2, re.compile(r"^(?i:chapter|chap\.?|ch\.)\s*([0-9]{1,4}|[ivxlcdm]{1,8})\b.{0,40}$")),
    (1, re.compile(r"^(?i:part|book|volume)\s+([0-9]{1,4}|[ivxlcdm]{1,8})\b.{0,40}$")),
]

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")

MAX_TITLE_LEN = 45


class SplitRules:
    """自定义分章规则（供 GUI / CLI 传入，未提供时用内置 match_heading）"""

    __slots__ = ("mode", "indent", "prefix", "numerals", "unit", "extra",
                 "pattern", "size", "builtin")

    def __init__(self, mode: str = "smart", indent: bool = False, prefix: str = "第",
                 numerals: str = "any", unit: str = "章", extra: str = "",
                 pattern: str = "", size: int = 4000, builtin: bool = True):
        self.mode = mode            # smart（默认）| simple | regex | size | none
        self.indent = indent        # 要求行首有空白
        self.prefix = prefix        # 编号前文字，如「第」
        self.numerals = numerals    # cn | digit | any
        self.unit = unit            # 章 / 节 / 回 / 卷 …
        self.extra = extra          # 附加正则（命中即视为标题）
        self.pattern = pattern      # regex 模式下的自定义正则
        self.size = size
        self.builtin = builtin      # 简易规则下是否同时识别内置的序章/卷/Chapter 等写法

    def to_dict(self) -> Dict[str, object]:
        return {k: getattr(self, k) for k in self.__slots__}


_NUMERALS = {
    "cn": r"[零〇一二三四五六七八九十百千两]{1,8}",
    "digit": r"[0-9]{1,8}",
    "any": r"[零〇一二三四五六七八九十百千两0-9]{1,8}",
}
_TITLE_TAIL = ("。", "，", "！", "？", "；", "…", ".", ",", ";", "!")


_NESTED_QUANT = re.compile(r"\((?:\?:)?[^()]*[+*][^()]*\)\s*[+*{]")
# 分组内含 alternation 且分组外带量词（如 (a|a?)+b$ / (a|aa)*b$）：
# 分支内含量词，或分支长度分歧且外量词为 * 时，回溯呈指数级增长。
# (a|aa)+ 这类分支确定、外量词为 + 的写法由 45 字符截断兜底，不在此拦截。
_ALT_GROUP_QUANT = re.compile(r"\((?:\?:)?[^()]*[+*?][^()]*\|[^()]*\)\s*[+*{]"
                              r"|\((?:\?:)?[^()]*\|[^()]*\)\s*\*"
                              r"|\((?:\?:)?[^()]*\|[^()]*[+*?][^()]*\)\s*[+*{]")
# 嵌套分组且内层分组带量词（如 ((a+)|b)+）：同样属于灾难回溯写法。
_NESTED_GROUP_QUANT = re.compile(r"\((?:\?:)?[^()]*\((?:\?:)?[^()]*[+*?][^()]*\)[^()]*\)\s*[+*{]")


def compile_user_regex(pattern: str) -> "re.Pattern[str]":
    """编译用户填的正则，并拦掉会让进程卡死的写法。

    Python 的 `re` 没有超时参数：`(a+)+$` 配上一行 40 个 `a` 就会指数级回溯，
    主线程直接冻死（界面「未响应」，只能杀进程）。规则来自 GUI 输入框与
    QSettings 预设，可能是别人给的，所以这里做两层护栏：
      1. 拒绝「分组内已有量词、分组外再叠量词」的嵌套量词；
      2. 匹配时把待匹配文本截到 MAX_TITLE_LEN 以内（见 build_matcher）。
    """
    body = (pattern or "").strip()
    if not body:
        raise TxtError("正则表达式为空")
    if (_NESTED_QUANT.search(body) or _ALT_GROUP_QUANT.search(body)
            or _NESTED_GROUP_QUANT.search(body)):
        raise TxtError("正则表达式里出现了嵌套量词（如 (a+)+）或带量词的分支/嵌套分组，"
                       "这类写法会指数级回溯把程序卡死；"
                       "请改写为更明确的匹配，例如 (a+) 或 [a]+")
    try:
        return re.compile(body)
    except re.error as exc:
        raise TxtError("正则表达式无效：%s" % exc)


def build_matcher(rules: SplitRules):
    """按规则生成 (raw_line, stripped) -> (level, title) | None 的匹配函数"""
    if rules.mode == "simple":
        num = _NUMERALS.get(rules.numerals) or _NUMERALS["any"]
        # 注意：必须用「等于某个卷部篇集字」，写成 `unit in "卷部篇集"` 会让空字符串也命中
        level = 1 if (rules.unit or "") in ("卷", "部", "篇", "集") else 2
        head = r"^\s+" if rules.indent else r"^\s*"
        main = re.compile(head + re.escape(rules.prefix or "") + r"\s*" + num
                          + r"\s*" + re.escape(rules.unit or "") + r".{0,30}$")
        extra = None
        if (rules.extra or "").strip():
            try:
                extra = compile_user_regex(rules.extra)
            except TxtError as exc:
                raise TxtError("附加规则%s" % str(exc).replace("正则表达式", "", 1))

        def match(raw: str, s: str):
            if not s or len(s) > MAX_TITLE_LEN:
                return None
            if s.endswith(_TITLE_TAIL):
                return None
            if main.match(raw if rules.indent else s):
                return level, s
            if extra is not None and extra.search(s[:MAX_TITLE_LEN]):
                return 2, s
            if rules.builtin:
                # 勾了"行首空格"时，内置规则也必须满足缩进，避免被放宽
                if rules.indent and not raw[:1].isspace():
                    return None
                return match_heading(s)
            return None

        return match

    if rules.mode == "regex":
        rx = compile_user_regex(rules.pattern)

        def match(raw: str, s: str):
            if not s:
                return None
            # 与内置规则同样的护栏：标题不会是一整段正文
            if len(s) > MAX_TITLE_LEN or s.endswith(_TITLE_TAIL):
                return None
            # 截断后再匹配：把回溯的搜索空间钉死在 45 个字符以内
            return (2, s) if rx.search(s[:MAX_TITLE_LEN]) else None

        return match

    return None


def match_heading(line: str) -> Optional[Tuple[int, str]]:
    """命中标题返回 (level, title)，否则 None。line 需已 strip。"""
    if not line or len(line) > MAX_TITLE_LEN:
        return None
    if line.endswith(("。", "，", "！", "？", "；", "…", ".", ",", ";", "!")):
        return None
    m = _MD_HEADING.match(line)
    if m:
        level = 1 if len(m.group(1)) <= 2 else 2
        return level, m.group(2).strip()
    for level, rx in _HEADING_RULES:
        if rx.match(line):
            return level, line
    return None




# ---------------------------------------------------------------------------
# 智能分章：规则融合 + 结构评分
# ---------------------------------------------------------------------------
# 设计目标：不再要求用户描述「你的标题长什么样」，而是让程序把所有可能的
# 标题族各切一遍，用**结构自洽性**挑出最像一本书的那一套。用户只有一个
# 开关：「智能识别」。
#
# 为什么结构评分可靠：真正的章节标题必然让切出来的书满足
#   · 序号连续（第1、2、3…章）——最强信号，正文里偶现的「第2章」会被打断
#   · 章节字数相近——作者不会让一章 200 字、下一章 5 万字
#   · 章节数量合理——网文通常 1500~8000 字/章
#   · 标题写法统一——同一本书不会一半「第X章」一半「Chapter X」
#   · 正文覆盖完整——切完不能把大段文字丢掉
# 五条加权求和，得分最高的族就是这本书的真实写法。

_SMART_NUM = r"零〇一二三四五六七八九十百千万两\d０-９"
_SMART_NUM_RUN = re.compile(r"[\d０-９]+|[零一二三四五六七八九十百千万〇两]+")

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}
_FULLWIDTH_DIGITS = {ord("０") + i: ord("0") + i for i in range(10)}

#: 行内出现句读 = 散文句而非标题。用于弱信号（N. / (N) / Chapter N）的否决。
_INNER_PROSE = re.compile(r"[，。！？；…“”「」『』]")

#: 无「第」字的卷标题（卷一 风起 / 第一部 …）与卷边界识别。
_SMART_ANY_VOLUME_RE = re.compile(
    r"^\s*(?:第\s*[%s]{1,8}\s*[卷部篇集]|[卷部篇集]\s*[%s]{1,6})"
    % (_SMART_NUM, _SMART_NUM))
_SMART_VOLUME_HEAD_RE = re.compile(
    r"^\s*(?:第\s*[%s]{1,8}\s*[卷部篇集]|[卷部篇集]\s*[%s]{1,6})(?=$|[\s：:、.．·\-—])"
    % (_SMART_NUM, _SMART_NUM))
_SMART_CHAPTER_MARK_RE = re.compile(
    r"(?:第\s*[%s]{1,8}\s*[章回节節話话折幕篇集部卷讲課课]|[卷部篇集]\s*[%s]{1,6})"
    % (_SMART_NUM, _SMART_NUM))

_SPECIAL_HEAD_RE = re.compile(r"^\s*(?:%s)" % "|".join((
    "序章", "序曲", "楔子", "引子", "前言", "序言", "自序", "后记", "後記",
    "尾声", "尾聲", "终章", "終章", "番外", "外传", "外傳", "特典",
    "特别篇", "特別篇", "附录", "附錄", "完本感言")))

#: 「无编号」的特殊章节名
SMART_SPECIALS = ("序章", "序曲", "楔子", "引子", "前言", "序言", "自序", "后记",
                  "後記", "尾声", "尾聲", "终章", "終章", "番外", "外传", "外傳",
                  "特典", "特别篇", "特別篇", "附录", "附錄", "完本感言")
_SPECIAL_ALT = "|".join(SMART_SPECIALS)

#: 候选标题族：(名字, 行首正则)。每条规则各切一遍，由结构评分裁决胜负。
_SMART_FAMILIES: List[Tuple[str, "re.Pattern[str]"]] = [
    ("第N章", re.compile(r"^\s*(?:第\s*[%s]{1,8}\s*[章回节節話话折幕篇集部卷讲課课]|%s)"
                        % (_SMART_NUM, _SPECIAL_ALT))),
    ("卷N篇N", re.compile(r"^\s*(?:[卷部篇集]\s*[%s]{1,6}|第\s*[%s]{1,8}\s*[卷部篇集])"
                         % (_SMART_NUM, _SMART_NUM))),
    ("N.", re.compile(r"^\s*[0-9０-９]{1,4}\s*[.、．]\s*\S")),
    ("(N)", re.compile(r"^\s*[（(]\s*[%s]{1,6}\s*[)）]\s*\S" % _SMART_NUM)),
    ("Chapter N", re.compile(r"(?i)^\s*(?:chapter|chap\.?|ch\.|part|section)\s*[0-9]{1,4}\b")),
    ("第N話", re.compile(r"^\s*第\s*[%s]{1,8}\s*[話话]" % _SMART_NUM)),
    # 卷 + 章双层结构：两级的序号各自从 1 开始，必须一起切，否则只剩卷。
    ("卷N+章N", re.compile(r"^\s*(?:第\s*[%s]{1,8}\s*[卷部篇集]"
                           r"|第\s*[%s]{1,8}\s*[章回节節話话折幕篇集部卷讲課课]"
                           r"|[%s]\s*[卷部篇集])"
                           % (_SMART_NUM, _SMART_NUM, _SMART_NUM))),
]

#: 五维权重（和为 1）
SMART_WEIGHTS = {
    "seq": 0.35,       # 序号连续性——最强信号
    "size": 0.20,      # 章节字数是否均匀
    "count": 0.15,     # 章节数是否合理
    "marker": 0.15,    # 标题写法是否统一
    "cover": 0.15,     # 正文覆盖率
}

#: 标题行最大长度：超过这个长度不可能是一行标题
SMART_MAX_TITLE = 60


def smart_cn_to_int(s: str) -> Optional[int]:
    """把「12」「１２」「十二」「一百零八」解析成整数；失败返回 None。"""
    s = (s or "").strip().translate(_FULLWIDTH_DIGITS)
    if not s:
        return None
    if s.isdigit():
        try:
            return int(s)
        except ValueError:
            return None
    total = section = current = 0
    for ch in s:
        if ch in _CN_DIGIT:
            current = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            unit = _CN_UNIT[ch]
            if unit == 10000:
                section = (section + current) * unit
                total += section
                section = 0
            else:
                if current == 0:
                    current = 1
                section += current * unit
            current = 0
        else:
            return None
    return total + section + current


def smart_ordinal(title: str) -> Optional[int]:
    """从标题里取第一个序号（用于连续性评分）。取不到返回 None。"""
    if not title:
        return None
    m = _SMART_NUM_RUN.search(title)
    return smart_cn_to_int(m.group(0)) if m else None


def smart_is_title(line: str) -> bool:
    """这一行**形态上**像不像章节标题。

    与旧实现的区别（也是「第01章 …卓艾！」被漏掉的原因）：
    旧逻辑先按「行尾是句读就否决」一刀切，导致带感叹号/问号的标题全被当成正文。
    现在的判据是：

    · **强信号**（行首是「第N章」「序章」「楔子」等结构性前缀）→ 直接通过，
      行尾带 ！？。 都不影响。网文/轻小说标题带标点极其常见。
    · **弱信号**（行首是「1.」「(一)」「Chapter N」）→ 要求行内不带句读标点，
      避免把「比赛进入所谓的“第四节”时，……」这种正文句当成标题。
    """
    if not line or len(line) > SMART_MAX_TITLE:
        return False
    # 「卷一 风起 / 第二部 远行」这类不带「第」字的卷标题也是结构标记。
    if _SMART_VOLUME_HEAD_RE.match(line):
        return True
    if re.match(r"^\s*(?:第\s*[%s]{1,8}\s*[章回节節話话折幕篇集部卷讲課课]|%s)"
                % (_SMART_NUM, _SPECIAL_ALT), line):
        return True
    if re.match(r"^\s*(?:[0-9０-９]{1,4}\s*[.、．]|[（(]\s*[%s]{1,6}\s*[)）]"
                r"|(?i:chapter|chap\.?|ch\.|part|section)\s*[0-9])" % _SMART_NUM, line):
        return not _INNER_PROSE.search(line)
    return False


def _smart_is_volume_boundary(title: str) -> bool:
    """纯卷标题（「第二卷 承」）会开启新的章节编号作用域；「第二卷 第一章」不算。

    每遇到一个纯卷标题，后续「第一章…第N章」都从 1 重新开始，不能拿上一卷
    的序号做去重。卷标题本身仍归入卷骨架单独做单调性过滤。
    """
    m = _SMART_ANY_VOLUME_RE.match(title or "")
    if not m:
        return False
    return not _SMART_CHAPTER_MARK_RE.search((title or "")[m.end():])


def _smart_skeleton(title: str) -> Tuple[str, str]:
    """标题的「骨架」：去掉序号后剩下的前后缀。比如

        第三回 结束        -> ("", "回")
        卷一 风起          -> ("", "卷")
        第 5 章 大战       -> ("第", "章")
        1. 初见            -> ("", ".")
    """
    m = re.match(r"^(\s*.{0,12}?)([%s]+)(.{0,4}?)(?:\s|$)" % _SMART_NUM, title or "")
    if not m:
        return ("", "")
    return (m.group(1).strip(), m.group(3).strip(" \t·.、．,，:：-—"))


def _smart_ordinal_lis(marks: List[Tuple[int, str, Optional[int]]]):
    """按序号单调性剔除正文里的假标题。

    **按骨架分组**做，不是全局做 —— 这一点很关键：一本书可能同时用
    「第一卷 / 第一章」两级编号（卷重新从 1 开始），全局去重会把
    「第一章」当成「第一卷」的重复序号误删。按骨架分组后：

        卷: [1, 2]          ← 各自连续
        章: [1, 2, 3, 4]    ← 各自连续
        特殊: 序章/楔子      ← 无序号，全保留

    组内两遍处理：
      1. 同一序号只保留**首次**出现（「第1章 这里不是标题」这种正文引用被去掉）；
      2. 求最长**严格递增**子序列——正文里跳出来一个序号倒挂的行必然被剔除。
    """
    import bisect
    groups: Dict[Tuple[Any, ...], List[Tuple[int, Tuple[int, str, Optional[int]]]]] = {}
    specials: List[Tuple[int, str, Optional[int]]] = []
    epoch = 0
    for k, m in enumerate(marks):
        if m[2] is None:
            specials.append(m)
            continue
        skel = _smart_skeleton(m[1])
        if _smart_is_volume_boundary(m[1]):
            epoch += 1
            key = (skel, "volume")
        else:
            key = (skel, epoch)
        groups.setdefault(key, []).append((k, m))

    keep_indexes = set()
    for _key, members in groups.items():
        numbered, seen = [], set()
        for k, m in members:
            if m[2] in seen:
                continue
            seen.add(m[2])
            numbered.append((k, m))
        if len(numbered) < 2:
            keep_indexes.update(k for k, _ in numbered)
            continue
        tails: List[int] = []
        tail_index: List[int] = []
        prev: List[Optional[int]] = [None] * len(numbered)
        for j, (_k, m) in enumerate(numbered):
            p = bisect.bisect_left(tails, m[2])
            if p == len(tails):
                tails.append(m[2])
                tail_index.append(j)
            else:
                tails[p] = m[2]
                tail_index[p] = j
            prev[j] = tail_index[p - 1] if p > 0 else None
        j: Optional[int] = tail_index[-1]
        while j is not None:
            keep_indexes.add(numbered[j][0])
            j = prev[j]

    out: List[Tuple[int, str, Optional[int]]] = []
    for k, m in enumerate(marks):
        if m[2] is None or k in keep_indexes:
            out.append(m)
    return out


def _smart_split_by(lines: List[str],
                    rx: "re.Pattern[str]") -> Tuple[List[Tuple[int, str]], int]:
    """用一条标题族正则切一遍，返回 [(行号, 标题)]（已过形态判别 + 序号过滤）。"""
    raw = []
    own = 0
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s or not smart_is_title(s):
            continue
        is_special = bool(_SPECIAL_HEAD_RE.match(s))
        # 「序章 / 楔子 / 番外 …」不属于任何编号族，但对**任何**一本有章节的书
        # 它们都是一个独立章节，所以无论用哪条族规则都要带上它们。
        matched = bool(rx.match(s))
        if matched and not is_special:
            own += 1
            raw.append((i, s, smart_ordinal(s)))
        elif is_special or _smart_is_volume_boundary(s):
            raw.append((i, s, smart_ordinal(s)))
    marks = _smart_ordinal_lis(raw)
    return [(i, ti) for i, ti, _n in marks], own


def smart_score(marks: List[Tuple[int, str]], lines: List[str],
                total_chars: int) -> Tuple[float, Dict[str, float]]:
    """五维结构评分：切出来的结果「像不像一本书」。"""
    n = len(marks)
    if n == 0:
        return 0.0, {k: 0.0 for k in SMART_WEIGHTS}

    sizes: List[int] = []
    for k, (line_no, title) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(lines)
        sizes.append(sum(len(lines[j].strip()) for j in range(line_no + 1, end)))
    if sizes:
        sizes[0] += sum(len(lines[j].strip()) for j in range(0, marks[0][0]))

    # 1. 序号连续性
    seqs = [s for s in (smart_ordinal(t) for _i, t in marks) if s is not None]
    if len(seqs) < 2:
        seq_cont = 0.3            # 没有序号信号：中低分，但不判死（可能是无编号排版）
    else:
        lo, hi = min(seqs), max(seqs)
        span = hi - lo + 1
        uniq = len(set(seqs))
        coverage_ratio = (uniq / span) if span > 0 else 0.0
        have_ratio = len(seqs) / n
        seq_cont = coverage_ratio * (0.5 + 0.5 * have_ratio)

    # 2. 章节字数均匀度（1 - 变异系数）
    total = max(1, total_chars)
    mean = sum(sizes) / n
    if mean <= 0:
        size_uni = 0.0
    else:
        var = sum((x - mean) ** 2 for x in sizes) / n
        cv = (var ** 0.5) / mean
        size_uni = max(0.0, 1.0 - min(cv, 1.0))

    # 3. 章节数合理性（网文通常 1500~8000 字/章）。
    #
    # 注意：按**最细粒度**的标题数来判，而不是标题总数。像
    # 「第一卷 / 第一章…第四章 / 第二卷」这种双层结构，标题总数是 6，
    # 但真正的「章」只有 4 个 —— 用总数会误判成「章节太少」。
    skel_counts: Dict[Tuple[str, str], int] = {}
    for _i, t in marks:
        skel_counts[_smart_skeleton(t)] = skel_counts.get(_smart_skeleton(t), 0) + 1
    finest = max(skel_counts.values()) if skel_counts else n
    if total < 12000:
        # 短文本（短篇 / 测试样本）：章节数本来就少，这条判据没有区分力，
        # 给中性分，别让「切得少」反而占便宜。
        count_sanity = 0.5
    else:
        lo_n, hi_n = total / 8000.0, total / 1500.0
        if lo_n <= finest <= hi_n:
            count_sanity = 1.0
        elif finest < lo_n:
            count_sanity = max(0.0, finest / lo_n) if lo_n > 0 else 0.0
        else:
            count_sanity = max(0.0, hi_n / finest) if finest > 0 else 0.0

    # 4. 标题写法一致性：最常用骨架的占比 + 用了几种骨架的惩罚。
    #    双层结构（卷+章）会有 2~3 种骨架，略降一点，但不判死。
    skels = skel_counts if skel_counts else {}
    marker_cons = (max(skels.values()) / n) if skels else 0.0
    if len(skels) > 1:
        marker_cons *= (1.0 - min(0.25, 0.08 * (len(skels) - 1)))

    # 5. 正文覆盖率：切完不能把大段文字丢掉
    assigned = sum(sizes) + sum(len(t) for _i, t in marks)
    coverage = min(1.0, assigned / total)

    breakdown = {
        "seq": round(seq_cont, 4),
        "size": round(size_uni, 4),
        "count": round(count_sanity, 4),
        "marker": round(marker_cons, 4),
        "cover": round(coverage, 4),
    }
    score = sum(SMART_WEIGHTS[k] * breakdown[k] for k in SMART_WEIGHTS)
    return round(score, 4), breakdown


def detect_headings(text: str) -> Tuple[List[Tuple[int, str]], Dict[str, object]]:
    """智能识别章节标题：所有标题族各切一遍，结构评分最高的获胜。

    返回 (marks, stats)：
      marks = [(行号, 标题)]，已按行号升序、已剔除正文里的假标题
      stats = {"family": 命中的族名, "score": 得分, "chapters": 章数,
               "breakdown": 五维明细, "candidates": [(族名, 得分, 章数), ...]}
    """
    lines = text.split("\n")
    total_chars = len(text)

    # 「卷 / 部 / 篇 / 集」是**分组**，不是章节。只要文本里还存在章节级标题
    # （第N章 / 第N話 / Chapter N / N. …），纯卷族就不是正确答案 ——
    # 否则会切出「第一卷 / 第二卷」两章，把整本书压成两个大块。
    chapter_level = any(
        own >= 1
        for name, rx in _SMART_FAMILIES
        if name != "卷N篇N"
        for _m, own in [_smart_split_by(lines, rx)]
    )

    candidates: List[Tuple[float, str, List[Tuple[int, str]], Dict[str, float]]] = []
    for name, rx in _SMART_FAMILIES:
        if name == "卷N篇N" and chapter_level:
            continue
        marks, own = _smart_split_by(lines, rx)
        # 只靠「序章/楔子」凑出来的族不算数：那本书真正的标题不是它
        if not marks or own < 1:
            continue
        score, breakdown = smart_score(marks, lines, total_chars)
        candidates.append((score, name, marks, breakdown))

    if not candidates:
        return [], {"family": "", "score": 0.0, "chapters": 0,
                    "breakdown": {}, "candidates": []}

    candidates.sort(key=lambda x: -x[0])
    best_score, best_name, best_marks, best_breakdown = candidates[0]
    return best_marks, {
        "family": best_name,
        "score": best_score,
        "chapters": len(best_marks),
        "breakdown": best_breakdown,
        "candidates": [(nm, sc, len(mk)) for sc, nm, mk, _b in candidates],
    }


# ---------------------------------------------------------------------------
# 切分
# ---------------------------------------------------------------------------

def _llm_refine(text: str, marks: List[Tuple[int, int, str]], llm: object,
                mode: str) -> Tuple[List[Tuple[int, int, str]], Optional[Dict[str, object]]]:
    """把 marks 交给 llmseg 复核。任何失败都保留原 marks（或升级成可读的 TxtError）。

    延迟导入 llmseg：没装 / 没用的环境不需要加载它，也不形成循环导入。
    """
    try:
        import llmseg  # type: ignore
    except ImportError:  # pragma: no cover - 单独运行 src 目录时的兜底
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            import llmseg  # type: ignore
        except ImportError:
            return marks, {"used": False, "degraded": True,
                           "reason": "找不到 llmseg 模块，已跳过 LLM 复核"}
    try:
        new_marks, info = llmseg.refine_marks(text, marks, llm)
    except Exception as exc:   # fallback=False 时会走到这里
        raise TxtError("LLM 辅助切分失败：%s" % exc)
    info = dict(info or {})
    info.setdefault("mode", mode)
    return [(int(a), int(b), str(c)) for a, b, c in new_marks], info


class Chapter:
    __slots__ = ("title", "level", "paragraphs", "char_count")

    def __init__(self, title: str, level: int = 2, paragraphs: Optional[List[str]] = None):
        self.title = title
        self.level = level
        self.paragraphs = paragraphs or []
        self.char_count = sum(len(p) for p in self.paragraphs)

    def __repr__(self) -> str:  # pragma: no cover
        return "<Chapter %s %d chars>" % (self.title, self.char_count)


def split_chapters(text: str, fallback_title: str, mode: str = "auto",
                   size: int = 4000, para_mode: str = "line",
                   drop_page_numbers: bool = False,
                   rules: Optional["SplitRules"] = None,
                   llm: Optional[object] = None) -> Tuple[List[Chapter], Dict[str, object]]:
    """
    mode: auto（有标题按标题，否则按长度）/ heading（只用标题）/ size（只按长度）/ none（整篇一章）
    para_mode: line（每行一段）/ blank（空行分段）/ indent（缩进分段）
    llm: 可选，LLM 辅助裁决标题行。None 时行为与不带该参数完全一致。
         可传 llmseg.LLMOptions / dict / 配置文件路径 / 自带 refine() 的裁决器；
         只在 mode 为 auto / heading 时生效（size / none 是显式指定的切法，不干预）。
    """
    matcher = None
    smart_info: Optional[Dict[str, object]] = None
    if rules is not None:
        if rules.mode == "smart":
            # 智能识别：由 detect_headings 统一裁决；一个标题都没认出时
            # 不能伪装成显式 heading 去报错，应保留 auto 的字数兜底。
            smart_marks, smart_info = detect_headings(text)
            if smart_marks or mode not in ("size", "none"):
                mode = "heading" if smart_marks else "auto"
        elif rules.mode in ("simple", "regex"):
            matcher = build_matcher(rules)
            mode = "heading"
        elif rules.mode == "size":
            mode, size = "size", rules.size
        elif rules.mode == "none":
            mode = "none"

    lines = text.split("\n")
    marks: List[Tuple[int, int, str]] = []  # (line_index, level, title)
    if smart_info is not None:
        marks = [(i, 2, title) for i, title in smart_marks]
    else:
        for i, raw in enumerate(lines):
            s = raw.strip()
            if not s:
                continue
            hit = matcher(raw, s) if matcher else match_heading(s)
            if hit:
                marks.append((i, hit[0], hit[1]))

    # LLM 复核：只增删标题行，正文与段落归并仍走下面的原逻辑
    llm_info: Optional[Dict[str, object]] = None
    if llm is not None and mode in ("auto", "heading"):
        marks, llm_info = _llm_refine(text, marks, llm, mode)

    stats: Dict[str, object] = {"lines": len(lines), "headings": len(marks), "encodings": {}}
    if llm_info:
        stats["llm"] = llm_info
    if smart_info:
        stats["smart"] = smart_info

    if mode == "none":
        body = _paragraphs(lines, 0, len(lines), para_mode, drop_page_numbers)
        return [Chapter(fallback_title, 2, body)], stats

    if mode == "size" or (mode == "auto" and not marks):
        stats["rule"] = "size" if not marks else "heading+size"
        return _split_by_size(lines, fallback_title, size, para_mode, drop_page_numbers,
                              stats, had_headings=bool(marks)), stats

    if mode == "heading" and not marks:
        hint = ""
        if llm_info and llm_info.get("degraded"):
            hint = "（LLM 复核未生效：%s）" % (llm_info.get("reason") or "原因未知")
        raise TxtError("未识别到任何章节标题：请调整「简易规则」的前缀/单位/数字类型，"
                       "或改用「正则表达式」「按字数均分」" + hint)

    chapters: List[Chapter] = []

    # 第一个标题之前的正文。
    #
    # 只在「确实像一篇前言」时才单独成章：第一个标题的序号必须 > 1
    # （说明前面那段是卷首语/简介），或者这段内容很短（< 3000 字）。
    # 否则一律并入第一章 —— 以前无条件补一个「前言」，
    # 一旦首章标题没被识别出来（例如标题以「！」结尾被误判成正文），
    # 整章正文就会挂到一个凭空出现的「前言」下面，用户完全看不出发生了什么。
    lead_paras: List[str] = []
    if marks and marks[0][0] > 0:
        body = _paragraphs(lines, 0, marks[0][0], para_mode, drop_page_numbers)
        chars = sum(len(p) for p in body)
        first_seq = smart_ordinal(marks[0][2])
        is_preface = chars >= 20 and ((first_seq is None or first_seq > 1) or chars < 3000)
        if is_preface:
            chapters.append(Chapter("前言", 2, body))
        elif body:
            # 不单独成前言时，首章之前的正文必须并入第一章；以前这里直接
            # 不保存 body，长卷首语会被静默丢掉。
            lead_paras = list(body)

    for idx, (line_no, level, title) in enumerate(marks):
        end = marks[idx + 1][0] if idx + 1 < len(marks) else len(lines)
        body = _paragraphs(lines, line_no + 1, end, para_mode, drop_page_numbers)
        if idx == 0 and lead_paras:
            body = lead_paras + body
        chapters.append(Chapter(_clean_title(title), level, body))

    stats["rule"] = "heading+llm" if (llm_info and llm_info.get("used")) else "heading"
    return chapters, stats


# 编号与章节名之间常见的分隔符：第二章.xxx / 第二章·xxx / 第二章、xxx / 第二章：xxx
_TITLE_SEPS = ".．·‚、,，:：;；-—–_|/"

# 需要跟着编号一起规范的「无编号」章节名：序章.开端 → 序章 开端
# 这份名单同时供 chapflow.is_special_chapter（编号时跳过这些章）使用，
# 别再各自维护一份：两处不一致会让「内容简介」这类标题在导入/编号里表现不同。
SPECIAL_HEADS = ("序章", "序言", "自序", "楔子", "引子", "引言", "前言",
                 "后记", "尾声", "终章", "番外", "附录", "作者的话", "内容简介")
_SPECIAL_HEAD = SPECIAL_HEADS


def tidy_title(title: str) -> str:
    """编号与章节名之间的分隔符统一成一个空格：第二章.俾斯麦 → 第二章 俾斯麦

    只处理「第X章 / Chapter N」这类编号标题；没有编号的标题原样返回。
    原本就用空格（含全角空格）分开的，沿用原来的空格，避免整本书被无端改写。
    """
    t = (title or "").strip()
    if not t:
        return t
    m = re.match(r"^(第\s*[零〇一二三四五六七八九十百千两0-9]{1,8}\s*[卷部篇集章回节话]"
                 r"|(?i:chapter|part|book|volume)\s*[0-9ivxlcdm]{1,8}"
                 r"|" + "|".join(_SPECIAL_HEAD) + r")(.*)$", t)
    if not m:
        return t
    head, rest = m.group(1), m.group(2)
    if not rest:
        return t
    if rest[:1] in (" ", "\u3000"):
        body = rest.lstrip(" \u3000\t")
        while body[:1] and body[0] in _TITLE_SEPS:
            body = body[1:].lstrip()
        return (head + rest[:1] + body) if body else head
    body = rest
    while body[:1] and body[0] in _TITLE_SEPS:
        body = body[1:].lstrip()
    return (head + " " + body) if body else head


def _clean_title(title: str) -> str:
    t = title.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    t = re.sub(r" {2,}", " ", t).strip()
    t = tidy_title(t)
    return t[:120] if len(t) > 120 else t


def _split_by_size(lines: List[str], title: str, size: int, para_mode: str,
                   drop_pn: bool, stats: Dict[str, object], had_headings: bool) -> List[Chapter]:
    size = max(500, int(size))
    chunks: List[Chapter] = []
    buf: List[str] = []
    buf_len = 0
    part = 1

    def flush() -> None:
        nonlocal buf, buf_len, part
        if not buf:
            return
        paras = _paragraphs("\n".join(buf).split("\n"), 0, len(buf), para_mode, drop_pn)
        if paras:
            name = title if len(chunks) == 0 and buf_len >= size // 2 else "%s（%d）" % (title, part)
            chunks.append(Chapter(name, 2, paras))
            part += 1
        buf = []
        buf_len = 0

    for line in lines:
        buf.append(line)
        buf_len += len(line)
        if buf_len >= size:
            # 尽量在段落边界断开：遇到空行时切
            if not line.strip() or buf_len >= size * 1.3:
                flush()
    flush()

    if not chunks:
        chunks = [Chapter(title, 2, [])]
    stats["rule"] = "size" if not had_headings else "heading+size"
    stats["chunks"] = len(chunks)
    return chunks


def _paragraphs(lines: List[str], start: int, end: int, mode: str,
                drop_pn: bool) -> List[str]:
    out: List[str] = []
    if mode == "blank":
        block: List[str] = []
        for i in range(start, end):
            s = lines[i].strip()
            if not s:
                if block:
                    out.append(_join(block))
                    block = []
                continue
            if drop_pn and _is_page_number(s):
                continue
            block.append(s)
        if block:
            out.append(_join(block))
    elif mode == "indent":
        cur: List[str] = []
        for i in range(start, end):
            raw = lines[i]
            s = raw.strip()
            if not s:
                if cur:
                    out.append(_join(cur))
                    cur = []
                continue
            if drop_pn and _is_page_number(s):
                continue
            indented = raw.startswith(("　　", "    ", "\t", "  "))
            if indented and cur:
                out.append(_join(cur))
                cur = [s]
            elif not cur:
                cur = [s]
            else:
                cur.append(s)
        if cur:
            out.append(_join(cur))
    else:  # line
        for i in range(start, end):
            s = lines[i].strip()
            if not s:
                continue
            if drop_pn and _is_page_number(s):
                continue
            out.append(s)
    return [p for p in out if p]


def _join(buf: List[str]) -> str:
    out = buf[0]
    for nxt in buf[1:]:
        if not out:
            out = nxt
            continue
        prev_ch = out[-1]
        next_ch = nxt[:1]
        if (prev_ch.isascii() and prev_ch.isalnum() and next_ch.isascii() and next_ch.isalnum()):
            out += " " + nxt
        else:
            out += nxt
    return out.strip()


def _is_page_number(s: str) -> bool:
    return bool(re.fullmatch(r"[-—\s]*\d{1,4}[-—\s]*", s))


# ---------------------------------------------------------------------------
# XHTML 生成
# ---------------------------------------------------------------------------

CONTROL_CHARS = set(chr(c) for c in list(range(0, 32)) if c not in (9, 10)) | {"\uFFFE", "\uFFFF"}


def xml_escape(s: str, attr: bool = False) -> str:
    out = []
    for ch in s:
        if ch in CONTROL_CHARS:
            continue
        if ch == "&":
            out.append("&amp;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif attr and ch == '"':
            out.append("&quot;")
        else:
            out.append(ch)
    return "".join(out)


XHTML11_DOCTYPE = ('<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
                   '"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">')
HTML5_DOCTYPE = "<!DOCTYPE html>"

BASE_STYLE = (
    "body{margin:0 5%;line-height:1.6;}\n"
    "h1{font-size:1.4em;margin:1.6em 0 1em;text-align:center;line-height:1.4;}\n"
    "p{margin:0.55em 0;text-indent:2em;}\n"
)


def build_xhtml(chapter: Chapter, *, epub_version: str = "3.0", language: str = "zh",
                css_href: Optional[str] = None, include_style: bool = True) -> str:
    """生成单个章节的 XHTML 文档"""
    is_epub2 = str(epub_version).startswith("2")
    head = ['<?xml version="1.0" encoding="utf-8"?>', HTML5_DOCTYPE if not is_epub2 else XHTML11_DOCTYPE]
    charset_meta = ('<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>'
                    if is_epub2 else '<meta charset="utf-8"/>')
    head.append('<html xmlns="http://www.w3.org/1999/xhtml"%s>'
                % (' xml:lang="%s" lang="%s"' % (xml_escape(language or "zh", True),
                                                 xml_escape(language or "zh", True))))
    head.append("<head>")
    head.append(charset_meta)
    head.append("<title>%s</title>" % xml_escape(chapter.title or "未命名章节"))
    if include_style:
        head.append('<style type="text/css">%s</style>' % BASE_STYLE)
    if css_href:
        head.append('<link rel="stylesheet" type="text/css" href="%s"/>' % xml_escape(css_href, True))
    head.append("</head>")
    head.append("<body>")

    body = ['<div class="txt-chapter">',
            "<h1>%s</h1>" % xml_escape(chapter.title or "未命名章节")]
    for p in chapter.paragraphs:
        body.append("<p>%s</p>" % xml_escape(p))
    body.append("</div>")
    head.extend(body)
    head.append("</body>")
    head.append("</html>")
    return "\n".join(head) + "\n"


def safe_filename(title: str, fallback: str = "chapter") -> str:
    """把标题变成安全的文件名片段（保留中文，去掉路径与非法字符）"""
    t = re.sub(r'[\\/:*?"<>|\r\n\t]', "", title or "").strip().strip(".")
    t = re.sub(r"\s+", "-", t)
    if not t:
        t = fallback
    return t[:40]
