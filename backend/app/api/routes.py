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
from ..services.embeddings import get_embedding_model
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
        bge_ok = True
        bge_msg = "ok"
        try:
            get_embedding_model()
        except Exception as e:
            bge_ok, bge_msg = False, str(e)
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
