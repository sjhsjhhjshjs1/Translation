"""嵌入向量模型惰性加载（模型路径由 config.yaml 指定）。

torch / sentence_transformers 均为函数内惰性导入：
打包时可整体排除这些重型依赖，未启用向量库（kb.enabled=false，默认）时
本模块完全不参与运行时。
"""

import logging

from ..config import CFG, cfg_path

log = logging.getLogger(__name__)

_model = None


def get_embedding_model():
    """惰性加载并缓存 SentenceTransformer。"""
    global _model
    if _model is None:
        import torch
        from sentence_transformers import SentenceTransformer

        path = cfg_path("bge_model")
        if not path.exists():
            raise FileNotFoundError(f"嵌入模型目录不存在: {path}")
        device = CFG.get("embedding", {}).get("device") or (
            "cuda" if torch.cuda.is_available() else "cpu")
        if device == "cuda" and not torch.cuda.is_available():
            device = "cpu"
        log.info("加载嵌入模型: %s (device=%s)", path, device)
        _model = SentenceTransformer(str(path), device=device)
    return _model


def unload() -> bool:
    """释放嵌入模型缓存（页头关闭向量库时调用，内存回落）。"""
    global _model
    if _model is None:
        return False
    _model = None
    import gc

    gc.collect()
    log.info("嵌入模型已卸载")
    return True


def embed_texts(texts: list[str], batch_size: int = 64) -> list[list[float]]:
    """批量向量化，返回归一化向量。"""
    model = get_embedding_model()
    vecs = model.encode(
        texts,
        batch_size=batch_size,
        normalize_embeddings=True,
        show_progress_bar=len(texts) > 1000,
    )
    return vecs.tolist()
