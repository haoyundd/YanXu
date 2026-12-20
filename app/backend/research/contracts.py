"""应用内置的科研数据契约，离线加载且不依赖历史 Skill 目录。"""

from functools import lru_cache
import json
from pathlib import Path

def read_json(path):
    """读取 UTF-8 数据，兼容 Windows 工具生成的 BOM。"""
    with Path(path).open(encoding="utf-8-sig") as stream:
        return json.load(stream)


@lru_cache(maxsize=1)
def schema():
    """从安装包加载公开契约，运行无需网络解析 Schema。"""
    return read_json(Path(__file__).resolve().parent / "schemas" / "contract.json")


def validate(name, value):
    """让模型输出校验与科研成果登记使用同一个内置数据定义。"""
    from jsonschema import Draft202012Validator

    document = schema()
    validator = Draft202012Validator({**document, "$ref": f"#/$defs/{name}"})
    errors = sorted(validator.iter_errors(value), key=lambda item: list(map(str, item.absolute_path)))
    if errors:
        error = errors[0]
        raise ValueError(f"{name}/{error.json_path}：{error.message}")


