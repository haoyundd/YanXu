"""解析科研材料并提供确定性的证据检索，不调用模型或外部接口。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import zipfile
from collections import Counter
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from xml.etree import ElementTree


SUPPORTED_SUFFIXES = {".docx", ".pdf", ".xlsx"}
IGNORED_DIRS = {".git", ".cache", "cache", "__pycache__", "node_modules", ".venv", "venv"}
WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def _file_hash(path: Path) -> str:
    """分块计算文件哈希，避免一次载入大文件。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_identity(relative_path: str, content_sha256: str) -> str:
    """以材料相对路径和内容哈希生成身份，区分内容相同的独立副本。"""
    # 内容哈希仍单独保存在 sha256 字段；证据身份同时绑定实际材料路径。
    normalized_path = relative_path.replace("\\", "/")
    payload = f"{normalized_path}\0{content_sha256}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def _block(source_id: str, stable_id: str, location: str, text: str, locator: dict) -> dict:
    """生成与原文位置绑定的证据块；同一文件重复解析保持标识稳定。"""
    return {"block_id": f"{source_id}:{stable_id}", "location": location,
            "text": text, "locator": locator}


def _xml_text(element: Any) -> str:
    """提取 OOXML 中的文本、制表符和换行，保留基本阅读顺序。"""
    parts = []
    for child in element.iter():
        local_name = child.tag.rsplit("}", 1)[-1]
        if local_name == "t" and child.text:
            parts.append(child.text)
        elif local_name == "tab":
            parts.append("\t")
        elif local_name in {"br", "cr"}:
            parts.append("\n")
    return "".join(parts)


def _markdown_cells(text: str) -> list[str]:
    """识别常见 Markdown 表格行，不把普通单个竖线误认为表格。"""
    stripped = text.strip()
    if stripped.count("|") < 2:
        return []
    return [cell.strip() for cell in stripped.strip("|").split("|")]


def _markdown_separator(cells: list[str]) -> bool:
    """识别 Markdown 表头分隔行。"""
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def _heading_level(paragraph: Any) -> int | None:
    """只读取 Word 实际大纲属性或标题样式，不凭正文文字猜标题。"""
    styles, current, seen = [], paragraph.style, set()
    while current is not None and current.style_id not in seen:
        seen.add(current.style_id)
        styles.append(current)
        current = current.base_style
    for element in [paragraph._p] + [style.element for style in styles]:
        values = element.xpath("./w:pPr/w:outlineLvl")
        if values:
            value = values[0].get(f"{{{WORD_NS['w']}}}val")
            if value is not None and value.isdigit():
                # 9 表示正文，显式正文属性优先于继承标题。
                return int(value) + 1 if int(value) < 9 else None
    for style in styles:
        match = re.fullmatch(r"(?:Heading|标题)\s*([1-9])", style.name or "", re.I)
        if match:
            return int(match.group(1))
    return None


def _section_metadata(block: dict, sections: list[dict]) -> None:
    """只附加导航元数据，保持既有原文、定位及 block_id 不变。"""
    block["section_path"] = [section["title"] for section in sections]
    block["section_ids"] = [section["node_id"] for section in sections]
    block["heading_parent_id"] = sections[-1]["node_id"] if sections else None


