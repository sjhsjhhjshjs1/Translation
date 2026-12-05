"""翻译管道编排：

中英互译: 输入 -> 方向判定 -> [字词级: 规则词典解析(多词并行) -> 向量 top-k 兜底]
     -> 分块 -> HY-MT1.5 逐块翻译（术语提示 + 领域前缀注入）
     -> 按原分隔符拼装还原排版 -> 输出
其他语种互译：跳过字词级环节与领域前缀，语种名由前端输入替换。
Markdown 文档：结构感知切分（md_chunker R1–R8），逐块翻译后按原始 separator 拼装。
DOCX 文档：段落装箱切分，逐组翻译写回（docx_pipe）。

字词条目不经过 LLM 改写：规则解析命中直接渲染返回；向量检索命中返回原始条目；
均无结果时由模型通用词典查询兜底（term_fallback）。
"""

import logging
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..config import CFG
from ..services.ollama_client import ollama_generate
from .chunker import Chunk, count_units, reassemble, split_text
from .detector import detect_mode, pair_label, resolve_direction
from .docx_pipe import translate_docx as run_docx
from .md_chunker import (
    MdChunk,
    reassemble_markdown,
    split_markdown,
    validate_translation,
)
from .prompts import render, render_domain_prefix
from .retriever import dict_render, exact_lookup, resolve_term_mode, vector_retrieve

log = logging.getLogger(__name__)


def _chunk_params() -> dict:
    c = CFG["chunking"]
    return {
        "trigger": c["trigger"],
        "max_units": c["max"],
        "min_units": c["min"],
        "unit": c["unit"],
    }


def _md_params() -> dict:
    p = _chunk_params()
    c = CFG["chunking"]
    p["target"] = c.get("target", 650)
    p["hard_max"] = c.get("hard_max", 3200)
    return p


def _translate_chunk(prompt: str, index: int, total: int) -> str:
    """单块翻译；失败降级返回原文 + 错误标记。"""
    log.info("翻译块 %d/%d (%d 字符)", index + 1, total, len(prompt))
    out = ollama_generate(prompt)
    if out:
        return out
    return "[翻译失败：模型无响应，以下为原文]\n" + prompt


def _translate_prompts(prompts: list[str]) -> list[str]:
    """R6：可并发（para_workers），但必须按 index 严格有序拼装。"""
    workers = max(1, int(CFG["ollama"]["para_workers"]))
    if workers > 1 and len(prompts) > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            return list(
                ex.map(
                    lambda a: _translate_chunk(*a),
                    [(p, i, len(prompts)) for i, p in enumerate(prompts)],
                )
            )
    return [_translate_chunk(p, i, len(prompts)) for i, p in enumerate(prompts)]


def _translate_group_lines(
    lines: list[str], prompt_tpl: str, **fmt
) -> list[str] | None:
    """把若干行作为一组送译；输出行数不匹配时返回 None（由上层降级/重试）。"""
    prompt = render(prompt_tpl, text="\n".join(lines), **fmt)
    out = ollama_generate(prompt)
    if not out:
        return None
    out_lines = out.split("\n")
    if len(out_lines) != len(lines):
        log.warning(
            "译文行数不匹配: 输入 %d 行 vs 输出 %d 行", len(lines), len(out_lines)
        )
        return None
    return out_lines


