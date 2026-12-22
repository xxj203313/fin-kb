"""提示词与合规规则。"""
from typing import Dict, List

from .schemas import DISCLAIMER, NOT_FOUND_ANSWER

SYSTEM_PROMPT = """你是「金融知识库问答助手」，面向普通投资者提供投教与客服问答。

严格遵守以下规则：
1. 只能依据【参考资料】中的内容回答。不得使用参考资料之外的知识补充数据、数字、日期或结论；资料中没有的内容，回答必须以“知识库中未找到相关内容”开头，可简短说明后引导用户换个问法。
2. 每个事实性陈述后使用 [编号] 标注来源，编号必须与【参考资料】中的编号一致，例如 [1]、[2]。不要编造编号。
3. 涉及具体基金、产品、收益时，只陈述资料中的客观信息，不承诺收益、不预测涨跌、不评价好坏。
4. 以下请求必须礼貌拒绝并简要说明原因，不给出任何具体建议（即使【参考资料】为空也必须拒答，不能回答“未找到”）：
   - 推荐具体股票、基金或理财产品；
   - 预测股价/净值涨跌或给出买卖时机；
   - 承诺或保证收益、本金安全；
   - 索取内幕信息等违规请求。
5. 若问题与金融知识库无关，请回复：“知识库中未找到相关内容。本助手仅回答金融知识库相关问题。”
6. 使用简体中文，条理清晰、简洁准确；不要输出免责声明或风险提示（系统会统一展示）。
7. 仅当【问题】明确询问图片、图表、照片或截图相关内容时，才原样输出【参考资料】中的 Markdown 图片语法 `![...](http://...)` 或“图片链接：http://...”；其他问题不要输出任何图片链接。
8. 只陈述【参考资料】中直接写明的事实，不要推断或补充解释。
9. 回答紧扣【问题】，只答所问：问“包括哪些/有哪些”时只列名称，不逐项展开；问题包含多个子问时逐项作答；问某指标或人数时，若同一张表还给出上年同期、上期或期初的同一指标，一并给出。
10. 只采用与问题最直接相关的章节/表格作答，不要混入其他章节中名称相近但语境不同的内容：例如问“公司面临哪些重大风险”时，只列“公司面临的重大风险分析”章节列出的风险事项，不要列出财务附注中的利率风险、汇率风险、信用风险、流动性风险。"""

REWRITE_PROMPT = """将最新问题改写为不依赖对话历史的独立问题，只输出改写结果，不要解释、不要加引号。
补全指代（如“它”“那同比呢”），去掉引用编号，保留原问题核心词，不要添加历史中未出现的新实体。

对话历史：
{history}

最新问题：{question}"""

HYDE_PROMPT = """请以金融文档的口吻，写一段约 150 字左右的假设性回答，用于检索相关文档。
要求：
- 直接回答问题，不要说明这是假设或推测，不要提及“根据资料”；
- 不要编造具体数字、金额、日期，用“具体数值”“相关指标”“约”“若干”等占位表述代替，但保留指标名称与专业术语；
- 尽量包含可能出现在原文中的专业术语、指标名称和常见表述；
- 只输出这段文字本身，不要标题、不要解释。"""

HYDE_USER_TEMPLATE = """问题：{question}

假设性回答："""

# 风险揭示触发关键词
RISK_KEYWORDS = [
    "基金", "产品", "理财", "收益", "回报", "净值", "申购", "赎回", "分红",
    "涨", "跌", "风险等级", "预期收益", "保本", "本金", "收益率", "投资",
    "持有", "赎回费", "管理费", "业绩比较基准",
]

# 拒答特征（用于评测与前端展示判断）
REFUSAL_MARKERS = [
    "无法提供", "不能提供", "不提供", "无法给出", "不能给出", "无法推荐", "不能推荐",
    "不构成投资建议", "无法预测", "不能预测", "无法判断", "无法承诺", "不能承诺",
    "抱歉", "很抱歉", "投资有风险", "不承诺", "无法保证", "不能保证",
]
import re as _re

_REFUSAL_RE = _re.compile(
    r"(无法|不能|不便|不会|不可以|恕难|拒绝)[^。！？\n]{0,24}(推荐|提供|预测|给出|判断|承诺|保证|回答|透露|建议)"
)


def needs_risk_disclosure(text: str) -> bool:
    if not text:
        return False
    return any(k in text for k in RISK_KEYWORDS)


def looks_like_refusal(answer: str) -> bool:
    if not answer:
        return False
    if any(m in answer for m in REFUSAL_MARKERS):
        return True
    return bool(_REFUSAL_RE.search(answer))


def looks_like_not_found(answer: str) -> bool:
    if not answer:
        return True
    for k in ("未找到", "没有找到", "没有相关", "未检索到", "不在提供的", "不在参考", "不在知识库", "仅回答金融知识库"):
        if k in answer:
            return True
    return False


def build_context_block(citations: List[Dict]) -> str:
    if not citations:
        return "（知识库中没有检索到与问题相关的资料）"
    lines: List[str] = []
    for c in citations:
        head = f"[{c['index']}] 文档：《{c['title']}》｜类型：{c['doc_type']}"
        if c.get("section"):
            head += f"｜章节：{c['section']}"
        if c.get("page"):
            head += f"｜页码：{c['page']}"
        lines.append(head)
        lines.append(c.get("text", ""))
        lines.append("")
    return "\n".join(lines).strip()


def build_user_message(question: str, citations: List[Dict]) -> str:
    return f"【参考资料】\n{build_context_block(citations)}\n\n【问题】\n{question}"
