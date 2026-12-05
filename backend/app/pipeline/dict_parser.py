"""词典规则解析器：基于 ECDICT / CEDICT 的纯规则查询，不再经过 LLM 改写。

解析逻辑移植自项目根目录 word-entries-to-JSON.py，
结构化结果与渲染结果都只保留"该显示的字段"：
    ECDICT(英->中): word / 音标 / 词性 / 义项(中英对齐) / 词形变化
    CEDICT(中->英): 词条 / 拼音(带声调) / 英文释义

索引持久化（避免每次进程启动都重新解析约 76MB 词典文本）：
    首次运行把两份词典解析成 SQLite 索引库 dict_index.sqlite 落盘，之后每次启动
    直接打开（毫秒级），查询按键取行、按需解析单条，不再把全部词条读进内存。
      - 命中条件：库内记录的"词典内容指纹"与当前词典文件一致（与路径、时间戳无关，
        重新安装 / 换目录后预构建的缓存依然有效）；词典文件被替换则自动重建一次；
      - 中文多字词的 jieba 注入词表在构建期选好并存入库内，启动时只做注入。
    缓存位置：
      - 开发环境：backend/data/cache/dict_index.sqlite
      - 打包环境：exe 旁 data/cache/（安装目录只读时退回用户目录）；
        打包前用 backend/scripts/build_dict_index.py 预构建，随包携带只读副本

对外接口：
    lookup_words(text)   从一段文本中提取多个候选词（中文 jieba 分词）并并行查词典，
                         返回结构化词条列表（保持输入中首次出现的顺序，去重）
    lookup_term(term)    查询单个词：精确 -> 前缀，返回 (结构化条目, 是否精确)
    render_entry(entry)  将结构化词条渲染为纯文本（只显示必要字段）
    render_text(text)    多词查询并直接渲染为可展示文本
    build_index_cache() 预构建索引库并落盘（打包脚本用）
"""

from __future__ import annotations

import atexit
import csv
import hashlib
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable, Optional

from ..config import CFG, cfg_path
from ..paths import cache_dir, resource_path

log = logging.getLogger(__name__)

try:
    import jieba

    _HAS_JIEBA = True
except ImportError:  # 未安装时中文按整串处理
    jieba = None
    _HAS_JIEBA = False

# ------------------------------------------------------------------
# CEDICT 正则（与 word-entries-to-JSON.py 一致）
# ------------------------------------------------------------------
_CEDICT_PATTERNS = [
    re.compile(
        r"^(?P<traditional>\S+)\s+(?P<simplified>\S+)\s+\[\[(?P<pinyin>.+?)\]\]\s+(?P<definitions>/.*)$"
    ),
    re.compile(
        r"^(?P<traditional>\S+)\s+(?P<simplified>\S+)\s+\[(?P<pinyin>[^\]]+)\]\s+(?P<definitions>/.*)$"
    ),
    re.compile(r"^(?P<traditional>\S+)\s+(?P<simplified>\S+)\s+(?P<definitions>/.*)$"),
]

_ECDICT_FIELDS = [
    "word",
    "phonetic",
    "definition",
    "translation",
    "pos",
    "collins",
    "oxford",
    "tag",
    "bnc",
    "frq",
    "exchange",
    "detail",
    "audio",
]
# 索引库只镜像 _parse_ecdict_row 用到的列（见 _ECDICT_FIELDS 的列序）；
# 解析逻辑若改用新列，需同步 _EN_COLUMNS / _ecdict_rows 并递增 CACHE_FORMAT_VERSION
_EN_COLUMNS = ("word", "phonetic", "definition", "translation", "pos", "exchange")

