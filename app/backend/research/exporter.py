"""将结构化稿件输出为Word，并回读核对实际交付内容。"""

import hashlib
import json
import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


def evidence_index(corpus):
    """建立证据ID到原文、来源和位置的映射，拒绝重复ID。"""
    index = {}
    for source in corpus["sources"]:
        for block in source["blocks"]:
            if block["block_id"] in index:
                raise ValueError("重复证据ID: " + block["block_id"])
            index[block["block_id"]] = {**block, "source_name": source["name"]}
    return index


def cited_text(paragraph, index):
    """在每条事实子串末尾插入可回查引用，同位置引用合并且稳定排序。"""
    return "".join(text for text, _ in cited_runs(paragraph, index))


def cited_runs(paragraph, index):
    """按原稿坐标区分正文与程序生成的来源标注，正文里的区间、公式和方括号不改样式。"""
    text = paragraph["text"]
    insertions = {}
    for claim in citation_records(paragraph):
        claim_text = claim["text"]
        # 新合同用明确字符范围消除重复句子歧义；旧输出仍可独立回读。
        start = claim.get("start", text.find(claim_text))
        if start < 0 or not claim_text:
            raise ValueError("主张不是正文子串: " + claim["claim_id"])
        end = claim.get("end", start + len(claim_text))
        if text[start:end] != claim_text:
            raise ValueError("主张字符范围与正文不一致: " + claim["claim_id"])
        tags = insertions.setdefault(end, [])
        for evidence_id in claim["evidence_ids"]:
            evidence = index[evidence_id]
            # 新版采用任务要求的方括号格式，旧主张台账保持原交付字节兼容。
            left, right = ("[", "]") if "citations" in paragraph else ("【", "】")
            tag = f"{left}{evidence['source_name']}，{evidence['location']}{right}"
            if tag not in tags:
                tags.append(tag)
    cursor = 0
    for end in sorted(insertions):
        yield text[cursor:end], False
        yield "".join(insertions[end]), True
        cursor = end
    if cursor < len(text):
        yield text[cursor:], False


def citation_records(paragraph):
    """兼容旧主张与新版轻量引文，重复文本必须显式定位，不能猜第一次出现。"""
    if "citations" not in paragraph:
        return paragraph.get("claims", [])
    text, records = paragraph["text"], []
    for number, citation in enumerate(paragraph["citations"], 1):
        quote = citation["text"]
        if not isinstance(quote, str) or not quote:
            raise ValueError("引文片段必须是非空文字")
        start = citation.get("start")
        if start is None:
            if text.count(quote) != 1:
                raise ValueError("引文片段缺失或重复，请提供明确start定位")
            start = text.index(quote)
        if type(start) is not int or start < 0 or text[start:start + len(quote)] != quote:
            raise ValueError("引文位置与正文不一致")
        scope = citation.get("scope", "claim")
        if scope not in {"claim", "paragraph"}:
            raise ValueError("引文scope必须为claim或paragraph")
        # 段落范围引用在段尾显示，短片段仍先检查存在，不能借scope绕过定位。
        records.append({"claim_id": f"citation-{number}", "text": text if scope == "paragraph" else quote,
                        "start": 0 if scope == "paragraph" else start,
                        "end": len(text) if scope == "paragraph" else start + len(quote),
                        "evidence_ids": citation["evidence_ids"]})
    return records


def _validate_review_info(report, review_info):
    """严格校验审阅交付信息；只允许控制端显式提供状态和真实段落定位。"""
    if review_info is None:
        return None
    if not isinstance(review_info, dict) or set(review_info) != {
            "label", "summary", "pending_paragraph_ids"}:
        raise ValueError("review_info必须且只能包含label、summary、pending_paragraph_ids")
    if review_info["label"] != "审阅稿（未通过完整验收）":
        raise ValueError("审阅稿必须保留未通过完整验收的固定标签")
    summary = review_info["summary"]
    if not isinstance(summary, str) or not summary.strip() or any(
            character in summary for character in "\r\n\x00"):
        raise ValueError("审阅状态summary必须是非空单行文字")
    pending = review_info["pending_paragraph_ids"]
    if not isinstance(pending, list) or any(not isinstance(item, str) or not item
                                            for item in pending):
        raise ValueError("pending_paragraph_ids必须是非空ID组成的列表")
    if len(set(pending)) != len(pending):
        raise ValueError("待审段落ID不能重复")
    paragraph_ids = [p["paragraph_id"] for chapter in report["chapters"]
                     for p in chapter["paragraphs"]]
    if len(set(paragraph_ids)) != len(paragraph_ids) or not set(pending) <= set(paragraph_ids):
        raise ValueError("审阅定位必须对应唯一且实际存在的报告段落")
    return {"label": review_info["label"], "summary": summary,
            "pending_paragraph_ids": list(pending)}


