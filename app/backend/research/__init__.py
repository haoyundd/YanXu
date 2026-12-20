"""研序应用的内置科研能力，不依赖历史 Skill 安装目录。"""

from .service import ResearchError, ResearchService

__all__ = ["ResearchError", "ResearchService", "preflight"]


def preflight() -> dict:
    """检查原生科研依赖与内置资源，供独立发布包的冷启动验收。"""
    from importlib.util import find_spec
    from pathlib import Path
    from .contracts import schema

    modules = {name: find_spec(name) is not None
               for name in ("docx", "pdfplumber", "pypdfium2", "openpyxl", "jsonschema")}
    resources = {"contract": bool(schema().get("$defs")),
                 "word_renderer": Path(__file__).with_name("render_word.ps1").is_file()}
    return {"implementation": "app.backend.research", "contract_version": "1.0",
            "modules": modules, "resources": resources, "passed": all(modules.values()) and all(resources.values())}
