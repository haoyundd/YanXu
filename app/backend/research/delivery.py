"""从唯一正式稿生成可回读报告，并绑定真实渲染。"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .exporter import export_docx, verify_docx
from .ingest import _file_hash


def protected_output(path, store, root, suffix=None):
    """禁止覆盖数据库、材料及其目录，避免报告重新进入语料。"""
    output = Path(path).resolve()
    if output == store.path or output.is_relative_to(root) or (suffix and output.suffix.lower() != suffix):
        raise ValueError("输出格式错误或目标与材料、运行数据库冲突")
    output.parent.mkdir(parents=True, exist_ok=True)
    return output


def review_notice(report, gate):
    """用当前检查结果标出未审或有阻断问题的段落，离开工作台后仍可辨认审阅稿。"""
    pending = set()
    for issue in gate.get("errors", []):
        if issue.get("kind") == "forward":
            pending.update(issue.get("targets", []))
        if issue.get("target"):
            pending.add(issue["target"])
    return {"label": "审阅稿（未通过完整验收）",
            "summary": "本稿供核对依据和修订内容使用。具体问题及章节审阅进度请查看工作台的审阅记录。",
            "pending_paragraph_ids": [p["paragraph_id"] for chapter in report["chapters"]
                                      for p in chapter["paragraphs"] if p["paragraph_id"] in pending]}


def produce(state, revision, gate, output, review):
    """先在同目录临时导出并回读，再发布通过保真检查的 Word。"""
    if not state["report"]:
        raise ValueError("缺少正式稿")
    if not review and (not gate["content_passed"] or not state["task"].get("numeric_verification", True)):
        raise ValueError("当前未通过内容门控，可显式导出审阅稿")
    # 上游共享导出器接受统一的引用锚点及语料索引。
    with tempfile.NamedTemporaryFile(suffix=".docx", dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        report = {**state["report"], "schema_version": "4.0"}
        notice = review_notice(report, gate) if review else None
        export_docx(report, state["corpus"], temporary, review_info=notice)
        readback = verify_docx(report, state["corpus"], temporary, review_info=notice)
        if not readback["passed"]:
            raise ValueError(f"Word 回读与登记稿不一致：{readback}")
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    return {"contract_version": "1.0", "delivery_kind": "review" if review else "final_candidate",
            "revision": revision, "docx": output.name, "docx_sha256": _file_hash(output),
            "content_gate": gate, "readback": readback, "final_acceptance": False}


def page_count(pdf):
    """从真实 PDF 读取页数，空文档及不可打开文档均不能验收。"""
    import pypdfium2

    document = pypdfium2.PdfDocument(pdf)
    try:
        pages = len(document)
        if pages < 1:
            raise ValueError("布局文件没有可读页面")
        return pages
    finally:
        document.close()


def render_docx(docx, pdf, engine):
    """调用本机 Word 或 LibreOffice，保留每次实际渲染的文件摘要。"""
    if not docx.is_file() or docx.suffix.lower() != ".docx" or pdf.exists():
        raise ValueError("需要现有 DOCX 和新的 PDF 路径")
    digest = _file_hash(docx)
    if engine == "word":
        shell = shutil.which("pwsh") or shutil.which("powershell.exe")
        if not shell or os.name != "nt":
            raise ValueError("Word 渲染需要 Windows PowerShell 及 Microsoft Word")
        command = [shell, "-NoProfile", "-NonInteractive", "-File", str(Path(__file__).with_name("render_word.ps1")),
                   "-InputDocx", str(docx), "-OutputPdf", str(pdf)]
        subprocess.run(command, check=True, capture_output=True, timeout=120)
    else:
        executable = shutil.which("soffice") or shutil.which("libreoffice")
        if not executable:
            raise ValueError("找不到 LibreOffice 的 soffice")
        with tempfile.TemporaryDirectory(dir=pdf.parent) as workspace:
            temporary = Path(workspace)
            profile = (temporary / "profile").as_uri()
            subprocess.run([executable, "-env:UserInstallation=" + profile, "--headless", "--convert-to", "pdf",
                            "--outdir", workspace, str(docx)],
                           check=True, capture_output=True, timeout=120)
            os.replace(temporary / f"{docx.stem}.pdf", pdf)
    if _file_hash(docx) != digest:
        raise ValueError("渲染过程中 Word 发生变化")
    return {"contract_version": "1.0", "docx_sha256": digest, "pdf": pdf.name,
            "pdf_sha256": _file_hash(pdf), "engine": engine, "pages": page_count(pdf),
            "inspected_pages": [], "reviewer": ""}


def verify_layout(docx, layout, folder):
    """要求全页目检记录以及与当前 Word、PDF 一致的字节摘要。"""
    pdf = (folder / layout["pdf"]).resolve()
    return (pdf.is_relative_to(folder) and pdf.is_file() and layout["docx_sha256"] == _file_hash(docx)
            and layout["pdf_sha256"] == _file_hash(pdf) and page_count(pdf) == layout["pages"]
            and sorted(layout["inspected_pages"]) == list(range(1, layout["pages"] + 1))
            and bool(layout["reviewer"].strip()))
