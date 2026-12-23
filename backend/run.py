"""后端可执行入口：对象式 uvicorn 启动（PyInstaller 打包入口，亦为开发启动方式）。

用法：
    uv run python backend/run.py [--host 127.0.0.1] [--port 8000]
    uv run python backend/run.py --port 0        # 动态端口（Electron 客户端场景）
    PyInstaller 打包：pyinstaller --onefile --noconsole --name translator-backend backend/run.py

要点（后台运行 / PyInstaller 兼容性）：
    - 必须以 app 对象形式传给 uvicorn.Config；禁止 `uvicorn "backend.app.main:app"`
      字符串形式，否则打包后报 Error loading ASGI app；
    - **端口双通道**：既向 stdout 输出 `TRANSLATOR_PORT=<port>` 标记，又写入端口文件
      ~/.trans-app/backend.port（JSON: {"port", "pid"}）。
      `--noconsole`（windowed）打包后 sys.stdout 可能为 None，仅靠 stdout 管道会失效，
      故 Electron 侧应同时轮询端口文件作为兜底通道；
    - `--noconsole` 下 stdout/stderr 为 None 时自动重定向到日志文件，避免 print() 抛错；
    - 日志一律写绝对路径（~/.trans-app/logs/backend.log）。相对路径在 onefile 下工作目录
      是临时解包目录，会写飞或丢失；
    - 监听 SIGTERM/SIGINT 体面退出，确保 uvicorn flush 后退出、端口及时释放；
    - 仅监听 127.0.0.1，不对局域网开放。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

# 保证以脚本方式运行（含打包环境）时能导入 backend 包
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402

# ---- 后台运行的固定落盘位置（绝对路径，跨平台）----
APP_DIR = Path.home() / ".trans-app"
LOG_DIR = APP_DIR / "logs"
PORT_FILE = APP_DIR / "backend.port"

log = logging.getLogger("backend")


def ensure_streams() -> None:
    """`--noconsole` 打包后 sys.stdout / sys.stderr 可能为 None，
    此时 print() 会抛 AttributeError 或被静默丢弃。这里兜底重定向到日志文件，
    使端口标记等输出仍能落盘可查。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None:
        sys.stdout = open(LOG_DIR / "stdout.log", "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(LOG_DIR / "stderr.log", "a", encoding="utf-8", buffering=1)


def configure_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # uvicorn 内部走标准 logging；把 root 配好即可让访问/运行日志落盘
    logging.basicConfig(
        filename=str(LOG_DIR / "backend.log"),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def write_port_file(port: int) -> None:
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再原子替换，避免 Electron 读到半截内容
        tmp = PORT_FILE.with_suffix(".port.tmp")
        tmp.write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
        os.replace(tmp, PORT_FILE)
    except OSError:
        log.exception("写入端口文件失败：%s", PORT_FILE)


def main() -> int:
    ensure_streams()
    configure_logging()

    ap = argparse.ArgumentParser(description="本地化翻译工具后端服务")
    ap.add_argument(
        "--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1，勿对公网开放）"
    )
    ap.add_argument("--port", type=int, default=8000, help="监听端口（0 = 动态分配）")
    ap.add_argument("--log-level", default="info")
    args = ap.parse_args()

    # 每次启动先清掉旧端口文件，杜绝 Electron 读到上一次进程残留的陈旧端口
    try:
        if PORT_FILE.exists():
            PORT_FILE.unlink()
    except OSError:
        pass

    from backend.app.main import app  # noqa: E402  应用对象，禁止字符串形式

    config = uvicorn.Config(
        app, host=args.host, port=args.port, log_level=args.log_level, access_log=False
    )
    server = uvicorn.Server(config)

    # 信号处理：收到 SIGTERM/SIGINT 时请求 uvicorn 体面退出（flush 后关闭）
    def _handle_term(signum, _frame):
        log.info("收到信号 %s，准备体面退出", signum)
        server.should_exit = True

    for _sig in ("SIGTERM", "SIGINT", "SIGBREAK"):  # SIGBREAK 仅 Windows 存在
        _s = getattr(signal, _sig, None)
        if _s is not None:
            try:
                signal.signal(_s, _handle_term)
            except (ValueError, OSError):
                # 非主线程 / 平台不支持时忽略，仍可由父进程强杀兜底
                pass

    thread = threading.Thread(target=server.run, name="uvicorn", daemon=True)
    thread.start()

    # 等待绑定完成，获取实际端口（--port 0 时为系统分配的动态端口）
    while not server.started:
        if not thread.is_alive():
            print("BACKEND_START_FAILED", flush=True)
            log.error("后端启动失败：uvicorn 线程提前退出")
            return 1
        time.sleep(0.05)

    actual_port = args.port
    if actual_port == 0 and server.servers:
        try:
            actual_port = server.servers[0].sockets[0].getsockname()[1]
        except (AttributeError, IndexError):
            pass

    # 通道①：写端口文件（兜底，--noconsole 下唯一可靠通道）
    write_port_file(actual_port)
    # 通道②：stdout 标记（开发/有控制台时 Electron 可直接 pipe 命中，更快）
    # Electron 主进程按行解析 stdout：优先 TRANSLATOR_PORT 标记，兜底 "Uvicorn running on"
    print(f"TRANSLATOR_PORT={actual_port}", flush=True)
    print(f"Uvicorn running on http://{args.host}:{actual_port}", flush=True)
    log.info("后端就绪：http://%s:%s (pid=%s)", args.host, actual_port, os.getpid())

    try:
        while thread.is_alive() and not server.should_exit:
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        server.should_exit = True
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        # 退出时清理端口文件，避免下次新进程启动早期误读旧值
        try:
            if PORT_FILE.exists():
                PORT_FILE.unlink()
        except OSError:
            pass
        log.info("后端已退出")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