def _delivery_text(paragraph, index, review_info):
    """仅对实际待审段落加交付标记，不改原文、引用位置或报告JSON。"""
    text = cited_text(paragraph, index)
    if review_info is not None and paragraph["paragraph_id"] in review_info["pending_paragraph_ids"]:
        return "〔审核待完成〕" + text
    return text


def export_docx(report, corpus, output_path, *, review_info=None):
    """输出正式稿或明确标识的审阅稿，两种模式均拒绝无法定位的来源。"""
    review_info = _validate_review_info(report, review_info)
    index = evidence_index(corpus)
    document = Document()
    section = document.sections[0]
    section.page_height, section.page_width = Cm(29.7), Cm(21)
    section.top_margin = section.bottom_margin = Cm(2.3)
    section.left_margin = section.right_margin = Cm(2.5)
    for name in ["Normal", "Title", "Subtitle", "Heading 1", "Heading 2"]:
        style = document.styles[name]
        style.font.name = "Times New Roman"
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    # 清除模板继承的装饰性段落边框，标题保持纯黑科研报告样式。
    for style in document.styles:
        for border in style.element.xpath(".//w:pBdr"):
            border.getparent().remove(border)
    normal = document.styles["Normal"]
    normal.font.size = Pt(11)
    normal.paragraph_format.line_spacing = 1.4
    normal.paragraph_format.space_after = Pt(7)
    for name, size in (("Title", 22), ("Heading 1", 16), ("Heading 2", 13)):
        heading = document.styles[name]
        heading.element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
        heading.font.size = Pt(size)
        heading.paragraph_format.keep_with_next = True
    title = document.add_paragraph(report["title"], "Title")
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for border in title._p.xpath(".//w:pBdr"):
        border.getparent().remove(border)
    subtitle = document.add_paragraph(
        review_info["label"] if review_info is not None else "调研综述", "Subtitle")
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subtitle.style.font.italic = False
    if review_info is not None:
        # 状态只出现于交付说明，主体仍保持研究综述文风。
        for run in subtitle.runs:
            run.bold = True
            run.font.color.rgb = RGBColor(156, 40, 20)
        document.add_paragraph(review_info["summary"])
    document.add_heading("目录", level=1)
    # 静态目录按真实结构列出标题，不在缺少排版信息时编造页码。
    structured = report.get("schema_version") in {"3.0", "4.0"}
    for chapter in report["chapters"]:
        document.add_paragraph(chapter["title"])
        if structured:
            for paragraph in chapter["paragraphs"]:
                if paragraph["role"] == "heading2":
                    entry = document.add_paragraph(paragraph["text"])
                    entry.paragraph_format.left_indent = Cm(0.74)
    for chapter_number, chapter in enumerate(report["chapters"]):
        chapter_heading = document.add_heading(chapter["title"], level=1)
        # 直接在首章标题分页，避免目录占满一页时独立分页段挤出空白页。
        if chapter_number == 0:
            chapter_heading.paragraph_format.page_break_before = True
        for paragraph in chapter["paragraphs"]:
            if structured and paragraph["role"] == "heading2":
                # 标题中的事实同样插入来源，role只控制结构而不豁免审核。
                p = document.add_heading(_delivery_text(paragraph, index, review_info), level=2)
            else:
                p = document.add_paragraph()
                if review_info and paragraph["paragraph_id"] in review_info["pending_paragraph_ids"]:
                    p.add_run("〔审核待完成〕").font.color.rgb = RGBColor(156, 40, 20)
                for text, is_source in cited_runs(paragraph, index):
                    run = p.add_run(text)
                    if is_source:
                        run.font.size = Pt(9.5)
                        run.font.color.rgb = RGBColor(45, 83, 92)
                p.paragraph_format.first_line_indent = Cm(0.74)
            p.paragraph_format.widow_control = True
    references_heading = document.add_heading("参考材料", level=1)
    references_heading.paragraph_format.page_break_before = True
    used = {eid for ch in report["chapters"] for p in ch["paragraphs"]
            for claim in citation_records(p) for eid in claim["evidence_ids"]}
    for source in corpus["sources"]:
        if any(block["block_id"] in used for block in source["blocks"]):
            reference = document.add_paragraph(source["name"])
            reference.paragraph_format.space_after = Pt(4)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    document.save(output)
    return str(output.resolve())


def _body_xml_text(body):
    """按OOXML语义读取文字和软换行；分页符不当文字，隐藏容器仍参与核对。"""
    parts = []
    for node in body.iter():
        if node.tag == qn("w:t"):
            parts.append(node.text or "")
        elif node.tag == qn("w:tab"):
            parts.append("\t")
        elif node.tag == qn("w:cr"):
            parts.append("\n")
        elif node.tag == qn("w:br") and node.get(qn("w:type"), "textWrapping") == "textWrapping":
            parts.append("\n")
    return "".join(parts)


