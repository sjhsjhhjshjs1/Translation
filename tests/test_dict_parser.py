"""词典规则解析器单元测试（迷你词典 -> 临时索引库，不依赖真实词典文件）。

覆盖：
    - 索引库构建：CEDICT / ECDICT 解析、同键重复"内容取末次、位置取首现"
    - 查询：精确 / 繁体键 / 前缀建议（词典原序、数量上限、范围边界）
    - 渲染：只显示必要字段
    - jieba 中文多字词表持久化注入
    - 索引库生命周期：只构建一次、词典变更自动重建、损坏自动重建、
      随包只读副本、不可写目录回退、并发首次加载
运行：uv run pytest tests/test_dict_parser.py -v
"""
import csv
import io
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import app.pipeline.dict_parser as dp  # noqa: E402
from app.pipeline.dict_parser import (build_index_cache, extract_terms,  # noqa: E402
                                      lookup_first_rendered, lookup_term,
                                      lookup_words, render_entry)

CEDICT_TEXT = (
    "# CC-CEDICT 注释行，应被跳过\n"
    "機器學習 机器学习 [ji1 qi4 xue2 xi2] /machine learning/ML/\n"
    "翻譯 翻译 [fan1 yi4] /to translate/\n"
    "學習 学习 [xue2 xi2] /to learn/\n"
)

# 行序刻意打乱：验证前缀建议按"词典原序"而非字母序
ECDICT_ROWS = [
    dp._ECDICT_FIELDS,  # 表头：应被跳过
    ["machine", "məˈʃiːn", "", "n. 机器", "n", "", "", "", "0", "0", "s:machines", "", ""],
    ["trainer", "", "", "n. 教练", "n", "", "", "", "0", "0", "", "", ""],
    ["learning", "", "learn", "v. 学习", "", "", "", "", "", "", "0:learn", "", ""],
    ["macro", "", "", "n. 宏", "", "", "", "", "", "", "", "", ""],
    # 同键（小写相同）重复：内容取末次（运动鞋），位置取首次出现
    ["Trainer", "", "", "n. 运动鞋", "", "", "", "", "", "", "", "", ""],
    ["machinery", "", "", "n. 机械", "", "", "", "", "", "", "", "", ""],
    ["macaroni", "", "", "n. 通心粉", "", "", "", "", "", "", "", "", ""],
    ["machinist", "", "", "n. 机械师", "", "", "", "", "", "", "", "", ""],
    ["macroeconomics", "", "", "n. 宏观经济学", "", "", "", "", "", "", "", "", ""],
]


@pytest.fixture
def store(tmp_path, monkeypatch):
    """在临时目录用迷你词典建好词典文件，并把模块的路径解析全部指向该目录。"""
    data = tmp_path / "data"
    data.mkdir()
    cedict = data / "cedict.u8"
    cedict.write_text(CEDICT_TEXT, encoding="utf-8")
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in ECDICT_ROWS:
        writer.writerow(row)
    ecdict = data / "ecdict.csv"
    ecdict.write_text(buf.getvalue(), encoding="utf-8")

    cache = tmp_path / "cache"
    bundle = tmp_path / "bundle"
    paths = {"cedict": cedict, "ecdict": ecdict}
    monkeypatch.setattr(dp, "_dict_path", lambda key: paths.get(key))
    monkeypatch.setattr(dp, "cache_dir", lambda: cache)
    monkeypatch.setattr(dp, "resource_path", lambda rel: bundle / rel)
    dp._reset_store()
    yield SimpleNamespace(
        cedict=cedict, ecdict=ecdict, cache=cache, bundle=bundle, paths=paths
    )
    dp._reset_store()


# ------------------------------------------------------------------
# 索引库构建 + 查询 + 渲染
# ------------------------------------------------------------------
def test_extract_terms_en(store):
    assert extract_terms("machine learning and others") == ["machine", "learning", "and", "others"]


def test_extract_terms_zh_jieba(store):
    terms = extract_terms("我们学习机器学习")
    assert "学习" in terms and "机器学习" in terms


def test_lookup_exact_and_render_zh(store):
    entries, exact = lookup_term("机器学习")
    assert exact and len(entries) == 1
    text = render_entry(entries[0])
    assert "机器学习" in text and "jī qì xué xí" in text and "machine learning" in text
    assert "raw" not in text  # 不渲染原始行


