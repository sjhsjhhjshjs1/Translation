# 说明：



改动后可以添加使用向量检索功能，用bge-small-zh转的中译英与英译中向量库大概3GB，向量检索中译英实测用处为语义检索兼具模糊匹配，英译中因为bge-small-zh对英文支持有限的原因语义的支持有限但是可以充当模糊匹配功能（对英译中词典检索场景来说也足够了）。exe进程占用内存200MB左右，开了向量库要占3000MB左右，只能说这个功能对于有足够存储预算的盆友算个额外功能的添头，不说可有可无但是性价比好像确实不高。



# 新增的文件

## vector_worker.py

```python
# Translation\backend\app\services\vector_worker.py

"""向量库工作进程：chromadb 检索与嵌入模型都在这个子进程里执行（由 kb.py 启停）。

为什么要单独一个进程：
    1. chromadb 的 HNSW 向量索引在 Rust 侧，集合释放后这部分内存只会留在分配器里复用，
       不会归还操作系统（实测三轮开关，主进程内存稳定驻留、不再下降也不再增长）；
    2. torch / transformers 一旦导入就无法卸载，约 350MB 常驻。
放在子进程里，关闭向量库 = 结束该进程，操作系统回收其全部内存，主进程保持基线。

通信：multiprocessing Pipe（父进程 -> 请求 dict，子进程 -> 应答 dict）。
    请求：{"id": 1, "op": "...", ...}
    应答：{"id": 1, "ok": True, "result": ...} 或 {"id": 1, "ok": False, "error": "..."}
操作：
    ping     加载嵌入模型（预热 / 健康检查用）
    status   {"collections": {方向: {"path": 库目录, "name": 集合名}}}
             -> {方向: 条目数 | None | "building" | "错误: ..."}
    query    {"path": 库目录, "name": 集合名, "texts": [...], "n_results": N}
             -> {"documents": [[...]], "metadatas": [[...]]}
    shutdown 结束进程

集合目录与集合名由父进程解析后传入，本进程不读配置（仅嵌入模型路径经 embeddings 模块读取）。
"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path
from typing import Any

log = logging.getLogger("vector_worker")


def _collection(path: str, name: str):
    import chromadb

    # 不缓存客户端 / 集合句柄：知识库可能被 build_kb.py 随时重建（--full 会删除并重建集合）
    client = chromadb.PersistentClient(path=path)
    return client.get_collection(name, embedding_function=None)


def _status(collections: dict[str, dict[str, str]]) -> dict[str, Any]:
    """collections：{方向: {"path": 库目录, "name": 集合名}}。"""
    import chromadb

    out: dict[str, Any] = {}
    for direction, spec in collections.items():
        path = spec["path"]
        if not Path(path).exists():
            out[direction] = None
            continue
        try:
            out[direction] = _collection(path, spec["name"]).count()
        except chromadb.errors.NotFoundError:
            # 目录在、集合暂缺：多半正在构建
            out[direction] = "building"
        except Exception as e:  # noqa: BLE001  正在重建 / sqlite 被占用等，按"暂不可用"处理
            log.warning("集合 %s 暂不可用: %s", direction, e)
            out[direction] = f"错误: {e}"
    return out


def _query(path: str, name: str, texts: list[str], n_results: int) -> dict[str, Any]:
    from .embeddings import embed_texts

    vectors = embed_texts(texts)  # 已归一化
    res = _collection(path, name).query(
        query_embeddings=vectors,
        n_results=n_results,
        include=["documents", "metadatas"],
    )
    return {"documents": res.get("documents") or [[]], "metadatas": res.get("metadatas")}


def _handle(req: dict[str, Any]) -> Any:
    op = req["op"]
    if op == "ping":
        from .embeddings import get_embedding_model

        get_embedding_model()
        return "ok"
    if op == "status":
        return _status(req["collections"])
    if op == "query":
        return _query(req["path"], req["name"], req["texts"], int(req["n_results"]))
    raise ValueError(f"未知操作: {op}")


def main(conn) -> None:
    """子进程入口：循环处理父进程的请求，直到收到 shutdown 或管道断开。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s vector-worker %(name)s: %(message)s",
    )
    log.info("向量库工作进程已启动 (pid=%s)", __import__("os").getpid())
    try:
        while conn.poll(None):
            req = conn.recv()
            if not isinstance(req, dict) or req.get("op") == "shutdown":
                break
            try:
                conn.send({"id": req.get("id"), "ok": True, "result": _handle(req)})
            except Exception as e:  # noqa: BLE001  单个请求失败不应拖垮工作进程
                log.error("请求 %s 失败: %s\n%s", req.get("op"), e, traceback.format_exc())
                conn.send({"id": req.get("id"), "ok": False, "error": f"{type(e).__name__}: {e}"})
    except (EOFError, BrokenPipeError, OSError):  # 父进程已退出或关闭了管道
        pass
    finally:
        log.info("向量库工作进程退出")
        conn.close()

```



# 需要改动的文件

## translator-backend.spec