def verify_docx(report, corpus, docx_path, *, review_info=None):
    """逐段比较实际Word与审核稿，包括引用标签；不以中间稿替代终稿。"""
    review_info = _validate_review_info(report, review_info)
    index = evidence_index(corpus)
    # 以当前已审核JSON重建期望内容，再打开真实交付文件，防止只检查导出前的数据。
    expected = [_delivery_text(p, index, review_info)
                for ch in report["chapters"] for p in ch["paragraphs"]]
    document = Document(docx_path)
    actual = [p.text for p in document.paragraphs]
    errors = []
    cursor = 0
    for number, text in enumerate(expected, 1):
        try:
            cursor = actual.index(text, cursor) + 1
        except ValueError:
            errors.append(f"Word正文第{number}段与审核稿不一致")
    for chapter in report["chapters"]:
        if chapter["title"] not in actual:
            errors.append("缺少章节: " + chapter["title"])
    # 比较完整顺序，额外复制一段已有正文也必须被检测到。
    expected_document = [report["title"],
                         review_info["label"] if review_info is not None else "调研综述"]
    structured = report.get("schema_version") in {"3.0", "4.0"}
    # 顺序清单同时记录样式，避免文字相同而实际标题层级已经丢失。
    expected_styles = ["Title", "Subtitle"]
    if review_info is not None:
        expected_document.append(review_info["summary"])
        expected_styles.append("Normal")
    expected_document.append("目录")
    expected_styles.append("Heading 1")
    for chapter in report["chapters"]:
        expected_document.append(chapter["title"])
        expected_styles.append("Normal")
        if structured:
            for paragraph in chapter["paragraphs"]:
                if paragraph["role"] == "heading2":
                    expected_document.append(paragraph["text"])
                    expected_styles.append("Normal")
    # 仅兼容旧导出器在目录末尾生成的真实分页段；普通空段不能冒充它。
    boundary = len(expected_document)
    if boundary < len(document.paragraphs):
        separator = document.paragraphs[boundary]
        if not separator.text and separator._p.xpath('.//w:br[@w:type="page"]'):
            expected_document.append("")
            expected_styles.append("Normal")
    for chapter in report["chapters"]:
        expected_document.append(chapter["title"])
        expected_styles.append("Heading 1")
        for paragraph in chapter["paragraphs"]:
            expected_document.append(_delivery_text(paragraph, index, review_info))
            expected_styles.append("Heading 2" if structured and paragraph["role"] == "heading2"
                                   else "Normal")
    expected_document.append("参考材料")
    expected_styles.append("Heading 1")
    used = {eid for ch in report["chapters"] for p in ch["paragraphs"]
            for claim in citation_records(p) for eid in claim["evidence_ids"]}
    for source in corpus["sources"]:
        if any(block["block_id"] in used for block in source["blocks"]):
            expected_document.append(source["name"])
            expected_styles.append("Normal")
    # 历史平面稿只兼容空白处理；新协议及审阅稿必须核对完整段落、顺序与标题样式。
    strict_structure = structured or review_info is not None
    compared_actual = actual if strict_structure else [text for text in actual if text.strip()]
    compared_expected = expected_document if strict_structure else [text for text in expected_document if text.strip()]
    if compared_actual != compared_expected:
        errors.append("Word全文顺序或段落数量与审核稿不一致")
    if strict_structure:
        actual_styles = [paragraph.style.name for paragraph in document.paragraphs]
        if actual_styles != expected_styles:
            errors.append("Word标题层级或正文样式与审核稿不一致")
        # python-docx不把内容控件内的段落列入paragraphs；必须检查底层正文。
        if len(document.element.body.xpath(".//w:p")) != len(document.paragraphs):
            errors.append("Word存在普通段落回读范围外的未审核内容")
        xml_text = _body_xml_text(document.element.body)
        if xml_text != "".join(actual):
            errors.append("Word底层正文含未审核文字")
        # 正式输出的页眉为空，页脚仅有PAGE域，不允许藏入额外材料。
        for section in document.sections:
            for part in (section.header, section.first_page_header, section.even_page_header,
                         section.footer, section.first_page_footer, section.even_page_footer):
                if part._element.xpath(".//w:t") or part._element.xpath(".//w:txbxContent"):
                    errors.append("Word页眉页脚存在未审核文字或文本框")
                if part._element.xpath(".//w:tbl"):
                    errors.append("Word页眉页脚新增未审核表格")
    if document.tables:
        errors.append("Word新增未审核表格")
    if document.element.xpath(".//w:txbxContent"):
        errors.append("Word存在未审核文本框")
    result = {"passed": not errors, "errors": errors,
            "expected_paragraphs": len(expected),
            "docx_sha256": hashlib.sha256(Path(docx_path).read_bytes()).hexdigest(),
            "layout_verified": False}
    if review_info is not None:
        # 回读通过只证明审阅文件忠实输出，绝不升级为正式内容验收。
        result.update(delivery_kind="review", final_acceptance=False)
    return result
