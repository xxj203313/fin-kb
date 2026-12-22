"""文档解析器：各格式 → 统一元素列表。

元素结构：
    {"kind": "text", "text": str, "section": str, "page": int}
    {"kind": "table", "text": str, "section": str, "page": int}   # text 为 Markdown 表格

ParsedDoc = {"title": str, "date": str, "issuer": str, "elements": [...], "quality": {...}}
"""
import csv
import io
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("fin_kb.parsers")

DATE_CN_RE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
DATE_ISO_RE = re.compile(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})")
YEAR_RE = re.compile(r"(19|20)\d{2}")
HEADING_PATTERNS = [
    re.compile(r"^第[一二三四五六七八九十百零〇]+[节章篇部分]"),
    re.compile(r"^[一二三四五六七八九十]+、"),
    re.compile(r"^（[一二三四五六七八九十]+）"),
    re.compile(r"^\([一二三四五六七八九十]+\)"),
    re.compile(r"^\d+\.\s*\S"),
]
TITLE_KEYWORDS = (
    "年度报告", "半年度报告", "季度报告", "招募说明书", "基金合同", "产品资料概要",
    "风险揭示", "风险提示", "免责声明", "管理办法", "实施细则", "支持计划", "通知",
    "意见", "指引", "办法", "规定", "条例", "问答", "FAQ", "常见问题",
)
ISSUER_RE = re.compile(
    r"([\u4e00-\u9fa5][\u4e00-\u9fa5A-Za-z0-9（）()]{1,39}?(?:股份有限公司|有限责任公司|股份公司|有限公司))"
)
ORG_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,30}?(?:人民政府|办公厅|委员会|管理委员会|监督管理局|管理局|"
    r"财政部|发展改革委|工业和信息化部|人力资源和社会保障部|中国人民银行|证监会|"
    r"基金业协会|交易所))"
)
ORG_REGION_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,12}?(?:省|市|县|区)[\u4e00-\u9fa5]{1,10}?(?:厅|局|部))"
)


# ---------------- 通用工具 ----------------

def _clean_text(s: str) -> str:
    s = s.replace("\u3000", " ").replace("\xa0", " ")
    lines = [ln.strip() for ln in s.splitlines()]
    out: List[str] = []
    for ln in lines:
        if not ln:
            continue
        if out and out[-1] == ln:  # 连续重复行
            continue
        out.append(ln)
    return "\n".join(out)


def _join_paragraph(lines: List[str]) -> str:
    """把 PDF 硬换行合并为自然段：行尾是标点或下一行以序号/标题开头则另起段。"""
    paras: List[str] = []
    cur = ""
    for ln in lines:
        ln = ln.strip()
        if not ln:
            if cur:
                paras.append(cur)
                cur = ""
            continue
        is_heading = any(p.match(ln) for p in HEADING_PATTERNS)
        if cur and (is_heading or cur[-1] in "。；：！？;:!?）)】」”"):
            paras.append(cur)
            cur = ln
        else:
            if cur and re.match(r"^[\u4e00-\u9fa5A-Za-z0-9]", ln) and not re.search(r"[A-Za-z]-$", cur):
                cur += ln
            elif cur:
                cur += ln
            else:
                cur = ln
    if cur:
        paras.append(cur)
    return "\n".join(paras)


def _extract_date(text: str) -> str:
    m = DATE_CN_RE.search(text)
    if m:
        y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y}-{mo:02d}-{d:02d}"
    m = DATE_ISO_RE.search(text)
    if m:
        y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y}-{mo:02d}-{d:02d}"
    m = YEAR_RE.search(text)
    if m:
        return m.group(0)
    return ""


def _extract_issuer(text: str) -> str:
    m = ISSUER_RE.search(text)
    if m:
        return m.group(1).strip()
    m = ORG_RE.search(text)
    if m:
        return m.group(1).strip()
    m = ORG_REGION_RE.search(text)
    if m:
        return m.group(1).strip()
    return ""


