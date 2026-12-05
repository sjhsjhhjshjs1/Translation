"""Chroma 集合加载与健康检查。

命名约定（collection 名 = 翻译方向）：
    chroma_zh2en —— 中文词条 -> 英文释义（CEDICT），中译英时检索
    chroma_en2zh —— 英文词条 -> 中文释义（ECDICT），英译中时检索

注意：不缓存 Collection 句柄。知识库可能被 build_kb.py 随时
重建（--full 会删除并重建集合），缓存的句柄会指向已删除的集合，
导致探针/检索长期误报。每次按需获取，成本仅是少量 sqlite 查询。
"""
import logging
from pathlib import Path

from ..config import CFG, cfg_path

log = logging.getLogger(__name__)

COLLECTIONS = {"zh2en": "chroma_zh2en", "en2zh": "chroma_en2zh"}

# chromadb 为可选依赖（kb.enabled=false 时未安装），仅在实际挂载向量库时惰性导入
_clients: dict = {}

# 运行时开关：None = 跟随 config.yaml -> kb.enabled；页面手动切换后覆盖
_runtime_enabled: bool | None = None


def _chromadb():
    import chromadb
    return chromadb


def chromadb_installed() -> bool:
    """chromadb 是否已安装（未安装时无法挂载向量库）。"""
    try:
        _chromadb()
        return True
    except ImportError:
        return False


def kb_enabled() -> bool:
    """向量库挂载状态：运行时开关优先，否则取 config.yaml -> kb.enabled（默认关闭）。"""
    if _runtime_enabled is not None:
        return _runtime_enabled
    return bool(CFG.get("kb", {}).get("enabled", False))


def set_kb_enabled(on: bool) -> None:
    """运行时挂载/卸载向量库（页头手动开关）。

    挂载时验证 chromadb 可用（未安装抛 ImportError，由路由转 400）；
    卸载时释放 Chroma 客户端缓存与嵌入模型缓存，内存回落。
    """
    global _runtime_enabled
    if on:
        _chromadb()  # 未安装则抛 ImportError
    _runtime_enabled = on
    if not on:
        released = len(_clients)
        _clients.clear()
        try:
            from . import embeddings
            freed = embeddings.unload()
        except Exception:
            freed = False
        log.info("向量库已卸载：释放 %d 个客户端，嵌入模型%s", released,
                 "已释放" if freed else "未加载")
    else:
        log.info("向量库已挂载")


def _get_client(direction: str):
    """获取（并缓存）该方向对应的 PersistentClient；未启用/目录不存在返回 None。"""
    if not kb_enabled():
        return None
    path = cfg_path(COLLECTIONS[direction])
    if not Path(path).exists():
        return None
    if direction not in _clients:
        _clients[direction] = _chromadb().PersistentClient(path=str(path))
    return _clients[direction]


def get_collection(direction: str):
    """direction: zh2en / en2zh（其余值返回 None）。集合不存在或暂不可访问时返回 None（调用方降级）。

    每次调用都重新 get_collection，避免缓存失效句柄；
    访问异常（如知识库正在重建、sqlite 被占用）同样返回 None。
    """
    name = COLLECTIONS.get(direction)
    if name is None:
        return None
    client = _get_client(direction)
    if client is None:
        log.warning("Chroma 目录不存在: %s（请先运行 build_kb.py）", cfg_path(name))
        return None
    try:
        return client.get_collection(name, embedding_function=None)
    except Exception as e:
        # 集合缺失 / 正在构建 / sqlite 锁等，一律按"暂不可用"处理，不缓存
        log.warning("Chroma 集合 %s 暂不可用: %s", name, e)
        return None


def check_chroma() -> dict:
    """健康检查：两个集合是否已构建及条目数。

    kb.enabled=false 时直接返回 disabled（不影响整体就绪状态）。
    collections 里每个方向的值：整数=条目数；None=目录不存在；
    "building"=目录在但集合暂不可访问（通常是构建进行中）；
    "错误: ..."=其他异常。
    """
    if not kb_enabled():
        return {"ok": True, "disabled": True, "collections": {}}
    info: dict = {"ok": True, "collections": {}}
    for direction in ("zh2en", "en2zh"):
        path = cfg_path(COLLECTIONS[direction])
        try:
            col = get_collection(direction)
            if col is None:
                if not Path(path).exists():
                    info["collections"][direction] = None
                else:
                    info["collections"][direction] = "building"  # 目录在、集合暂缺：多半正在构建
                info["ok"] = False
            else:
                n = col.count()
                info["collections"][direction] = n
                if n == 0:
                    info["ok"] = False
        except Exception as e:
            info["collections"][direction] = f"错误: {e}"
            info["ok"] = False
    if not info["ok"]:
        info["error"] = ("知识库集合缺失、为空或正在构建 —— 若尚未构建请运行 "
                         "`python backend/scripts/build_kb.py`；若构建正在进行请稍候刷新")
    return info
