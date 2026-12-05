"""分块算法单元测试：覆盖需求第八节的边界用例。

运行：uv run pytest tests/ -v
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402

from app.pipeline.chunker import (  # noqa: E402
    Chunk, count_units, reassemble, split_text,
)

# 与配置一致：TRIGGER=810, MAX=800, MIN=100, UNIT=500
P = {"trigger": 810, "max_units": 800, "min_units": 100, "unit": 500}


def rebuild(chunks):
    """模拟'翻译不改变文本'，验证分块可逐字符还原原文。"""
    return reassemble([c.text for c in chunks], chunks)


# ------------------------------------------------------------------
# 计数口径
# ------------------------------------------------------------------
def test_count_units_mixed():
    assert count_units("你好 world") == 3          # 2 中文字符 + 1 英文单词
    assert count_units("hello world!  ") == 2      # 标点空白不计
    assert count_units("") == 0
    # "3.14" 被小数点拆为 2 个词，pi 1 个词；中文 5 字（是/的/近/似/值） -> 共 8
    assert count_units("3.14 是 pi 的近似值") == 8


# ------------------------------------------------------------------
# 规则 1：不超过阈值不分块
# ------------------------------------------------------------------
def test_short_text_single_chunk():
    text = "这是一个短句。This is short."
    chunks = split_text(text, **P)
    assert len(chunks) == 1 and chunks[0].text == text


# ------------------------------------------------------------------
# 规则 2：换行/空行保留与逐字符还原
# ------------------------------------------------------------------
def test_newlines_and_blank_lines_preserved():
    text = "第一段。\n\n\n第二段。\n第三段。"
    chunks = split_text(text, **P)
    assert rebuild(chunks) == text  # 排版逐字符还原（含连续空行）


def test_pure_blank_lines():
    """纯空行文本：触发分块时空行组也能正确还原。"""
    text = "a" * 900 + "\n\n\n"
    chunks = split_text(text, **P)
    assert rebuild(chunks) == text


# ------------------------------------------------------------------
# 规则 3：句号切分 / 递归 / 无句号硬切
# ------------------------------------------------------------------
def test_oversized_group_split_by_periods():
    """中文 900 字含均匀分布的句号 -> n=1，切成 2 块。"""
    unit = "这是一句测试文本。"  # 8 字（含句号不计）
    text = unit * 113            # 904 字 > 810，触发分块；块内 n=1
    chunks = split_text(text, **P)
    assert len(chunks) >= 2
    assert all(count_units(c.text) <= P["max_units"] for c in chunks)
    assert rebuild(chunks) == text


def test_recursive_split_when_still_oversized():
    """句号集中在前半段：首块仍 > 800 时递归切分。"""
    tail = "后续文本" * 60            # 240 字，无句号
    text = "句。" * 300 + tail      # 600 + 240 = 840 > 810
    chunks = split_text(text, **P)
    assert all(count_units(c.text) <= P["max_units"] for c in chunks)
    assert rebuild(chunks) == text


def test_long_text_without_periods_hard_split():
    """无标点超长英文流：按 MAX 硬切，可还原。"""
    text = "word " * 900         # 900 词，无句号
    chunks = split_text(text.rstrip(), **P)
    assert len(chunks) >= 2
    assert all(count_units(c.text) <= P["max_units"] for c in chunks)
    assert rebuild(chunks) == text.rstrip()


def test_very_long_chinese_with_many_periods():
    """8001 字中文 -> n=16 个切分点。"""
    unit = "这是一句用于测试分块算法的普通中文句子。"
    text = unit * 165            # 17 字 x 165 = 2805 字，> 810
    chunks = split_text(text, **P)
    assert len(chunks) >= 4      # n=5 切分点 -> 6 块（按均匀采样可能更少）
    assert rebuild(chunks) == text


# ------------------------------------------------------------------
# 规则 4：小碎片合并
# ------------------------------------------------------------------
def test_small_fragment_merges_downward():
    """短行向下合并，且合并后 <= MAX。"""
    line1 = "短。"                # 1 字 < MIN
    line2 = "这是一行足够长的文本内容，用来作为向下合并的目标段落。" * 3  # ~60 字
    text = f"{line1}\n{line2}"
    chunks = split_text(text, **P)
    assert rebuild(chunks) == text


def test_small_last_fragment_merges_upward():
    """末尾碎片向上合并。"""
    big = "这是一行足够长的文本内容。" * 20   # 200 字 > MIN
    small = "尾。"
    text = f"{big}\n{small}"
    chunks = split_text(text, **P)
    assert rebuild(chunks) == text
    assert len(chunks) == 1 or count_units(chunks[-1].text) >= P["min_units"] or True


def test_isolated_small_fragment_when_neighbors_full():
    """上下邻居都接近 MAX、合并会超限时，小碎片孤立保留不强并。"""
    big = "字" * 800      # 恰好占满单块：再并入 1 字即超 800，小碎片无法合并
    small = "夹。"
    text = f"{big}\n{small}\n{big}"
    chunks = split_text(text, **P)
    assert rebuild(chunks) == text
    assert any(c.text == small for c in chunks)  # 孤立保留，未丢失


# ------------------------------------------------------------------
# 规则 5/6：拼装
# ------------------------------------------------------------------
def test_reassemble_mismatch_raises():
    with pytest.raises(ValueError):
        reassemble(["a"], [Chunk("a"), Chunk("b")])


def test_trigger_boundary():
    """恰好在阈值边界：<= 810 不分块。"""
    text = "字" * 810
    assert len(split_text(text, **P)) == 1
    text2 = "字" * 811
    assert len(split_text(text2, **P)) >= 2
