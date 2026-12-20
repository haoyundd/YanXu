"""把主 Agent 的研究计划拆为可独立取证的主题，按原件选择候选片段。"""

from .cross_source import cross_source_candidates
from .source_requirements import SourceGap, source_gaps


def validate_plan(plan, required=()):
    """按指定章节或模型自己拟定的目录逐项检查，问题总数相等并不代表覆盖一致。"""
    chapters = plan.get("chapters") or required
    if required and chapters != required:
        raise ValueError("研究目录须与任务指定的章节一致")
    questions = plan["questions"]
    if len({q["id"] for q in questions}) != len(questions):
        raise ValueError("请为每个研究问题分配唯一编号")
    if chapters:
        expected = {c["chapter_id"] for c in chapters}
        present = {q["chapter_id"] for q in questions}
        if len(expected) != len(chapters):
            raise ValueError("章节编号重复")
        if expected != present:
            raise ValueError(f"研究问题遗漏章节 {sorted(expected - present)}，目录外章节 {sorted(present - expected)}")


def topic_questions(plan, chapter_id):
    """仅选择本章问题，查不到时不把其他主题的结论冒充当前研究。"""
    return [q for q in plan["questions"] if q["chapter_id"] == chapter_id]


def validate_topic(topic, findings, sources):
    """核对当前主题的问题、支持原文及明确必引来源。原文的语义支持交给独立审阅。"""
    questions = {q["id"] for q in topic["questions"]}
    answered = {f["question_id"] for f in findings}
    if answered != questions:
        raise ValueError(f"请补查尚未回答的问题 {sorted(questions - answered)}，移除本章以外编号 {sorted(answered - questions)}")
    cited = set()
    for finding in findings:
        supports = [r for r in finding["evidence"] if r["relation"] == "supports"]
        if not supports:
            raise ValueError(f"研究问题 {finding['question_id']} 的认识需要实际支持原文，请补查或收窄结论")
        cited.update(sources.get(ref["evidence_id"]) for ref in supports)
    gaps = list(source_gaps(topic["rules"], topic["chapter_id"], cited))
    if gaps:
        raise SourceGap(gaps)


def _with_context(sources, preferred, selected, excluded, budget):
    """在主题取证时按原件顺序读完短文。大表另读表尾，长文保留检索命中的局部原文。"""
    ranges = {hit["evidence_id"]: (hit["start"], hit["end"]) for hit in selected}
    for sid in dict.fromkeys(preferred):
        if sid not in sources:
            continue
        blocks = sources[sid]["blocks"]
        # 表尾可能有汇总、注释或普通明细，三者都只作为原文呈现，不擅自认定其统计含义。
        if blocks[-1].get("locator", {}).get("kind") == "sheet_row":
            blocks = blocks[-4:]
        # 即使正文很短，两百个独立块的标识与区间也会明显挤占模型上下文。
        if len(blocks) > 96:
            continue
        cost = sum(len(b["text"]) for b in blocks)
        if cost > min(6400, budget):
            continue
        budget -= cost
        for block in blocks:
            if block["block_id"] not in excluded:
                ranges[block["block_id"]] = (0, len(block["text"]))
    return [(b["block_id"], *ranges[b["block_id"]]) for src in sources.values() for b in src["blocks"]
            if b["block_id"] in ranges]


def select_excerpts(corpus, query, preferred, excluded=(), *, limit=8, size=480, context_chars=0):
    """优先每份指定原件各选一处，再跨文件补查。排除表头和空行，不以命中代替支持判断。"""
    sources = {}
    for source in corpus["sources"]:
        if source["role"] != "reference":
            continue
        blocks = []
        for block in source["blocks"]:
            loc = block.get("locator", {})
            # 目录可经导航工具展开，条目本身不作为研究发现的候选事实。
            if any(title.strip().casefold() in {"目录", "contents", "table of contents"}
                   for title in block.get("section_path", ())):
                continue
            if loc.get("kind") == "sheet_row" and loc.get("row") == loc.get("header_row"):
                continue
            if block["text"].strip():
                blocks.append(block)
        if blocks:
            sources[source["source_id"]] = {**source, "blocks": blocks}
    selected = []
    skipped = set(excluded)
    for sid in dict.fromkeys(preferred):
        if sid not in sources or len(selected) >= limit:
            continue
        source = sources[sid]
        hit = cross_source_candidates({"sources": [source]}, query, skipped, limit=1, max_chars=size)
        if not hit:
            # 文件编号已由规划者选定。无关键词命中时提供一处入口，保留目录和全文补读能力。
            block = next((b for b in source["blocks"] if b["block_id"] not in skipped), None)
            if not block:
                continue
            hit = [{"evidence_id": block["block_id"], "start": 0, "end": min(size, len(block["text"]))}]
        selected.extend(hit)
        skipped.add(hit[0]["evidence_id"])
    if len(selected) < limit:
        selected.extend(cross_source_candidates({"sources": list(sources.values())}, query, skipped,
                                                limit=limit - len(selected), max_chars=size))
    if context_chars and selected:
        return _with_context(sources, preferred, selected, set(excluded), context_chars)
    return [(hit["evidence_id"], hit["start"], hit["end"]) for hit in selected]
