"""按真实材料结构分页导航；目录摘要只用于找原文，不表示阅读或语义支持。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path


def _summary(text: str, limit: int = 160) -> str:
    """压缩空白并明确限制目录摘要长度，不替代原文。"""
    value = re.sub(r"\s+", " ", text).strip()
    return value if len(value) <= limit else value[:limit] + "…"


def build_navigation(corpus: dict) -> dict:
    """从新旧语料构建文档、真实章节、原文块树，绝不改写语料或阅读状态。"""
    nodes, roots = {}, []
    for source in corpus.get("sources", []):
        source_id = source["source_id"]
        root_id = f"{source_id}:document"
        roots.append(root_id)
        blocks = source.get("blocks", [])
        positions = {block["block_id"]: index for index, block in enumerate(blocks)}
        ordering = {block_id: (index, 1) for block_id, index in positions.items()}
        nodes[root_id] = {"node_id": root_id, "kind": "document", "source_id": source_id,
                          "title": source.get("name", source_id), "role": source.get("role", "reference"),
                          "parse_status": source.get("parse_status", "unknown"),
                          "block_count": len(blocks), "children": []}
        sections = [entry for block in blocks for entry in block.get("document_sections", [])]
        for block in blocks:
            if block.get("heading_level"):
                sections.append({"node_id": block["block_id"], "title": block.get("text", ""),
                                 "level": block["heading_level"], "parent_id": block.get("heading_parent_id"),
                                 "evidence_id": block["block_id"], "location": block.get("location"),
                                 "origin": "word_heading"})
        section_ids = {entry["node_id"] for entry in sections}
        for section in sections:
            node_id = section["node_id"]
            # 导言、章节与页块按原材料顺序排列，而不是按节点类型分组。
            section_position = positions.get(node_id)
            if section_position is None:
                section_position = next((index for index, block in enumerate(blocks)
                                         if block.get("locator", {}).get("page", 0) >= section.get("page", 1)), 0)
            ordering[node_id] = (section_position, 0)
            nodes[node_id] = {**section, "kind": "section", "source_id": source_id,
                              "title": _summary(section.get("title", "")), "children": []}
            if section.get("origin") == "pdf_bookmark":
                nodes[node_id]["evidence_id"] = f"{source_id}:page{section['page']}"
                nodes[node_id]["location"] = f"第{section['page']}页"
        for section in sections:
            parent_id = section.get("parent_id")
            parent = parent_id if parent_id in section_ids else root_id
            nodes[parent]["children"].append(section["node_id"])
        for block in blocks:
            # 标题本身是章节的回查锚点，不再重复列一份正文块。
            if block.get("block_id") in section_ids:
                continue
            block_id = block["block_id"]
            locator = block.get("locator", {})
            parent_candidates = [value for value in block.get("section_ids", []) if value in section_ids]
            parent_id = parent_candidates[-1] if parent_candidates else root_id
            if locator.get("kind") == "sheet_row":
                # 工作表名来自原工作簿；不从行内容猜测研究章节。
                sheet_id = f"{source_id}:sheet:{locator.get('sheet', '')}"
                if sheet_id not in nodes:
                    nodes[sheet_id] = {"node_id": sheet_id, "kind": "section", "source_id": source_id,
                                       "title": locator.get("sheet", ""), "origin": "worksheet", "children": []}
                    nodes[root_id]["children"].append(sheet_id)
                    ordering[sheet_id] = (positions[block_id], 0)
                parent_id = sheet_id
            nodes[block_id] = {"node_id": block_id, "kind": "block", "source_id": source_id,
                               "evidence_id": block_id, "title": block.get("location", block_id),
                               "location": block.get("location"), "summary": _summary(block.get("text", "")),
                               "section_path": list(block.get("section_path", [])), "children": []}
            if locator.get("kind") == "pdf_page":
                nodes[block_id]["page"] = locator.get("page")
                nodes[block_id]["needs_visual_read"] = locator.get("needs_ocr", False)
            nodes[parent_id]["children"].append(block_id)
        nodes[root_id]["navigation_basis"] = "document_structure" if sections else (
            "pages" if any(block.get("locator", {}).get("kind") == "pdf_page" for block in blocks) else "blocks")
        for node in nodes.values():
            if node.get("source_id") == source_id:
                node["children"].sort(key=lambda child: ordering.get(child, (len(blocks), 0)))
    return {"schema_version": "1.0", "root_ids": roots, "nodes": nodes,
            "read_state": "not_tracked", "summary_is_evidence": False}


def navigate(corpus: dict, source_id: str | None = None, node_id: str | None = None,
             offset: int = 0, limit: int = 10) -> dict:
    """逐层分页返回目录；完整原文通过 evidence_id 另行读取，不静默截断页数。"""
    if type(offset) is not int or offset < 0 or type(limit) is not int or limit <= 0:
        raise ValueError("offset 必须是非负整数，limit 必须是正整数。")
    navigation = build_navigation(corpus)
    nodes = navigation["nodes"]
    if source_id is not None and f"{source_id}:document" not in nodes:
        raise KeyError(f"来源不存在：{source_id}")
    parent = node_id or (f"{source_id}:document" if source_id else None)
    if parent is not None and parent not in nodes:
        raise KeyError(f"导航节点不存在：{parent}")
    if parent is not None and source_id is not None and nodes[parent]["source_id"] != source_id:
        raise ValueError("node_id 不属于指定 source_id。")
    children = nodes[parent]["children"] if parent else navigation["root_ids"]
    total = len(children)
    items = []
    for child_id in children[offset:offset + limit]:
        node = dict(nodes[child_id])
        node["child_count"] = len(node.pop("children"))
        items.append(node)
    return {"items": items, "parent_id": parent, "total": total, "offset": offset, "limit": limit,
            "has_more": offset + limit < total, "next_offset": offset + limit if offset + limit < total else None,
            "read_state": "not_tracked", "summary_is_evidence": False}


def original_read_hint(source: dict, block: dict) -> dict:
    """给出真实原文件与页面入口；仅描述可回查位置，不声称已经视觉阅读。"""
    locator = block.get("locator", {})
    result = {"path": source.get("path"), "evidence_id": block.get("block_id"),
              "location": block.get("location"), "visual_read_performed": False}
    if locator.get("kind") == "pdf_page":
        result.update({"page": locator.get("page"), "render_available": True,
                       "render_method": "render_pdf_page", "needs_ocr": locator.get("needs_ocr", False)})
    else:
        result["render_available"] = False
    return result


def render_pdf_page(corpus: dict, evidence_id: str, output: str) -> dict:
    """只渲染已登记 PDF 原页，校验材料版本并拒绝覆盖任何已有文件。"""
    from .ingest import _file_hash, resolve_evidence
    resolved = resolve_evidence(corpus, evidence_id)
    locator = resolved.get("locator", {})
    original = Path(resolved["path"]).resolve()
    target = Path(output).resolve()
    if original.suffix.lower() != ".pdf" or locator.get("kind") != "pdf_page":
        raise ValueError("只有 PDF 原页证据可以渲染。")
    if target.suffix.lower() != ".png" or target.exists() or target == original:
        raise ValueError("输出必须是尚不存在的 .png 文件，不能覆盖原材料或旧输出。")
    if _file_hash(original) != resolved["sha256"]:
        raise ValueError("原材料已变化，不能用旧定位生成阅读图像。")
    page_number = locator.get("page")
    if type(page_number) is not int or page_number < 1:
        raise ValueError("PDF 证据缺少有效的原页码。")
    import pypdfium2
    document = pypdfium2.PdfDocument(original)
    try:
        page = document[page_number - 1]
        try:
            bitmap = page.render(scale=1.5)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                # 排他创建防止并发任务在检查后覆盖已存在输出。
                with target.open("xb") as handle:
                    bitmap.to_pil().save(handle, format="PNG")
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()
    if _file_hash(original) != resolved["sha256"]:
        target.unlink()
        raise ValueError("渲染期间原材料发生变化，已移除本次无效图像。")
    return {"output": str(target), "evidence_id": evidence_id, "page": page_number,
            "source_sha256": resolved["sha256"], "png_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "visual_read_performed": False, "ocr_performed": False}
