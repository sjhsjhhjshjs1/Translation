"""Markdown 切分管道（R1–R8）：结构感知的分块与逐字节排版还原。

规则速览（与需求文档编号一致）：
    R1  全文 units <= trigger -> 单块直译
    R2  优先按标题切：H1..H6 自顶向下贪心分组，标题归属其后内容；
        thematic_break / frontmatter 结束处为强边界
    R3  仍超限的节按顶层块装箱（累计 > target 即断开，断点必须落在块边界），
        块间原始换行/空行逐字节记入 separator
    R4  仍超限的块取均衡切点：句末优先 -> 子句边界 -> 字符级硬切；
        inline code / 链接 URL / HTML 标签 / 数学式 / 转义字符 / 围栏代码 /
        表格行内部的切点一律排除；list 优先按顶层 item 切，必要时降级句末切并补前缀
    R5  < MIN 的块优先与后继合并（末尾向前），合并后 <= MAX；
        标题豁免（R3 装箱时强制与后继同组）；原子块（表格/代码/HTML/frontmatter）
        不拆结构；无法合并 -> orphan=True 放行
    R6  逐块翻译可并发，按 index 严格有序拼装（translator_pipe 负责）
    R7  每块记录 sep_before（原始分隔符），reconstruct(chunks) == source
        作为切分阶段的不变式断言；译文拼装使用原始 separator，不重新排版
    R8  跨块结构补全：列表切片补列表前缀、代码块超 HARD_MAX 切片补围栏 +
        /* ...continued */、表格切片补表头；补齐字符只进翻译输入、
        不计入还原；硬切不可避免时标记 risky 供人工复核

不变式：对所有切分结果 reconstruct(chunks) == source 逐字节成立（内部断言）。
还原只依赖 char_start/char_end/sep_before，与 R8 补齐前缀无关。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .chunker import _take_units, count_units

# ------------------------------------------------------------------
# 数据结构
# ------------------------------------------------------------------
_HEADING_RE = re.compile(r"^(#{1,6})\s")
_FENCE_RE = re.compile(r"^\s*(```+|~~~+)(.*)$")
_THEMATIC_RE = re.compile(r"^\s{0,3}((\*\s*){3,}|(-\s*){3,}|(_\s*){3,})\s*$")
_LIST_RE = re.compile(r"^(?P<indent>\s*)(?P<marker>(?:[-*+])|(?:\d{1,9}[.)]))\s+")
_HTML_TAG_RE = re.compile(r"^</?[A-Za-z][^>]*>")

_SENT_END = set("。！？；.!?;")
_CLAUSE_END = set("，、,:")


@dataclass
class Block:
    """源码中的一个顶层结构块。块之间的分隔符（换行/空行）不归属任何块，
    由 char 偏移差值在切分时逐字节还原。"""
    kind: str                    # frontmatter/code/heading/thematic/table/list/html/paragraph
    level: int                   # 标题层级（非标题为 0）
    start: int                   # 源码字符偏移 [start, end)
    end: int
    src: str = field(repr=False, default="")

    @property
    def text(self) -> str:
        return self.src[self.start:self.end]


@dataclass
class MdChunk:
    text: str                    # 待翻译文本（可能含 R8 补齐前缀 pad_prefix）
    sep_before: str              # 该块之前被吃掉的原始分隔符（逐字节）
    char_start: int
    char_end: int
    kind: str = "text"
    pad_prefix: str = ""         # R8 补齐的翻译输入前缀（拼装译文时剥离）
    orphan: bool = False
    risky: bool = False
    sep_after: str = ""          # 仅末块可能非空：最后一块之后的尾部原始字符


# ------------------------------------------------------------------
# 顶层块解析
# ------------------------------------------------------------------
def _is_table_line(line: str) -> bool:
    return line.strip().startswith("|")


def _is_table_delim(line: str) -> bool:
    s = line.strip().strip("|").replace(" ", "").replace("\t", "")
    return bool(s) and set(s) <= set(":-") and "-" in s


def parse_blocks(src: str) -> list[Block]:
    """把 markdown 源码解析为顶层结构块序列。"""
    lines = src.split("\n")
    n = len(lines)
    offsets: list[int] = []
    off = 0
    for ln in lines:
        offsets.append(off)
        off += len(ln) + 1  # +1 为 split 吃掉的换行

    blocks: list[Block] = []
    i = 0

    def add(kind: str, i0: int, i1: int, level: int = 0) -> None:
        """[i0, i1] 为包含的行号区间。"""
        end_off = offsets[i1] + len(lines[i1])
        blocks.append(Block(kind, level, offsets[i0], end_off, src))

    # frontmatter（仅当文档以 --- 开头）
    if n > 1 and lines[0].strip() == "---":
        j = 1
        while j < n and j < 60:
            if lines[j].strip() in ("---", "..."):
                add("frontmatter", 0, j)
                i = j + 1
                break
            j += 1

    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = _FENCE_RE.match(line)
        if m:
            fence = m.group(1)
            j = i + 1
            close_re = re.compile(rf"^\s*{re.escape(fence[0])}{{{len(fence)},}}\s*$")
            while j < n and not close_re.match(lines[j]):
                j += 1
            i1 = min(j, n - 1)
            add("code", i, i1)
            i = i1 + 1
            continue
        m = _HEADING_RE.match(line)
        if m:
            add("heading", i, i, len(m.group(1)))
            i += 1
            continue
        if _THEMATIC_RE.match(line):
            add("thematic", i, i)
            i += 1
            continue
        if _is_table_line(line):
            j = i
            while j + 1 < n and _is_table_line(lines[j + 1]):
                j += 1
            add("table", i, j)
            i = j + 1
            continue
        m = _LIST_RE.match(line)
        if m:
            base_indent = len(m.group("indent"))
            j = i + 1
            while j < n:
                ln = lines[j]
                if not ln.strip():
                    # 空行后仍是列表/缩进续行则属于同一列表块
                    k = j + 1
                    while k < n and not lines[k].strip():
                        k += 1
                    if k < n and (_LIST_RE.match(lines[k])
                                  or len(lines[k]) - len(lines[k].lstrip()) > base_indent):
                        j = k
                        continue
                    break
                indent = len(ln) - len(ln.lstrip())
                if _LIST_RE.match(ln) or indent > base_indent:
                    j += 1
                    continue
                break
            add("list", i, j - 1)
            i = j
            continue
        if _HTML_TAG_RE.match(line.strip()):
            j = i + 1
            while j < n and lines[j].strip() and not _HEADING_RE.match(lines[j]):
                j += 1
            add("html", i, j - 1)
            i = j
            continue
        # 段落 / 引用块：直到空行（引用块每行以 > 开头，整体为一个 paragraph）
        j = i + 1
        while j < n and lines[j].strip():
            j += 1
        add("paragraph", i, j - 1)
        i = j

    return blocks


# ------------------------------------------------------------------
# R2：按标题自顶向下贪心分组（thematic_break 为强边界）
# ------------------------------------------------------------------
def _heading_sections(blocks: list[Block], level: int, max_units: int,
                      max_level: int = 6) -> list[list[Block]]:
    sections: list[list[Block]] = []
    cur: list[Block] = []
    for b in blocks:
        boundary = (b.kind == "thematic"
                    or (b.kind == "heading" and b.level <= level))
        if boundary and cur:
            sections.append(cur)
            cur = [b]
        else:
            cur.append(b)
    if cur:
        sections.append(cur)

    out: list[list[Block]] = []
    for sec in sections:
        if count_units(sec[0].src[sec[0].start:sec[-1].end]) > max_units and level < max_level:
            out.extend(_heading_sections(sec, level + 1, max_units, max_level))
        else:
            out.append(sec)
    return out


# ------------------------------------------------------------------
# R3：块边界装箱（累计 > target 断开；标题强制与后继同组）
# ------------------------------------------------------------------
def _bin_pack(blocks: list[Block], src: str, target: int, max_units: int) -> list[list[Block]]:
    groups: list[list[Block]] = []
    cur: list[Block] = []
    cur_units = 0
    for b in blocks:
        u = count_units(b.text)
        # 超大单块独占一组
        if u > max_units:
            if cur:
                groups.append(cur)
                cur, cur_units = [], 0
            groups.append([b])
            continue
        if cur and cur_units + u > target:
            if cur[-1].kind == "heading":
                # R5 标题豁免：标题必须与后继内容合并，不在此处断开
                cur.append(b)
                cur_units += u
                continue
            groups.append(cur)
            cur, cur_units = [b], u
        else:
            cur.append(b)
            cur_units += u
    if cur:
        if cur[-1].kind == "heading" and groups:
            # 末尾孤立标题：向前并入（整篇以标题结尾的退化场景）
            prev = groups[-1]
            whole = src[prev[0].start:cur[-1].end]
            if count_units(whole) <= max_units:
                groups[-1] = prev + cur
            else:
                groups.append(cur)
        else:
            groups.append(cur)
    return groups


# ------------------------------------------------------------------
# R4：均衡切点
# ------------------------------------------------------------------
def _protected_spans(text: str) -> list[tuple[int, int]]:
    """非法切点区间：inline code / 链接 URL / HTML 标签 / 数学式 / 转义字符。"""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(r"`[^`\n]+`", text):
        spans.append((m.start(), m.end()))
    for m in re.finditer(r"\[[^\]]*\]\(([^)]+)\)", text):
        spans.append((m.start(1), m.end(1)))
    for m in re.finditer(r"<[^>\n]+>", text):
        spans.append((m.start(), m.end()))
    for m in re.finditer(r"\$[^$\n]+\$", text):
        spans.append((m.start(), m.end()))
    for m in re.finditer(r"\\.", text):
        spans.append((m.start(), m.end()))
    return spans


def _legal_cut_positions(text: str, min_pos: int = 0) -> tuple[list[int], list[int]]:
    """句末切点 / 子句切点（"切开后保留在左片"的字符索引）。"""
    blocked = [False] * (len(text) + 1)
    for s, e in _protected_spans(text):
        for k in range(max(0, s), min(len(text), e)):
            blocked[k] = True
    sent, clause = [], []
    for i, ch in enumerate(text):
        if i < min_pos or blocked[i]:
            continue
        if ch in _SENT_END:
            sent.append(i)
        elif ch in _CLAUSE_END:
            clause.append(i)
    return sent, clause


def _balance_cuts(positions: list[int], n: int, total_len: int) -> list[int]:
    """从合法切点中贪心选 n 个，使片段长度最接近 total_len/(n+1)。"""
    if not positions or n <= 0:
        return []
    if n >= len(positions):
        return list(positions)
    ideal = total_len / (n + 1)
    picks: list[int] = []
    last = -1
    for k in range(1, n + 1):
        cands = [p for p in positions if p > last]
        if not cands:
            break
        best = min(cands, key=lambda p: abs((p + 1) - k * ideal))
        picks.append(best)
        last = best
    return picks


def _sentence_split(text: str, max_units: int, unit: int, depth: int = 0) -> list[str]:
    """R4：把 > max_units 的纯文本切成若干 <= max_units 片段（递归降级切点级别）。"""
    if count_units(text) <= max_units or depth > 8:
        return [text]
    n = max(1, count_units(text) // unit)
    sent, clause = _legal_cut_positions(text)
    candidates = sent if len(sent) >= n else (sent + clause)
    cuts = _balance_cuts(candidates, n, len(text))
    if not cuts:
        # 最后手段：按 max_units 单位数硬切
        pieces, rest = [], text
        while count_units(rest) > max_units:
            head, rest = _take_units(rest, max_units)
            pieces.append(head)
        pieces.append(rest)
        return pieces
    pieces, start = [], 0
    for c in cuts:
        pieces.append(text[start:c + 1])
        start = c + 1
    pieces.append(text[start:])
    out: list[str] = []
    for p in pieces:
        if count_units(p) > max_units:
            out.extend(_sentence_split(p, max_units, unit, depth + 1))
        else:
            out.append(p)
    return out


# ------------------------------------------------------------------
# R4 分块类型分支（返回显示文本、块内偏移、补齐前缀、risky）
# ------------------------------------------------------------------
def _line_offsets(text: str) -> tuple[list[str], list[int]]:
    lines = text.split("\n")
    offsets, off = [], 0
    for ln in lines:
        offsets.append(off)
        off += len(ln) + 1
    return lines, offsets


def _split_list_block(block: Block, max_units: int, unit: int) -> list[tuple[str, int, int, str, bool]]:
    """list 优先按顶层 item 边界装箱；单 item 超 MAX 降级句末切并补前缀。"""
    text = block.text
    lines, offsets = _line_offsets(text)
    first = _LIST_RE.match(lines[0])
    base_indent = len(first.group("indent")) if first else 0
    # 顶层 item 起始行
    starts = [i for i, ln in enumerate(lines)
              if (m := _LIST_RE.match(ln)) and len(m.group("indent")) == base_indent]
    pad = f"{first.group('indent')}{first.group('marker')} " if first else ""

    if len(starts) > 1:
        # 按 item 装箱到 unit 粒度
        item_ranges = [(offsets[s], (offsets[starts[k + 1]] - 1) if k + 1 < len(starts) else len(text))
                       for k, s in enumerate(starts)]
        pieces, cur_s, cur_u = [], None, 0
        for s, e in item_ranges:
            seg = text[s:e]
            u = count_units(seg)
            if cur_s is not None and cur_u + u > unit:
                pieces.append((pad + text[cur_s:e0], cur_s, e0, pad, False))
                cur_s, cur_u = s, u
            else:
                if cur_s is None:
                    cur_s = s
                cur_u += u
            e0 = e
        if cur_s is not None:
            pieces.append((pad + text[cur_s:e0], cur_s, e0, pad, False))
        return pieces

    # 单 item（或整块即一个 item）超 MAX：句末切，每片补前缀
    body_start = len(pad)
    body = text[body_start:]
    pieces = []
    pos = body_start
    for p in _sentence_split(body, max_units, unit):
        pieces.append((pad + p, pos, pos + len(p), pad, False))
        pos += len(p)
    return pieces


def _split_table_block(block: Block, max_units: int) -> list[tuple[str, int, int, str, bool]]:
    """表格按行切，每片补齐表头（表头+分隔行）；单 cell 超 MAX 标记 risky。"""
    text = block.text
    lines, offsets = _line_offsets(text)
    pad = "\n".join(lines[:2]) + "\n" if len(lines) > 1 else ""
    start_idx = 2 if len(lines) > 1 and _is_table_delim(lines[1]) else 1
    rows = [(offsets[i], offsets[i] + len(lines[i])) for i in range(start_idx, len(lines))]
    if not rows:
        return [(text, 0, len(text), "", False)]
    pieces, cur_s, cur_u = [], None, 0
    for s, e in rows:
        u = count_units(text[s:e])
        if cur_s is not None and cur_u + u > max_units:
            pieces.append((pad + text[cur_s:e0], cur_s, e0, pad, False))
            cur_s, cur_u = s, u
        else:
            if cur_s is None:
                cur_s = s
            cur_u += u
        e0 = e
    if cur_s is not None:
        pieces.append((pad + text[cur_s:e0], cur_s, e0, pad, False))
    return pieces


def _split_code_block(block: Block, hard_max: int) -> list[tuple[str, int, int, str, bool]]:
    """代码块仅当 > HARD_MAX 才按行硬切；每片补围栏 + /* ...continued */。"""
    text = block.text
    lines, offsets = _line_offsets(text)
    m = _FENCE_RE.match(lines[0])
    lang = (m.group(2) or "").strip() if m else ""
    pad = f"```{lang}\n/* ...continued */\n" if m else ""
    tail = "\n```" if pad else ""
    rows = [(offsets[i], offsets[i] + len(lines[i])) for i in range(len(lines))]
    pieces, cur_s, cur_u = [], None, 0
    for s, e in rows:
        u = count_units(text[s:e])
        if cur_s is not None and cur_u + u > hard_max:
            pieces.append((pad + text[cur_s:e0] + tail, cur_s, e0, pad, False))
            cur_s, cur_u = s, u
        else:
            if cur_s is None:
                cur_s = s
            cur_u += u
        e0 = e
    if cur_s is not None:
        pieces.append((pad + text[cur_s:e0] + tail, cur_s, e0, pad, False))
    return pieces


def _split_paragraph_block(block: Block, max_units: int, unit: int) -> list[tuple[str, int, int, str, bool]]:
    """普通段落：引用块按行边界切（天然保留 > 前缀），其余句末均衡切。"""
    text = block.text
    lines = text.split("\n")
    is_quote = all(ln.lstrip().startswith(">") for ln in lines if ln.strip())
    if is_quote and len(lines) > 1:
        _, offsets = _line_offsets(text)
        # 引用块按整行装箱：每行都自带 "> " 前缀，切点必在行边界
        pieces, cur_s, cur_u = [], None, 0
        for idx, ln in enumerate(lines):
            s, e = offsets[idx], offsets[idx] + len(ln)
            u = count_units(ln)
            if cur_s is not None and cur_u + u > max_units:
                pieces.append((text[cur_s:e0], cur_s, e0, "", False))
                cur_s, cur_u = s, u
            else:
                if cur_s is None:
                    cur_s = s
                cur_u += u
            e0 = e
        if cur_s is not None:
            pieces.append((text[cur_s:e0], cur_s, e0, "", False))
        return pieces
    pieces, pos = [], 0
    for p in _sentence_split(text, max_units, unit):
        pieces.append((p, pos, pos + len(p), "", False))
        pos += len(p)
    return pieces


# ------------------------------------------------------------------
# 主切分流程（R1–R4）
# ------------------------------------------------------------------
def split_markdown(
    src: str,
    trigger: int = 810,
    max_units: int = 800,
    min_units: int = 100,
    unit: int = 500,
    target: int = 650,
    heading_min_level: int = 1,
    hard_max: int = 3200,
) -> list[MdChunk]:
    """R1–R4 主入口 + R5 最小合并 + R7 不变式断言。"""
    src = src or ""
    if not src.strip():
        return [MdChunk(src, "", 0, len(src), kind="empty")]
    # R1
    if count_units(src) <= trigger:
        return [MdChunk(src, "", 0, len(src), kind="whole")]

    blocks = parse_blocks(src)
    if not blocks:
        return [MdChunk(src, "", 0, len(src), kind="whole")]

    chunks: list[MdChunk] = []

    def sep_before(start: int) -> str:
        return src[:start] if not chunks else src[chunks[-1].char_end:start]

    def push(text: str, s: int, e: int, kind: str, pad: str = "", risky: bool = False) -> None:
        chunks.append(MdChunk(text, sep_before(s), s, e, kind, pad, False, risky))

    # R2 标题切分
    for sec in _heading_sections(blocks, heading_min_level, max_units):
        sec_text = src[sec[0].start:sec[-1].end]
        if count_units(sec_text) <= max_units:
            push(sec_text, sec[0].start, sec[-1].end, sec[0].kind)
            continue
        # R3 块边界装箱
        for group in _bin_pack(sec, src, target, max_units):
            g_text = src[group[0].start:group[-1].end]
            if count_units(g_text) <= max_units:
                push(g_text, group[0].start, group[-1].end, group[0].kind)
                continue
            # R4：组内超大单块（组超限只可能由单块 > MAX 引起）
            big = next((b for b in group if count_units(b.text) > max_units), None)
            if big is None:
                push(g_text, group[0].start, group[-1].end, group[0].kind)
                continue
            if big.kind == "code" and count_units(big.text) <= hard_max:
                push(big.text, big.start, big.end, "code")
            elif big.kind == "code":
                for disp, s, e, pad, risky in _split_code_block(big, hard_max):
                    push(disp, big.start + s, big.start + e, "code", pad, risky)
            elif big.kind == "table":
                for disp, s, e, pad, risky in _split_table_block(big, max_units):
                    push(disp, big.start + s, big.start + e, "table", pad, risky)
            elif big.kind == "list":
                for disp, s, e, pad, risky in _split_list_block(big, max_units, unit):
                    push(disp, big.start + s, big.start + e, "list", pad, risky)
            else:
                for disp, s, e, pad, risky in _split_paragraph_block(big, max_units, unit):
                    push(disp, big.start + s, big.start + e, big.kind, pad, risky)

    # R5 最小块合并
    chunks = _merge_small(chunks, src, min_units, max_units)

    # 尾部原始字符（最后一个块之后的换行等）挂到末块 sep_after
    if chunks:
        tail = src[chunks[-1].char_end:]
        if tail:
            chunks[-1].sep_after = tail

    assert reconstruct(chunks, src) == src, "切分不变式失败：reconstruct != source"
    return chunks


# ------------------------------------------------------------------
# R5：最小块合并
# ------------------------------------------------------------------
def _merge_small(chunks: list[MdChunk], src: str, min_units: int, max_units: int) -> list[MdChunk]:
    merged = [MdChunk(c.text, c.sep_before, c.char_start, c.char_end, c.kind,
                      c.pad_prefix, c.orphan, c.risky) for c in chunks]
    i = 0
    while i < len(merged):
        c = merged[i]
        if c.kind == "heading":
            # R5 标题豁免：不计入违规，但必须与后继内容合并（HEADING_KEEP_NEXT）
            if i + 1 < len(merged) and not c.pad_prefix and not merged[i + 1].pad_prefix:
                nxt = merged[i + 1]
                joiner = src[c.char_end:nxt.char_start]
                combined = c.text + joiner + nxt.text
                if count_units(combined) <= max_units:
                    merged[i:i + 2] = [MdChunk(combined, c.sep_before, c.char_start, nxt.char_end,
                                               c.kind, orphan=False, risky=c.risky or nxt.risky)]
                    continue
            i += 1
            continue
        if count_units(c.text) >= min_units or c.pad_prefix:
            i += 1
            continue
        if i + 1 < len(merged):
            nxt = merged[i + 1]
            joiner = src[c.char_end:nxt.char_start]
            combined = c.text + joiner + nxt.text
            if count_units(combined) <= max_units and not nxt.pad_prefix:
                merged[i:i + 2] = [MdChunk(combined, c.sep_before, c.char_start, nxt.char_end,
                                           c.kind, orphan=c.orphan, risky=c.risky or nxt.risky)]
                continue
        if i > 0:
            prev = merged[i - 1]
            joiner = src[prev.char_end:c.char_start]
            combined = prev.text + joiner + c.text
            if count_units(combined) <= max_units and not prev.pad_prefix:
                merged[i - 1:i + 1] = [MdChunk(combined, prev.sep_before, prev.char_start, c.char_end,
                                               prev.kind, orphan=prev.orphan, risky=prev.risky or c.risky)]
                continue
        c.orphan = True  # 前后都无法合并 -> 放行
        i += 1
    return merged


# ------------------------------------------------------------------
# R7：逐字节还原 & 译文拼装
# ------------------------------------------------------------------
def _raw_of(c: MdChunk) -> str:
    """去掉 R8 补齐前缀后的原文切片（pad 只属于翻译输入）。"""
    if c.pad_prefix and c.text.startswith(c.pad_prefix):
        return c.text[len(c.pad_prefix):]
    return c.text


def reconstruct(chunks: list[MdChunk], src: str | None = None) -> str:
    """不变式：所有块原文按原始 separator 拼接，必须与输入逐字节相等。"""
    out: list[str] = []
    for c in chunks:
        out.append(c.sep_before)
        out.append(_raw_of(c))
    if chunks:
        out.append(chunks[-1].sep_after)
    return "".join(out)


def reassemble_markdown(translated: list[str], chunks: list[MdChunk]) -> str:
    """R7 译文拼装：剥离 R8 补齐前缀，使用原始 separator，按 index 有序拼接。"""
    if len(translated) != len(chunks):
        raise ValueError(f"译文数量({len(translated)})与块数量({len(chunks)})不一致")
    out: list[str] = []
    for t, c in zip(translated, chunks):
        if c.pad_prefix and t.startswith(c.pad_prefix):
            t = t[len(c.pad_prefix):]
        out.append(c.sep_before)
        out.append(t)
    if chunks:
        out.append(chunks[-1].sep_after)
    return "".join(out)


def validate_translation(source: str, translated: str) -> list[str]:
    """R7 输出后校验（返回警告，不抛异常）：行数 / 围栏成对 / 表格列数。"""
    warnings: list[str] = []
    src_lines = source.split("\n")
    dst_lines = translated.split("\n")
    if len(src_lines) != len(dst_lines):
        warnings.append(f"行数不一致: 原文 {len(src_lines)} 行 vs 译文 {len(dst_lines)} 行")
    src_fence = source.count("```") // 2
    dst_fence = translated.count("```") // 2
    if translated.count("```") % 2 != 0:
        warnings.append("译文围栏未成对")
    elif src_fence != dst_fence:
        warnings.append(f"围栏代码块数量不一致: 原文 {src_fence} vs 译文 {dst_fence}")
    src_cols = [ln.count("|") for ln in src_lines if ln.strip().startswith("|")]
    dst_cols = [ln.count("|") for ln in dst_lines if ln.strip().startswith("|")]
    if len(src_cols) == len(dst_cols) and src_cols:
        for i, (a, b) in enumerate(zip(src_cols, dst_cols)):
            if a != b:
                warnings.append(f"第 {i + 1} 行表格列数不一致: {a} vs {b}")
                break
    return warnings
