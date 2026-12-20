"""在 Windows 上构建包含前端和科研核心的独立可执行目录。"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path


def main() -> None:
    """依赖已安装后打包，不读取运行目录或用户密钥。"""
    root = Path(__file__).resolve().parents[1]
    app = root / "app"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-dir", type=Path, default=app / "release")
    release = parser.parse_args().release_dir.resolve()
    if not (app / "frontend" / "dist" / "index.html").is_file():
        raise SystemExit("请先在 app/frontend 中完成前端构建")
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
               "--name", "ResearchConsole", "--distpath", str(release),
               "--workpath", str(app / "build"), "--specpath", str(app / "build"),
               "--additional-hooks-dir", str(app / "build_hooks"),
               "--paths", str(root),
               "--add-data", str(app / "backend/research/schemas") + ";app/backend/research/schemas",
               "--add-data", str(app / "backend/research/render_word.ps1") + ";app/backend/research",
               "--collect-all", "pypdfium2", "--collect-all", "pypdfium2_raw"]
    # 科研实现由包导入收集，仅契约和渲染器作为资源，解析器保留依赖元数据。
    for dependency in ("jsonschema", "openpyxl", "pdfplumber"):
        command.extend(["--hidden-import", dependency])
    for package in ("python-docx", "pdfplumber", "openpyxl", "pypdfium2"):
        command.extend(["--copy-metadata", package])
    # 某些宿主 Python 对 SSL 增加了本地信任策略文件，打包时一并保留。
    trust_policy = Path(sysconfig.get_path("stdlib")) / "codex-rejected-cas.pem"
    if trust_policy.is_file():
        command.extend(["--add-data", str(trust_policy) + ";."])
    # 冻结构建使用同一份静态资源快照，避免并行 Vite 构建替换哈希文件。
    (app / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frontend-", dir=app / "build") as temporary:
        snapshot = Path(temporary) / "dist"
        shutil.copytree(app / "frontend" / "dist", snapshot)
        command.extend(["--add-data", str(snapshot) + ";app/frontend/dist", str(app / "launcher.py")])
        subprocess.run(command, cwd=root, check=True)
    target = release / "ResearchConsole"
    shutil.copy2(app / "start.bat", target / "start.bat")
    shutil.copy2(app / "setup-code.bat", target / "setup-code.bat")
    shutil.make_archive(str(release / "研序Agent-Windows"), "zip", target)
    print("Windows 应用与压缩包已生成：", target)


if __name__ == "__main__":
    main()
