"""预构建词典索引缓存（离线，幂等）。

用法：
    uv run python backend/scripts/build_dict_index.py           # 已有有效缓存则跳过
    uv run python backend/scripts/build_dict_index.py --force   # 无条件重建

把 ECDICT / CEDICT 解析为 SQLite 索引库 backend/data/cache/dict_index.sqlite。
运行时（web 前后端 / Electron + PyInstaller 打包的后端）查词直接打开该库，不再每次
进程启动重新解析约 76MB 词典文本（约 12 秒）。打包前执行一次，索引库随 backend/data
一起进入安装包，客户端首次启动即免构建；词典文件内容变化时运行时自动重建。
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 使 backend.app 可导入

from app.pipeline.dict_parser import build_index_cache  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
log = logging.getLogger("build_dict_index")


def main() -> None:
    ap = argparse.ArgumentParser(description="预构建词典索引缓存（ECDICT / CEDICT -> SQLite）")
    ap.add_argument(
        "--force", action="store_true", help="无条件重建（默认已有有效缓存则跳过）"
    )
    args = ap.parse_args()

    log.info("开始构建词典索引库（force=%s）", args.force)
    path = build_index_cache(force=args.force)
    if path is None:
        raise SystemExit("构建失败：未找到词典文件，请检查 config.yaml 的 paths.cedict / paths.ecdict")
    log.info("词典索引库就绪: %s（%.1f MB）", path, path.stat().st_size / 1e6)


if __name__ == "__main__":
    main()
