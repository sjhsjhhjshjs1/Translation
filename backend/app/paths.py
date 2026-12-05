"""资源路径兼容函数：开发环境（项目根目录）与 PyInstaller 打包环境通用。

三类路径：
    resource_path() —— 读取类资源（config.yaml、词典数据、前端 dist）：
        打包时 PyInstaller 解包到 _MEIPASS（onefile）或 exe 旁边（onedir），
        按 "exe 目录 -> _MEIPASS -> 项目根" 顺序取第一个存在的路径。
    data_path() —— 写入类目录（outputs、chroma 向量库）：
        必须落在可写位置：打包时为 exe 所在目录，开发时为项目根目录。
    cache_dir() —— 可写缓存目录（词典索引库等可重建的派生数据）：
        exe 旁 data/cache，不可写时退回用户目录；随包内置的只读副本仍经 resource_path() 读取。

约定：打包布局中项目相对路径 "backend/data/xxx" 映射为 "<bundle>/data/xxx"，
"frontend/dist" 映射为 "<bundle>/frontend/dist"，"config.yaml" 在 bundle 根。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def is_bundled() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    """打包后可执行文件所在目录；开发环境退回项目根目录。"""
    if is_bundled():
        return Path(sys.executable).resolve().parent
    return PROJECT_ROOT


def user_data_dir() -> Path:
    """用户级可写目录（安装目录只读时的兜底）：Windows 取 %LOCALAPPDATA%，其余取 ~/.cache。"""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "local-translator"


def is_writable_dir(p: Path) -> bool:
    """目录可创建且可写入（实际创建探针文件验证）。"""
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / f".write-probe-{os.getpid()}"
        probe.touch()
        probe.unlink()
        return True
    except OSError:
        return False


def cache_dir() -> Path:
    """可写缓存目录：存放可重建的派生数据（如词典索引库 dict_index.sqlite）。

    开发环境：项目根 backend/data/cache；
    打包环境：exe 旁 data/cache（与词典数据同布局，安装目录可写时直接复用）；
    不可写时（如装在 Program Files）依次退回：用户目录 -> 系统临时目录。
    """
    rel = "data/cache" if is_bundled() else "backend/data/cache"
    candidates = [
        bundle_dir() / rel,
        user_data_dir() / "cache",
        Path(tempfile.gettempdir()) / "local-translator" / "cache",
    ]
    for c in candidates:
        if is_writable_dir(c):
            return c
    return Path(tempfile.gettempdir())


def _meipass() -> Path | None:
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else None


def _bundle_candidates(rel: str) -> list[Path]:
    """打包环境下 rel 的可能位置（含 backend/ 前缀剥离映射）。

    布局约定（PyInstaller 6 one-dir，内容目录默认 _internal）：
        <exe_dir>/../_internal/<rel>            —— 未剥离
        <exe_dir>/../_internal/data/xxx         —— 剥离 backend/ 前缀（spec datas 映射）
        <exe_dir>/<rel> / <exe_dir>/data/xxx    —— onedir 无 _internal 时
        sys._MEIPASS 下同样两组
    """
    # 注意：必须用字符串处理前缀剥离——Windows 上 str(Path(...)) 产生反斜杠路径，
    # startswith("backend/") 会恒为 False（此前打包后词典加载失败的根因）
    rel_posix = rel.replace("\\", "/")
    stripped = rel_posix[len("backend/"):] if rel_posix.startswith("backend/") else rel_posix

    bases: list[Path] = []
    exe_dir = bundle_dir()
    bases.append(exe_dir / "_internal")   # PyInstaller 6 one-dir 内容目录
    bases.append(exe_dir)                 # onedir / 手动放置
    meipass = _meipass()
    if meipass is not None:
        bases.append(meipass)             # onefile 解包目录（通常即 _internal）

    out: list[Path] = []
    for base in bases:
        out.append(base / rel_posix)
        if stripped != rel_posix:
            out.append(base / stripped)
    return out


def resource_path(rel: str) -> Path:
    """读取类资源路径：依次尝试 项目根 -> 打包候选（exe 目录 / _internal / _MEIPASS）。"""
    rel = str(rel)
    candidates = [PROJECT_ROOT / rel, *_bundle_candidates(rel)]
    for c in candidates:
        if c.exists():
            return c
    # 均不存在：返回首个候选（调用方按缺失处理）
    return candidates[0]


def resource_dir(rel: str) -> Path:
    """读取类目录（如 frontend/dist）：存在性同上，但目录本身可能作为挂载点允许不存在。"""
    return resource_path(rel)


def data_path(rel: str) -> Path:
    """写入类路径：打包时 exe 目录下，开发时项目根目录下（自动创建）。"""
    p = bundle_dir() / rel
    p.mkdir(parents=True, exist_ok=True)
    return p