def _parse_docx(path: Path, source_id: str) -> tuple[list[dict], list[dict]]:
    """按原文顺序解析段落、真实表格、文本表格、文本框与脚注。"""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(path)
    blocks, limitations = [], []
    paragraph_index, table_index = 0, 0
    markdown_header: list[str] = []
    sections: list[dict] = []
    # 按底层文档顺序遍历，避免先读全部段落、再读全部表格而丢失相邻语境。
    elements = list(document.element.body)
    for body_index, element in enumerate(elements):
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "p":
            # 空段落也计数，引用位置不因过滤空白而发生偏移。
            paragraph_index += 1
            paragraph = Paragraph(element, document)
            raw_text = paragraph.text
            lines = raw_text.splitlines() or [raw_text]
            cells = _markdown_cells(lines[0])
            next_cells = []
            if body_index + 1 < len(elements) and elements[body_index + 1].tag.endswith("}p"):
                next_cells = _markdown_cells(Paragraph(elements[body_index + 1], document).text)
            # 同一 Word 段落也可能通过软换行保存整张 Markdown 表格。
            if len(lines) > 1 and _markdown_separator(_markdown_cells(lines[1])):
                next_cells = _markdown_cells(lines[1])
            if cells and _markdown_separator(next_cells):
                markdown_header = cells
            elif not cells:
                markdown_header = []
            contextual_text = raw_text
            locator = {"kind": "paragraph", "paragraph": paragraph_index}
            if cells and markdown_header:
                contextual_text = f"表头：{' | '.join(markdown_header)}\n原文：{raw_text}"
                locator["markdown_header"] = markdown_header.copy()
            blocks.append(_block(source_id, f"p{paragraph_index}", f"第{paragraph_index}段",
                                 contextual_text, locator))
            block = blocks[-1]
            block["paragraph_style"] = paragraph.style.name if paragraph.style is not None else None
            level = _heading_level(paragraph)
            if level is not None:
                while sections and sections[-1]["level"] >= level:
                    sections.pop()
                parent_id = sections[-1]["node_id"] if sections else None
                block["heading_level"] = level
                sections.append({"node_id": block["block_id"], "title": raw_text, "level": level})
                _section_metadata(block, sections)
                block["heading_parent_id"] = parent_id
            else:
                _section_metadata(block, sections)
            # 文本框通常不出现在 python-docx 的 paragraph.text 中，单独保留其内容。
            for box_index, textbox in enumerate(element.xpath(".//w:txbxContent"), 1):
                box_text = "\n".join(_xml_text(part) for part in textbox.iter(f"{{{WORD_NS['w']}}}p"))
                blocks.append(_block(source_id, f"p{paragraph_index}box{box_index}",
                                     f"第{paragraph_index}段文本框{box_index}", box_text,
                                     {"kind": "textbox", "paragraph": paragraph_index, "textbox": box_index}))
                _section_metadata(blocks[-1], sections)
        elif tag == "tbl":
            table_index += 1
            markdown_header = []
            table = Table(element, document)
            headers = [cell.text for cell in table.rows[0].cells] if table.rows else []
            for row_index, row in enumerate(table.rows, 1):
                values = [cell.text for cell in row.cells]
                text = f"表头：{' | '.join(headers)}\n" + " | ".join(
                    f"第{column}列（{headers[column - 1] if column <= len(headers) else ''}）：{value}"
                    for column, value in enumerate(values, 1))
                blocks.append(_block(source_id, f"t{table_index}r{row_index}",
                                     f"第{table_index}表第{row_index}行", text,
                                     {"kind": "table_row", "table": table_index,
                                      "row": row_index, "headers": headers, "cells": values}))
                _section_metadata(blocks[-1], sections)
            if element.xpath(".//w:txbxContent"):
                limitations.append({"code": "table_textboxes_not_extracted", "location": f"第{table_index}表",
                                    "detail": "表格中含文本框，其文字需回查原文件。"})
            if len(element.xpath(".//w:tbl")):
                limitations.append({"code": "nested_tables_not_extracted", "location": f"第{table_index}表",
                                    "detail": "表格中含嵌套表格，其单元格需回查原文件。"})
    # 脚注、尾注和页眉页脚来自独立 XML 部件，不依赖 Word 分页器。
    with zipfile.ZipFile(path) as package:
        parts = sorted(name for name in package.namelist() if re.fullmatch(
            r"word/(?:footnotes|endnotes|header\d+|footer\d+)\.xml", name))
        for part_name in parts:
            root = ElementTree.fromstring(package.read(part_name))
            kind = Path(part_name).stem
            if kind in {"footnotes", "endnotes"}:
                label = "脚注" if kind == "footnotes" else "尾注"
                note_tag = "footnote" if kind == "footnotes" else "endnote"
                for note in root.findall(f"w:{note_tag}", WORD_NS):
                    note_id = note.get(f"{{{WORD_NS['w']}}}id", "")
                    if note.get(f"{{{WORD_NS['w']}}}type") in {"separator", "continuationSeparator"}:
                        continue
                    text = "\n".join(_xml_text(item) for item in note.findall("w:p", WORD_NS))
                    blocks.append(_block(source_id, f"{kind}{note_id}", f"{label}{note_id}", text,
                                         {"kind": kind, "note_id": note_id, "part": part_name}))
            else:
                blocks.append(_block(source_id, kind, f"{kind}部件", _xml_text(root),
                                     {"kind": "header_footer", "part": part_name}))
        main_xml = package.read("word/document.xml")
        if b"<w:altChunk" in main_xml:
            limitations.append({"code": "unsupported_embedded_content", "detail": "嵌入外部文档块未解析，需人工回查。"})
        if any(name.startswith("word/media/") for name in package.namelist()):
            limitations.append({"code": "images_not_ocr", "detail": "文档含图片；图片内文字、图表未经过 OCR。"})
    return blocks, limitations