def _extract_title(lines: List[str], fallback: str) -> str:
    """从首页文本行中提取标题。"""
    lines = [ln.strip() for ln in lines if ln.strip()]
    if not lines:
        return fallback
    joined = "".join(lines[:30])
    # 年报类：公司名 + 年份 + 年度报告
    for kw in ("年度报告", "半年度报告", "季度报告"):
        if kw in joined:
            year = ""
            ym = re.search(r"(19|20)\d{2}", joined)
            if ym:
                year = ym.group(0)
            company = ""
            m = ISSUER_RE.search(joined)
            if m:
                company = m.group(1)
            if company and year:
                return f"{company} {year} {kw}"
            if year:
                return f"{year} {kw}"
            return kw
    # 政策/基金/风险揭示类：取首个含关键词的行
    for ln in lines[:12]:
        if len(ln) >= 4 and any(k in ln for k in TITLE_KEYWORDS):
            title = ln
            idx = lines.index(ln)
            if idx + 1 < len(lines) and lines[idx + 1].startswith("（") and len(lines[idx + 1]) <= 40:
                title = f"{title}{lines[idx + 1]}"
            return title[:200]
    # 兜底：首个长度合适的非噪声行
    for ln in lines[:8]:
        if 2 <= len(ln) <= 80 and not re.fullmatch(r"[\d\W_]+", ln):
            return ln[:200]
    return fallback


def _table_to_markdown(rows: List[List[Any]]) -> str:
    """二维数组 → Markdown 表格。去除全空列/行。"""
    if not rows:
        return ""
    norm: List[List[str]] = []
    for row in rows:
        cells = []
        for c in row:
            if c is None:
                cells.append("")
            else:
                cells.append(re.sub(r"\s+", " ", str(c)).strip())
        norm.append(cells)
    # 去掉全空行
    norm = [r for r in norm if any(c for c in r)]
    if not norm:
        return ""
    ncols = max(len(r) for r in norm)
    for r in norm:
        r.extend([""] * (ncols - len(r)))
    # 去掉全空列
    keep = [j for j in range(ncols) if any(r[j] for r in norm)]
    if not keep:
        return ""
    norm = [[r[j] for j in keep] for r in norm]
    header = norm[0]
    body = norm[1:]

    def esc(c: str) -> str:
        return c.replace("|", "\\|").replace("\n", " ")

    lines = ["| " + " | ".join(esc(c) for c in header) + " |"]
    lines.append("| " + " | ".join("---" for _ in header) + " |")
    for r in body:
        lines.append("| " + " | ".join(esc(c) for c in r) + " |")
    return "\n".join(lines)


def _empty_doc(title: str = "") -> Dict[str, Any]:
    return {"title": title, "date": "", "issuer": "", "elements": [], "quality": {}}


def _norm_cell(value: Any) -> str:
    return re.sub(r"\s+", "", "" if value is None else str(value))