```spec
# Translation\packaging\translator-backend.spec

# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：翻译工具后端（one-dir 模式）。

产物：backend-dist/translator-backend.exe（入口 backend/run.py，对象式 uvicorn）。

打包内容：
    - 入口 backend/run.py
    - config.yaml（随包副本，resource_path 优先读取 exe 旁副本）
    - 词典数据 backend/data -> bundle/data（对应 paths.py 的 backend/ 前缀剥离映射）；
      其中 backend/data/cache/dict_index.sqlite 为预构建的词典索引库（打包前由
      build_backend 脚本调用 backend/scripts/build_dict_index.py 生成），运行时经
      resource_path("backend/data/cache") 作为只读副本读取，客户端首次启动免构建
    - 前端构建产物 frontend/dist -> bundle/frontend/dist（后端静态托管）
    - 嵌入模型 backend/models/<name> -> bundle/models/<name>：只带 model.safetensors
      （与 pytorch_model.bin 是重复权重），运行时经 resource_path("backend/models/...")
      的前缀剥离映射读取

向量库依赖（torch / transformers / sentence_transformers / chromadb 及其传递依赖）
随包携带：exact_vector 字词模式与向量检索在安装包内可直接工作，不再需要额外安装。
刻意排除的是验证过用不到的部分（见 excludes 注释），以及可选开关：
    TRANSLATOR_BUNDLE_KB=1  —— 把已构建的向量库 chroma_zh2en / chroma_en2zh（约 3GB）
                               一并打入 bundle 根（build_backend.bat --with-kb）；
                               不设置时向量库目录需放在 exe 旁或配置为绝对路径。
"""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_ROOT = Path(SPECPATH).resolve().parent  # noqa: F821

block_cipher = None

# chromadb 的 API 实现类（chromadb.api.rust）、遥测、迁移脚本（migrations/*.sql）
# 都是运行时按字符串 / 包内路径惰性加载的，静态分析看不到，必须整包显式收集；
# 测试目录不收集。
CHROMADB_MODULES = collect_submodules(
    "chromadb", filter=lambda name: not name.startswith("chromadb.test")
)
CHROMADB_DATA = collect_data_files("chromadb")
# transformers 5 依赖的 kernels 用 Path(__file__) 读取 python_depends.json，无官方 hook，
# 缺失时导入即抛 "Cannot load dependency data"
KERNELS_DATA = collect_data_files("kernels")

# 注意：输出目录由命令行 --distpath 指定（build_backend.bat 已配置为
# 项目根 backend-dist/，与 client/main.js 的查找路径一致）；
# spec 内不设置 distpath（PyInstaller 的 EXE/COLLECT 不接受该参数）。


def _model_datas() -> list:
    """嵌入模型文件 -> (源路径, 包内目录)；目录不存在（未放置模型）时返回空并提示。

    注意：datas 的目标是"目录"而不是文件路径，文件名由 PyInstaller 沿用源文件名。
    """
    base = PROJECT_ROOT / "backend" / "models"
    skip = {"pytorch_model.bin", "README.md", ".gitattributes"}
    out = []
    models = sorted(p for p in base.glob("*") if p.is_dir()) if base.is_dir() else []
    for model_dir in models:
        if not (model_dir / "model.safetensors").is_file() and not (model_dir / "pytorch_model.bin").is_file():
            continue  # 非模型目录
        for f in model_dir.rglob("*"):
            if not f.is_file() or f.name in skip or ".cache" in f.parts:
                continue
            rel_parent = f.parent.relative_to(model_dir).as_posix()  # "." 表示模型根目录
            dest = f"models/{model_dir.name}" if rel_parent == "." else f"models/{model_dir.name}/{rel_parent}"
            out.append((str(f), dest))
    if not out:
        print("[spec] 提示：backend/models 下未找到嵌入模型，安装包内向量检索将不可用")
    return out


def _kb_datas() -> list:
    """可选：随包携带已构建的向量库（TRANSLATOR_BUNDLE_KB=1 时启用）。"""
    if os.environ.get("TRANSLATOR_BUNDLE_KB") != "1":
        return []
    out = []
    for name in ("chroma_zh2en", "chroma_en2zh"):
        d = PROJECT_ROOT / name
        if d.is_dir():
            out.append((str(d), name))
    return out


datas = [
    (str(PROJECT_ROOT / "config.yaml"), "."),
    (str(PROJECT_ROOT / "backend" / "data"), "data"),
    (str(PROJECT_ROOT / "frontend" / "dist"), "frontend/dist"),
    *_model_datas(),
    *_kb_datas(),
    *CHROMADB_DATA,
    *KERNELS_DATA,
]

a = Analysis(  # noqa: F821
    [str(PROJECT_ROOT / "backend" / "run.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.loops.iocp",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "jieba",
        "lxml.etree",
        "docx",
        # 向量库链路为惰性导入（kb.enabled 打开时才 import），静态分析可能漏掉
        *CHROMADB_MODULES,
        "chromadb_rust_bindings",
        "sentence_transformers",
        "transformers",
        "torch",
        "scipy.sparse",
        "sklearn.metrics",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 未安装 / 与本项目无关的重型库
        "torchvision", "torchaudio", "torchtext",
        "tensorflow", "tensorflowjs", "keras", "matplotlib", "pytest",
        "tkinter", "IPython",
        # chromadb / huggingface_hub 的可选依赖：已验证在"加载模型 -> 向量化 ->
        # chroma 写入 / 检索"完整流程中不会被导入（现有向量库未持久化嵌入函数配置）
        "onnxruntime",          # chromadb 默认嵌入函数专用，本项目用 sentence-transformers
        "kubernetes",           # chromadb HttpClient 的部署探测，本地 PersistentClient 不用
        "hf_xet",               # huggingface 分块下载器，本地模型不需要
        "pandas",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="translator-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,          # 保留控制台：Electron 主进程解析 TRANSLATOR_PORT / Uvicorn running on
    disable_windowed_traceback=False,
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="translator-backend",
)
```