def _cell_text(value: Any) -> str:
    """将 Excel 值转换为可读文本，保留日期、布尔值和数值精度。"""
    if value is None:
        return ""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)


def _parse_xlsx(path: Path, source_id: str) -> tuple[list[dict], list[dict]]:
    """同时读取公式与缓存，将每一行绑定到表头及准确单元格。"""
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    # 解析器不执行Excel公式；双读仅保留表达式及文件自带缓存，并明确缺失缓存。
    formulas = load_workbook(path, data_only=False, read_only=False)
    cached = load_workbook(path, data_only=True, read_only=False)
    blocks, limitations = [], []
    try:
        for sheet_index, sheet in enumerate(formulas.worksheets, 1):
            cache_sheet = cached[sheet.title]
            rows = list(sheet.iter_rows())
            nonempty = [row for row in rows if any(cell.value is not None for cell in row)]
            # 表头常在标题下方：选择前 25 行中接近最宽行、以文本为主的最早行。
            candidates = nonempty[:25]
            maximum_width = max((sum(cell.value is not None for cell in row) for row in candidates), default=0)
            header_row = next((row for row in candidates
                               if sum(cell.value is not None for cell in row) >= max(1, maximum_width * .6)
                               and sum(isinstance(cell.value, str) and cell.data_type != "f" for cell in row)
                               >= sum(cell.value is not None for cell in row) * .5), nonempty[0] if nonempty else [])
            # 表头是启发式识别结果；同时保留真实行号与单元格，允许回查并纠正误判。
            headers = {cell.column: _cell_text(cell.value) for cell in header_row if cell.value is not None}
            header_number = header_row[0].row if header_row else None
            merges = list(sheet.merged_cells.ranges)
            for row in nonempty:
                rendered, cell_details = [], []
                for cell in row:
                    if cell.value is None:
                        continue
                    column_name = headers.get(cell.column, f"列{get_column_letter(cell.column)}")
                    entry = {"coordinate": cell.coordinate, "header": column_name,
                             "value": _cell_text(cell.value), "number_format": cell.number_format}
                    displayed = entry["value"]
                    # 百分比显示保留底层原值，避免 0.75 在百分比列被误读成 0.75%。
                    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool) and "%" in cell.number_format:
                        displayed = f"{cell.value * 100:g}%（底层值={entry['value']}）"
                    if cell.data_type == "f":
                        cache_value = cache_sheet[cell.coordinate].value
                        entry["formula"] = cell.value
                        entry["cached_value"] = cache_value if isinstance(cache_value, (str, int, float, bool, type(None))) else _cell_text(cache_value)
                        displayed = f"公式{cell.value}；缓存={_cell_text(cache_value) if cache_value is not None else '未提供，需重算'}"
                        if cache_value is None:
                            limitations.append({"code": "formula_cache_missing", "location": f"{sheet.title}!{cell.coordinate}",
                                                "detail": "保留了公式，但未提供缓存结果；不能把空缓存当零。"})
                    merge = next((str(item) for item in merges if cell.coordinate in item), None)
                    if merge:
                        entry["merged_range"] = merge
                        displayed += f"（合并区域{merge}）"
                    rendered.append(f"{cell.coordinate}（{column_name}）={displayed}")
                    cell_details.append(entry)
                row_number = row[0].row
                header_context = " | ".join(f"{get_column_letter(col)}：{value}" for col, value in headers.items())
                blocks.append(_block(source_id, f"s{sheet_index}r{row_number}",
                                     f"工作表“{sheet.title}”第{row_number}行", f"表头：{header_context}\n" + " | ".join(rendered),
                                     {"kind": "sheet_row", "sheet": sheet.title, "row": row_number,
                                      "header_row": header_number, "cells": cell_details}))
            if getattr(sheet, "_images", None):
                limitations.append({"code": "images_not_ocr", "location": sheet.title, "detail": "工作表内图片未经过 OCR。"})
            if getattr(sheet, "_charts", None):
                limitations.append({"code": "charts_not_rendered", "location": sheet.title, "detail": "已保留单元格，图表展示需回查原文件。"})
    finally:
        formulas.close()
        cached.close()
    return blocks, limitations


