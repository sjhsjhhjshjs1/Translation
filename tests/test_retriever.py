"""向量检索契约测试（mock 集合与嵌入模型，无需安装 chromadb）。

覆盖：
    - kb_enabled/set_kb_enabled 运行时开关与卸载语义
    - vector_retrieve 入参校验（非法 direction / 未启用 / 空集合）
    - vector_retrieve 出参格式化（pinyin+english / translation / 无元数据降级）
运行：uv run pytest tests/test_retriever.py -v
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import pytest  # noqa: E402

import app.services.kb as kb  # noqa: E402
from app.pipeline import retriever  # noqa: E402


class FakeCollection:
    def __init__(self, docs, metas, count=1):
        self._docs = docs
        self._metas = metas
        self._count = count

    def count(self):
        return self._count

    def query(self, query_embeddings, n_results):
        assert len(query_embeddings) == 1, "query_embeddings 必须是 [[float]]"
        return {"documents": [self._docs], "metadatas": [self._metas]}


class FakeModel:
    def encode(self, texts, normalize_embeddings=True):
        assert normalize_embeddings is True
        assert isinstance(texts, list) and len(texts) == 1

        class V:
            def tolist(self_inner):
                return [[0.1, 0.2, 0.3]]

        return V()


@pytest.fixture(autouse=True)
def _reset_kb_state(monkeypatch):
    """每个用例都从"未启用"状态开始，不依赖真实配置/文件系统。"""
    monkeypatch.setattr(kb, "_runtime_enabled", None)
    monkeypatch.setattr(kb, "_clients", {})
    yield
    kb._runtime_enabled = None
    kb._clients.clear()


def _enable(monkeypatch, col):
    """模拟已挂载向量库：kb_enabled True，get_collection 返回假集合。

    vector_retrieve 在函数内惰性 import，因此 patch 源模块属性
    （app.services.kb.get_collection / app.services.embeddings.get_embedding_model）。
    """
    monkeypatch.setattr(kb, "_runtime_enabled", True)
    monkeypatch.setattr(retriever, "kb_enabled", lambda: True)
    monkeypatch.setattr("app.services.kb._chromadb", lambda: object())  # 表示已安装
    monkeypatch.setattr("app.services.kb.get_collection", lambda d: col)
    monkeypatch.setattr("app.services.embeddings.get_embedding_model", lambda: FakeModel())


def test_kb_toggle_unload(monkeypatch):
    """卸载开关：清空客户端缓存；未安装 chromadb 时挂载抛 ImportError。"""
    kb._clients["zh2en"] = object()
    monkeypatch.setattr(kb, "_chromadb", lambda: (_ for _ in ()).throw(ImportError("no chroma")))
    with pytest.raises(ImportError):
        kb.set_kb_enabled(True)
    kb.set_kb_enabled(False)
    assert kb.kb_enabled() is False
    assert kb._clients == {}


def test_vector_retrieve_disabled_returns_empty(monkeypatch):
    monkeypatch.setattr(retriever, "kb_enabled", lambda: False)
    assert retriever.vector_retrieve("any", "zh2en") == []


def test_vector_retrieve_bad_direction_returns_empty(monkeypatch):
    col = FakeCollection(["x"], [{"translation": "y"}])
    _enable(monkeypatch, col)
    assert retriever.vector_retrieve("word", "any") == []
    assert retriever.vector_retrieve("word", "auto") == []


def test_vector_retrieve_empty_collection(monkeypatch):
    _enable(monkeypatch, FakeCollection([], [], count=0))
    assert retriever.vector_retrieve("word", "en2zh") == []


def test_vector_retrieve_format_zh(monkeypatch):
    col = FakeCollection(
        ["汉 汉 [han4]"],
        [{"pinyin": "han4", "english": "Chinese", "source": "cedict"}],
    )
    _enable(monkeypatch, col)
    out = retriever.vector_retrieve("汉", "zh2en")
    assert out == ["汉 汉 [han4] /Chinese/"]


def test_vector_retrieve_format_en(monkeypatch):
    col = FakeCollection(["hello"], [{"translation": "int. 喂；你好", "source": "ecdict"}])
    _enable(monkeypatch, col)
    out = retriever.vector_retrieve("hello", "en2zh")
    assert out == ["hello: int. 喂；你好"]


def test_vector_retrieve_no_metadata_falls_back_to_doc(monkeypatch):
    """metadatas 为 None / 条目无元数据时降级为原文档文本。"""
    col = FakeCollection(["rawword"], [None])
    _enable(monkeypatch, col)
    assert retriever.vector_retrieve("rawword", "en2zh") == ["rawword"]


def test_vector_retrieve_none_metadatas_field(monkeypatch):
    class ColNoMetas(FakeCollection):
        def query(self, query_embeddings, n_results):
            return {"documents": [self._docs], "metadatas": None}

    _enable(monkeypatch, ColNoMetas(["w"], []))
    assert retriever.vector_retrieve("w", "en2zh") == ["w"]