## build_backend.bat

```bat
# Translation\packaging\build_backend.bat

@echo off
REM ============================================================
REM 打包翻译工具后端为 PyInstaller 可执行程序（Windows）
REM 产物：backend-dist\translator-backend\
REM   translator-backend.exe  —— 由 Electron 客户端 spawn（--port 0）
REM   data\                   —— 词典数据（含预构建的索引库 data\cache\dict_index.sqlite）
REM   frontend\dist\          —— 前端静态资源（后端托管）
REM   config.yaml             —— 配置（可在外层同级放置副本覆盖内置）
REM   _internal\models\...    —— 嵌入模型（仅 safetensors 权重）+ torch / chromadb 等向量库依赖
REM 用法：packaging\build_backend.bat [--with-kb]
REM   --with-kb  把已构建的向量库 chroma_zh2en / chroma_en2zh（约 3GB）一并打入安装包；
REM             不加时向量库目录需放在 exe 旁，或在 config.yaml 中配置为绝对路径
REM 前置：已执行 uv sync；已构建前端（cd frontend ^&^& npm run build）；
REM       嵌入模型已放置到 backend\models\bge-small-zh（否则安装包内向量检索不可用）
REM ============================================================
setlocal
cd /d %~dp0\..

if /i "%~1"=="--with-kb" set TRANSLATOR_BUNDLE_KB=1
if defined TRANSLATOR_BUNDLE_KB (
    echo [选项] --with-kb：向量库数据将随包携带
)

echo [1/4] 构建前端...
pushd frontend
call npm run build || goto :err
popd

echo [2/4] 安装 PyInstaller...
uv pip install pyinstaller || goto :err

if not exist backend\models\bge-small-zh\model.safetensors (
    echo [提示] 未找到嵌入模型 backend\models\bge-small-zh，安装包内向量检索将不可用
)

echo [3/4] 预构建词典索引（随包携带，客户端首次启动免构建）...
uv run python backend\scripts\build_dict_index.py --force || goto :err

echo [4/4] PyInstaller 打包...
uv run python -m PyInstaller packaging\translator-backend.spec --noconfirm --clean ^
  --distpath backend-dist --workpath build\pyinstaller || goto :err

echo.
echo 完成：backend-dist\translator-backend\translator-backend.exe
exit /b 0

:err
echo 构建失败。
exit /b 1

```



## build_backend.ps1

```ps1
# ============================================================
# 打包翻译工具后端为 PyInstaller 可执行程序（Windows）
# 产物：backend-dist\translator-backend\
#   translator-backend.exe  —— 由 Electron 客户端 spawn（--port 0）
#   data\                   —— 词典数据（含预构建的索引库 data\cache\dict_index.sqlite）
#   frontend\dist\          —— 前端静态资源（后端托管）
#   config.yaml             —— 配置（可在外层同级放置副本覆盖内置）
#   _internal\models\...    —— 嵌入模型（仅 safetensors 权重）+ torch / chromadb 等向量库依赖
# 用法：packaging\build_backend.ps1 [-WithKb]
#   -WithKb   把已构建的向量库 chroma_zh2en / chroma_en2zh（约 3GB）一并打入安装包；
#             不加时向量库目录需放在 exe 旁，或在 config.yaml 中配置为绝对路径
# 前置：已执行 uv sync；已构建前端（cd frontend; npm run build）；
#       嵌入模型已放置到 backend\models\bge-small-zh（否则安装包内向量检索不可用）
# ============================================================
param([switch]$WithKb)

$ErrorActionPreference = "Stop"
Set-Location -Path (Join-Path $PSScriptRoot "..")

try {
    if ($WithKb) {
        $env:TRANSLATOR_BUNDLE_KB = "1"
        Write-Host "[选项] -WithKb：向量库数据将随包携带"
    }

    Write-Host "[1/4] 构建前端..."
    Push-Location -Path "frontend"
    try {
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build 失败，退出码: $LASTEXITCODE" }
    } finally {
        Pop-Location
    }

    Write-Host "[2/4] 安装 PyInstaller..."
    & uv pip install pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "uv pip install pyinstaller 失败，退出码: $LASTEXITCODE" }

    if (-not (Test-Path "backend\models\bge-small-zh\model.safetensors")) {
        Write-Host "[提示] 未找到嵌入模型 backend\models\bge-small-zh，安装包内向量检索将不可用"
    }

    Write-Host "[3/4] 预构建词典索引（随包携带，客户端首次启动免构建）..."
    & uv run python backend\scripts\build_dict_index.py --force
    if ($LASTEXITCODE -ne 0) { throw "预构建词典索引失败，退出码: $LASTEXITCODE" }

    Write-Host "[4/4] PyInstaller 打包..."
    & uv run python -m PyInstaller packaging\translator-backend.spec --noconfirm --clean --distpath backend-dist
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败，退出码: $LASTEXITCODE" }

    Write-Host ""
    Write-Host "完成：backend-dist\translator-backend\translator-backend.exe"
} catch {
    Write-Error "构建失败：$_"
    exit 1
}
```



## kb.py