def _pdf_table_rows(table) -> Optional[List[List[str]]]:
    """按单元格几何位置重建 PDF 表格（合并跨行/跨列的表头、去掉空列）。

    PyMuPDF 的 table.extract() 对多层表头的表格会按物理网格输出大量空单元格
    （例如 18 列中有 12 列为空），Markdown 表格噪音大、不利于检索。
    这里改为：
    - 以文字单元格最多的行作为“数据行”样本，用这些行的单元格边界推出列；
    - 数据行之前的行按水平覆盖范围归入各列并拼接为列名；
    - 数据行按单元格中心点归入对应列。
    重建结果若丢失了原 extract() 的任何文字、表头异常长或结构无法识别，返回 None，
    由调用方回退到原始 extract() 结果。
    """
    try:
        raw_rows = table.extract() or []
        cells_rows = [list(getattr(r, "cells", None) or []) for r in table.rows]
    except Exception:  # noqa: BLE001
        return None
    if not raw_rows or not cells_rows:
        return None

    def cell_text(v: Any) -> str:
        if v is None:
            return ""
        return re.sub(r"[ \t]+", " ", str(v).replace("\r", "")).strip()

    old_rows = [[cell_text(c) for c in (r or [])] for r in raw_rows]
    n = min(len(raw_rows), len(cells_rows))
    raw_rows = raw_rows[:n]
    cells_rows = cells_rows[:n]
    texts = [[cell_text(v) for v in (raw_rows[i] or [])] for i in range(n)]
    if any(len(cells_rows[i]) != len(texts[i]) for i in range(n)):
        return None

    counts = [sum(1 for t in row if _norm_cell(t)) for row in texts]
    max_count = max(counts) if counts else 0
    if max_count == 0:
        return None
    data_idxs = [i for i, c in enumerate(counts) if c == max_count]
    first_data = data_idxs[0]

    xs: List[float] = []
    for i in data_idxs:
        for cb in cells_rows[i]:
            if cb is not None:
                xs.extend([float(cb[0]), float(cb[2])])
    if not xs:
        return None
    xs.sort()
    bounds: List[float] = []
    for x in xs:
        if not bounds or abs(x - bounds[-1]) > 1.5:
            bounds.append(x)
    cols = [(bounds[j], bounds[j + 1]) for j in range(len(bounds) - 1)]
    # 合并过窄的列（表格竖线常形成 5pt 左右的细列）
    merged: List[Tuple[float, float]] = []
    for a, b in cols:
        if merged and (b - a) < 6:
            merged[-1] = (merged[-1][0], b)
        elif merged and (merged[-1][1] - merged[-1][0]) < 6:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    cols = merged
    if not cols:
        return None

    def col_for(cb: Tuple[float, float, float, float], mode: str) -> List[int]:
        x0, x1 = float(cb[0]), float(cb[2])
        cx = (x0 + x1) / 2
        if mode == "body":
            for j, (a, b) in enumerate(cols):
                if a - 0.5 <= cx <= b + 0.5:
                    return [j]
            nearest = min((abs(cx - (a + b) / 2), j) for j, (a, b) in enumerate(cols))
            return [nearest[1]]
        hits: List[int] = []
        for j, (a, b) in enumerate(cols):
            width = max(b - a, 0.1)
            inter = min(x1, b) - max(x0, a)
            if inter > 0 and inter / width >= 0.5:
                hits.append(j)
        return hits or col_for(cb, "body")

    header_parts: List[List[str]] = [[] for _ in cols]
    for i in range(first_data):
        for cb, t in zip(cells_rows[i], texts[i]):
            if cb is None or not _norm_cell(t):
                continue
            for j in col_for(cb, "header"):
                header_parts[j].append(_norm_cell(t))
    if first_data == 0:
        header = [""] * len(cols)
        for cb, t in zip(cells_rows[0], texts[0]):
            if cb is None or not _norm_cell(t):
                continue
            for j in col_for(cb, "body"):
                header[j] += _norm_cell(t)
        body_start = 1
    else:
        header = ["".join(p) for p in header_parts]
        body_start = first_data
    if any(len(h) > 24 for h in header):
        return None

    out_rows: List[List[str]] = []
    for i in range(body_start, n):
        row = [""] * len(cols)
        for cb, t in zip(cells_rows[i], texts[i]):
            if cb is None or not cell_text(t):
                continue
            j = col_for(cb, "body")[0]
            v = re.sub(r"\s*\n\s*", "", t)
            v = re.sub(r"\s+", " ", v).strip()
            row[j] = f"{row[j]} {v}".strip() if row[j] else v
        if any(row):
            out_rows.append(row)
    if not out_rows:
        return None

    new_rows = [header] + out_rows
    # 内容保全校验：原 extract() 中的每段文字都应出现在重建结果中
    old_tokens = [_norm_cell(c) for r in old_rows for c in r if _norm_cell(c)]
    new_joined = "".join(_norm_cell(c) for r in new_rows for c in r)
    if any(tok not in new_joined for tok in old_tokens):
        return None
    return new_rows


