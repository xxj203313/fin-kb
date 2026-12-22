"""请求/响应模型与常量。"""
from typing import List, Optional

from pydantic import BaseModel, Field

DOC_TYPES = ["年报", "基金", "政策", "用户FAQ", "风险揭示"]
SUPPORTED_EXTENSIONS = [".pdf", ".docx", ".xlsx", ".csv", ".md", ".txt", ".html", ".htm"]

DISCLAIMER = "⚠️ 以上内容仅供参考，不构成投资建议。投资有风险，决策需谨慎。"

NOT_FOUND_ANSWER = (
    "知识库中未找到相关内容。您可以尝试换个问法，或由管理员导入更多资料后再提问。"
)

FORMAT_RULES = [
    "支持格式：PDF、DOCX、XLSX、CSV、Markdown（.md）、TXT、HTML",
    "PDF 必须是文字型（文字可选中）；扫描件 / 图片型 PDF 无法提取文字，会被拒绝",
    "不支持：图片、加密 PDF、旧版 .doc、PPT、压缩包、可执行文件",
    "单个文件不超过 50MB",
    "上传时必须选择文档类型：年报 / 基金 / 政策 / 用户FAQ / 风险揭示",
    "内容须为金融相关资料，文字清晰可读，一份文档一个主题",
    "建议在文档首页包含标题、日期、发行机构，便于自动提取与按日期过滤",
    "风险揭示文档请保留完整条款原文，命中产品/基金类问题时系统会检索并展示",
    "FAQ 建议一问一答：问题以 Q: 或 问： 开头，答案以 A: 或 答： 开头，条目间空行分隔",
]


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    conversation_id: Optional[str] = None
    doc_types: Optional[List[str]] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    issuer: Optional[str] = None


class Citation(BaseModel):
    index: int
    doc_id: str
    title: str
    doc_type: str
    section: str = ""
    page: int = 0
    snippet: str = ""


class RiskItem(BaseModel):
    doc_id: str
    title: str
    section: str = ""
    page: int = 0
    snippet: str = ""