```python
# Translation\backend\app\services\kb.py

"""向量库挂载与访问。

检索与嵌入模型都在独立的"向量库工作进程"（vector_worker.py）里执行：
关闭向量库 = 结束该进程，操作系统回收其全部内存，主进程保持基线占用。原因：
    - chromadb 的 HNSW 向量索引在 Rust 侧，集合释放后内存留在分配器里复用，
      不会归还操作系统（实测三轮开关，主进程内存不再下降也不再增长）；
    - torch / transformers 一旦导入就无法卸载，约 350MB 常驻。
主进程因此不导入 chromadb / torch：向量库未挂载时这些库完全不加载。

命名约定（collection 名 = 翻译方向）：
    chroma_zh2en —— 中文词条 -> 英文释义（CEDICT），中译英时检索
    chroma_en2zh —— 英文词条 -> 中文释义（ECDICT），英译中时检索
"""
import importlib.util
import itertools
import logging
import multiprocessing
import threading
from typing import Any

from ..config import CFG, cfg_path

log = logging.getLogger(__name__)

COLLECTIONS = {"zh2en": "chroma_zh2en", "en2zh": "chroma_en2zh"}

_TIMEOUT_STARTUP = 180  # 首次请求：子进程启动 + 导入 torch/transformers + 加载模型（打包环境约 10 秒）
_TIMEOUT_CALL = 60

# 运行时开关：None = 跟随 config.yaml -> kb.enabled；页面手动切换后覆盖
_runtime_enabled: bool | None = None

_worker_lock = threading.Lock()  # 串行化"确保工作进程在运行 + 一次请求/应答"
_proc: Any = None  # multiprocessing.Process
_conn: Any = None  # 与工作进程通信的管道（父进程端）
_req_ids = itertools.count(1)


class VectorStoreError(RuntimeError):
    """向量库工作进程返回的错误（集合缺失、查询失败等）。"""


class VectorStoreUnavailable(VectorStoreError):
    """向量库不可用：未挂载，或工作进程启动失败 / 已退出 / 无响应。"""


def kb_enabled() -> bool:
    """向量库挂载状态：运行时开关优先，否则取 config.yaml -> kb.enabled（默认关闭）。"""
    if _runtime_enabled is not None:
        return _runtime_enabled
    return bool(CFG.get("kb", {}).get("enabled", False))


def chromadb_installed() -> bool:
    """chromadb 是否已安装（未安装时无法挂载向量库）。

    只查包是否存在、不导入：主进程导入 chromadb 本身就会带来数十 MB 运行时。
    """
    return importlib.util.find_spec("chromadb") is not None


def set_kb_enabled(on: bool) -> None:
    """运行时挂载/卸载向量库（页头手动开关）。

    挂载时要求 chromadb 可用（未安装抛 ImportError，由路由转 400），并在后台预热；
    卸载时结束工作进程，回收向量索引与嵌入模型的全部内存。
    """
    global _runtime_enabled
    if on and not chromadb_installed():
        raise ImportError("chromadb 未安装")
    _runtime_enabled = on
    if not on:
        ended = release()
        log.info("向量库已卸载：%s", "工作进程已结束，内存已回收" if ended else "工作进程未在运行")
    else:
        log.info("向量库已挂载")
        prewarm()


def prewarm() -> None:
    """后台启动工作进程并加载嵌入模型：挂载后首个请求（健康检查 / 检索）不必干等。

    打包环境首次加载 torch + 模型约 10 秒；预热期间用户关闭向量库时，
    release() 会等工作进程启动完成后立即结束它，不会留下进程。
    """

    def _run() -> None:
        try:
            if kb_enabled():
                _call("ping", timeout=_TIMEOUT_STARTUP)
        except Exception as e:  # noqa: BLE001  预热失败只记日志，首次使用时会再尝试
            log.warning("向量库预热失败（首次使用时再启动）: %s", e)

    threading.Thread(target=_run, name="vector-warmup", daemon=True).start()


def release() -> bool:
    """结束向量库工作进程，回收其全部内存。返回是否确有进程被结束。"""
    global _proc, _conn
    with _worker_lock:
        proc, conn = _proc, _conn
        _proc = _conn = None
    if proc is None:
        return False
    if conn is not None:
        try:
            conn.send({"op": "shutdown"})
        except OSError:
            pass
        try:
            conn.close()
        except OSError:
            pass
    if proc.is_alive():
        proc.join(timeout=3)  # 先让它正常退出；超时则强制结束（只读访问，无需善后）
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)
    log.info("向量库工作进程已结束 (pid=%s)", proc.pid)
    return True


def _drop_worker() -> None:
    """（持锁调用）丢弃已失效的工作进程：不等待、不报错。"""
    global _proc, _conn
    proc, conn = _proc, _conn
    _proc = _conn = None
    if conn is not None:
        try:
            conn.close()
        except OSError:
            pass
    if proc is not None and proc.is_alive():
        proc.terminate()


def _ensure_worker() -> Any:
    """（持锁调用）确保工作进程在运行，返回父进程端的管道连接。"""
    global _proc, _conn
    if _proc is not None and _proc.is_alive() and _conn is not None:
        return _conn
    _drop_worker()
    from .vector_worker import main as worker_main

    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=True)
    try:
        proc = ctx.Process(target=worker_main, args=(child,), name="vector-worker", daemon=True)
        proc.start()
    finally:
        child.close()  # 父进程只保留 parent 端，这样工作进程退出时父进程能感知管道断开
    _proc, _conn = proc, parent
    log.info("向量库工作进程已启动 (pid=%s)", proc.pid)
    return parent


def _call(op: str, timeout: float = _TIMEOUT_CALL, **payload: Any) -> Any:
    """向工作进程发送请求并等待应答。

    工作进程中途退出（管道断开）时重新启动并重试一次：所有操作都是只读的，重试安全。
    超时不重试，避免让调用方多等一个超时周期。
    """
    if not kb_enabled():
        raise VectorStoreUnavailable("向量库未挂载")
    for attempt in range(2):
        rid = next(_req_ids)
        with _worker_lock:
            try:
                conn = _ensure_worker()
                conn.send({"id": rid, "op": op, **payload})
                if not conn.poll(timeout):
                    raise TimeoutError(f"向量库工作进程 {timeout:g} 秒内无响应")
                resp = conn.recv()
            except (OSError, EOFError) as e:  # 管道断开（EOFError / BrokenPipe）/ 工作进程已退出 / 超时
                _drop_worker()
                if attempt == 0 and not isinstance(e, TimeoutError):
                    log.info("向量库工作进程已退出，重新启动后重试一次（%s）", e)
                    continue
                raise VectorStoreUnavailable(f"向量库工作进程不可用: {e}") from e
        if resp.get("id") != rid:
            raise VectorStoreUnavailable("向量库工作进程应答错位")
        if not resp.get("ok"):
            raise VectorStoreError(resp.get("error") or "未知错误")
        return resp["result"]
    raise VectorStoreUnavailable("向量库工作进程不可用")  # 不可达：循环内必然 return 或 raise


def vector_query(query: str, direction: str, n_results: int) -> dict | None:
    """向量 top-k 检索，返回 {"documents": [[...]], "metadatas": [[...]]}。

    未挂载 / 方向非法 / 库不可用（目录缺失、集合不存在、工作进程异常）时返回 None，
    调用方按"无命中"处理。
    """
    name = COLLECTIONS.get(direction)
    if name is None or not kb_enabled():
        return None
    try:
        return _call(
            "query",
            path=str(cfg_path(name)),
            name=name,
            texts=[query],
            n_results=int(n_results),
        )
    except VectorStoreError as e:
        log.warning("向量检索失败: %s", e)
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
    try:
        counts = _call(
            "status",
            collections={
                direction: {"path": str(cfg_path(name)), "name": name}
                for direction, name in COLLECTIONS.items()
            },
        )
    except VectorStoreError as e:
        return {"ok": False, "error": str(e), "collections": {}}
    info: dict = {"ok": True, "collections": counts}
    for n in counts.values():
        if not isinstance(n, int) or n == 0:
            info["ok"] = False
    if not info["ok"]:
        info["error"] = ("知识库集合缺失、为空或正在构建 —— 若尚未构建请运行 "
                         "`python backend/scripts/build_kb.py`；若构建正在进行请稍候刷新")
    return info


def embedding_status() -> tuple[bool, str]:
    """嵌入模型是否可加载（由工作进程实际加载一次），返回 (是否正常, 说明)。"""
    try:
        _call("ping", timeout=_TIMEOUT_STARTUP)
        return True, "ok"
    except VectorStoreError as e:
        return False, str(e)


def worker_pid() -> int | None:
    """向量库工作进程的 pid（未运行时为 None），供诊断 / 测试使用。"""
    proc = _proc
    return proc.pid if proc is not None and proc.is_alive() else None

```