def _table_caption(blocks: List[Tuple], table_top: float, max_gap: float = 45.0) -> str:
    """取表格上方最近的、像标题的一行文字作为表名（如“1、利润构成”“按产品分类分析”）。"""
    cands: List[Tuple[float, str]] = []
    for b in blocks:
        text = b[4] or ""
        if not text.strip():
            continue
        gap = table_top - b[3]
        if -2 <= gap <= max_gap:
            cands.append((gap, text))
    cands.sort(key=lambda x: x[0])
    for _, text in cands:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for ln in reversed(lines):
            if not (2 <= len(ln) <= 30):
                continue
            if "单位" in ln or "适用" in ln:
                continue
            if re.fullmatch(r"[\d\W_]+", ln) or ln.endswith("。"):
                continue
            return re.sub(r"\s+", " ", ln)
    return ""


# ---------------- PDF ----------------

def _toc_page_map(doc) -> Dict[int, str]:
    """页码(1起) → 章节路径。基于 TOC 顺序与层级。"""
    toc = doc.get_toc() or []
    if not toc:
        return {}
    entries = [(lvl, (title or "").strip(), int(pg)) for lvl, title, pg in toc if pg and pg > 0]
    if not entries:
        return {}
    n = doc.page_count
    # 每个条目活跃区间：[起始页, 下一个同级或更高级条目起始页 - 1]
    active_ranges: List[Tuple[int, int, str, int]] = []  # start, end, path, level
    stack: List[Tuple[int, str]] = []
    for i, (lvl, title, pg) in enumerate(entries):
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        stack.append((lvl, title))
        # 结束页：后面第一个 level <= lvl 的条目
        end = n
        for j in range(i + 1, len(entries)):
            if entries[j][0] <= lvl:
                end = entries[j][2] - 1
                break
        end = max(end, pg)
        path = "/".join(t for _, t in stack)
        active_ranges.append((pg, end, path, lvl))
    page_map: Dict[int, str] = {}
    for p in range(1, n + 1):
        best = ""
        best_lvl = 0
        for start, end, path, lvl in active_ranges:
            if start <= p <= end and lvl >= best_lvl:
                best = path
                best_lvl = lvl
        if best:
            page_map[p] = best
    return page_map


def _block_in_table(block_rect: Tuple[float, float, float, float], table_rects: List[Tuple[float, float, float, float]]) -> bool:
    bx0, by0, bx1, by1 = block_rect
    b_area = max((bx1 - bx0) * (by1 - by0), 1.0)
    for tx0, ty0, tx1, ty1 in table_rects:
        ix0, iy0 = max(bx0, tx0), max(by0, ty0)
        ix1, iy1 = min(bx1, tx1), min(by1, ty1)
        if ix1 > ix0 and iy1 > iy0:
            inter = (ix1 - ix0) * (iy1 - iy0)
            if inter / b_area > 0.4:
                return True
        cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
        if tx0 <= cx <= tx1 and ty0 <= cy <= ty1:
            return True
    return False


def _pdf_page_images(doc, page, seen: set) -> List[Dict[str, Any]]:
    """提取 PDF 页面中的内嵌位图（过滤过小的图标/线条）。返回 [{"data": bytes, "content_type": str}]。"""
    import hashlib

    out: List[Dict[str, Any]] = []
    try:
        infos = page.get_images(full=True)
    except Exception:  # noqa: BLE001
        return out
    for info in infos:
        xref = info[0]
        try:
            img = doc.extract_image(xref)
        except Exception:  # noqa: BLE001
            continue
        if not img or not img.get("image"):
            continue
        w = int(img.get("width") or 0)
        h = int(img.get("height") or 0)
        data = img["image"]
        if w < 80 or h < 80 or len(data) < 2000:
            continue
        digest = hashlib.sha1(data).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        ext = (img.get("ext") or "png").lower()
        ctype = {
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "png": "image/png",
            "gif": "image/gif",
            "bmp": "image/bmp",
            "webp": "image/webp",
            "tiff": "image/tiff",
        }.get(ext, f"image/{ext}")
        out.append({"data": data, "content_type": ctype})
    return out