def _parse_pdf(path: Path, source_id: str) -> tuple[list[dict], list[dict]]:
    """逐页保留 PDF 文本；文字不足时明确要求 OCR，不伪造解析成功。"""
    import pdfplumber

    blocks, limitations = [], []
    bookmarks = _pdf_bookmarks(path, source_id)
    with pdfplumber.open(path) as document:
        for page_number, page in enumerate(document.pages, 1):
            # 使用 PDF 内容流的文字顺序，防止双栏正文被按同一纵坐标逐行交错。
            # 表格继续从原页几何结构单独提取，页级证据标识和原件摘要保持稳定。
            text = page.extract_text(layout=False, use_text_flow=True) or ""
            nonspace_length = len(re.sub(r"\s", "", text))
            # 文本长度只能提示可疑扫描页，不能证明解析完整；不会自动虚构OCR结果。
            needs_ocr = nonspace_length < 20
            # 页面表格保留每个单元格及表头，原始逐页文本同时保留。
            tables = []
            for table_index, rows in enumerate(page.extract_tables(), 1):
                tables.append({"table": table_index, "headers": rows[0] if rows else [], "rows": rows})
            blocks.append(_block(source_id, f"page{page_number}", f"第{page_number}页", text,
                                 {"kind": "pdf_page", "page": page_number, "tables": tables,
                                  "needs_ocr": needs_ocr, "text_order": "content_stream"}))
            active = [entry for entry in bookmarks if entry["page"] <= page_number]
            if active:
                last = active[-1]
                chain = {entry["node_id"]: entry for entry in bookmarks}
                sections = [last]
                while sections[0].get("parent_id") in chain:
                    sections.insert(0, chain[sections[0]["parent_id"]])
                _section_metadata(blocks[-1], sections)
                blocks[-1]["locator"]["section_precision"] = "page"
            if needs_ocr:
                limitations.append({"code": "needs_ocr", "location": f"第{page_number}页",
                                    "detail": "可提取文字少于 20 个非空白字符，可能为扫描页或空白页，需检查。"})
    # 书签挂在首个块上作为来源结构信息；页级块与既有证据标识保持不变。
    if blocks and bookmarks:
        blocks[0]["document_sections"] = bookmarks
    return blocks, limitations