# 词形变化 exchange 字段的键含义（ECDICT 约定）
_EXCHANGE_LABELS = {
    "0": "原型",
    "1": "词形类型",
    "p": "过去式",
    "d": "过去分词",
    "i": "现在分词",
    "3": "第三人称单数",
    "r": "比较级",
    "t": "最高级",
    "s": "复数",
    "z": "未知词形",
    "b": "词缀",
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_LATIN_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")

# ------------------------------------------------------------------
# 持久化索引（SQLite）
# ------------------------------------------------------------------
CACHE_FORMAT_VERSION = 1  # 表结构或 CEDICT 行匹配规则变化时递增（自动触发重建）
CACHE_FILENAME = "dict_index.sqlite"
_CACHE_REL = "backend/data/cache"  # 开发环境相对项目根；打包后映射为 <bundle>/data/cache
_JIEBA_INJECT_LIMIT = 40000

_SCHEMA = """
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
-- 中文索引：k 为查询键（简体或繁体），内容以简体词条为准
CREATE TABLE zh (
    k           TEXT PRIMARY KEY,
    simplified  TEXT NOT NULL,
    traditional TEXT NOT NULL,
    pinyin      TEXT NOT NULL,
    definitions TEXT NOT NULL
) WITHOUT ROWID;
-- 英文索引：k = word 小写；seq 为词典中首次出现的行号（前缀建议按词典原序返回）
CREATE TABLE en (
    k           TEXT PRIMARY KEY,
    seq         INTEGER NOT NULL,
    word        TEXT NOT NULL,
    phonetic    TEXT NOT NULL,
    definition  TEXT NOT NULL,
    translation TEXT NOT NULL,
    pos         TEXT NOT NULL,
    exchange    TEXT NOT NULL
) WITHOUT ROWID;
-- 注入 jieba 的中文多字词（构建期按词长降序选好，启动时直接注入）
CREATE TABLE jieba_words (seq INTEGER PRIMARY KEY, word TEXT NOT NULL);
"""

_SQL_ZH = "SELECT simplified, traditional, pinyin, definitions FROM zh WHERE k = ?"
_SQL_EN_COLS = ", ".join(_EN_COLUMNS)
_SQL_EN = f"SELECT {_SQL_EN_COLS} FROM en WHERE k = ?"
# 上界为"前缀最后一个码点 +1"，走主键范围扫描（BINARY 排序 = 码点序，与 Python 一致）
_SQL_EN_PREFIX = (
    f"SELECT {_SQL_EN_COLS} FROM en WHERE k >= ? AND k < ? ORDER BY seq LIMIT ?"
)
_SQL_JIEBA = "SELECT word FROM jieba_words ORDER BY seq LIMIT ?"
_UPSERT_EN = """
INSERT INTO en (k, seq, word, phonetic, definition, translation, pos, exchange)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(k) DO UPDATE SET
    word = excluded.word, phonetic = excluded.phonetic,
    definition = excluded.definition, translation = excluded.translation,
    pos = excluded.pos, exchange = excluded.exchange
"""  # seq 保留首次出现的行号：与旧内存索引"位置按首现、内容取末次"一致

_store_path: Optional[Path] = None  # 本进程正在使用的索引库
_con: Optional[sqlite3.Connection] = None  # 只读连接（查询经 _con_lock 串行化）
_con_lock = threading.Lock()
_load_lock = threading.Lock()
_loaded = False


# ------------------------------------------------------------------
# 基础工具
# ------------------------------------------------------------------
def _clean(text: Any) -> str:
    return "" if text is None else str(text).replace("\ufeff", "").strip()


def _split_lines(text: Any) -> list[str]:
    text = _clean(text).replace("\\n", "\n")
    if not text:
        return []
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def _split_semicolon(text: str) -> list[str]:
    text = _clean(text)
    return [x.strip() for x in text.split(";") if x.strip()] if text else []


def _merge_senses(def_lines: list[str], zh_lines: list[str]) -> list[dict]:
    """英文 definition 与中文 translation 按行对齐合并（对齐 word-entries-to-JSON.py）。"""
    merged = []
    for i in range(max(len(def_lines), len(zh_lines))):
        en = def_lines[i] if i < len(def_lines) else ""
        zh_raw = zh_lines[i] if i < len(zh_lines) else ""
        m = re.match(r"^(\[[^\]]+\]|[a-z]+\.)\s*", zh_raw)
        pos_tag = m.group(1) if m else ""
        zh_content = zh_raw[m.end() :].strip() if m else zh_raw
        subs = [p.strip() for p in re.split(r"[,，;；]", zh_content) if p.strip()]
        merged.append(
            {
                "en": en,
                "zh_raw": zh_raw,
                "pos_tag": pos_tag,
                "zh_sub_items": subs if subs else ([zh_content] if zh_content else []),
            }
        )
    return merged


# ------------------------------------------------------------------
# ECDICT 解析（按需：查到哪一行解析哪一行）
# ------------------------------------------------------------------
def _parse_exchange(raw: Any) -> dict[str, str]:
    raw = _clean(raw)
    out = {}
    if not raw:
        return out
    for part in raw.split("/"):
        part = part.strip()
        if part and ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _parse_ecdict_row(row: dict[str, Any]) -> dict[str, Any]:
    word = _clean(row.get("word"))
    exchange = _parse_exchange(row.get("exchange"))
    def_lines = _split_lines(row.get("definition"))
    zh_lines = _split_lines(row.get("translation"))
    pos = _clean(row.get("pos"))
    return {
        "direction": "en2zh",
        "word": word,
        "phonetic": _clean(row.get("phonetic")),
        "pos_list": _split_semicolon(pos),
        "senses": _merge_senses(def_lines, zh_lines),
        "translation_lines": zh_lines,
        "exchange": {k: v for k, v in exchange.items() if k not in ("0", "1")},
        "lemma": exchange.get("0", ""),
        "variant_type": exchange.get("1", ""),
    }


def _ecdict_rows(path: Path) -> Iterable[tuple]:
    """ECDICT CSV -> (k, seq, word, phonetic, definition, translation, pos, exchange)。

    k 为 word 小写；seq 为 CSV 中的实际行号；首行表头跳过。
    """
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for seq, row in enumerate(csv.reader(f), start=1):
            if not row:
                continue
            word = _clean(row[0])
            if not word or (seq == 1 and word == "word"):
                continue

            def col(idx: int) -> str:
                return _clean(row[idx]) if idx < len(row) else ""

            yield (
                word.lower(),
                seq,
                word,
                col(1),  # phonetic
                col(2),  # definition
                col(3),  # translation
                col(4),  # pos
                col(10),  # exchange
            )


# ------------------------------------------------------------------
# CEDICT 解析
# ------------------------------------------------------------------
_TONE_MAP = {
    "a": ["ā", "á", "ǎ", "à"],
    "e": ["ē", "é", "ě", "è"],
    "i": ["ī", "í", "ǐ", "ì"],
    "o": ["ō", "ó", "ǒ", "ò"],
    "u": ["ū", "ú", "ǔ", "ù"],
    "ü": ["ǖ", "ǘ", "ǚ", "ǜ"],
    "v": ["ǖ", "ǘ", "ǚ", "ǜ"],
}


def _pinyin_tone_numbers_to_marks(pinyin: str) -> str:
    """拼音数字声调 -> 带声调符号。"""
    result = []
    for syllable in pinyin.split():
        m = re.match(r"^([a-zA-ZüvÜV]+)([1-5])$", syllable)
        if not m:
            result.append(syllable)
            continue
        base, tone = m.group(1), int(m.group(2))
        if tone == 5:
            result.append(base)
            continue
        b = base.lower()
        idx = next((b.index(c) for c in "aoe" if c in b), None)
        if idx is None:
            if "iu" in b:
                idx = b.index("u")
            elif "ui" in b:
                idx = b.index("i")
            else:
                idx = next((b.rindex(c) for c in "iuvü" if c in b), None)
        if idx is None or b[idx] not in _TONE_MAP:
            result.append(base)
            continue
        marked = _TONE_MAP[b[idx]][tone - 1]
        result.append(base[:idx] + marked + base[idx + 1 :])
    return " ".join(result)


def _split_cedict_definitions(text: str) -> list[str]:
    text = _clean(text)
    if text.startswith("/"):
        text = text[1:]
    if text.endswith("/"):
        text = text[:-1]
    return [x.strip() for x in text.split("/") if x.strip()]


def _match_cedict_line(line: str) -> Optional[tuple[str, str, str, str]]:
    """CEDICT 行 -> (繁体, 简体, 原始拼音, 原始释义段)；注释 / 空行 / 不合格式返回 None。"""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    for pat in _CEDICT_PATTERNS:
        m = pat.match(line)
        if m:
            return (
                m.group("traditional").strip(),
                m.group("simplified").strip(),
                (m.groupdict().get("pinyin") or "").strip(),
                m.group("definitions"),
            )
    return None


def _cedict_entry(
    simplified: str, traditional: str, pinyin_raw: str, definitions_raw: str
) -> dict:
    """索引库中的一行 -> CEDICT 结构化词条。"""
    return {
        "direction": "zh2en",
        "term": simplified,
        "simplified": simplified,
        "traditional": traditional,
        "pinyin": _pinyin_tone_numbers_to_marks(pinyin_raw) if pinyin_raw else "",
        "definitions": _split_cedict_definitions(definitions_raw),
    }


# ------------------------------------------------------------------
# 索引库构建与加载
# ------------------------------------------------------------------
def _dict_path(key: str) -> Optional[Path]:
    """config.yaml 中登记的词典文件路径；未登记时返回 None。"""
    if key not in CFG["paths"]:
        return None
    return cfg_path(key)


def _file_digest(path: Optional[Path]) -> str:
    """词典文件内容哈希（分块读取）；未登记 / 不存在 / 不可读分别给出稳定标记。"""
    if path is None:
        return "unconfigured"
    if not path.is_file():
        return "missing"
    h = hashlib.blake2b(digest_size=16)
    try:
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError as e:
        log.warning("词典文件无法读取 %s: %s", path, e)
        return "unreadable"
    return h.hexdigest()


def _fingerprint() -> str:
    """当前词典内容指纹：格式版本 + 两份词典文件的内容哈希（与路径、时间戳无关）。"""
    return "|".join(
        [
            str(CACHE_FORMAT_VERSION),
            _file_digest(_dict_path("cedict")),
            _file_digest(_dict_path("ecdict")),
        ]
    )


def _cache_candidates() -> list[Path]:
    """可能存在有效索引库的路径（先可写目录，再随包内置的只读副本），去重保序。"""
    out: list[Path] = []
    seen: set[str] = set()
    for p in (cache_dir() / CACHE_FILENAME, resource_path(_CACHE_REL) / CACHE_FILENAME):
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _open_ro(path: Path) -> sqlite3.Connection:
    """以只读方式打开索引库（连接可跨线程使用，外部经 _con_lock 串行化查询）。"""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True, check_same_thread=False)