def parse_pdf(path: str) -> Dict[str, Any]:
    import pymupdf as fitz  # 延迟导入

    doc = fitz.open(path)
    try:
        if doc.needs_pass:
            raise ValueError("encrypted")
        page_map = _toc_page_map(doc)
        toc_titles = set()
        for lvl, title, pg in doc.get_toc() or []:
            if title:
                toc_titles.add(re.sub(r"\s+", "", title))

        elements: List[Dict[str, Any]] = []
        first_page_lines: List[str] = []
        head_texts: List[str] = []
        seen_images: set = set()

        for pno in range(doc.page_count):
            page = doc[pno]
            page_no = pno + 1
            section = page_map.get(page_no, "")
            h = page.rect.height
            w = page.rect.width
            # 封面页（第 1 页）的图片多为 logo/封面图，不提取，避免图片链接混入正文块干扰检索
            page_images = [] if page_no == 1 else _pdf_page_images(doc, page, seen_images)

            # 1) 表格
            blocks = page.get_text("blocks")
            table_rects: List[Tuple[float, float, float, float]] = []
            try:
                tf = page.find_tables()
                tables = tf.tables
            except Exception as e:  # noqa: BLE001
                logger.debug("page %s find_tables 失败: %s", page_no, e)
                tables = []
            for t in tables:
                try:
                    rows = t.extract()
                except Exception:  # noqa: BLE001
                    continue
                # 优先按单元格几何重建（多层表头合并、去空列）；失败时回退原始 extract()
                rebuilt = _pdf_table_rows(t)
                md = _table_to_markdown(rebuilt if rebuilt else rows)
                if md and md.count("\n") >= 1:
                    caption = _table_caption(blocks, float(t.bbox[1]))
                    table_text = f"{caption}\n{md}" if caption else md
                    elements.append({"kind": "table", "text": table_text, "section": section, "page": page_no})
                    table_rects.append(tuple(t.bbox))

            # 2) 正文块
            page_lines: List[str] = []
            for b in blocks:
                x0, y0, x1, y1, text = b[0], b[1], b[2], b[3], b[4]
                if not text or not text.strip():
                    continue
                # 页眉页脚
                if (y1 > h - 40 or y0 < 32) and len(text.strip()) < 40:
                    continue
                if _block_in_table((x0, y0, x1, y1), table_rects):
                    continue
                t = _clean_text(text)
                if not t:
                    continue
                # 跳过与 TOC 标题完全相同的行（避免重复噪声；封面页除外）
                if page_no > 1 and re.sub(r"\s+", "", t) in toc_titles:
                    continue
                # 跳过纯页码行（如 "1"、"2"，取值不超过总页数，避免误删年份）
                if re.fullmatch(r"\d{1,4}", t) and int(t) <= doc.page_count:
                    continue
                page_lines.extend(t.split("\n"))
            if page_no <= 3:
                head_texts.append("\n".join(page_lines))
            if page_no == 1:
                first_page_lines = page_lines

            if page_lines:
                para_text = _join_paragraph(page_lines)
                if para_text.strip():
                    el = {"kind": "text", "text": para_text, "section": section, "page": page_no}
                    if page_images:
                        el["images"] = page_images
                    elements.append(el)
                    page_images = []
            if page_images:
                elements.append({"kind": "image", "text": "", "section": section, "page": page_no, "images": page_images})

        full_head = "\n".join(head_texts)
        title = _extract_title(first_page_lines, Path(path).stem)
        date = _extract_date(full_head)
        # 发行方：优先从首页（封面）提取，其次从正文前几页提取
        issuer = _extract_issuer("\n".join(first_page_lines))
        if not issuer:
            # 正文首页常见“XX公司（以下简称...）”，限制在前 300 字避免匹配到长句
            issuer = _extract_issuer(full_head[:300])

        # 质量信息
        total_chars = sum(len(el["text"]) for el in elements)
        sample_pages = min(doc.page_count, 10)
        sample_chars = 0
        for pno in range(sample_pages):
            sample_chars += len(doc[pno].get_text().strip())
        avg_per_page = sample_chars / max(sample_pages, 1)
        quality = {
            "total_chars": total_chars,
            "avg_chars_per_page": round(avg_per_page, 1),
            "page_count": doc.page_count,
            "has_toc": bool(doc.get_toc()),
        }
        return {"title": title, "date": date, "issuer": issuer, "elements": elements, "quality": quality}
    finally:
        doc.close()


# ---------------- DOCX ----------------