## embeddings.py

```python
# Translation\backend\app\services\embeddings.py

"""嵌入向量模型惰性加载（模型路径由 config.yaml 指定）。

torch / sentence_transformers 均为函数内惰性导入：向量库未挂载时不加载、不占内存。
打包时这些依赖与嵌入模型（仅 safetensors 权重）随包携带
（见 packaging/translator-backend.spec），安装包内向量检索可直接工作。
"""

import logging
import threading

from ..config import CFG, cfg_path

log = logging.getLogger(__name__)

_model = None
_load_lock = threading.Lock()  # 并发首次加载时只加载一份（预热线程 / 健康检查 / 检索可能同时触发）


def get_embedding_model():
    """惰性加载并缓存 SentenceTransformer（线程安全；打包环境首次加载约 10 秒）。"""
    global _model
    if _model is None:
        with _load_lock:
            if _model is not None:  # 等锁期间已被其他线程加载
                return _model
            _model = _load_model()
    return _model


def _load_model():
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
    return SentenceTransformer(str(path), device=device)


def unload() -> bool:
    """释放嵌入模型缓存（页头关闭向量库时调用，内存回落）。"""
    global _model
    with _load_lock:
        loaded = _model is not None
        _model = None
    if not loaded:
        return False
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

```



## main.py

```python
# Translation\backend\app\main.py

"""FastAPI 入口（应用对象由 backend/run.py 以对象形式传给 uvicorn，禁止字符串形式启动）。

生产/打包：python backend/run.py --port 8000（--port 0 表示动态端口）。
开发：uv run python backend/run.py --port 8000（前端 Vite 代理到本服务）。
"""
import logging
import threading

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api.routes import router
from .config import CFG
from .paths import resource_path
from .pipeline.dict_parser import load_dictionaries

logging.basicConfig(
    level=getattr(logging, CFG["app"].get("log_level", "INFO")),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger(__name__)

app = FastAPI(title="本地化翻译工具", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],  # Vite 开发服务器
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)


# ------------------------------------------------------------------
# 前端静态资源托管：存在 frontend/dist（开发构建或打包内置）时由后端直接服务，
# Electron 客户端经 http://127.0.0.1:<port> 加载，与 API 同源，天然免 CORS。
# ------------------------------------------------------------------
_dist_dir = resource_path("frontend/dist")
if _dist_dir.is_dir():
    app.mount("/", StaticFiles(directory=str(_dist_dir), html=True), name="frontend")
    logging.getLogger(__name__).info("前端静态资源托管: %s", _dist_dir)


@app.on_event("startup")
def warmup() -> None:
    log.info("翻译服务启动于 http://%s:%s", CFG["app"]["host"], CFG["app"]["port"])
    log.info("提示：可用 GET /api/health 检查 Ollama / Chroma / bge-m3 就绪状态")
    # 后台预热词典索引（命中持久化缓存约 1 秒），首个查词请求无需等待
    threading.Thread(target=load_dictionaries, name="dict-warmup", daemon=True).start()
    # 配置默认挂载向量库时，同步后台预热（启动工作进程并加载嵌入模型）
    from .services import kb

    if kb.kb_enabled():
        kb.prewarm()
```
## retriever.py

