"""大稿按章修订。只缩小模型本轮可写范围，登记和验收仍以完整报告为单位。"""

from math import ceil


def revision_batches(data):
    """按问题的真实归属分组，跨章或无法定位的问题仍由全稿处理。"""
    report = data.get("current_report")
    if not report or data["task"]["min_length"] <= 2000 or len(report["chapters"]) < 2:
        return []
    groups = {chapter["chapter_id"]: [] for chapter in report["chapters"]}
    owners = {p["paragraph_id"]: c["chapter_id"] for c in report["chapters"] for p in c["paragraphs"]}
    for index, issue in enumerate(data.get("issues", [])):
        target = issue.get("target")
        if issue["code"] == "global_issue":
            return []
        chapter = target if issue["code"] in {"reverse_issue", "required_sources"} else owners.get(target)
        if chapter not in groups:
            return []
        groups[chapter].append(index)
    return [(c, groups[c["chapter_id"]]) for c in report["chapters"] if groups[c["chapter_id"]]]


def scope_revision(data, batch, count_chars):
    """仅投递本章问题、本章引文和适用的研究认识，按原章篇幅分配全稿最低字数。"""
    chapter, indices = batch
    cid = chapter["chapter_id"]
    report = data["current_report"]
    total = sum(count_chars(item) for item in report["chapters"])
    minimum = ceil(count_chars(chapter) * data["task"]["min_length"] / max(1, total))
    data["revision_scope"] = {"chapter_id": cid, "min_chars": minimum}
    data["current_report"] = {**report, "chapters": [chapter]}
    data["issues"] = [data["issues"][i] for i in indices]
    data["chapter_requirements"] = [r for r in data.get("chapter_requirements", []) if r["chapter_id"] == cid]
    research = data.get("research")
    if research:
        questions = {q["id"] for q in research["plan"]["questions"] if q.get("chapter_id") == cid}
        linked = {fid for p in chapter["paragraphs"] for fid in p["finding_ids"]}
        related = [f for f in research["findings"] if f["id"] in linked or f["question_id"] in questions]
        # 无关联时留空。不能让无关章节的研究编号成为填补依据缺口的选项。
        # 修订也要能看到原件措辞和归属，特别是原发现本身已被审阅者质疑时。发送前由 model_data 压缩元数据。
        research["findings"] = related


def compact_feedback(feedback):
    """保留原句、理由和真实证据。相同的转述和已通过算式无需在修订输入中重复。"""
    result = []
    for claim in feedback:
        item = dict(claim)
        if item.get("statement") == item.get("quote"):
            item.pop("statement", None)
        item["numeric_results"] = [r for r in item.get("numeric_results", []) if r["status"] != "pass"]
        item["evidence"] = [{key: ref[key] for key in ("evidence_id", "relation", "quote")}
                            for ref in item.get("evidence", [])]
        result.append(item)
    return result


def paragraph_brief(data, count_chars):
    """正文篇幅富余时，为待改段落分配建议篇幅。已通过的正文计入下限，标题和手动修订不参与。"""
    scope = data["revision_scope"]
    chapter = data["current_report"]["chapters"][0]
    minimum = scope["min_chars"]
    if data.get("user_scope") or not minimum or count_chars(chapter) <= 1.5 * minimum:
        return None
    targets = {issue.get("target") for issue in data.get("issues", [])}
    body = [p for p in chapter["paragraphs"] if p["role"] == "body"]
    affected = [p["paragraph_id"] for p in body if p["paragraph_id"] in targets]
    if not affected:
        return None
    kept = count_chars({**chapter, "paragraphs": [p for p in body if p["paragraph_id"] not in targets]})
    # 以全章均值为参考，不能因保留段已达标，就把其他问题段压成没有依据的孤立结论。
    target = ceil(1.25 * max(minimum / len(body), (minimum - kept) / len(affected)))
    return {"paragraph_ids": affected, "suggested_chars_each": target, "retained_chars": kept}


def scope_manual(data, scope, count_chars):
    """缩小本次模型写作输入。待审问题按正文归属过滤，其他章节不进入这次编辑。"""
    cid, pid = scope["chapter_id"], scope["paragraph_id"]
    data["user_scope"] = scope
    if not cid:
        return
    report = data["current_report"]
    chapter = next(c for c in report["chapters"] if c["chapter_id"] == cid)
    ids = {p["paragraph_id"] for p in chapter["paragraphs"] if not pid or p["paragraph_id"] == pid}
    if not ids:
        raise ValueError("目标段落已变化，无法执行修订")
    targets = ids if pid else ids | {cid}
    indices = [i for i, item in enumerate(data.get("issues", [])) if item.get("target") in targets]
    if pid:
        chapter = {**chapter, "paragraphs": [p for p in chapter["paragraphs"] if p["paragraph_id"] == pid]}
    required = data["task"]["min_length"] - sum(count_chars(c) for c in report["chapters"]) + count_chars(chapter)
    scope_revision(data, (chapter, indices), count_chars)
    data["revision_scope"]["min_chars"] = max(0, required)


def merge_manual(original, partial, scope):
    """仅将确认的目标写回原始报告。模型即使提交完整对象，也无权替换其他正文、标题或顺序。"""
    cid, pid = scope["chapter_id"], scope["paragraph_id"]
    if not cid:
        result = partial
    else:
        supplied = partial["chapters"]
        before = next(c for c in original["chapters"] if c["chapter_id"] == cid)
        if (len(supplied) != 1 or supplied[0]["chapter_id"] != cid or supplied[0]["title"] != before["title"]
                or original["title"] != partial["title"]):
            raise ValueError("仅可修订确认的章节正文")
        after = supplied[0]
        ids = [p["paragraph_id"] for p in after["paragraphs"]]
        others = {p["paragraph_id"] for c in original["chapters"] if c["chapter_id"] != cid for p in c["paragraphs"]}
        if set(ids) & others or len(ids) != len(set(ids)):
            raise ValueError("段落编号重复或属于其他章节")
        if pid:
            if ids != [pid]:
                raise ValueError("只允许替换已确认的段落，不可增删或改动其他段落")
            after = {**before, "paragraphs": [after["paragraphs"][0] if p["paragraph_id"] == pid else p
                                             for p in before["paragraphs"]]}
        elif ids[:len(before["paragraphs"])] != [p["paragraph_id"] for p in before["paragraphs"]]:
            raise ValueError("请保留本章原有段落的编号和顺序")
        result = {**original, "chapters": [after if c["chapter_id"] == cid else c for c in original["chapters"]]}
    if result == original:
        raise ValueError("本次未实际修改任何文字、引文或研究关联，请按确认的目标修订")
    return result
