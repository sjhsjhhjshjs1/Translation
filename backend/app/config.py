"""配置加载：读取 config.yaml（经 paths.resource_path 兼容打包环境），提供全局配置对象与路径解析。"""
from pathlib import Path

import yaml

from .paths import PROJECT_ROOT, resource_path

# 打包优先取 exe 旁 / _MEIPASS 内的 config.yaml，退回项目根
CONFIG_PATH = resource_path("config.yaml")


def _load() -> dict:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_PATH}")
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


CFG: dict = _load()


def cfg_path(key: str) -> Path:
    """将 config.yaml 中的相对路径解析为绝对路径（兼容 PyInstaller 打包布局）。"""
    p = Path(CFG["paths"][key])
    if p.is_absolute():
        return p
    return resource_path(str(p))


def project_path(p: str | Path) -> Path:
    """把相对路径解析为项目根目录下的绝对路径。"""
    p = Path(p)
    return p if p.is_absolute() else PROJECT_ROOT / p
