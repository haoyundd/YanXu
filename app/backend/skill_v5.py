"""兼容历史 Python 导入名，科研执行已迁入应用原生模块。"""

from .research.service import CONTRACT_VERSION, ResearchError, ResearchService, _digest

# 仅保留旧测试与外部脚本的导入兼容，不再加载 Skill 或执行科研 CLI。
SkillV5Bridge = ResearchService
SkillV5Error = ResearchError

__all__ = ["CONTRACT_VERSION", "SkillV5Bridge", "SkillV5Error", "_digest"]
