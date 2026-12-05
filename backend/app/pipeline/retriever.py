"""字词级检索：规则词典解析优先，向量 top-k 按模式启用。

两种字词模式（term_mode）：
    exact        —— 仅规则精确匹配，没有就是没有（不查向量、不查模型）
    exact_vector —— 规则精确先行，向量检索打底（需 kb.enabled=true）

字词条目不经过 LLM 改写：规则解析命中直接渲染返回。
exact_vector 未命中时降级到向量检索返回原始条目；
词典与向量均无结果时（仅该模式）由模型通用查询兜底。
"""

import logging

from ..config import CFG
from ..services.kb import kb_enabled
from .detector import is_chinese
from .dict_parser import lookup_first_rendered, lookup_words, render_entry

log = logging.getLogger(__name__)

TERM_MODES = ("exact", "exact_vector")


def resolve_term_mode(mode: str | None) -> str:
    """请求模式优先，否则取配置默认；非法值回退 exact。"""
    if mode in TERM_MODES:
        return mode
    default = CFG.get("word", {}).get("term_mode", "exact")
    return default if default in TERM_MODES else "exact"


def exact_lookup(query: str) -> str | None:
    """规则词典精确命中，返回渲染后的纯文本（未命中返回 None）。"""
    return lookup_first_rendered(query)


def dict_lookup(text: str) -> list[dict]:
    """多词并行查词典（中文 jieba 分词），返回结构化词条列表。"""
    entries = lookup_words(text)
    log.info("词典查询: %r -> %d 条", text[:50], len(entries))
    return entries


def dict_render(text: str) -> tuple[str, list[str]]:
    """多词查询并渲染为展示文本，返回 (渲染文本, 逐条渲染列表)。"""
    entries = lookup_words(text)
    if not entries:
        return "", []
    blocks = [render_entry(e) for e in entries]
    return "\n\n".join(blocks), blocks


def vector_retrieve(query: str, direction: str) -> list[str]:
    """向量 top-k 检索词典条目，返回格式化条目列表。

    kb.enabled=false（默认）时直接返回空（调用方按"无命中"处理）。
    direction 仅支持 zh2en / en2zh；其他值返回空。
    """
    from ..services.embeddings import get_embedding_model
    from ..services.kb import get_collection

    if not kb_enabled() or direction not in ("zh2en", "en2zh"):
        return []
    col = get_collection(direction)
    if col is None or col.count() == 0:
        return []
    try:
        model = get_embedding_model()
        vec = model.encode([query], normalize_embeddings=True).tolist()
        res = col.query(query_embeddings=vec, n_results=CFG["retrieve"]["top_k"])
        row = (res.get("documents") or [[]])[0]
        metas_row = (res.get("metadatas") or [[]])[0] or []
        out = []
        for i, doc in enumerate(row):
            meta = metas_row[i] if i < len(metas_row) else None
            out.append(_format_entry(doc, meta or {}))
        return out
    except Exception as e:
        log.warning("向量检索失败: %s", e)
        return []


def _format_entry(doc: str, meta: dict) -> str:
    """向量条目 -> 展示文本。注意 zh2en 的 doc 本身已含拼音（build_kb 的
    doc = 繁体 + 简体 + [拼音]），避免重复拼接。"""
    pinyin = (meta.get("pinyin") or "").strip()
    english = (meta.get("english") or "").strip()
    if pinyin and english:
        mid = f" [{pinyin}]" if pinyin not in doc else ""
        return f"{doc}{mid} /{english}/"
    if meta.get("translation"):
        return f"{doc}: {meta['translation']}"
    return doc


def retrieve_terms(
    query: str, direction: str, term_mode: str | None = None
) -> list[str]:
    """字词级检索统一入口：按 term_mode 决定精确 / 精确+向量。"""
    mode = resolve_term_mode(term_mode)
    exact = exact_lookup(query)
    if exact is not None:
        log.info("字词检索[规则命中]: %s", query)
        return [exact]
    if mode == "exact":
        log.info("字词检索[exact 未命中，不查向量]: %s", query)
        return []
    hits = vector_retrieve(query, direction)
    log.info(
        "字词检索[向量 top-%d]: %s -> %d 条", CFG["retrieve"]["top_k"], query, len(hits)
    )
    return hits


__all__ = [
    "exact_lookup",
    "dict_lookup",
    "dict_render",
    "vector_retrieve",
    "retrieve_terms",
    "resolve_term_mode",
    "is_chinese",
]
