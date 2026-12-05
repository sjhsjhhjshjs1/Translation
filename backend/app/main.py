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