def _open_valid(path: Path, fingerprint: str) -> Optional[sqlite3.Connection]:
    """索引库存在且指纹一致时返回只读连接，否则返回 None（损坏 / 过期 / 不存在）。"""
    if not path.is_file():
        return None
    con = None
    try:
        con = _open_ro(path)
        row = con.execute("SELECT v FROM meta WHERE k = 'fingerprint'").fetchone()
        if row is not None and row[0] == fingerprint:
            return con
    except sqlite3.Error as e:
        log.warning("词典索引库 %s 无法读取，将重建: %s", path, e)
    if con is not None:
        con.close()
    return None


def _close_con() -> None:
    global _con
    with _con_lock:
        if _con is not None:
            try:
                _con.close()
            except sqlite3.Error:
                pass
            _con = None


def _rows(sql: str, params: tuple = ()) -> list[tuple]:
    """查询并取回全部行；索引库不可用时记错并返回空（词典查询降级为"未收录"）。"""
    con = _con
    if con is None:
        return []
    try:
        with _con_lock:
            return con.execute(sql, params).fetchall()
    except sqlite3.Error as e:
        log.error("词典索引查询失败（%s）: %s", _store_path, e)
        return []


def _silent_unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _fill_zh(con: sqlite3.Connection, path: Optional[Path]) -> list[str]:
    """填充中文索引，返回注入 jieba 的中文多字词表（词长降序，取前 N 个）。"""
    keys: dict[str, None] = {}  # 插入序：简体先、繁体后（与旧内存索引的键序一致）
    if path is None:
        log.warning("配置中未登记 cedict 路径，中文索引为空")
        return []
    if not path.is_file():
        log.warning("CEDICT 文件不存在: %s", path)
        return []

    def rows() -> Iterable[tuple]:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                m = _match_cedict_line(line)
                if not m:
                    continue
                traditional, simplified, pinyin, definitions = m
                keys.setdefault(simplified)
                yield (simplified, simplified, traditional, pinyin, definitions)
                if traditional != simplified:
                    keys.setdefault(traditional)
                    # 繁体键指向同一词条（term 仍为简体），与旧内存索引一致
                    yield (traditional, simplified, traditional, pinyin, definitions)

    try:
        con.executemany("INSERT OR REPLACE INTO zh VALUES (?, ?, ?, ?, ?)", rows())
    except (OSError, UnicodeDecodeError) as e:
        log.error("构建 CEDICT 索引失败（已收录的部分仍可用）: %s", e)
    words = sorted((w for w in keys if len(w) >= 3), key=len, reverse=True)
    words = words[:_JIEBA_INJECT_LIMIT]
    con.executemany("INSERT INTO jieba_words VALUES (?, ?)", enumerate(words))
    return words


