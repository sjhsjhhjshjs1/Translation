"""长文本分块与排版还原算法（纯函数，无外部依赖，便于单元测试）。

统一计数口径 count_units：
    中文按字符数（每个 CJK 字符计 1），英文按单词数，二者相加；
    空白、标点不计。所有阈值（TRIGGER/MAX/MIN/UNIT）均基于该口径。

算法概要：
    1. 总字数 <= TRIGGER：不分块，直接返回单块。
    2. 按回车（\\n）切分并按行打包成组（组 <= MAX），组间换行记入 sep_after，
       空行与原始换行全部被保留，用于最终排版还原。
    3. 组仍 > MAX：在该块中均匀选取 n = 块字数 // UNIT 个句号（。/.）
       作为切分点切成 n+1 块；切完仍超限的子块递归本过程；
       无句号的超长块按 MAX 单位数硬切兜底。
    4. 块字数 < MIN：优先与下一块合并（末尾块向上合并），合并后不超过 MAX；
       上下都无法合并且会超限则孤立保留。
    5. 拼装：chunk.text + chunk.sep_after 顺序拼接，逐字符还原原文排版。

数据结构：
    Chunk(text, sep_after)  —— sep_after 为该块之后被吃掉的原始分隔符
                              （如 "\\n"、"\\n\\n"，末块为 ""）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

# ------------------------------------------------------------------
# 预编译正则（保持不变，但后续使用方式优化）
# ------------------------------------------------------------------
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
_PERIOD_RE = re.compile(r"。")
_DOT_RE = re.compile(r"\.")

# 【优化1】合并为单次扫描正则，避免两次 findall
# 匹配顺序：先尝试匹配英文单词（含连字符/撇号），再匹配单个CJK字符
_UNIFIED_TOKEN_RE = re.compile(
    r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*|[\u4e00-\u9fff\u3400-\u4dbf]"
)


@dataclass
class Chunk:
    text: str
    sep_after: str = ""


# ------------------------------------------------------------------
# 统一计数口径（性能优化版）
# ------------------------------------------------------------------
# 【优化2】使用 lru_cache 缓存短文本计数结果
# 分块过程中大量子串会被重复计数（如合并检查、递归切分）
@lru_cache(maxsize=8192)
def count_units(text: str) -> int:
    """中文按字符、英文按单词，混排相加；忽略空白与标点。"""
    # 【优化3】单次扫描替代两次 findall
    return len(_UNIFIED_TOKEN_RE.findall(text))


# ------------------------------------------------------------------
# 内部工具
# ------------------------------------------------------------------
def _period_positions(text: str) -> list[int]:
    """句号（。/.）位置；英文句点避开小数（两侧均为数字则不算）。"""
    pos = [m.start() for m in _PERIOD_RE.finditer(text)]
    for m in _DOT_RE.finditer(text):
        i = m.start()
        prev_digit = i > 0 and text[i - 1].isdigit()
        next_digit = i + 1 < len(text) and text[i + 1].isdigit()
        if not (prev_digit and next_digit):
            pos.append(i)
    return sorted(pos)


def _evenly_sample(items: list[int], n: int) -> list[int]:
    """从有序序列中均匀采 n 个切分点（分层采样，去重）。"""
    if n <= 0 or not items:
        return []
    if n >= len(items):
        return list(items)
    picked = sorted(
        {min(len(items) - 1, int((i + 0.5) * len(items) / n)) for i in range(n)}
    )
    return [items[j] for j in picked]


def _take_units(text: str, k: int) -> tuple[str, str]:
    """按 count_units 口径截取前 k 个单位，返回 (head, tail)。

    【优化4】改用 _UNIFIED_TOKEN_RE.finditer 逐token推进，
    避免每步都调用 CJK_RE.match + WORD_RE.match 两次正则。
    """
    count = 0
    last_end = 0
    for m in _UNIFIED_TOKEN_RE.finditer(text):
        if count >= k:
            break
        count += 1  # noqa: SIM113
        last_end = m.end()

    # 若 token 数不足 k，或刚好等于 k，last_end 即为截断点
    # 注意：finditer 跳过非匹配字符（空白/标点），这些不计入 count
    # 但我们需要保留它们，所以截断点就是最后一个匹配token的结束位置
    # 特殊情况：text 开头有非token字符，finditer 会跳过，last_end 仍正确
    return text[:last_end], text[last_end:]


# ------------------------------------------------------------------
# 规则 3：句号切分（含递归与无句号硬切兜底）
# ------------------------------------------------------------------
def split_by_periods(
    text: str,
    max_units: int,
    unit: int,
    sep_after: str = "",
    _depth: int = 0,
) -> list[Chunk]:
    """把 > max_units 的单块切成若干 <= max_units 的子块。"""
    # 【优化5】缓存当前文本的 unit 计数，避免下方多次调用
    text_units = count_units(text)
    if text_units <= max_units or _depth > 64:
        return [Chunk(text, sep_after)]

    n = text_units // unit
    positions = _period_positions(text)
    chunks: list[Chunk] = []

    if positions:
        points = _evenly_sample(positions, n)
        start = 0
        for pt in points:
            piece = text[start : pt + 1]
            start = pt + 1
            # 【优化6】利用缓存，count_units(piece) 大概率命中 cache
            if count_units(piece) > max_units:
                chunks.extend(split_by_periods(piece, max_units, unit, "", _depth + 1))
            else:
                chunks.append(Chunk(piece, ""))
        tail = text[start:]
        if count_units(tail) > max_units:
            chunks.extend(
                split_by_periods(tail, max_units, unit, sep_after, _depth + 1)
            )
        else:
            chunks.append(Chunk(tail, sep_after))
    else:
        rest = text
        while count_units(rest) > max_units:
            head, rest = _take_units(rest, max_units)
            chunks.append(Chunk(head, ""))
        chunks.append(Chunk(rest, sep_after))
    return chunks


# ------------------------------------------------------------------
# 规则 4：小碎片合并
# ------------------------------------------------------------------
def _merge_small(chunks: list[Chunk], min_units: int, max_units: int) -> list[Chunk]:
    merged = [Chunk(c.text, c.sep_after) for c in chunks]
    i = 0
    while i < len(merged):
        c = merged[i]
        c_units = count_units(c.text)  # 【优化7】缓存当前块计数
        if c_units >= min_units:
            i += 1
            continue
        if i + 1 < len(merged):
            nxt = merged[i + 1]
            # 【优化8】合并后文本是新字符串，cache miss 不可避免，
            # 但相比原版每次都对原始块重复计数，总体仍大幅减少调用
            combined = c.text + c.sep_after + nxt.text
            if count_units(combined) <= max_units:
                merged[i : i + 2] = [Chunk(combined, nxt.sep_after)]
                continue
        if i > 0:
            prev = merged[i - 1]
            combined = prev.text + prev.sep_after + c.text
            if count_units(combined) <= max_units:
                merged[i - 1 : i + 1] = [Chunk(combined, c.sep_after)]
                continue
        i += 1
    return merged


# ------------------------------------------------------------------
# 主入口 & 还原（逻辑不变）
# ------------------------------------------------------------------
def split_text(
    text: str,
    trigger: int = 810,
    max_units: int = 800,
    min_units: int = 100,
    unit: int = 500,
) -> list[Chunk]:
    if count_units(text) <= trigger:
        return [Chunk(text, "")]

    lines = text.split("\n")
    chunks: list[Chunk] = []
    buf: list[str] = []

    def flush(last: bool) -> None:
        if not buf:
            return
        sep = "" if last else "\n"
        chunks.extend(split_by_periods("\n".join(buf), max_units, unit, sep))

    for line in lines:
        candidate = "\n".join(buf + [line]) if buf else line
        if buf and count_units(candidate) > max_units:
            flush(last=False)
            buf = [line]
        else:
            buf.append(line)
    flush(last=True)

    return _merge_small(chunks, min_units, max_units)


# ------------------------------------------------------------------
# 规则 5/6：按序拼装，原样还原换行与段落
# ------------------------------------------------------------------
def reassemble(translated: list[str], chunks: list[Chunk]) -> str:
    """按原文顺序拼接译文 + 各块原始分隔符，还原排版。"""
    if len(translated) != len(chunks):
        raise ValueError(f"译文数量({len(translated)})与块数量({len(chunks)})不一致")
    return "".join(t + c.sep_after for t, c in zip(translated, chunks))