```python
# Translation\backend\app\pipeline\retriever.py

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
from ..services import kb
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
    检索在向量库工作进程中进行（kb.vector_query）；
    direction 仅支持 zh2en / en2zh；其他值返回空。
    """
    if not kb.kb_enabled() or direction not in ("zh2en", "en2zh"):
        return []
    res = kb.vector_query(query, direction, CFG["retrieve"]["top_k"])
    if not res:
        return []
    row = (res.get("documents") or [[]])[0]
    metas_row = (res.get("metadatas") or [[]])[0] or []
    out = []
    for i, doc in enumerate(row):
        meta = metas_row[i] if i < len(metas_row) else None
        out.append(_format_entry(doc, meta or {}))
    return out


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

```



## routes.py

```python
# Translation\backend\app\api\routes.py

"""HTTP 路由：/api/translate、/api/dict/lookup、/api/translate/file、
/api/ollama/*、/api/health、/api/state/domain。"""

import logging
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from ..config import CFG
from ..paths import data_path
from ..pipeline.retriever import (
    dict_lookup,
    dict_render,
    resolve_term_mode,
    vector_retrieve,
)
from ..pipeline.translator_pipe import (
    translate,
    translate_docx_file,
    translate_markdown,
)
from ..services import kb
from ..services.ollama_client import check_ollama, list_models, pull_model, pull_status
from .schemas import (
    DictLookupRequest,
    DictLookupResponse,
    FileTranslateItem,
    FileTranslateResponse,
    TranslateRequest,
    TranslateResponse,
)
from .state import STATE

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")


@router.post("/translate", response_model=TranslateResponse)
def api_translate(req: TranslateRequest) -> TranslateResponse:
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="输入为空或纯空白")
    # 记录前端最后一次填写的领域，供剪贴板翻译复用
    STATE.set_domain(req.domain)
    try:
        out = translate(
            text=req.text,
            domain=req.domain,
            direction=req.direction,
            src_lang=req.src_lang,
            dst_lang=req.dst_lang,
            term_mode=req.term_mode,
        )
    except FileNotFoundError as e:  # 模型/词典文件缺失
        raise HTTPException(status_code=503, detail=str(e))
    return TranslateResponse(**out)


@router.post("/dict/lookup", response_model=DictLookupResponse)
def api_dict_lookup(req: DictLookupRequest) -> DictLookupResponse:
    """字词词典：规则解析多词并行查询（中文 jieba 分词），不经过 LLM 改写。"""
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="输入为空或纯空白")
    rendered, blocks = dict_render(req.text)
    entries = dict_lookup(req.text)
    if not rendered:
        # 规则未命中：exact_vector 模式给出来自向量库的近似条目作为参考
        mode = resolve_term_mode(req.term_mode)
        if mode == "exact":
            return DictLookupResponse(rendered="", terms=[], entries=[])
        from ..pipeline.detector import resolve_direction

        direction = resolve_direction(req.text, req.direction)
        hits = vector_retrieve(req.text.strip(), direction)
        return DictLookupResponse(rendered="\n".join(hits), terms=hits, entries=[])
    return DictLookupResponse(rendered=rendered, terms=blocks, entries=entries)


def _unique_path(path: Path) -> Path:
    """同名文件自动加序号，避免覆盖已有译文。"""
    if not path.exists():
        return path
    for i in range(1, 1000):
        cand = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not cand.exists():
            return cand
    raise RuntimeError(f"无法为 {path.name} 生成可用文件名")


def _decode_text(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030", errors="replace")


def _translate_one(
    data: bytes,
    filename: str,
    save_dir: Path,
    domain: str = "",
    direction: str = "auto",
    src_lang: str = "",
    dst_lang: str = "",
) -> FileTranslateItem:
    """翻译单个文件并把译文保存到 save_dir，返回结果项。"""
    suffix = Path(filename).suffix.lower()
    stem = Path(filename).stem or "document"
    if suffix in (".md", ".markdown", ".txt"):
        text = _decode_text(data)
        if suffix in (".md", ".markdown"):
            out = translate_markdown(
                text,
                domain=domain,
                direction=direction,
                src_lang=src_lang,
                dst_lang=dst_lang,
            )
        else:
            out = translate(
                text=text,
                domain=domain,
                direction=direction,
                src_lang=src_lang,
                dst_lang=dst_lang,
            )
        out_path = _unique_path(save_dir / f"{stem}_translated{suffix}")
        out_path.write_text(out["result"], encoding="utf-8")
        return FileTranslateItem(
            filename=filename,
            status="ok",
            saved_as=str(out_path),
            chunks=out["chunks"],
            warnings=out.get("warnings", []),
        )

    if suffix == ".docx":
        td = tempfile.TemporaryDirectory(prefix="trans_docx_")
        try:
            src_path = Path(td.name) / "source.docx"
            dst_path = Path(td.name) / "translated.docx"
            src_path.write_bytes(data)
            stats = translate_docx_file(
                str(src_path),
                str(dst_path),
                domain=domain,
                direction=direction,
                src_lang=src_lang,
                dst_lang=dst_lang,
            )
            out_path = _unique_path(save_dir / f"{stem}_translated.docx")
            out_path.write_bytes(dst_path.read_bytes())
            return FileTranslateItem(
                filename=filename,
                status="ok",
                saved_as=str(out_path),
                chunks=stats.get("chunks", 0),
            )
        finally:
            td.cleanup()

    raise ValueError(
        f"不支持的文件类型 {suffix or '(无扩展名)'}，仅支持 .md / .txt / .docx"
    )


@router.post("/translate/file", response_model=FileTranslateResponse)
async def api_translate_file(
    files: list[UploadFile] = File(default=[]),
    local_paths: str = Form(""),
    domain: str = Form(""),
    direction: str = Form("auto"),
    src_lang: str = Form(""),
    dst_lang: str = Form(""),
) -> FileTranslateResponse:
    """批量文件翻译。两种模式：

    - 上传模式：multipart 附带一个或多个文件，译文保存到 ``files.output_dir``
      （默认项目根目录 outputs/，同名自动加序号），逐个返回保存路径；
    - 本地路径模式：``local_paths`` 传逗号分隔的本机文件路径（不传 files），
      译文直接保存到源文件所在文件夹。

    单个文件失败不影响其他文件（status=error + detail）。
    """
    results: list[FileTranslateItem] = []
    max_bytes = int(CFG["files"]["max_upload_mb"]) * 1024 * 1024

    async def handle(data: bytes, filename: str, save_dir: Path) -> None:
        if not data:
            results.append(
                FileTranslateItem(
                    filename=filename, status="error", detail="文件内容为空"
                )
            )
            return
        if len(data) > max_bytes:
            results.append(
                FileTranslateItem(
                    filename=filename,
                    status="error",
                    detail=f"超过 {CFG['files']['max_upload_mb']}MB 上限",
                )
            )
            return
        try:
            results.append(
                _translate_one(
                    data, filename, save_dir, domain, direction, src_lang, dst_lang
                )
            )
        except FileNotFoundError as e:  # 模型/词典文件缺失
            results.append(
                FileTranslateItem(
                    filename=filename, status="error", detail=f"服务未就绪: {e}"
                )
            )
        except ValueError as e:
            results.append(
                FileTranslateItem(filename=filename, status="error", detail=str(e))
            )
        except Exception as e:  # 单文件异常不影响批量任务
            log.exception("文件翻译失败: %s", filename)
            results.append(
                FileTranslateItem(
                    filename=filename, status="error", detail=f"翻译失败: {e}"
                )
            )

    # 本地路径模式：译文保存到源文件所在文件夹
    if local_paths.strip():
        for raw in local_paths.replace(";", ",").split(","):
            p = Path(raw.strip().strip('"'))
            if not p.exists():
                results.append(
                    FileTranslateItem(
                        filename=str(p), status="error", detail="文件不存在"
                    )
                )
                continue
            await handle(p.read_bytes(), p.name, p.parent)

    # 上传模式：译文保存到配置的输出目录（打包环境为 exe 旁可写目录）
    if files:
        save_dir = data_path(CFG["files"].get("output_dir", "outputs"))
        for f in files:
            data = await f.read()
            await handle(data, f.filename or "unnamed", save_dir)

    if not results:
        raise HTTPException(
            status_code=400, detail="未提供任何文件（files 或 local_paths 至少其一）"
        )
    ok = sum(1 for r in results if r.status == "ok")
    log.info("[文件翻译] 共 %d 个，成功 %d 个", len(results), ok)
    return FileTranslateResponse(results=results)


@router.get("/kb/status")
def api_kb_status() -> dict:
    """向量库状态：enabled / chromadb 是否安装 / 各方向集合条目数。"""
    enabled = kb.kb_enabled()
    info: dict = {
        "enabled": enabled,
        "chromadb_installed": kb.chromadb_installed(),
        "collections": {},
    }
    if enabled and info["chromadb_installed"]:
        info["collections"] = kb.check_chroma().get("collections", {})
    return info


class _KbToggle(BaseModel):
    enabled: bool


@router.post("/kb/toggle")
def api_kb_toggle(req: _KbToggle) -> dict:
    """页头手动挂载/卸载向量库。卸载即时释放客户端与嵌入模型缓存（省内存）。"""
    try:
        kb.set_kb_enabled(bool(req.enabled))
    except ImportError:
        raise HTTPException(
            status_code=400,
            detail="未安装 chromadb —— 请先执行 `uv pip install chromadb sentence-transformers` 并构建知识库")
    return api_kb_status()


@router.get("/ollama/models")
def api_ollama_models() -> dict:
    """Ollama 模型清单：已安装 + 配置所需模型（含安装状态）。"""
    return list_models()


@router.post("/ollama/pull")
def api_ollama_pull(req: dict) -> dict:
    """后台拉取模型（ollama pull）。Ollama 为系统级服务，不由本应用管理进程。"""
    model = (req or {}).get("model", "")
    accepted, message = pull_model(model)
    if not accepted:
        raise HTTPException(status_code=409, detail=message)
    return {"accepted": True, "message": message}


@router.get("/ollama/pull-status")
def api_ollama_pull_status() -> dict:
    """模型拉取进度（running / model / 尾部日志 / error）。"""
    return pull_status()


@router.get("/health")
def api_health() -> dict:
    from ..services.kb import kb_enabled

    ollama = check_ollama()
    vector_on = kb_enabled()
    if vector_on:
        chroma = kb.check_chroma()
        # 嵌入模型在向量库工作进程中实际加载一次
        bge_ok, bge_msg = kb.embedding_status()
    else:
        # 向量库未挂载：不检查 Chroma / 嵌入模型，不影响就绪状态
        chroma = {"ok": True, "disabled": True, "collections": {}}
        bge_ok, bge_msg = True, "disabled"
    ready = (
        ollama.get("reachable")
        and not ollama.get("missing")
        and chroma["ok"]
        and bge_ok
    )
    return {
        "ready": ready,
        "vector_enabled": vector_on,
        "ollama": ollama,
        "chroma": chroma,
        "bge_m3": {"ok": bge_ok, "detail": bge_msg},
        "models": {
            "para_model": CFG["ollama"]["para_model"],
        },
    }


@router.get("/state/domain")
def get_domain() -> dict:
    """读取前端最后一次填写的领域（默认复用）。"""
    domain = STATE.last_domain or CFG["hotkey"].get("default_domain", "")
    return {"domain": domain}

```