def _docx_table_md(table) -> str:
    rows = []
    for row in table.rows:
        rows.append([cell.text.strip() for cell in row.cells])
    return _table_to_markdown(rows)


def parse_docx(path: str) -> Dict[str, Any]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(path)
    elements: List[Dict[str, Any]] = []
    stack: List[Tuple[int, str]] = []  # (level, title)
    head_lines: List[str] = []
    cur_lines: List[str] = []
    cur_section = ""
    first_para_texts: List[str] = []

    def flush():
        nonlocal cur_lines
        if cur_lines:
            text = _join_paragraph(cur_lines)
            if text.strip():
                elements.append({"kind": "text", "text": text, "section": cur_section, "page": 0})
            cur_lines = []

    def current_path() -> str:
        return "/".join(t for _, t in stack)

    body = document.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p = Paragraph(child, document)
            text = p.text.strip()
            # 段落内嵌图片（DrawingML a:blip / VML v:imagedata）
            for blip in child.iter():
                btag = blip.tag.split("}")[-1]
                rid = None
                if btag == "blip":
                    rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                elif btag == "imagedata":
                    rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
                if not rid:
                    continue
                try:
                    part = document.part.related_parts.get(rid)
                    if part is None:
                        continue
                    data = part.blob
                    if len(data) < 2000:
                        continue
                    ctype = getattr(part, "content_type", "") or "image/png"
                    flush()
                    elements.append({"kind": "image", "text": "", "section": cur_section, "page": 0, "images": [{"data": data, "content_type": ctype}]})
                except Exception:  # noqa: BLE001
                    continue
            if not text:
                continue
            style = (p.style.name if p.style is not None else "") or ""
            m = re.match(r"Heading\s*(\d+)", style, re.I)
            if m:
                flush()  # 先按旧章节输出已累积段落
                lvl = int(m.group(1))
                while stack and stack[-1][0] >= lvl:
                    stack.pop()
                stack.append((lvl, text))
                cur_section = current_path()
            elif style.lower() == "title":
                if not first_para_texts:
                    first_para_texts.insert(0, text)
            else:
                if len(first_para_texts) < 10:
                    first_para_texts.append(text)
                if any(pat.match(text) for pat in HEADING_PATTERNS) and len(text) <= 40:
                    flush()  # 先按旧章节输出已累积段落
                    lvl = 2
                    while stack and stack[-1][0] >= lvl:
                        stack.pop()
                    stack.append((lvl, text))
                    cur_section = current_path()
                else:
                    cur_lines.append(text)
        elif tag == "tbl":
            flush()
            t = Table(child, document)
            md = _docx_table_md(t)
            if md:
                elements.append({"kind": "table", "text": md, "section": cur_section, "page": 0})
    flush()

    head = "\n".join(first_para_texts[:10])
    title = first_para_texts[0][:200] if first_para_texts else Path(path).stem
    if any(k in head for k in TITLE_KEYWORDS) and first_para_texts:
        title = _extract_title(first_para_texts[:10], Path(path).stem)
    date = _extract_date(head)
    issuer = _extract_issuer(head)
    total_chars = sum(len(el["text"]) for el in elements)
    return {
        "title": title,
        "date": date,
        "issuer": issuer,
        "elements": elements,
        "quality": {"total_chars": total_chars, "avg_chars_per_page": total_chars, "page_count": 0, "has_toc": False},
    }


# ---------------- XLSX / CSV ----------------

def _split_md_table(md: str, max_rows: int = 60) -> List[str]:
    """把 Markdown 表格按行拆成多段，每段重复表头。"""
    lines = md.split("\n")
    if len(lines) <= max_rows + 2:
        return [md]
    header = lines[:2]
    body = lines[2:]
    parts = []
    for i in range(0, len(body), max_rows):
        parts.append("\n".join(header + body[i : i + max_rows]))
    return parts