def _pdf_bookmarks(path: Path, source_id: str) -> list[dict]:
    """读取 PDF 真正书签；组件缺失或书签不可解析时回退逐页导航。"""
    try:
        import pypdfium2
        document = pypdfium2.PdfDocument(path)
        try:
            sections, stack = [], []
            for index, bookmark in enumerate(document.get_toc(), 1):
                # 兼容 pypdfium2 的轻量记录与 PdfBookmark 对象两种公开接口。
                if hasattr(bookmark, "get_dest"):
                    destination = bookmark.get_dest()
                    page_index = destination.get_index() if destination is not None else None
                    title = bookmark.get_title()
                else:
                    page_index, title = bookmark.page_index, bookmark.title
                if page_index is None or not 0 <= page_index < len(document):
                    continue
                level = int(bookmark.level) + 1
                while stack and stack[-1]["level"] >= level:
                    stack.pop()
                entry = {"node_id": f"{source_id}:bookmark{index}", "title": title,
                         "page": page_index + 1, "level": level,
                         "parent_id": stack[-1]["node_id"] if stack else None,
                         "origin": "pdf_bookmark"}
                sections.append(entry)
                stack.append(entry)
            # 异常乱序目标不能可靠映射章节范围，诚实回退页级目录。
            return sections if [item["page"] for item in sections] == sorted(item["page"] for item in sections) else []
        finally:
            document.close()
    except Exception:
        return []


def _material_paths(root: Path) -> list[Path]:
    """只枚举输入目录内指定材料格式，跳过隐藏、缓存目录及符号链接。"""
    paths = []
    for directory, subdirs, filenames in os.walk(root, followlinks=False):
        subdirs[:] = sorted(name for name in subdirs if not name.startswith(".")
                            and name.casefold() not in IGNORED_DIRS
                            and not (Path(directory) / name).is_symlink())
        for filename in filenames:
            path = Path(directory) / filename
            if filename.startswith(".") or path.suffix.lower() not in SUPPORTED_SUFFIXES or path.is_symlink():
                continue
            if not path.resolve().is_relative_to(root):
                continue
            paths.append(path)
    return sorted(paths, key=lambda item: item.relative_to(root).as_posix().casefold())


def ingest_materials(input_dir: str, output_path: str,
                     requirements_names: list[str] | None = None) -> dict:
    """解析目录内材料并原子写出语料 JSON；需求文件角色仅由参数决定。"""
    root = Path(input_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"材料目录不存在：{root}")
    output = Path(output_path).resolve()
    if output.suffix.lower() != ".json":
        raise ValueError("语料输出必须使用 .json 后缀，防止覆盖原始材料。")
    requirement_set = {name.replace("\\", "/").casefold() for name in requirements_names or []}
    corpus = {"schema_version": "1.0", "input_dir": str(root), "sources": [], "limitations": []}
    parsers = {".docx": _parse_docx, ".xlsx": _parse_xlsx, ".pdf": _parse_pdf}
    material_paths = _material_paths(root)
    # 显式需求名称必须与可解析材料对应，防止错名后静默变成纯参考材料。
    available_names = {path.relative_to(root).as_posix().casefold() for path in material_paths}
    missing_requirements = sorted(requirement_set - available_names)
    if missing_requirements:
        raise ValueError(f"指定需求文件不存在或不是可解析材料：{'、'.join(missing_requirements)}")
    if not material_paths:
        raise ValueError("指定目录没有可解析的 Word、PDF 或 Excel 材料。")
    for path in material_paths:
        sha256 = _file_hash(path)
        relative_name = path.relative_to(root).as_posix()
        source_id = _source_identity(relative_name, sha256)
        source = {"source_id": source_id, "name": relative_name, "path": str(path.resolve()),
                  "sha256": sha256, "role": "requirements" if relative_name.casefold() in requirement_set else "reference",
                  "blocks": [], "parse_status": "complete", "limitations": []}
        try:
            blocks, limitations = parsers[path.suffix.lower()](path, source_id)
            if _file_hash(path) != sha256:
                raise RuntimeError("解析期间材料发生变化，请重新解析。")
            source["blocks"], source["limitations"] = blocks, limitations
            if not any(block["text"].strip() for block in blocks):
                source["limitations"].append({"code": "empty_text", "detail": "没有提取到正文，需回查原材料。"})
            if source["limitations"]:
                source["parse_status"] = "limited"
        except Exception as error:
            # 单个文件失败不丢失其他材料，但必须在输出中显式记录，供工作流阻断验收。
            source["parse_status"] = "failed"
            source["limitations"] = [{"code": "parse_failed", "detail": f"{type(error).__name__}: {error}"}]
        corpus["sources"].append(source)
        corpus["limitations"].extend({"source_id": source_id, "source_name": relative_name, **issue}
                                      for issue in source["limitations"])
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                         suffix=".tmp", delete=False) as handle:
            temporary_name = handle.name
            json.dump(corpus, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temporary_name, output)
    finally:
        if temporary_name and Path(temporary_name).exists():
            Path(temporary_name).unlink()
    return corpus