def test_lookup_traditional_key_maps_to_simplified_entry(store):
    """繁体键命中同一词条：term / simplified 仍为简体，traditional 为繁体。"""
    entries, exact = lookup_term("機器學習")
    assert exact and len(entries) == 1
    assert entries[0]["term"] == "机器学习"
    assert entries[0]["simplified"] == "机器学习"
    assert entries[0]["traditional"] == "機器學習"
    assert "繁体: 機器學習" in render_entry(entries[0])


def test_lookup_prefix_suggestion(store):
    """未精确命中 -> 前缀建议；范围上界正确排除 macr* 等其他前缀。"""
    entries, exact = lookup_term("mach")
    assert not exact and [e["word"] for e in entries] == ["machine", "machinery", "machinist"]
    # 过短前缀不给建议
    assert lookup_term("m") == ([], False)
    assert lookup_term("") == ([], False)
    assert lookup_term("zzzz") == ([], False)


def test_prefix_suggestion_follows_dictionary_order_and_limit(store):
    """前缀建议按词典原序（而非字母序）返回，且不超过数量上限。"""
    entries, exact = lookup_term("mac")
    assert not exact and len(entries) == dp._PREFIX_LIMIT == 5
    assert [e["word"] for e in entries] == [
        "machine", "macro", "machinery", "macaroni", "machinist",
    ]
    entries, _ = lookup_term("MACR")  # 前缀查询键不区分大小写
    assert [e["word"] for e in entries] == ["macro", "macroeconomics"]


def test_duplicate_key_last_content_wins_with_first_position(store):
    entries, exact = lookup_term("trainer")
    assert exact and len(entries) == 1
    assert entries[0]["word"] == "Trainer"           # 内容取末次出现的行
    assert entries[0]["translation_lines"] == ["n. 运动鞋"]
    entries, exact = lookup_term("Trainer")          # 查询键不区分大小写
    assert exact and entries[0]["word"] == "Trainer"


def test_lookup_words_multi_parallel(store):
    entries = lookup_words("machine learning")
    assert [e["word"] for e in entries] == ["machine", "learning"]
    assert entries[0]["_exact"] is True and entries[0]["_query"] == "machine"
    entries = lookup_words("机器学习")
    assert entries[0]["term"] == "机器学习"


def test_render_en_shows_only_needed_fields(store):
    text = render_entry(lookup_term("machine")[0][0])
    assert "/məˈʃiːn/" in text and "机器" in text and "复数: machines" in text


def test_lookup_first_rendered(store):
    assert "n. 机器" in lookup_first_rendered("machine")
    assert "原型: learn" in lookup_first_rendered("learning")
    assert lookup_first_rendered("machin") is None  # 前缀建议不算精确命中


# ------------------------------------------------------------------
# jieba 中文多字词表
# ------------------------------------------------------------------
def test_jieba_wordlist_persisted(store):
    """中文多字词表（长度 >= 3，按词长降序、同长按词典出现序）在构建期选好并存入库内。"""
    dp.load_dictionaries()
    words = [r[0] for r in dp._rows("SELECT word FROM jieba_words ORDER BY seq")]
    assert words == ["机器学习", "機器學習"]  # 翻译 / 学习 仅 2 字，不注入
    assert dp._inject_jieba_words() is None  # 幂等：可重复注入
    assert extract_terms("我们学习机器学习").count("机器学习") == 1


# ------------------------------------------------------------------
# 索引库生命周期
# ------------------------------------------------------------------
def test_cache_built_once_then_reused(store, monkeypatch):
    target = store.cache / dp.CACHE_FILENAME
    assert not target.exists()
    dp.load_dictionaries()  # 首次启动：构建并落盘
    assert dp._store_path == target and target.is_file()
    mtime = target.stat().st_mtime_ns
    dp._reset_store()

    def _boom(*_a, **_k):
        raise AssertionError("存在有效缓存时不应重新构建")

    monkeypatch.setattr(dp, "_persist_store", _boom)
    dp.load_dictionaries()  # 再次启动：直接命中，不构建
    assert dp._store_path == target and target.stat().st_mtime_ns == mtime
    assert lookup_term("machine")[1] is True