def parse_xlsx(path: str) -> Dict[str, Any]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    elements: List[Dict[str, Any]] = []
    sheet_names = wb.sheetnames
    for name in sheet_names:
        ws = wb[name]
        rows = []
        for row in ws.iter_rows(values_only=True):
            if row is None:
                continue
            if all(c is None or str(c).strip() == "" for c in row):
                continue
            rows.append(["" if c is None else str(c) for c in row])
        if not rows:
            continue
        md = _table_to_markdown(rows)
        if md:
            for part in _split_md_table(md, max_rows=60):
                elements.append({"kind": "table", "text": part, "section": str(name), "page": 0})
    wb.close()
    total_chars = sum(len(el["text"]) for el in elements)
    title = Path(path).stem
    head = "\n".join(el["text"][:500] for el in elements[:2])
    date = _extract_date(head)
    issuer = _extract_issuer(head)
    return {
        "title": title,
        "date": date,
        "issuer": issuer,
        "elements": elements,
        "quality": {"total_chars": total_chars, "avg_chars_per_page": total_chars, "page_count": 0, "has_toc": False},
    }


def parse_csv(path: str) -> Dict[str, Any]:
    raw = Path(path).read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="ignore")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(c.strip() for c in r)]
    md = _table_to_markdown(rows) if rows else ""
    elements = []
    if md:
        for part in _split_md_table(md, max_rows=60):
            elements.append({"kind": "table", "text": part, "section": "", "page": 0})
    total_chars = sum(len(el["text"]) for el in elements)
    head = md[:500]
    return {
        "title": Path(path).stem,
        "date": _extract_date(head),
        "issuer": _extract_issuer(head),
        "elements": elements,
        "quality": {"total_chars": total_chars, "avg_chars_per_page": total_chars, "page_count": 0, "has_toc": False},
    }


# ---------------- MD / TXT ----------------

def _parse_markdown_text(text: str, is_md: bool) -> List[Dict[str, Any]]:
    elements: List[Dict[str, Any]] = []
    stack: List[Tuple[int, str]] = []
    cur: List[str] = []
    cur_section = ""

    def flush():
        nonlocal cur
        if cur:
            body = "\n".join(cur).strip()
            if body:
                elements.append({"kind": "text", "text": body, "section": cur_section, "page": 0})
            cur = []

    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i]
        # Markdown 表格
        if is_md and ln.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            flush()
            tbl = [ln, lines[i + 1]]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                tbl.append(lines[i])
                i += 1
            elements.append({"kind": "table", "text": "\n".join(tbl), "section": cur_section, "page": 0})
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", ln) if is_md else None
        if m:
            flush()  # 先按旧章节输出已累积段落
            lvl = len(m.group(1))
            title = m.group(2).strip()
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, title))
            cur_section = "/".join(t for _, t in stack)
            i += 1
            continue
        if ln.strip() == "":
            # 空行分段
            if cur:
                cur.append("")
            i += 1
            continue
        cur.append(ln)
        i += 1
    flush()

    # 把以空行分隔的文本块再按段落整理（去掉空行开头的块）
    cleaned: List[Dict[str, Any]] = []
    for el in elements:
        if el["kind"] == "text":
            parts = [p.strip() for p in re.split(r"\n\s*\n", el["text"]) if p.strip()]
            for p in parts:
                cleaned.append({"kind": "text", "text": p, "section": el["section"], "page": 0})
        else:
            cleaned.append(el)
    return cleaned


def parse_md(path: str) -> Dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    elements = _parse_markdown_text(text, is_md=True)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    h1 = next((re.sub(r"^#+\s*", "", ln) for ln in lines if ln.startswith("# ")), "")
    title = h1 or _extract_title(lines[:10], Path(path).stem)
    head = "\n".join(lines[:10])
    total_chars = sum(len(el["text"]) for el in elements)
    return {
        "title": title,
        "date": _extract_date(head),
        "issuer": _extract_issuer(head),
        "elements": elements,
        "quality": {"total_chars": total_chars, "avg_chars_per_page": total_chars, "page_count": 0, "has_toc": False},
    }


