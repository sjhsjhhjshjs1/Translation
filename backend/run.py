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
from pathlib import Path

# 保证以脚本方式运行（含打包环境）时能导入 backend 包
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402


def main() -> int:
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