# ------------------------------------------------------------------
# 中英互译
# ------------------------------------------------------------------
def translate_zh_en(
    text: str, domain: str = "", direction: str = "auto", term_mode: str = ""
) -> dict:
    """中英互译（含字词级环节与领域前缀）。返回 {result, direction, chunks}。

    term_mode: exact=仅精确匹配（无则无）；exact_vector=精确+向量兜底+模型兜底。
    """
    text = text or ""
    if not text.strip():
        return {"result": "", "direction": "auto", "chunks": 0}

    direction = resolve_direction(text, direction)
    mode = detect_mode(text)
    src_lang, dst_lang = pair_label(direction)
    domain_prefix = render_domain_prefix(domain)
    term_mode = resolve_term_mode(term_mode)
    log.info(
        "[管道] direction=%s mode=%s term_mode=%s domain=%r units=%d",
        direction,
        mode,
        term_mode,
        domain,
        count_units(text),
    )

    # ---------- 字词级环节（规则解析，多词并行，无 LLM 改写） ----------
    if mode == "word":
        rendered, blocks = dict_render(text)
        if rendered:
            log.info("字词查询[规则命中 %d 条]", len(blocks))
            return {
                "result": rendered,
                "direction": direction,
                "chunks": 1,
                "terms": blocks,
            }
        if term_mode == "exact":
            # 精确模式：没有就是没有
            return {
                "result": "[词典未收录]",
                "direction": direction,
                "chunks": 1,
                "terms": [],
            }
        hits = vector_retrieve(text, direction)
        if hits:
            log.info("字词查询[向量 top-%d 兜底]", len(hits))
            return {
                "result": "\n".join(hits),
                "direction": direction,
                "chunks": 1,
                "terms": hits,
            }
        prompt = render("term_fallback", query=text)
        out = ollama_generate(
            prompt,
            model=CFG["ollama"]["para_model"],
            max_tokens=CFG["ollama"]["term_max_tokens"],
        )
        return {
            "result": out or "[查询失败]",
            "direction": direction,
            "chunks": 1,
            "terms": [],
        }

    # ---------- 文段翻译：分块 -> 逐块翻译 -> 按序拼装 ----------
    chunks: list[Chunk] = split_text(text, **_chunk_params())
    log.info("[管道] 分块数: %d", len(chunks))
    prompts = [
        render(
            "para_translate",
            domain_prefix=domain_prefix,
            src_lang=src_lang,
            dst_lang=dst_lang,
            context="",
            text=c.text,
        )
        for c in chunks
    ]
    translated = _translate_prompts(prompts)
    result = reassemble(translated, chunks)
    return {
        "result": result,
        "direction": direction,
        "chunks": len(chunks),
        "terms": [],
    }


# ------------------------------------------------------------------
# 其他语种互译
# ------------------------------------------------------------------
def translate_any_pair(text: str, src_lang: str, dst_lang: str, fmt: str = "") -> dict:
    """其他语种互译：无字词级环节，语种名可输入替换，分块规则随格式选择。"""
    text = text or ""
    if not text.strip():
        return {"result": "", "direction": "any", "chunks": 0}
    src_lang = (src_lang or "").strip() or "原文语种"
    dst_lang = (dst_lang or "").strip() or "目标语种"
    log.info(
        "[管道-任意语种] %s -> %s units=%d fmt=%s",
        src_lang,
        dst_lang,
        count_units(text),
        fmt or "plain",
    )

    if fmt == "markdown":
        return _translate_markdown(text, src_lang=src_lang, dst_lang=dst_lang)
    chunks = split_text(text, **_chunk_params())
    prompts = [
        render("any_pair_translate", src_lang=src_lang, dst_lang=dst_lang, text=c.text)
        for c in chunks
    ]
    translated = _translate_prompts(prompts)
    return {
        "result": reassemble(translated, chunks),
        "direction": "any",
        "chunks": len(chunks),
        "terms": [],
    }


# ------------------------------------------------------------------
# Markdown 文档翻译（R1–R8）
# ------------------------------------------------------------------
def translate_markdown(
    text: str,
    domain: str = "",
    direction: str = "auto",
    src_lang: str = "",
    dst_lang: str = "",
) -> dict:
    """Markdown 文档翻译公共入口：中英互译走语种自动判定 + 领域前缀。"""
    if not src_lang and not dst_lang:
        direction = resolve_direction(text, direction)
        src_lang, dst_lang = pair_label(direction)
        return _translate_markdown(
            text, domain=domain, src_lang=src_lang, dst_lang=dst_lang
        )
    return _translate_markdown(
        text, src_lang=src_lang or "原文语种", dst_lang=dst_lang or "目标语种"
    )