def _fill_en(con: sqlite3.Connection, path: Optional[Path]) -> None:
    if path is None:
        log.warning("配置中未登记 ecdict 路径，英文索引为空")
        return
    if not path.is_file():
        log.warning("ECDICT 文件不存在: %s", path)
        return
    try:
        con.executemany(_UPSERT_EN, _ecdict_rows(path))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        log.error("构建 ECDICT 索引失败（已收录的部分仍可用）: %s", e)


def _write_store(dest: Path, fingerprint: str) -> tuple[int, int]:
    """把两份词典解析写入 dest（新建索引库），返回 (中文词条数, 英文词条数)。"""
    con = sqlite3.connect(dest)
    try:
        con.execute("PRAGMA journal_mode = OFF")
        con.execute("PRAGMA synchronous = OFF")
        con.executescript(_SCHEMA)
        _fill_zh(con, _dict_path("cedict"))
        _fill_en(con, _dict_path("ecdict"))
        n_zh = con.execute("SELECT count(*) FROM zh").fetchone()[0]
        n_en = con.execute("SELECT count(*) FROM en").fetchone()[0]
        con.executemany(
            "INSERT INTO meta VALUES (?, ?)",
            [
                ("fingerprint", fingerprint),
                ("format_version", str(CACHE_FORMAT_VERSION)),
                ("zh_count", str(n_zh)),
                ("en_count", str(n_en)),
                ("built_at", time.strftime("%Y-%m-%d %H:%M:%S")),
            ],
        )
        con.commit()
    finally:
        con.close()
    return n_zh, n_en


