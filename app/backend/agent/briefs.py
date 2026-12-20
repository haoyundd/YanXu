"""为各科研角色准备必要原文和上下文。这里不产生结论或审阅裁决。"""

import re

from ..research.source_requirements import chapter_focus, chapter_source_rules
from ..research.topics import topic_questions, validate_plan, validate_topic


class MaterialIds:
    """仅在模型与工具之间用短编号。映射由当前工作包的目录重建，登记和原文仍使用完整编号。"""

    _prefix = re.compile(r"^(src:[a-f0-9]{32}|D[0-9]+)(?=:|$)")
    _fields = {"source_id", "source_ids", "evidence_id", "evidence_ids", "node_id", "parent_id"}

    def __init__(self, sources):
        """参考资料排在委托书前，正审省略委托书时仍维持同一套编号。兼容非标准编号的旧任务。"""
        ordered = sorted(sources, key=lambda s: (s.get("role") == "requirements", s["source_id"]))
        ids = [source["source_id"] for source in ordered]
        self.short = {sid: f"D{i}" for i, sid in enumerate(ids, 1)} if all(
            re.fullmatch(r"src:[a-f0-9]{32}", sid) for sid in ids) else {}
        self.full = {alias: sid for sid, alias in self.short.items()}

    def apply(self, value, *, restore=False, field=""):
        """只转换契约中的标识字段及出处字典的键。正文、用户要求、原文、表格值和坐标逐字保留。"""
        mapping = self.full if restore else self.short
        if not mapping:
            return value
        if isinstance(value, dict):
            if field == "origins":
                return {self.apply(k, restore=restore, field="evidence_id"): v for k, v in value.items()}
            return {k: self.apply(v, restore=restore, field=k) for k, v in value.items()}
        if isinstance(value, list):
            return [self.apply(v, restore=restore, field=field) for v in value]
        if isinstance(value, str) and field in self._fields:
            return self._prefix.sub(lambda m: mapping.get(m[0], m[0]), value)
        return value

    def resolve(self, identifier):
        """工具单个参数可传本包短编号，也可传旧检查点中的完整编号。"""
        return self.apply(identifier, restore=True, field="evidence_id")