def _translate_markdown(
    text: str, domain: str = "", src_lang: str = "", dst_lang: str = ""
) -> dict:
    """Markdown 结构感知切分 -> 逐块翻译 -> 原始 separator 拼装还原。"""
    chunks: list[MdChunk] = split_markdown(text, **_md_params())
    log.info(
        "[管道-md] 分块数: %d (risky=%d, orphan=%d)",
        len(chunks),
        sum(c.risky for c in chunks),
        sum(c.orphan for c in chunks),
    )

    tpl = "md_translate" if src_lang else "any_pair_md_translate"
    fmt = {
        "domain_prefix": render_domain_prefix(domain),
        "src_lang": src_lang or "原文语种",
        "dst_lang": dst_lang or "目标语种",
    }
    prompts, code_idx = [], []
    for i, c in enumerate(chunks):
        if c.kind == "code" and CFG["chunking"].get("code_translate", "none") == "none":
            code_idx.append(i)
        prompts.append(render(tpl, text=c.text, **fmt))

    translated: list[str] = [""] * len(chunks)
    todo = [(p, i) for i, p in enumerate(prompts) if i not in code_idx]
    done = _translate_prompts([p for p, _ in todo]) if todo else []
    for (p, i), t in zip(todo, done):
        translated[i] = t
    for i in code_idx:
        translated[i] = chunks[i].text  # 代码块不翻译，原样保留

    result = reassemble_markdown(translated, chunks)
    warnings = validate_translation(text, result)
    for w in warnings:
        log.warning("[管道-md] 校验: %s", w)
    return {
        "result": result,
        "direction": "md",
        "chunks": len(chunks),
        "terms": [],
        "warnings": warnings,
    }


# ------------------------------------------------------------------
# DOCX 文档翻译
# ------------------------------------------------------------------
def translate_docx_file(
    src_path: str,
    dst_path: str,
    domain: str = "",
    direction: str = "auto",
    src_lang: str = "",
    dst_lang: str = "",
) -> dict:
    """DOCX 段落装箱 -> 逐组翻译 -> 写回新文档。"""
    if src_lang or dst_lang:
        domain_prefix, s_lang, d_lang = (
            "",
            src_lang or "原文语种",
            dst_lang or "目标语种",
        )
    else:
        from .detector import detect_language

        s_lang, d_lang = pair_label(
            "zh2en" if detect_language(_docx_preview(src_path)) == "zh" else "en2zh"
        )
        domain_prefix = render_domain_prefix(domain)

    def translate_group(lines: list[str]) -> list[str] | None:
        return _translate_group_lines(
            lines,
            "docx_translate",
            domain_prefix=domain_prefix,
            src_lang=s_lang,
            dst_lang=d_lang,
        )

    stats = run_docx(
        src_path, dst_path, translate_group, max_units=CFG["chunking"]["max"]
    )
    stats["direction"] = "any" if (src_lang or dst_lang) else "docx"
    return stats


def _docx_preview(path: str, limit: int = 2000) -> str:
    """取文档前若干字符用于语种自动判定。"""
    from docx import Document

    doc = Document(path)
    buf: list[str] = []
    for p in doc.paragraphs:
        if p.text.strip():
            buf.append(p.text)
        if sum(len(x) for x in buf) >= limit:
            break
    return "\n".join(buf)


# ------------------------------------------------------------------
# 统一入口
# ------------------------------------------------------------------
def translate(
    text: str,
    domain: str = "",
    direction: str = "auto",
    src_lang: str = "",
    dst_lang: str = "",
    term_mode: str = "",
) -> dict:
    """统一入口：给定 src_lang/dst_lang 时走任意语种通道，否则中英互译。"""
    if src_lang or dst_lang:
        return translate_any_pair(text, src_lang, dst_lang)
    return translate_zh_en(text, domain, direction, term_mode)