## run.py

```python
# Translation\backend\run.py

"""后端可执行入口：对象式 uvicorn 启动（PyInstaller 打包入口，亦为开发启动方式）。

用法：
    uv run python backend/run.py [--host 127.0.0.1] [--port 8000]
    uv run python backend/run.py --port 0        # 动态端口（Electron 客户端场景）

要点（PyInstaller 兼容性）：
    - 必须以 app 对象形式传给 uvicorn.Config；禁止 `uvicorn "backend.app.main:app"`
      字符串形式，否则打包后报 Error loading ASGI app；
    - 启动后输出 TRANSLATOR_PORT=<port> 标记与 "Uvicorn running on" 日志，
      Electron 主进程解析两者之一获取实际端口（--port 0 时为系统分配端口）；
    - 仅监听 127.0.0.1，不对局域网开放。
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from multiprocessing import freeze_support
from pathlib import Path

# 保证以脚本方式运行（含打包环境）时能导入 backend 包
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402


def main() -> int:
    # 必须先于参数解析：向量库工作进程由同一个可执行文件以 spawn 方式启动（打包后带
    # --multiprocessing-fork 参数），freeze_support 会让子进程执行完工作循环后直接退出；
    # 否则子进程会继续往下走、再启动一个后端服务。
    freeze_support()

    ap = argparse.ArgumentParser(description="本地化翻译工具后端服务")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1，勿对公网开放）")
    ap.add_argument("--port", type=int, default=8000, help="监听端口（0 = 动态分配）")
    ap.add_argument("--log-level", default="info")
    args = ap.parse_args()

    from backend.app.main import app  # noqa: E402  应用对象，禁止字符串形式

    config = uvicorn.Config(app, host=args.host, port=args.port,
                            log_level=args.log_level, access_log=False)
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    thread.start()

    # 等待绑定完成，获取实际端口（--port 0 时为系统分配的动态端口）
    while not server.started:
        if thread.is_alive() is False:
            print("BACKEND_START_FAILED", flush=True)
            return 1
        time.sleep(0.05)
    actual_port = args.port
    if actual_port == 0 and server.servers:
        actual_port = server.servers[0].sockets[0].getsockname()[1]

    # Electron 主进程按行解析 stdout：优先 TRANSLATOR_PORT 标记，兜底 "Uvicorn running on"
    print(f"TRANSLATOR_PORT={actual_port}", flush=True)
    print(f"Uvicorn running on http://{args.host}:{actual_port}", flush=True)

    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        server.should_exit = True
        thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

```

