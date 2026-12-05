# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：翻译工具后端（one-dir 模式）。

产物：backend-dist/translator-backend.exe（入口 backend/run.py，对象式 uvicorn）。

打包内容：
    - 入口 backend/run.py
    - config.yaml（bundle 根，resource_path 优先读取 exe 旁副本）
    - 词典数据 backend/data -> bundle/data（对应 paths.py 的 backend/ 前缀剥离映射）；
      其中 backend/data/cache/dict_index.sqlite 为预构建的词典索引库（打包前由
      build_backend 脚本调用 backend/scripts/build_dict_index.py 生成），运行时经
      resource_path("backend/data/cache") 作为只读副本读取，客户端首次启动免构建
    - 前端构建产物 frontend/dist -> bundle/frontend/dist（后端静态托管）

刻意排除（默认向量库关闭，运行时不参与）：
    torch / transformers / sentence_transformers / chromadb 及其传递依赖，
    使产物体积可控；如需打包内启用向量库，移除对应 excludes 并自行携带嵌入模型。
"""
from pathlib import Path

PROJECT_ROOT = Path(SPECPATH).resolve().parent  # noqa: F821

block_cipher = None

# 注意：输出目录由命令行 --distpath 指定（build_backend.bat 已配置为
# 项目根 backend-dist/，与 client/main.js 的查找路径一致）；
# spec 内不设置 distpath（PyInstaller 的 EXE/COLLECT 不接受该参数）。


a = Analysis(  # noqa: F821
    [str(PROJECT_ROOT / "backend" / "run.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=[
        (str(PROJECT_ROOT / "config.yaml"), "."),
        (str(PROJECT_ROOT / "backend" / "data"), "data"),
        (str(PROJECT_ROOT / "frontend" / "dist"), "frontend/dist"),
    ],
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
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torch", "torchvision", "torchaudio",
        "transformers", "sentence_transformers", "chromadb",
        "tokenizers", "huggingface_hub", "safetensors",
        "numpy", "pandas", "scipy", "sympy", "PIL", "onnxruntime",
        "tensorflow", "keras", "matplotlib", "pytest",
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
