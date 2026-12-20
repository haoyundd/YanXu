"""按任务、正文版本和 Unicode 字符坐标解析选区，从已登记成果重建问答对象。"""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from ..workspace import Snapshot


class Selection(BaseModel):
    """选区使用 Python 字符下标和左闭右开区间，界面显示的引文按钮不参与计数。"""
    model_config = ConfigDict(extra="forbid")
    chapter_id: str | None = Field(None, max_length=200)
    paragraph_id: str | None = Field(None, max_length=200)
    claim_id: str | None = Field(None, max_length=200)
    graph_node_id: str | None = Field(None, min_length=1, max_length=256)
    evidence_ids: list[str] = Field(default_factory=list, max_length=16)
    selected_text: str | None = Field(None, max_length=6000)
    start: int | None = Field(None, ge=0)
    end: int | None = Field(None, ge=1)


class Question(BaseModel):
    """使用独立的单轮模型选择，前一条消息的选择不会变成本轮授权。"""
    model_config = ConfigDict(extra="forbid")
    conversation_id: str = Field(pattern="^[0-9a-f]{32}$")
    message: str = Field(min_length=1, max_length=3000)
    report_revision: int | None = Field(None, ge=1)
    view: str = Field("overview", max_length=40)
    selection: Selection | None = None
    use_model: bool = False


def chapter_number(message):
    """解析常见中、阿拉伯数字章次，按登记顺序取章，不假定内部编号为 chN。"""
    match = re.search(r"第\s*([0-9一二三四五六七八九十两]+)\s*章", message)
    if not match:
        return None
    digits = "〇一二三四五六七八九"
    word = match[1].replace("两", "二")
    if word.isdecimal():
        return int(word)
    if re.fullmatch("[一二三四五六七八九]?十[一二三四五六七八九]?", word):
        left, right = word.split("十")
        return 10 * digits.index(left or "一") + digits.index(right or "〇")
    return digits.index(word) if len(word) == 1 and word in digits else 0


def overlap(item, start, end):
    """同词出现多次也只匹配与选区相交的引文和主张。"""
    left = item.get("start")
    if start is None:
        return True
    if left is None:
        return False
    right = item.get("end", left + len(item.get("text", "")))
    return left < end and right > start


def graph_object(view: Snapshot, node_id: str):
    """只按当前任务已登记的标识取节点。正文、原文与主张仍走坐标校验分支。"""
    if not view.historical and not view.entry.legacy:
        if node_id in view.sources and view.sources[node_id]["role"] == "reference":
            return "source", view.sources[node_id]
        if node_id.startswith("finding:"):
            for finding in (view.state.get("research") or {}).get("findings", []):
                if "finding:" + finding["id"] == node_id:
                    return "finding", finding
        if node_id.startswith("audit:"):
            audit = view.state.get("audits", {}).get(node_id[6:])
            if audit and audit.get("status") == "current":
                return "audit", audit
    raise ValueError("当前版本没有这条可用的图谱记录，请重新定位")


def checked_selection(view: Snapshot, selection: Selection) -> Selection:
    """依次反查主张、段落、章节归属，原文 ID 仅允许参考材料。"""
    result = selection.model_copy(deep=True)
    if result.graph_node_id:
        if result.model_dump(exclude_defaults=True).keys() != {"graph_node_id"}:
            raise ValueError("请单独选择图节点，避免把其他位置的判断拼入当前记录")
        graph_object(view, result.graph_node_id)
        return result
    result.evidence_ids = list(dict.fromkeys(result.evidence_ids))
    for eid in result.evidence_ids:
        if eid not in view.blocks or view.blocks[eid]["role"] != "reference":
            raise ValueError("证据不属于当前任务或是任务说明，不能作为事实依据")
    if result.claim_id:
        if result.claim_id not in view.claims:
            raise ValueError("当前正文没有这条有效审阅判断")
        pid, claim = view.claims[result.claim_id]
        if result.paragraph_id and result.paragraph_id != pid:
            raise ValueError("审阅判断与所选段落不匹配")
        result.paragraph_id = pid
    if result.paragraph_id:
        if result.paragraph_id not in view.paragraphs:
            raise ValueError("当前正文没有选定的段落")
        cid, paragraph = view.paragraphs[result.paragraph_id]
        if result.chapter_id and result.chapter_id != cid:
            raise ValueError("段落不属于所选章节")
        result.chapter_id = cid
    if result.chapter_id and not any(c["chapter_id"] == result.chapter_id
                                     for c in (view.report or {}).get("chapters", [])):
        raise ValueError("当前正文没有选定的章节")
    if result.selected_text is not None or result.start is not None or result.end is not None:
        if not result.paragraph_id or not result.selected_text:
            raise ValueError("请选择同一段落内的文字")
        text = paragraph["text"]
        if result.start is None and result.end is None:
            left = text.find(result.selected_text)
            if left < 0 or text.find(result.selected_text, left + 1) >= 0:
                raise ValueError("选区缺失或有多处相同文字，请重新划选")
            result.start, result.end = left, left + len(result.selected_text)
        if (result.start is None or result.end is None or not 0 <= result.start < result.end <= len(text)
                or text[result.start:result.end] != result.selected_text):
            raise ValueError("选区与正文不一致，请重新划选")
        if result.claim_id and not overlap(claim, result.start, result.end):
            raise ValueError("此主张与选中文字没有重合")
    return result


def resolve(view: Snapshot, question: Question, history: list[dict]):
    """只有明确承接的追问才沿用同一版本的关联。指定其他章节时先解除旧段落关联。"""
    if not question.message.strip():
        raise ValueError("请输入问题")
    if question.report_revision is None and view.report_revision is not None and question.selection:
        raise ValueError("请刷新正文版本后重新选择")
    selected = checked_selection(view, question.selection or Selection())
    if question.selection is None and re.search("这|上述|刚才|它|再看|接着|为什么|依据呢|怎么算|继续|那", question.message):
        last = next((m for m in reversed(history) if m["role"] == "assistant" and m["status"] == "complete"), {})
        if last.get("report_revision") == view.report_revision and last.get("selection"):
            try:
                selected = checked_selection(view, Selection(**last["selection"]))
            except ValueError:
                pass
    number = chapter_number(question.message)
    if number is not None:
        chapters = (view.report or {}).get("chapters", [])
        if 1 <= number <= len(chapters):
            cid = chapters[number-1]["chapter_id"]
            if cid != selected.chapter_id:
                selected = Selection(chapter_id=cid)
        elif view.report:
            raise ValueError("所问章次超出当前报告范围")
    return selected