def lookup_allowance(task, status, progress, data, drafted):
    """按剩余调用和实测平均用量调节额外取证轮数，保留必要补查和提交。硬限额仍由 RunMeter 逐次执行。"""
    settings, used = task.get("run_settings", {}), task.get("usage", {})
    work = status.get("remaining_work", 0)
    if progress or data.get("writing_scope"):
        plan = progress["plan"] if progress else data["research"]["plan"]
        count = len(data.get("task", {}).get("chapters") or plan.get("chapters", []))
        # 按目标篇幅和自然段估算一次正反审与一次完整返工，合稿后立即换成实际数量。
        paragraphs = max(5 * count, data.get("task", {}).get("min_length", 0) // 250)
        work = 2 * (paragraphs + count) + count + (count - drafted) + 1
        if progress:
            work += count - progress["next"]
    if not work or not used or not settings:
        return None
    calls = settings["max_calls"] - used["calls"]
    if settings["max_tokens"] is not None and used["calls"] and used["tokens"]:
        remaining = settings["max_tokens"] - used["tokens"] - used.get("reserved_tokens", 0)
        calls = min(calls, remaining * used["calls"] // used["tokens"])
    # 先给每个后续对象一次提交机会。限制额外工具往返，不删除待审对象或降低通过标准。
    return max(1, (calls - 1) // work)


def needs_topics(data):
    """多来源长文分开规划与取证。小任务仍可一次完成研究，避免额外模型调用。"""
    task = data["task"]
    return (task.get("min_length", 0) > 2000 or len(task.get("chapters", [])) > 1) and (
        sum(s["role"] == "reference" for s in data["sources"]) > 1)


def start_topics(plan, task, corpus):
    """目录与材料编号先通过校验，随后按实际标题提取要求，保证逐章取证能稳定恢复。"""
    validate_plan(plan, task.get("chapters", []))
    roles = {s["source_id"]: s["role"] for s in corpus["sources"]}
    questions = []
    for question in plan["questions"]:
        # 委托书已作为任务要求提供。它与真实参考材料并列时只从检索范围移除，不改动模型原始回执。
        selected = [sid for sid in question["source_ids"] if roles.get(sid) != "requirements"]
        if not selected or any(roles.get(sid) != "reference" for sid in selected):
            raise ValueError(f"问题 {question['id']} 只可选择目录中的 reference 文件 source_id")
        questions.append({**question, "source_ids": selected})
    return {"plan": {**plan, "questions": questions}, "next": 0, "findings": [],
            "focus": chapter_focus(corpus, plan["chapters"]),
            "rules": chapter_source_rules(corpus, plan["chapters"])}


def topic_scope(progress):
    """一个问题组共享一次取证上下文，已经完成的主题不重复发送。"""
    plan = progress["plan"]
    chapter = plan["chapters"][progress["next"]]
    cid = chapter["chapter_id"]
    return {**chapter, "questions": topic_questions(plan, cid),
            "rules": [rule for rule in progress["rules"] if rule["chapter_id"] == cid]}


def finish_topic(progress, topic, findings, names):
    """仅合并校验过的当前主题，按登记顺序统一分配发现编号；失败不污染已保存的检查点。"""
    validate_topic(topic, findings, names)
    combined = list(progress["findings"])
    for finding in findings:
        combined.append({**finding, "id": f"f{len(combined) + 1}"})
    return {**progress, "next": progress["next"] + 1, "findings": combined}


def select_reading(data, kind, progress=None):
    """从主问题和章节要求规划一次取证。反审另外搜索已引原文以外的材料。"""
    topic = data.get("topic")
    if topic:
        questions, rules = topic["questions"], topic["rules"]
        title = (progress or {}).get("focus", {}).get(topic["chapter_id"]) or topic["title"]
        excluded = set()
    elif kind == "reverse":
        chapter = data["chapters"][0]
        title = chapter["title"]
        questions = topic_questions(data.get("question_scope") or {}, chapter["chapter_id"])
        rules = data.get("chapter_requirements", [])
        excluded = {eid for p in chapter["paragraphs"] for cite in p["citations"] for eid in cite["evidence_ids"]}
    elif kind == "report" and data.get("revision_scope") and data.get("sources") and not data.get("user_scope"):
        # 缺少材料的工单先打开真正的原件；纯格式补正、已有明确数值结论的工单不重复检索。
        issues = [p for p in data.get("issues", []) if p["code"] in {
            "required_sources", "semantic_insufficient", "semantic_unsupported", "reverse_issue"}]
        if not issues:
            return None
        chapter = data["current_report"]["chapters"][0]
        questions = topic_questions((data.get("research") or {}).get("plan", {}), chapter["chapter_id"])
        rules = [*data.get("chapter_requirements", []),
                 *({"sources": issue["missing"]} for issue in issues if issue.get("missing"))]
        title = " ".join([chapter["title"], *(p.get("detail", {}).get("description", "")[:100] for p in issues)])
        excluded = {eid for p in chapter["paragraphs"] for cite in p["citations"] for eid in cite["evidence_ids"]}
    else:
        return None
    required = {name for rule in rules for name in rule["sources"]}
    preferred = [s["source_id"] for s in data["sources"] if s["name"] in required]
    preferred.extend(sid for q in questions for sid in q["source_ids"])
    query = " ".join([title, *(q["question"] for q in questions)])
    return query, list(dict.fromkeys(preferred)), excluded


def model_data(data):
    """只压缩提交给模型的副本，原文、坐标、版本和完整任务要求仍由工作包保管。"""
    result = {k: v for k, v in data.items() if k != "writer_context_id"}
    if result.get("requirements"):
        # 任务要求只能作指令，省略可被误当成参考资料的证据编号；分页情况仍保留。
        if not result.get("requirements_more"):
            result["requirements"] = "\n".join(item["text"] for item in result["requirements"])
    if result.get("sources"):
        result["sources"] = [{k: value for k, value in src.items() if k != "limitations" or value}
                             for src in result["sources"]]
    if data.get("topic") and data.get("excerpts"):
        # 短文连续原段已有标题和发言人。保留出处与原文，省略重复的章节路径及长度。
        result["excerpts"] = [{key: item[key] for key in ("source", "evidence_id", "passage_id", "text")}
                              for item in data["excerpts"]]
    research = result.get("research")
    scope = data.get("writing_scope") or data.get("revision_scope")
    origins = result.pop("origins", {})
    if origins and research:
        # 每个位置只传一次，只包含本次写作能看到的发现。
        visible = {ref["evidence_id"] for f in research["findings"] for ref in f["evidence"]}
        result["origins"] = {eid: location for eid, location in origins.items() if eid in visible}
    if research and scope:
        # 只发送本章问题，保留完整目录供衔接。原文只保留一次，不重复传送字符坐标。
        plan = research["plan"]
        result["research"] = {
            "plan": {**plan, "questions": topic_questions(plan, scope["chapter_id"])},
            "findings": [{**f, "evidence": [
                {k: r[k] for k in ("evidence_id", "relation", "quote") if k in r}
                for r in f["evidence"]]} for f in research["findings"]]}
    report = result.get("current_report")
    if report and report.get("chapters"):
        # 每个引用片段直接携带证据，不再同时传一份正文及一份重复的引文全文。
        result["current_report"] = {**report, "chapters": [
            {**ch, "paragraphs": [editable_paragraph(p) for p in ch["paragraphs"]]}
            for ch in report["chapters"]]}
    if result.get("chapters"):
        # 全文只传一次，段落结构、引文边界与材料身份仍可还原，移除作者内部关联。
        result["chapters"] = [
            {**chapter, "paragraphs": [
                {"paragraph_id": p["paragraph_id"], "text": p["text"], "citations": [
                    {"start": c["start"], "end": c["start"] + len(c["text"]), "evidence_ids": c["evidence_ids"]}
                    for c in p["citations"]]} for p in chapter["paragraphs"]]}
            for chapter in result["chapters"]]
        result.pop("question_scope", None)
    return result


def editable_paragraph(paragraph):
    """按已有引文边界恢复模型写作片段，区分无引文分析和事实，逐字保留其余文字。"""
    text = paragraph["text"]
    parts, cursor = [], 0
    for cite in sorted(paragraph["citations"], key=lambda c: c["start"]):
        start = cite["start"]
        if start < cursor or not text.startswith(cite["text"], start):
            return paragraph  # 兼容旧稿的重叠引文，不能丢失任何正文。
        if start > cursor:
            parts.append({"text": text[cursor:start], "evidence_ids": []})
        parts.append({"text": cite["text"], "evidence_ids": cite["evidence_ids"]})
        cursor = start + len(cite["text"])
    if text[cursor:]:
        parts.append({"text": text[cursor:], "evidence_ids": []})
    return {"paragraph_id": paragraph["paragraph_id"], "role": paragraph["role"],
            "finding_ids": paragraph["finding_ids"], "segments": parts}