## package.json

```json
// Translation\client\package.json

{
  "name": "translator-client",
  "version": "2.0.0",
  "description": "本地化翻译工具 Electron 客户端（Alt+D 划词翻译）",
  "main": "main.js",
  "scripts": {
    "start": "electron .",
    "dist": "electron-builder"
  },
  "dependencies": {
    "selection-hook": "^2.1.2"
  },
  "devDependencies": {
    "electron": "^33.0.0",
    "electron-builder": "^25.1.8"
  },
  "build": {
    "appId": "com.localtranslator.app",
    "productName": "译 · 翻译工具",
    "directories": {
      "output": "release"
    },
    "files": [
      "main.js",
      "preload.js",
      "popup/**/*"
    ],
    "extraResources": [
      {
        "from": "../backend-dist/translator-backend",
        "to": "backend",
        "filter": ["**/*"]
      }
    ],
    "win": {
      "target": ["nsis"]
    },
    "nsis": {
      "oneClick": false,
      "allowToChangeInstallationDirectory": true,
      "useZip": true,
      "shortcutName": "译 · 翻译工具"
    }
  }
}

```



# 打包

注：其实不加直接-WithKb正常打包，然后将向量库复制到最后得到的 【安装目录\resources\backend\_internal】下面就可以，因为后端可以带着原样打包但是Electron builder打包不了那么大会失败，这个我还没有去搞。我是直接用win-unpacked文件夹直接整个复制了使用（绿色安装）。

```cmd
build_backend.bat --with-kb  # cmd
```
```powershell
build_backend.ps1 -WithKb  # powershell
```

```powershell
cd client && npm install && npm run dist
```

