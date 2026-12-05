"""请求/响应模型。"""
from pydantic import BaseModel, Field


class TranslateRequest(BaseModel):
    text: str = Field(..., description="待翻译文本")
    domain: str = Field(default="", description="领域名（可空）")
    direction: str = Field(default="auto", description="auto / zh2en / en2zh")
    src_lang: str = Field(default="", description="任意语种通道：源语种名")
    dst_lang: str = Field(default="", description="任意语种通道：目标语种名")
    term_mode: str = Field(default="", description="字词模式：exact=仅精确匹配 / exact_vector=精确+向量兜底（空取配置默认）")


class TranslateResponse(BaseModel):
    result: str
    direction: str
    chunks: int
    terms: list[str] = Field(default_factory=list, description="字词翻译时的检索结果（词典原始条目）")
    warnings: list[str] = Field(default_factory=list, description="Markdown 译文的排版校验警告")


class DictLookupRequest(BaseModel):
    text: str = Field(..., description="待查词（支持中英文混输，自动分词多词并行查询）")
    direction: str = Field(default="auto", description="auto / zh2en / en2zh（影响未命中时的向量兜底）")
    term_mode: str = Field(default="", description="exact=仅精确匹配 / exact_vector=精确+向量兜底（空取配置默认）")


class DictLookupResponse(BaseModel):
    rendered: str = Field(default="", description="多词渲染后的完整展示文本")
    terms: list[str] = Field(default_factory=list, description="逐条渲染的词典条目")
    entries: list[dict] = Field(default_factory=list, description="结构化词条（规则解析结果）")


class FileTranslateItem(BaseModel):
    """单个文件的翻译结果。"""
    filename: str
    status: str = Field(..., description="ok / error")
    saved_as: str = Field(default="", description="译文保存的绝对路径")
    chunks: int = 0
    warnings: list[str] = Field(default_factory=list)
    detail: str = Field(default="", description="失败原因")


class FileTranslateResponse(BaseModel):
    results: list[FileTranslateItem]
