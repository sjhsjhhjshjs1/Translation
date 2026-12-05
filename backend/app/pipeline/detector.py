"""方向判定与模式（字词 / 文段）检测。"""
import re

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def is_chinese(text: str) -> bool:
    return bool(_CJK_RE.search(text))


def detect_language(text: str) -> str:
    """返回 "zh" 或 "en"（中英混排按占比判定）。"""
    text = text.strip()
    if not text:
        return "en"
    total = len(text)
    chinese = len(_CJK_RE.findall(text))
    english = len(re.findall(r"[a-zA-Z]", text))
    if total > 0 and chinese / total >= 0.3:
        return "zh"
    if total > 0 and english / total >= 0.4:
        return "en"
    if " " in text and english > 0:
        return "en"
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            return "zh"
        if ch.isalpha():
            return "en"
    return "en"


def detect_mode(text: str) -> str:
    """"word"（字词查询）或 "paragraph"（文段翻译）。"""
    text = text.strip()
    if any(p in text for p in "。？！，；.?!,;"):
        return "paragraph"
    if re.search(r"[a-zA-Z]", text):
        return "paragraph" if len(text.split()) >= 3 else "word"
    if _CJK_RE.search(text):
        return "paragraph" if len(_CJK_RE.findall(text)) >= 5 else "word"
    return "paragraph"


def resolve_direction(text: str, direction: str | None) -> str:
    """方向：手动覆盖优先（zh2en / en2zh / auto），否则自动判定。"""
    if direction in ("zh2en", "en2zh"):
        return direction
    return "zh2en" if detect_language(text) == "zh" else "en2zh"


def pair_label(direction: str) -> tuple[str, str]:
    """direction -> (源语种名, 目标语种名)，用于提示词。"""
    return ("中文", "English") if direction == "zh2en" else ("English", "中文")