def _persist_store(fingerprint: str) -> Path:
    """现场构建索引库并原子落盘；返回本进程实际使用的库路径。"""
    target_dir = cache_dir()
    target = target_dir / CACHE_FILENAME
    tmp = target_dir / f".{CACHE_FILENAME}.{os.getpid()}.tmp"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)  # 不依赖 cache_dir() 的建目录副作用
        n_zh, n_en = _write_store(tmp, fingerprint)
    except (OSError, sqlite3.Error) as e:
        _silent_unlink(tmp)
        # 目标目录不可写（如装在 Program Files 的只读资源目录）：退回临时文件
        log.warning("索引库无法写入 %s（%s），改用临时文件", tmp, e)
        fd, name = tempfile.mkstemp(prefix="dict_index_", suffix=".sqlite")
        os.close(fd)
        tmp = Path(name)
        n_zh, n_en = _write_store(tmp, fingerprint)
    try:
        os.replace(tmp, target)
    except OSError as e:
        # 目标被其他进程占用（Windows 下已打开的文件不能被替换）：本次会话先用临时文件
        log.warning("索引库落盘 %s 失败（%s），本次会话使用临时文件", target, e)
        atexit.register(_silent_unlink, tmp)
        target = tmp
    log.info("词典索引库已构建: zh=%d 条, en=%d 条, %.0f MB -> %s", n_zh, n_en, target.stat().st_size / 1e6, target)
    return target


def _reset_store() -> None:
    """关闭索引库连接并回到未加载状态（重建索引 / 测试用；下次查询自动重新加载）。"""
    global _store_path, _loaded
    _close_con()
    _store_path = None
    _loaded = False