def parse_txt(path: str) -> Dict[str, Any]:
    raw = Path(path).read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="ignore")
    # TXT：按空行分段，识别标题行
    elements: List[Dict[str, Any]] = []
    cur_section = ""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if p.strip()]
    for p in paras:
        lines = [ln.strip() for ln in p.split("\n") if ln.strip()]
        if len(lines) == 1 and len(lines[0]) <= 40 and any(pat.match(lines[0]) for pat in HEADING_PATTERNS):
            cur_section = lines[0]
            continue
        if len(lines) == 1 and len(lines[0]) <= 40 and re.match(r"^(Q|问)[:：]", lines[0]):
            elements.append({"kind": "text", "text": lines[0], "section": cur_section, "page": 0})
            continue
        body = _join_paragraph(lines)
        if body.strip():
            elements.append({"kind": "text", "text": body, "section": cur_section, "page": 0})
    lines_all = [ln.strip() for ln in text.splitlines() if ln.strip()]
    title = _extract_title(lines_all[:10], Path(path).stem)
    head = "\n".join(lines_all[:10])
    total_chars = sum(len(el["text"]) for el in elements)
    return {
        "title": title,
        "date": _extract_date(head),
        "issuer": _extract_issuer(head),
        "elements": elements,
        "quality": {"total_chars": total_chars, "avg_chars_per_page": total_chars, "page_count": 0, "has_toc": False},
    }


# ---------------- HTML ----------------

def parse_html(path: str) -> Dict[str, Any]:
    from bs4 import BeautifulSoup

    raw = Path(path).read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="ignore")
    soup = BeautifulSoup(text, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header"]):
        tag.decompose()

    elements: List[Dict[str, Any]] = []
    stack: List[Tuple[int, str]] = []
    cur_section = ""

    def handle_table(tbl) -> None:
        rows = []
        for tr in tbl.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            rows.append([c.get_text(" ", strip=True) for c in cells])
        md = _table_to_markdown(rows)
        if md:
            elements.append({"kind": "table", "text": md, "section": cur_section, "page": 0})

    body = soup.body or soup
    for el in body.find_all(["h1", "h2", "h3", "h4", "p", "li", "table", "img"]):
        if el.name == "table":
            # 避免嵌套表重复
            if el.find_parent("table") is None:
                handle_table(el)
            continue
        if el.name == "img":
            src = (el.get("src") or "").strip()
            if src.startswith("data:image/"):
                try:
                    header, b64 = src.split(",", 1)
                    import base64
                    data = base64.b64decode(b64)
                    ctype = header[5:].split(";")[0] or "image/png"
                    if len(data) >= 2000:
                        elements.append({"kind": "image", "text": "", "section": cur_section, "page": 0, "images": [{"data": data, "content_type": ctype}]})
                except Exception:  # noqa: BLE001
                    pass
            continue
        if el.find_parent("table") is not None:
            continue
        txt = el.get_text(" ", strip=True)
        if not txt:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            lvl = int(el.name[1])
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, txt))
            cur_section = "/".join(t for _, t in stack)
        else:
            elements.append({"kind": "text", "text": txt, "section": cur_section, "page": 0})

    title_tag = soup.find("title")
    h1 = soup.find("h1")
    title = (h1.get_text(strip=True) if h1 else "") or (title_tag.get_text(strip=True) if title_tag else "") or Path(path).stem
    head = "\n".join(el["text"] for el in elements[:10])
    total_chars = sum(len(el["text"]) for el in elements)
    return {
        "title": title[:200],
        "date": _extract_date(head + "\n" + title),
        "issuer": _extract_issuer(head),
        "elements": elements,
        "quality": {"total_chars": total_chars, "avg_chars_per_page": total_chars, "page_count": 0, "has_toc": False},
    }


# ---------------- 分发 ----------------

PARSERS = {
    ".pdf": parse_pdf,
    ".docx": parse_docx,
    ".xlsx": parse_xlsx,
    ".csv": parse_csv,
    ".md": parse_md,
    ".txt": parse_txt,
    ".html": parse_html,
    ".htm": parse_html,
}


def parse_file(path: str) -> Dict[str, Any]:
    ext = Path(path).suffix.lower()
    parser = PARSERS.get(ext)
    if parser is None:
        raise ValueError(f"不支持的文件格式：{ext}")
    return parser(path)