def _tokens(text: str) -> Counter:
    """切分中文二元词、英文词和数字；单字查询使用独立的短查询分支。"""
    tokens: Counter = Counter()
    for match in re.finditer(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9_-]*|\d+(?:\.\d+)?(?:[%％])?", text.casefold()):
        value = match.group()
        if re.fullmatch(r"[\u4e00-\u9fff]+", value):
            if len(value) == 1:
                tokens[value] += 1
            else:
                tokens.update(value[index:index + 2] for index in range(len(value) - 1))
        else:
            tokens[value.rstrip("%％")] += 1
    return tokens


def search_evidence(corpus: dict, query: str, limit: int = 8) -> list[dict]:
    """按关键词覆盖度检索证据；不扩大为语义支持判断，排名可重复。"""
    query = query.strip()
    if not query or limit <= 0:
        return []
    query_tokens = _tokens(query)
    if not query_tokens:
        return []
    results = []
    for source in corpus.get("sources", []):
        for block in source.get("blocks", []):
            text = block.get("text", "")
            if not text.strip():
                continue
            haystack = _tokens(text)
            score = 0.0
            for token in query_tokens:
                weight = 3.0 if token[0].isdigit() else (2.0 if token[0].isascii() else 1.0)
                count = haystack.get(token, 0)
                if len(token) == 1 and re.fullmatch(r"[\u4e00-\u9fff]", token):
                    count = text.count(token)
                if count:
                    score += weight * (1 + .1 * math.log1p(count))
            if not score:
                continue
            if query.casefold() in text.casefold():
                score += 2.0
            results.append({"block_id": block["block_id"], "source_name": source["name"],
                            "location": block["location"], "text": text, "score": round(score, 6)})
    return sorted(results, key=lambda item: (-item["score"], item["source_name"], item["block_id"]))[:limit]


def resolve_evidence(corpus: dict, block_id: str) -> dict:
    """根据证据标识回查原文件哈希与原文位置；重复文件保留所有来源路径。"""
    matches = []
    for source in corpus.get("sources", []):
        for block in source.get("blocks", []):
            if block["block_id"] == block_id:
                matches.append({"source_id": source["source_id"], "source_name": source["name"],
                                "path": source["path"], "sha256": source["sha256"], **block})
    if not matches:
        raise KeyError(f"证据不存在：{block_id}")
    result = matches[0].copy()
    if len(matches) > 1:
        result["source_aliases"] = [{"name": item["source_name"], "path": item["path"]} for item in matches]
    return result


def verify_sources(corpus: dict) -> list[dict]:
    """检测语料生成后原文件是否丢失或变化，以阻止引用过期证据。"""
    issues = []
    for source in corpus.get("sources", []):
        path = Path(source["path"])
        try:
            current_hash = _file_hash(path)
            if current_hash != source["sha256"]:
                issues.append({"source_id": source["source_id"], "source_name": source["name"],
                               "code": "source_changed", "expected_sha256": source["sha256"],
                               "actual_sha256": current_hash, "detail": "原文件已变化，关联证据与审核结果应失效。"})
        except OSError as error:
            issues.append({"source_id": source["source_id"], "source_name": source["name"],
                           "code": "source_unavailable", "detail": str(error)})
    return issues
