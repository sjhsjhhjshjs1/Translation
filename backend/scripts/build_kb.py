"""知识库构建脚本（离线，幂等，可增量重建）。

用法：
    uv run python backend/scripts/build_kb.py            # 增量构建（upsert，幂等）
    uv run python backend/scripts/build_kb.py --full     # 全量重建（删除后重建集合）

词典 -> chunks（默认每行 1 个 chunk，可用 --merge-lines N 连续 N 行合并）-> bge-m3 向量化
    -> 写入 Chroma：
        CEDICT(中->英) -> chroma_zh2en
        ECDICT(英->中) -> chroma_en2zh

幂等/增量：每条 chunk 的 id 为内容哈希，重复执行只更新变化的部分，不重复入库。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 使 backend.app 可导入

import chromadb  # noqa: E402
from app.config import CFG, cfg_path  # noqa: E402
from app.services.embeddings import embed_texts  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("build_kb")

COLLECTION_DIRS = {"zh2en": "chroma_zh2en", "en2zh": "chroma_en2zh"}


# ------------------------------------------------------------------
# 词典解析：返回 (doc_text, metadata, chunk_id) 三元组列表
# ------------------------------------------------------------------
def parse_cedict(merge_lines: int) -> list[tuple[str, dict, str]]:
    """CEDICT 中->英：行格式 `繁体 简体 [拼音] /释义1/释义2/`。"""
    entries = []
    with open(cfg_path("cedict"), encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^(\S+)\s+(\S+)\s+(?:\[([^\]]+)\])?\s*(.*)$", line)
            if not m:
                continue
            trad, simp, pinyin, rest = m.groups()
            english = " /".join(re.findall(r"/([^/]+)/", rest))
            doc = f"{trad}" + (f" {simp}" if simp and simp != trad else "")
            meta = {
                "traditional": trad,
                "simplified": simp or "",
                "pinyin": pinyin or "",
                "english": english,
                "source": "cedict",
            }
            entries.append((doc, meta))
    return _merge(entries, merge_lines, "zh")


def parse_ecdict(merge_lines: int) -> list[tuple[str, dict, str]]:
    """ECDICT 英->中：CSV，word,phonetic,definition,translation,pos,..."""
    entries = []
    with open(cfg_path("ecdict"), encoding="utf-8") as f:
        for row in csv.reader(f):
            if not row or not row[0].strip():
                continue
            word = row[0].strip()
            translation = row[3].strip() if len(row) > 3 else ""
            definition = row[2].strip() if len(row) > 2 else ""
            meta = {
                "translation": translation,
                "definition": definition,
                "source": "ecdict",
            }
            entries.append((word, meta))
    return _merge(entries, merge_lines, "en")


def _merge(entries, merge_lines: int, lang: str) -> list[tuple[str, dict, str]]:
    """连续 N 行合并为一个 chunk；chunk_id = 内容哈希（保证幂等）。

    词典中可能存在完全重复的词条（如 CEDICT 同一词的重复行），
    重复内容会产生相同的 chunk_id 导致 upsert 报错，这里按内容去重（保留首条）。
    """
    chunks = []
    seen: set[str] = set()
    for i in range(0, len(entries), merge_lines):
        group = entries[i : i + merge_lines]
        if len(group) == 1:
            doc, meta = group[0]
            meta = dict(meta)
        else:
            doc = "\n".join(d for d, _ in group)
            meta = {
                "merged": len(group),
                "source": group[0][1].get("source", ""),
                "lang": lang,
            }
        cid = hashlib.md5(doc.encode("utf-8")).hexdigest()
        if cid in seen:
            continue  # 重复词条，跳过
        seen.add(cid)
        chunks.append((doc, meta, cid))
    return chunks


# ------------------------------------------------------------------
# 构建 / 增量更新单个集合
# ------------------------------------------------------------------
def build_collection(
    direction: str, chunks: list[tuple[str, dict, str]], full: bool
) -> None:
    dir_key = COLLECTION_DIRS[direction]
    path = str(cfg_path(dir_key))
    client = chromadb.PersistentClient(path=path)
    name = CFG["paths"][dir_key]
    if full:
        try:
            client.delete_collection(name)
            log.info("[%s] 已删除旧集合，全量重建", name)
        except Exception:
            pass
    col = client.get_or_create_collection(name)

    existing = set(col.get()["ids"]) if col.count() else set()
    new_chunks = [c for c in chunks if c[2] not in existing]
    log.info(
        "[%s] 已有 %d 条，新增/更新 %d 条，总计 %d 条",
        name,
        len(existing),
        len(new_chunks),
        len(chunks),
    )

    if not new_chunks:
        log.info("[%s] 无变化，跳过向量化", name)
        return
    batch = CFG["retrieve"]["batch_size"]
    done = 0
    for i in range(0, len(new_chunks), batch):
        part = new_chunks[i : i + batch]
        vecs = embed_texts([c[0] for c in part], batch_size=batch)
        col.upsert(
            ids=[c[2] for c in part],
            documents=[c[0] for c in part],
            metadatas=[c[1] for c in part],
            embeddings=vecs,
        )
        done += len(part)
        log.info("[%s] 向量化进度: %d/%d", name, done, len(new_chunks))
    log.info("[%s] 构建完成，集合当前共 %d 条", name, col.count())


def main() -> None:
    ap = argparse.ArgumentParser(description="构建翻译知识库（bge-m3 + Chroma）")
    ap.add_argument(
        "--full", action="store_true", help="全量重建（默认增量 upsert，幂等）"
    )
    ap.add_argument(
        "--merge-lines",
        type=int,
        default=int(CFG["kb"].get("merge_lines", 1)) if "kb" in CFG else 1,
        help="连续 N 行合并为一个 chunk（默认 1，即每行一个）",
    )
    args = ap.parse_args()

    log.info("开始构建知识库 (merge_lines=%d, full=%s)", args.merge_lines, args.full)
    jobs = {
        "zh2en": parse_cedict(args.merge_lines),  # 中->英 -> chroma_zh2en
        "en2zh": parse_ecdict(args.merge_lines),  # 英->中 -> chroma_en2zh
    }
    for direction, chunks in jobs.items():
        build_collection(direction, chunks, args.full)
    log.info("全部完成。")


if __name__ == "__main__":
    main()
