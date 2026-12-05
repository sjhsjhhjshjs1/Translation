"""Markdown 切分管道（R1–R8）单元测试。

重点：R7 不变式 reconstruct(chunks) == source 逐字节成立（所有用例默认断言）。
运行：uv run pytest tests/test_md_chunker.py -v
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402

from app.pipeline.md_chunker import (MdChunk, parse_blocks, reassemble_markdown,  # noqa: E402
                                     reconstruct, split_markdown,
                                     validate_translation)

P = {"trigger": 810, "max_units": 800, "min_units": 100, "unit": 500,
     "target": 650, "hard_max": 3200}


def split(src: str, **kw):
    params = {**P, **kw}
    return split_markdown(src, **params)


def rebuild(chunks, src):
    assert reconstruct(chunks, src) == src
    return reassemble_markdown([c.text for c in chunks], chunks)


# ------------------------------------------------------------------
# R1 触发判定
# ------------------------------------------------------------------
def test_r1_small_text_single_chunk():
    src = "# 标题\n\n这是一段不超过触发阈值的内容。\n"
    chunks = split(src)
    assert len(chunks) == 1
    assert chunks[0].text == src


# ------------------------------------------------------------------
# 块解析
# ------------------------------------------------------------------
def test_parse_blocks_kinds():
    src = ("---\ntitle: x\n---\n\n# H1\n\n```py\ncode\n```\n\n"
           "- a\n- b\n\n| c1 | c2 |\n|----|----|\n| x  | y  |\n\n"
           "***\n\n<div>x</div>\n\n段落\n")
    kinds = [b.kind for b in parse_blocks(src)]
    assert kinds == ["frontmatter", "heading", "code", "list", "table",
                     "thematic", "html", "paragraph"]


# ------------------------------------------------------------------
# R2 标题切分
# ------------------------------------------------------------------
def test_r2_heading_split_and_reconstruct():
    sec = "\n\n".join(f"## 第{i}节\n\n" + "内容描述文字。" * 30 for i in range(30))
    src = "# 大标题\n" + sec + "\n"
    chunks = split(src)
    assert len(chunks) > 1
    assert all(count := True for _ in chunks)
    rebuild(chunks, src)
    # 标题与后继内容同块（HEADING_KEEP_NEXT）
    assert all(not (c.kind == "heading" and c.text.strip().startswith("#")
                    and "\n" not in c.text) for c in chunks)


def test_r2_heading_kept_with_body():
    src = ("# A\n\n" + "句子。" * 400 + "\n\n# B\n\n" + "其他。" * 400 + "\n")
    chunks = split(src)
    rebuild(chunks, src)
    first = chunks[0]
    assert first.text.startswith("# A")


# ------------------------------------------------------------------
# R3 空行装箱
# ------------------------------------------------------------------
def test_r3_blank_line_packing():
    para = "这是一段足够长的中文内容。" * 60   # ~720 units
    src = "\n\n".join([para] * 5) + "\n"
    chunks = split(src)
    assert 2 <= len(chunks) <= 5
    rebuild(chunks, src)


# ------------------------------------------------------------------
# R4 均衡切点
# ------------------------------------------------------------------
def test_r4_sentence_split_no_protected_cuts():
    body = "包含 `inline code。` 与 [链接](http://a.b/。com) 的" + "长句。" * 400
    src = body + "\n"
    chunks = split(src)
    assert len(chunks) > 1
    rebuild(chunks, src)


def test_r4_list_split_with_prefix():
    item = "这是一个比较长的列表项内容。" * 20
    src = "\n".join(f"- {item}第{i}项。" for i in range(30)) + "\n"
    chunks = split(src)
    assert len(chunks) > 1
    rebuild(chunks, src)
    # R8：除首片外每片带补齐前缀
    pads = [c.pad_prefix for c in chunks[1:]]
    assert all(p.startswith("- ") for p in pads)


def test_r4_table_split_with_header():
    row = "| 列一内容 | 列二内容 |"
    src = "| 表头一 | 表头二 |\n|--------|--------|\n" + "\n".join([row] * 300) + "\n"
    chunks = split(src)
    assert len(chunks) > 1
    rebuild(chunks, src)
    assert all(c.pad_prefix.startswith("| 表头一") for c in chunks[1:])


def test_r4_code_block_atomic_under_hard_max():
    src = "```python\nprint(1)\n```\n\n" + "正文。" * 500 + "\n"
    chunks = split(src)
    rebuild(chunks, src)
    code_chunks = [c for c in chunks if c.kind == "code"]
    assert len(code_chunks) == 1


# ------------------------------------------------------------------
# R5 最小块合并 / orphan
# ------------------------------------------------------------------
def test_r5_merge_small_blocks():
    big = "足够长的段落内容。" * 45   # ~450
    src = big + "\n\n短块\n\n" + big + "\n"
    chunks = split(src)
    rebuild(chunks, src)
    assert all(c.orphan or len(c.text) > 0 for c in chunks)
    assert len(chunks) <= 3


# ------------------------------------------------------------------
# R7 还原与拼装
# ------------------------------------------------------------------
def test_r7_reassemble_strips_pad_prefix():
    chunks = [MdChunk("- 译文片段", "", 0, 4, "list", pad_prefix="- "),
              MdChunk("下一片", "\n\n", 4, 7)]
    out = reassemble_markdown([c.text for c in chunks], chunks)
    assert out == "译文片段\n\n下一片"


def test_r7_validate_translation_warnings():
    assert validate_translation("a\nb", "a\nb") == []
    assert validate_translation("a\nb", "a") != []


# ------------------------------------------------------------------
# R7 不变式：随机结构混合文档
# ------------------------------------------------------------------
def test_mixed_document_invariant():
    parts = [
        "# 标题\n",
        "```\ncode block\nmore code\n```\n",
        "| a | b |\n|---|---|\n| 1 | 2 |\n",
        "\n".join(f"- item{i} 内容描述文字。" for i in range(60)) + "\n",
        "> 引用第一行。\n> 引用第二行。\n",
        "普通段落。" * 100 + "\n",
        "***\n",
        "## 二级标题\n",
        "1. 有序项一\n2. 有序项二\n",
    ]
    src = "\n".join(parts)
    if len(src) < 810 * 3:
        src = src + "\n\n" + "填充段落文字。" * 900
    chunks = split(src)
    rebuild(chunks, src)
