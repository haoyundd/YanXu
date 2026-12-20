"""对经验证的格式解析器赋予独立于内容版本的材料身份。"""

from importlib.metadata import version
from pathlib import Path
from unicodedata import normalize

from .evidence_graph import fingerprint
from .ingest import _file_hash, _material_paths, _parse_docx, _parse_pdf, _parse_xlsx

PARSERS = {".docx": (_parse_docx, ("python-docx",)), ".pdf": (_parse_pdf, ("pdfplumber", "pypdfium2")),
           ".xlsx": (_parse_xlsx, ("openpyxl",))}


def parse(directory, requirement_files):
    """登记源文件、原文块、结构和解析限制，材料原件始终只读。"""
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("材料路径必须是目录")
    files = _material_paths(root)
    keys = [normalize("NFC", path.relative_to(root).as_posix()) for path in files]
    if len({key.casefold() for key in keys}) != len(keys):
        raise ValueError("材料相对路径在跨平台比较下重复")
    requirement_names = {normalize("NFC", item.replace("\\", "/")).casefold() for item in requirement_files}
    if not requirement_names <= {key.casefold() for key in keys}:
        raise ValueError("任务要求文件缺失")
    if not files:
        raise ValueError("材料目录没有 Word、PDF 或 Excel 文件")
    sources = []
    for path, key in zip(files, keys):
        parser, libraries = PARSERS[path.suffix.lower()]
        parser_version = "5.0.0/" + "/".join(f"{name}:{version(name)}" for name in libraries)
        if path.suffix.lower() == ".pdf":
            # 解析策略参与证据指纹，旧阅读顺序的审阅不能误复用为新顺序的定位。
            parser_version += "/text-flow-v1"
        identifier = "src:" + fingerprint(key)[:32]
        digest = _file_hash(path)
        try:
            blocks, limitations = parser(path, identifier)
        except Exception as error:
            blocks, limitations = [], [{"code": "parse_failed", "detail": type(error).__name__}]
        if _file_hash(path) != digest:
            raise ValueError(f"解析期间文件发生变化：{key}")
        if not any(block["text"].strip() for block in blocks):
            limitations.append({"code": "empty_text", "detail": "没有可提取正文"})
        if len({block["block_id"] for block in blocks}) != len(blocks):
            raise ValueError(f"解析定位重复：{key}")
        for block in blocks:
            block["fingerprint"] = fingerprint({"parser": parser_version, "block": block})
        sources.append({
            "source_id": identifier, "name": key, "relative_path": path.relative_to(root).as_posix(),
            "sha256": digest, "role": "requirements" if key.casefold() in requirement_names else "reference",
            "parse_status": "limited" if limitations else "complete", "parser_version": parser_version,
            "limitations": limitations, "blocks": blocks,
        })
    return {"contract_version": "1.0", "sources": sources}


def indexes(corpus):
    """将证据 ID 映射到原文和显式来源身份，不从 ID 猜定位。"""
    sources = {source["source_id"]: source for source in corpus["sources"]}
    blocks = {block["block_id"]: {
        **block, "source_id": source["source_id"], "source_name": source["name"], "role": source["role"],
    } for source in sources.values() for block in source["blocks"]}
    return sources, blocks


def source_position(block):
    """模型读原文时用原件的标题层次区分作者和章节。定位与可引用的逐字原文保持分离。"""
    return {key: block[key] for key in ("location", "section_path") if block.get(key)}


def original_path(root, source):
    """读取材料时防止路径逃逸及意外使用符号链接。"""
    directory = Path(root).resolve()
    path = (directory / source["relative_path"]).resolve()
    if not path.is_relative_to(directory):
        raise ValueError("来源路径超出材料目录")
    return path


def changed_files(root, corpus):
    """门控前复核真实材料，以免延迟更新时沿用过期解析。"""
    current = {file.relative_to(root).as_posix(): file for file in _material_paths(Path(root))}
    expected = {source["relative_path"]: source for source in corpus["sources"]}
    return sorted(set(current) ^ set(expected) | {
        name for name in current.keys() & expected.keys()
        if _file_hash(current[name]) != expected[name]["sha256"]
    })
