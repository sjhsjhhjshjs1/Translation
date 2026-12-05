"""DOCX 翻译管道：按段落分块 -> 逐块翻译 -> 写回原文档。

切分设计（与 md 管道同一套阈值口径）：
    - 文档的正文段落与表格单元格段落统一视为"段落单元"，保持文档顺序索引；
    - 装箱：按段落单位数顺序累加，累计 + 下一段 > MAX 时断开（组 <= MAX 近似 target）；
    - 单段超 MAX：按句末/子句均衡切（复用 md_chunker 的 R4 工具），翻译后拼回该段；
    - 空段落不送译、不改动；
    - 写回：译文按行对应段落（提示词强制行数一致）。

图片与非文本元素的处理策略（保证"翻译其他、屏蔽无关"）：
    - 含 w:drawing / w:pict / w:object 的 run 一律不触碰（图片、形状、OLE 对象原样保留）；
    - 文本只写回纯文本 run：优先复用第一个纯文本 run（保留其字符格式），
      其余纯文本 run 清空；纯图片段落整体跳过，不追加任何文本；
    - 遍历覆盖 w:sdt（内容控件）内的段落；页眉页脚、文本框、域代码不翻译；
    - 单组翻译异常只降级该组（保留原文），不影响整篇文档。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from .chunker import count_units
from .md_chunker import _balance_cuts, _legal_cut_positions

log = logging.getLogger(__name__)

# 视为"非文本"的 run 内部元素（命中即跳过该 run）
_MEDIA_TAGS = (qn("w:drawing"), qn("w:pict"), qn("w:object"))
_FIELD_TAGS = (qn("w:fldChar"), qn("w:instrText"))
_SKIP_ANCESTORS = (qn("w:drawing"), qn("w:pict"))


@dataclass
class ParaUnit:
    """一个待翻译的段落单元（正文段落或表格单元格内的段落）。"""
    para: Paragraph
    index: int                  # 文档内顺序索引（含空段）
    text: str

    @property
    def units(self) -> int:
        return count_units(self.text)


def iter_paragraphs(doc: Document) -> list[ParaUnit]:
    """按文档顺序收集所有非空文本段落（正文 + 表格单元格 + sdt 内容控件）。

    纯图片/纯对象段落（无可见文本）天然被过滤，不参与翻译。
    """
    units: list[ParaUnit] = []
    idx = 0

    def handle_paragraph(p: Paragraph) -> None:
        nonlocal idx
        t = p.text
        if t.strip():
            units.append(ParaUnit(p, idx, t))
        idx += 1

    def handle_table(tbl: Table) -> None:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    handle_paragraph(p)
                for sub in cell.tables:
                    handle_table(sub)

    def handle_element(el) -> None:
        """递归处理 body 子元素：段落 / 表格 / sdt 内容控件。"""
        if el.tag == qn("w:p"):
            handle_paragraph(Paragraph(el, doc))
        elif el.tag == qn("w:tbl"):
            handle_table(Table(el, doc))
        elif el.tag == qn("w:sdt"):
            content = el.find(qn("w:sdtContent"))
            if content is not None:
                for sub in content.iterchildren():
                    handle_element(sub)
        # 其他元素（书签、sectPr、proofErr 等）直接跳过

    body = doc.element.body
    for child in body.iterchildren():
        handle_element(child)
    return units


def pack_groups(units: list[ParaUnit], max_units: int) -> list[list[ParaUnit]]:
    """装箱：组内段落单位数总和 <= max_units；单段超 MAX 独占一组。"""
    groups: list[list[ParaUnit]] = []
    cur: list[ParaUnit] = []
    cur_u = 0
    for u in units:
        if u.units > max_units:
            if cur:
                groups.append(cur)
                cur, cur_u = [], 0
            groups.append([u])
            continue
        if cur and cur_u + u.units > max_units:
            groups.append(cur)
            cur, cur_u = [u], u.units
        else:
            cur.append(u)
            cur_u += u.units
    if cur:
        groups.append(cur)
    return groups


def split_long_paragraph(text: str, max_units: int, unit: int = 500) -> list[str]:
    """单段超 MAX：句末优先 -> 子句 -> 字符级硬切（复用 R4 均衡切点工具）。"""
    if count_units(text) <= max_units:
        return [text]
    n = max(1, count_units(text) // unit)
    sent, clause = _legal_cut_positions(text)
    candidates = sent if len(sent) >= n else (sent + clause)
    cuts = _balance_cuts(candidates, n, len(text))
    if not cuts:
        from .chunker import _take_units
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
    return [p for p in pieces if p]


def _is_media_run(r_el) -> bool:
    """run 是否包含图片/形状/OLE 对象或域代码。"""
    if any(r_el.find(tag) is not None for tag in _MEDIA_TAGS + _FIELD_TAGS):
        return True
    # 位于浮动对象/图片内部的 run（如文本框）同样跳过
    parent = r_el.getparent()
    while parent is not None:
        if parent.tag in _SKIP_ANCESTORS:
            return True
        parent = parent.getparent()
    return False


def _text_run_elements(para: Paragraph) -> list:
    """段落内所有"纯文本" run 元素（含超链接内的 run，排除图片/域）。"""
    out = []
    for r_el in para._p.iter(qn("w:r")):
        if _is_media_run(r_el):
            continue
        out.append(r_el)
    return out


def set_paragraph_text(para: Paragraph, text: str) -> bool:
    """写回译文：只操作纯文本 run，保留段落样式、首个文本 run 字符格式与全部图片。

    返回是否完成写回；纯图片/纯对象段落返回 False（原文不动）。
    """
    r_els = _text_run_elements(para)
    if not r_els:
        return False
    from docx.text.run import Run
    Run(r_els[0], para).text = text
    for r_el in r_els[1:]:
        Run(r_el, para).text = ""
    return True


def translate_docx(
    src_path: str,
    dst_path: str,
    translate_group: Callable[[list[str]], Optional[list[str]]],
    max_units: int = 800,
) -> dict:
    """翻译整个 docx 并写出到 dst_path。

    translate_group: 输入一组段落原文（逐行），返回等长译文列表；
                     返回 None 表示失败（该组保留原文）。
    返回 {paragraphs, groups, chunks} 统计信息。
    """
    doc = Document(src_path)
    units = iter_paragraphs(doc)
    groups = pack_groups(units, max_units)
    log.info("[docx] 段落 %d 个，分 %d 组", len(units), len(groups))

    total_chunks = 0
    for gi, group in enumerate(groups, 1):
        try:
            if len(group) == 1 and group[0].units > max_units:
                # 超长单段：切成多片翻译后拼回
                pieces = split_long_paragraph(group[0].text, max_units)
                total_chunks += len(pieces)
                translated_pieces = translate_group(pieces)
                if translated_pieces and len(translated_pieces) == len(pieces):
                    set_paragraph_text(group[0].para, "".join(translated_pieces))
                else:
                    log.warning("[docx] 第 %d 组翻译失败，保留原文", gi)
                continue

            texts = [u.text for u in group]
            total_chunks += 1
            translated = translate_group(texts)
            if not translated or len(translated) != len(texts):
                log.warning("[docx] 第 %d 组译文行数不匹配，逐段重试", gi)
                translated = []
                for t in texts:
                    single = translate_group([t])
                    translated.append(single[0] if single and single[0] else t)
            for u, line in zip(group, translated):
                if not set_paragraph_text(u.para, line):
                    log.info("[docx] 段落 %d 为纯图片/对象，跳过写回", u.index)
        except Exception:
            # 单组异常不影响整篇：该组保留原文
            log.exception("[docx] 第 %d 组处理异常，保留原文", gi)

    doc.save(dst_path)
    return {"paragraphs": len(units), "groups": len(groups), "chunks": total_chunks}