def load_dictionaries() -> None:
    """加载持久化索引（幂等、线程安全）：有效缓存直接打开，否则现场构建并落盘。"""
    global _store_path, _con, _loaded
    if _loaded:
        return
    with _load_lock:
        if _loaded:
            return
        t0 = time.time()
        try:
            fingerprint = _fingerprint()
            for cand in _cache_candidates():
                con = _open_valid(cand, fingerprint)
                if con is not None:
                    _store_path, _con = cand, con
                    log.info("词典索引缓存命中: %s", cand)
                    break
            else:
                log.info("词典索引缓存不存在或已过期，开始构建（约 10 秒，仅此一次）")
                path = _persist_store(fingerprint)
                _store_path, _con = path, _open_ro(path)
        except Exception:
            # 构建失败不应拖垮服务：本次会话词典查询降级为"未收录"，下次启动再试
            log.exception("词典索引加载失败，本次会话词典查询不可用")
            _close_con()
            _store_path = None
        meta = dict(_rows("SELECT k, v FROM meta WHERE k IN ('zh_count', 'en_count')"))
        log.info(
            "词典索引就绪: zh=%s 条, en=%s 条, 耗时 %.2fs",
            meta.get("zh_count", "?"),
            meta.get("en_count", "?"),
            time.time() - t0,
        )
        _inject_jieba_words()
        _loaded = True


def build_index_cache(force: bool = False) -> Optional[Path]:
    """预构建索引库并落盘（供打包脚本用：产物随 backend/data 一起携带，客户端首启免构建）。

    默认仅在无有效缓存时构建；force=True 无条件重建。返回落盘后的路径。
    """
    with _load_lock:
        _reset_store()  # 关闭本进程已打开的连接，避免占用目标文件
        fingerprint = _fingerprint()
        if not force:
            for cand in _cache_candidates():
                con = _open_valid(cand, fingerprint)
                if con is not None:
                    con.close()
                    log.info("词典索引库已存在且有效，跳过构建: %s", cand)
                    return cand
        path = _persist_store(fingerprint)
        log.info("词典索引库已就绪: %s", path)
        return path


def _inject_jieba_words(limit: int = _JIEBA_INJECT_LIMIT) -> None:
    """把索引库中预先选好的中文多字词表注入 jieba 自定义词典，提高整词命中率。

    词表在索引构建期已按"长度降序、取前 N 个"选好并存入 jieba_words 表，
    启动时只做注入（约 0.1 秒），不再依赖内存中的中文索引。
    """
    if not _HAS_JIEBA or _con is None:
        return
    t0 = time.time()
    words = [r[0] for r in _rows(_SQL_JIEBA, (limit,))]
    for w in words:
        jieba.add_word(w, freq=10**6, tag="nz")
    log.info("jieba 自定义词典注入 %d 词，耗时 %.1fs", len(words), time.time() - t0)


def is_chinese(text: str) -> bool:
    return bool(_CJK_RE.search(text))


# ------------------------------------------------------------------
# 候选词提取（多词并行匹配的前置）
# ------------------------------------------------------------------
def extract_terms(text: str) -> list[str]:
    """从输入中提取候选查询词：
    - 中文部分用 jieba 分词（未安装则整段作为一个候选）；
    - 英文部分按非字母数字切分为单词；
    保持出现顺序，去重，去掉纯空白/单字符标点。

    先完成词典索引加载与 jieba 自定义词典注入（幂等），保证首次查询即可整词命中。
    """
    load_dictionaries()
    text = text.strip()
    if not text:
        return []
    terms: list[str] = []
    seen: set[str] = set()

    def _add(t: str) -> None:
        t = t.strip()
        if not t or t in seen:
            return
        seen.add(t)
        terms.append(t)

    if _HAS_JIEBA:
        for tok in jieba.lcut(text):
            tok = tok.strip()
            if not tok:
                continue
            if _CJK_RE.search(tok) and not _LATIN_RE.fullmatch(tok):
                # 纯中文 token（可能含标点粘连，剥掉非 CJK 字符）
                core = "".join(_CJK_RE.findall(tok))
                if core:
                    _add(core)
            else:
                for w in _LATIN_RE.findall(tok):
                    if len(w) > 1 or w.isalpha():
                        _add(w)
    else:
        for w in _LATIN_RE.findall(text):
            _add(w)
        core = "".join(_CJK_RE.findall(text))
        if core:
            _add(core)

    return terms


# ------------------------------------------------------------------
# 查询
# ------------------------------------------------------------------
_PREFIX_LIMIT = 5


def _lookup_zh(term: str) -> Optional[dict]:
    rows = _rows(_SQL_ZH, (term,))
    if not rows:
        return None
    simplified, traditional, pinyin, definitions = rows[0]
    return _cedict_entry(simplified, traditional, pinyin, definitions)


