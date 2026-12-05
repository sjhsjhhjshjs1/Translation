"""Ollama 调用封装：超时、重试、明确错误信息、模型管理。

Ollama 是系统级服务（不打包进应用、随应用退出不杀进程）：
    - 模型列表：GET /api/ollama/models（已安装 + 配置所需）
    - 拉取模型：POST /api/ollama/pull {model}，后台执行 ollama pull 并记录日志
    - 拉取进度：GET /api/ollama/pull-status
模型存放目录可由用户通过环境变量 OLLAMA_MODELS 自定义（Ollama 自身支持）。
"""

import logging
import re
import subprocess
import threading
import time

import requests

from ..config import CFG

log = logging.getLogger(__name__)

_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-:/]*$")

# 后台拉取任务状态（单任务）
_pull_lock = threading.Lock()
_pull_state: dict = {"running": False, "model": "", "log": [], "error": ""}


def list_models() -> dict:
    """已安装模型 + 配置所需模型清单。"""
    base = CFG["ollama"]["base_url"]
    installed: list[str] = []
    error = ""
    try:
        resp = requests.get(f"{base}/api/tags", timeout=5)
        resp.raise_for_status()
        installed = [m.get("name", "") for m in resp.json().get("models", [])]
    except Exception as e:
        error = f"无法连接 Ollama ({base}): {e}"
    required = [CFG["ollama"]["para_model"]]
    return {
        "installed": installed,
        "required": [{"name": m, "installed": m in installed} for m in required],
        "error": error,
    }


def pull_model(model: str) -> tuple[bool, str]:
    """后台启动 ollama pull；已在拉取或名称非法时拒绝。返回 (accepted, message)。"""
    model = (model or "").strip()
    if not _MODEL_NAME_RE.match(model):
        return False, f"非法模型名: {model!r}"
    with _pull_lock:
        if _pull_state["running"]:
            return False, f"正在拉取 {_pull_state['model']}，请等待完成"
        _pull_state.update(running=True, model=model, log=[], error="")

    def _run() -> None:
        try:
            proc = subprocess.Popen(
                ["ollama", "pull", model],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    with _pull_lock:
                        _pull_state["log"].append(line)
                        del _pull_state["log"][:-50]  # 仅保留尾部日志
            code = proc.wait()
            with _pull_lock:
                if code != 0:
                    _pull_state["error"] = f"ollama pull 退出码 {code}"
        except FileNotFoundError:
            with _pull_lock:
                _pull_state["error"] = "未找到 ollama 命令，请先安装 Ollama"
        except Exception as e:
            with _pull_lock:
                _pull_state["error"] = str(e)
        finally:
            with _pull_lock:
                _pull_state["running"] = False

    threading.Thread(target=_run, name="ollama-pull", daemon=True).start()
    log.info("开始后台拉取模型: %s", model)
    return True, f"开始拉取 {model}"


def pull_status() -> dict:
    """拉取进度：running / model / 尾部日志 / error。"""
    with _pull_lock:
        return dict(_pull_state)


class OllamaError(RuntimeError):
    """Ollama 不可用 / 模型缺失 / 调用失败。"""


def check_ollama() -> dict:
    """健康检查：服务是否可达、所需模型是否已拉取。"""
    base = CFG["ollama"]["base_url"]
    info: dict = {"reachable": False, "models": [], "missing": []}
    try:
        resp = requests.get(f"{base}/api/tags", timeout=5)
        resp.raise_for_status()
        info["reachable"] = True
        info["models"] = [m.get("name", "") for m in resp.json().get("models", [])]
    except Exception as e:
        info["error"] = (
            f"无法连接 Ollama ({base}): {e} —— 请先执行 `ollama serve` 或安装启动 Ollama"
        )
        return info
    for m in (CFG["ollama"]["para_model"],):
        if m not in info["models"]:
            info["missing"].append(m)
    if info["missing"]:
        info["error"] = (
            "模型未拉取: "
            + ", ".join(info["missing"])
            + " —— 请执行 `ollama pull <模型名>`"
        )
    return info


def ollama_generate(
    prompt: str,
    model: str | None = None,
    max_tokens: int | None = None,
    retries: int | None = None,
) -> str | None:
    """调用 Ollama /api/generate（非流式）。失败重试，最终失败返回 None（交由上层降级）。"""
    oc = CFG["ollama"]
    model = model or oc["para_model"]
    max_tokens = max_tokens or oc["max_tokens"]
    retries = oc["retries"] if retries is None else retries
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": oc["temperature"],
            "top_p": oc["top_p"],
            "num_predict": max_tokens,
        },
    }
    backoff = oc["retry_backoff"]
    for attempt in range(retries + 1):
        try:
            resp = requests.post(
                f"{oc['base_url']}/api/generate",
                json=payload,
                timeout=oc["timeout"],
                proxies={"http": None, "https": None},
            )
            if resp.status_code != 200:
                raise OllamaError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            return (data.get("response") or "").strip()
        except Exception as e:
            log.warning("Ollama 调用失败(第%d次): %s", attempt + 1, e)
            if attempt < retries:
                time.sleep(backoff)
                backoff *= 2
    return None