def test_cache_invalidated_when_dictionary_changes(store):
    dp.load_dictionaries()
    assert lookup_term("神经网络") == ([], False)
    store.cedict.write_text(
        CEDICT_TEXT + "神經網絡 神经网络 [shen2 jing1 wang3 luo4] /neural network/\n",
        encoding="utf-8",
    )
    dp._reset_store()
    dp.load_dictionaries()  # 词典内容指纹变化：自动重建一次
    entries, exact = lookup_term("神经网络")
    assert exact and entries[0]["definitions"] == ["neural network"]
    assert [r[0] for r in dp._rows("SELECT word FROM jieba_words ORDER BY seq")] == [
        "机器学习", "機器學習", "神经网络", "神經網絡",
    ]


def test_corrupt_cache_is_rebuilt(store):
    target = store.cache / dp.CACHE_FILENAME
    store.cache.mkdir()
    target.write_bytes(b"this is not a sqlite file")
    dp.load_dictionaries()
    assert dp._store_path == target
    assert lookup_term("machine")[1] is True


def test_bundled_readonly_copy_used_when_cache_dir_not_writable(store, monkeypatch):
    """安装目录不可写时，直接使用随包内置的只读副本，不触发构建。"""
    bundled = store.bundle / "backend" / "data" / "cache"
    bundled.mkdir(parents=True)
    target = bundled / dp.CACHE_FILENAME
    target.write_bytes(build_index_cache(force=True).read_bytes())  # 模拟随包携带的副本

    def _boom(*_a, **_k):
        raise AssertionError("随包只读副本有效时不应重新构建")

    monkeypatch.setattr(dp, "_persist_store", _boom)
    locked = store.cache / "locked"
    locked.touch()  # 其"子目录"必然无法创建，模拟不可写的缓存目录
    monkeypatch.setattr(dp, "cache_dir", lambda: locked / "cache")
    dp.load_dictionaries()
    assert dp._store_path == target
    assert lookup_term("machine")[1] is True
    assert not (locked / "cache").exists()


def test_persist_falls_back_to_temp_file_when_not_writable(store, monkeypatch):
    """缓存目录不可写且无随包副本：退回临时文件，本次会话查询照常可用。"""
    locked = store.cache / "locked"
    store.cache.mkdir()
    locked.touch()
    monkeypatch.setattr(dp, "cache_dir", lambda: locked / "cache")
    dp.load_dictionaries()
    path = dp._store_path
    assert path is not None and path.is_file()
    assert not path.is_relative_to(store.cache)
    assert lookup_term("machine")[1] is True
    dp._reset_store()
    path.unlink()  # 清理本次会话的临时文件


def test_lookup_degrades_when_store_unavailable(store):
    """索引加载失败时词典查询降级为"未收录"，不抛异常。"""
    dp._store_path, dp._loaded = None, True
    assert lookup_term("machine") == ([], False)
    assert lookup_words("machine 机器学习") == []


def test_concurrent_first_load_builds_once(store, monkeypatch):
    """多个线程同时首次查询：索引库只构建一次，且所有线程都拿到结果。"""
    calls = []
    real_persist = dp._persist_store

    def _spy(fingerprint):
        calls.append(fingerprint)
        return real_persist(fingerprint)

    monkeypatch.setattr(dp, "_persist_store", _spy)
    results = {}
    errors = []

    def worker(i):
        try:
            results[i] = lookup_term("machine")
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(calls) == 1
    assert len(results) == 8 and all(exact for _, exact in results.values())


def test_build_index_cache_force_and_skip(store, monkeypatch):
    target = store.cache / dp.CACHE_FILENAME
    builds = []
    real_persist = dp._persist_store

    def _spy(fingerprint):
        builds.append(fingerprint)
        return real_persist(fingerprint)

    monkeypatch.setattr(dp, "_persist_store", _spy)
    assert build_index_cache() == target and target.is_file() and len(builds) == 1
    assert build_index_cache() == target and builds == [dp._fingerprint()]  # 有效缓存：跳过
    assert build_index_cache(force=True) == target and len(builds) == 2    # force：无条件重建
    assert dp._store_path is None and dp._loaded is False  # 重建后回到未加载态
    assert lookup_term("machine")[1] is True  # 下次查询自动加载新库