def _prefix_upper_bound(key: str) -> Optional[str]:
    """主键范围扫描的上界：前缀最后一个码点 +1；越过码点空间上限时返回 None（不给建议）。"""
    code = ord(key[-1]) + 1
    if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
        return None
    return key[:-1] + chr(code)


def lookup_term(term: str) -> tuple[list[dict], bool]:
    """查询单个词：先精确命中（全部同形词），否则给出前缀建议。返回 (entries, exact)。"""
    load_dictionaries()
    term = term.strip()
    if not term:
        return [], False
    if is_chinese(term):
        entry = _lookup_zh(term)
        return ([entry], True) if entry else ([], False)
    key = term.lower()
    exact = _rows(_SQL_EN, (key,))
    if exact:
        return [_parse_ecdict_row(dict(zip(_EN_COLUMNS, exact[0])))], True
    # 前缀建议（仅英文；过长前缀没有意义）
    if len(key) >= 2:
        upper = _prefix_upper_bound(key)
        if upper is not None:
            sug = _rows(_SQL_EN_PREFIX, (key, upper, _PREFIX_LIMIT))
            if sug:
                return [_parse_ecdict_row(dict(zip(_EN_COLUMNS, r))) for r in sug], False
    return [], False


def lookup_words(text: str, max_terms: int = 32) -> list[dict]:
    """多词并行查词典：返回结构化词条列表（保持输入中首次出现的顺序，去重）。"""
    terms = extract_terms(text)[:max_terms]
    if not terms:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(terms))) as ex:
        results = list(ex.map(lookup_term, terms))
    out: list[dict] = []
    seen_keys: set[tuple] = set()
    for term, (entries, exact) in zip(terms, results):
        for e in entries:
            key = (e["direction"], e.get("word") or e.get("term"))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            out.append({**e, "_query": term, "_exact": exact})
    return out


# ------------------------------------------------------------------
# 渲染（只显示该显示的字段）
# ------------------------------------------------------------------
def render_entry(entry: dict) -> str:
    """结构化词条 -> 纯文本，仅渲染必要字段。"""
    if entry["direction"] == "en2zh":
        return _render_ecdict(entry)
    return _render_cedict(entry)


def _render_ecdict(e: dict) -> str:
    lines = []
    head = e["word"]
    if e.get("phonetic"):
        head += f"  /{e['phonetic']}/"
    lines.append(head)
    if e.get("pos_list"):
        lines.append("  词性: " + ", ".join(e["pos_list"]))
    for s in e["senses"]:
        if s["zh_raw"]:
            lines.append("  " + s["zh_raw"])
    if e.get("lemma") and e["lemma"].lower() != e["word"].lower():
        lines.append(f"  原型: {e['lemma']}")
    if e.get("exchange"):
        parts = [
            f"{_EXCHANGE_LABELS.get(k, k)}: {v}" for k, v in e["exchange"].items() if v
        ]
        if parts:
            lines.append("  词形: " + " / ".join(parts))
    return "\n".join(lines)


def _render_cedict(e: dict) -> str:
    head = e["term"]
    if e.get("traditional") and e["traditional"] != e["simplified"]:
        head += f"（繁体: {e['traditional']}）"
    if e.get("pinyin"):
        head += f"  [{e['pinyin']}]"
    lines = [head]
    for d in e["definitions"]:
        lines.append("  /" + d + "/")
    return "\n".join(lines)


def render_text(text: str) -> tuple[str, list[dict]]:
    """多词查询并渲染为展示文本，返回 (渲染文本, 结构化条目)。"""
    entries = lookup_words(text)
    if not entries:
        return "", []
    blocks = []
    for e in entries:
        block = render_entry(e)
        if not e["_exact"]:
            block += "\n  （未精确命中，以上为前缀建议）"
        blocks.append(block)
    return "\n\n".join(blocks), entries


def lookup_first_rendered(term: str) -> Optional[str]:
    """单词精确命中时返回渲染文本（供文段翻译的术语提示使用），未命中返回 None。"""
    entries, exact = lookup_term(term)
    if exact and entries:
        return render_entry(entries[0])
    return None
