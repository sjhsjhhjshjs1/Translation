需要改动的文件：translator-backend.spec、build_backend.bat、build_backend.ps1（加 --with-kb 开关和模型缺失提示）、kb.py、embeddings.py、main.py，以及 README。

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



## build_backend.ps1（加 --with-kb 开关和模型缺失提示）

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

"""Chroma 集合加载与健康检查。

命名约定（collection 名 = 翻译方向）：
    chroma_zh2en —— 中文词条 -> 英文释义（CEDICT），中译英时检索
    chroma_en2zh —— 英文词条 -> 中文释义（ECDICT），英译中时检索

注意：不缓存 Collection 句柄。知识库可能被 build_kb.py 随时
重建（--full 会删除并重建集合），缓存的句柄会指向已删除的集合，
导致探针/检索长期误报。每次按需获取，成本仅是少量 sqlite 查询。
"""
import logging
import threading
from pathlib import Path

from ..config import CFG, cfg_path

log = logging.getLogger(__name__)

COLLECTIONS = {"zh2en": "chroma_zh2en", "en2zh": "chroma_en2zh"}

# chromadb 仅在实际挂载向量库时惰性导入（未挂载时不加载）；
# 安装包内 chromadb 已随包携带，开发环境需 pip/uv 安装。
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
        prewarm_embeddings()


def prewarm_embeddings() -> None:
    """后台预热嵌入模型：挂载后首个请求（健康检查 / 检索）不必等待模型加载。

    打包环境首次加载 torch + 模型约 10 秒；预热失败只记日志，首次使用时会再尝试。
    """
    def _run() -> None:
        try:
            from . import embeddings

            embeddings.get_embedding_model()
            if not kb_enabled():  # 预热期间用户又关闭了向量库：不留驻内存
                embeddings.unload()
        except Exception as e:
            log.warning("嵌入模型预热失败（首次使用时再加载）: %s", e)

    threading.Thread(target=_run, name="embedding-warmup", daemon=True).start()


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
    # 配置默认挂载向量库时，同步后台预热嵌入模型（打包环境首次加载约 10 秒）
    from .services import kb

    if kb.kb_enabled():
        kb.prewarm_embeddings()

```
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



## 打包连带向量库（知识库）打包后端

```cmd
build_backend.bat --with-kb
```
```powershell
packaging\build_backend.ps1 -WithKb
```