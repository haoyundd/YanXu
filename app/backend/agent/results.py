"""处理单个模型工作包的返回值。仅修复确定的传输格式问题，内容仍走原有契约。"""

import json

from jsonschema import Draft202012Validator


class MissingResult(Exception):
    """保留未通过校验的结构和字段位置，供同一工作包定点补正。"""

    def __init__(self, message: str, previous: dict | None = None):
        super().__init__(message)
        self.previous = previous


def offset_review(part: dict, offset: int) -> dict:
    """把分片局部位置映射到整段。多份来源可共享同一正文量值，逐项复制以免累加偏移。"""
    def absolute(span):
        """仅转换正文坐标，原件中的字符范围保持原样。"""
        return {**span, "start": offset + span["start"], "end": offset + span["end"]}

    claims = [{**absolute(claim), "numeric": [
        {**number, "reported": absolute(number["reported"])} for number in claim["numeric"]
    ]} for claim in part["claims"]]
    return {**part, "claims": claims}


def review_prefix(parts: list[dict], body: str) -> list[dict]:
    """恢复到首个坐标失效的分片，由独立模型检查点重建该片。已登记的审阅不受影响。"""
    for index, part in enumerate(parts):
        for claim in part["claims"]:
            left, right = claim["start"], claim["end"]
            if body[left:right] != claim["quote"] or any(
                not left <= item["reported"]["start"] < item["reported"]["end"] <= right
                for item in claim["numeric"]
            ):
                return parts[:index]
    return parts


def _unique_object(pairs):
    """字段重名时无法推断应保留哪项，交回模型处理。"""
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("重复字段")
    return value


def _recover_object(messages):
    """只读最后一次独立提交。完整 JSON 后多一个右花括号可以无损去掉，截断、拼包均拒绝。"""
    last = messages[-1] if messages else None
    invalid = getattr(last, "invalid_tool_calls", None) or []
    if len(invalid) != 1 or getattr(last, "tool_calls", None) or invalid[0].get("name") != "YanxuWorkResult":
        return None
    text = invalid[0].get("args")
    if not isinstance(text, str):
        return None
    try:
        text = text.strip()
        value, end = json.JSONDecoder(object_pairs_hook=_unique_object).raw_decode(text)
        if isinstance(value, dict) and text[end:].strip() == "}":
            return value
    except (ValueError, RecursionError):
        return None
    return None


def checked_result(result: dict, schema: dict) -> tuple[dict, bool]:
    """先校验模型契约，再交给宿主绑定原文。路径与约束可回传模型，材料原文不写入事件。"""
    value = result.get("structured_response")
    recovered = value is None
    if recovered:
        value = _recover_object(result.get("messages"))
    if not isinstance(value, dict):
        raise MissingResult("请用一次 YanxuWorkResult 工具调用提交完整 JSON 对象，检查引号、逗号和括号。")
    errors = list(Draft202012Validator(schema).iter_errors(value))
    if errors:
        # 同一种遗漏要一次指出全部下标。直接截断 anyOf 的 message 只会展示一长段原文，丢失缺失字段。
        details = {}
        for error in errors:
            if error.validator == "anyOf" and all(set(option) == {"required"} for option in error.validator_value):
                reason = "至少提供其中一项 " + " 或 ".join("、".join(item["required"]) for item in error.validator_value)
            else:
                reason = error.message if len(error.message) < 170 else error.message[-170:]
            details.setdefault(reason, []).append(error.json_path)
        instructions = "\n".join(f"{', '.join(paths)}：{message}" for message, paths in details.items())
        raise MissingResult("请同时补正下列字段，保留其他内容。数组下标从 0 开始。\n" + instructions[:1600], value)
    return value, recovered
