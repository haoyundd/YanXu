"""科研成果的版本事务与工作包，不包含命令行或模型执行逻辑。"""

import os
from pathlib import Path

from .contracts import validate
from .evidence import resolve_context
from .ingest import search_evidence
from .materials import changed_files, indexes, source_position
from .research_workflow import (VERSION, add_report, add_research, audit_problems, build_graph,
                               comparison_candidates, gate, paragraph_map, queue, refresh, register_audit)
from .review_plan import supplement_review
from .run_store import RunStore

KINDS = ("research", "report", "forward", "reverse", "global")

def run_root(store, state):
    """解析运行挂载的源目录，迁移时可用 update-sources 重新挂载。"""
    return (store.directory / state["materials"]).resolve()


def relative_materials(store, path):
    """同盘优先保存相对路径，跨盘保留可以显式更新的位置。"""
    directory = Path(path).resolve()
    try:
        return Path(os.path.relpath(directory, store.directory)).as_posix()
    except ValueError:
        return str(directory)


def navigation_list(corpus):
    """为工作包提供短材料地图，完整层次经 navigate 分页。"""
    return [{**{key: source[key] for key in ("source_id", "name", "role", "parse_status", "limitations")},
             "block_count": len(source["blocks"])} for source in corpus["sources"]]


def packet_data(state, kind, target):
    """构建工作包与其实际输入脚印，正向审阅不泄漏先前裁决。"""
    corpus = state["corpus"]
    sources, blocks = indexes(corpus)
    data = {"task": state["task"], "sources": navigation_list(corpus)}
    # 向写作、反审和全局审阅提供强制来源，不把作者规划或任务书带入事实判定。
    if kind in {"report", "reverse", "global"} and state.get("chapter_requirements"):
        data["chapter_requirements"] = [rule for rule in state["chapter_requirements"]
                                        if kind != "reverse" or rule["chapter_id"] == target]
    # 短行很多的任务书往往把最后的章节和验收条件放在末尾。按字符分页并显式标明剩余入口。
    requirements = [item for item in blocks.values() if item["role"] == "requirements" and item["text"].strip()]
    data["requirements"] = []
    remaining = 12000
    for item in requirements:
        text = item["text"][:remaining]
        data["requirements"].append({"evidence_id": item["block_id"], "text": text,
                                     "total_chars": len(item["text"]), "location": item["location"]})
        remaining -= len(text)
        if not remaining:
            if len(data["requirements"]) < len(requirements) or len(text) < len(item["text"]):
                data["requirements_more"] = "任务书还有后文，请通过目录和原文工具继续核对。"
            break
    evidence_ids = {item["evidence_id"] for item in data["requirements"]}
    scopes = [{"source_id": sid, "query": "*"} for sid, source in sources.items() if source["role"] == "requirements"]
    if kind in {"research", "report"}:
        data.update(research=state["research"], current_report=state["report"], issues=audit_problems(state))
        if kind == "report" and state["research"]:
            # 写作拿到的原文归属来自解析器，避免把同一合集中的作者或研究条件混用。
            data["origins"] = {ref["evidence_id"]: source_position(blocks[ref["evidence_id"]])
                               for finding in state["research"]["findings"] for ref in finding["evidence"]
                               if ref["evidence_id"] in blocks}
    elif kind == "forward":
        chapter, paragraph = paragraph_map(state["report"])[target]
        data.update(chapter_id=chapter, paragraph=paragraph, writer_context_id=state.get("writer_context"))
        # 正审只核对这段话能否从原件推出。完整委托要求仍交给写作、章节反审及全局审阅。
        data["task"] = {"title": state["task"].get("title", "")}
        data["requirements"] = []
        data.pop("requirements_more", None)
        data["sources"] = [{"source_id": sid, "name": src["name"]} for sid, src in sources.items()
                           if src["role"] == "reference"]
        evidence_ids, scopes = set(), []
        references = sorted({eid for cite in paragraph["citations"] for eid in cite["evidence_ids"]})
        data["evidence"] = []
        remaining = 12000
        for eid in references:
            block = blocks[eid]
            amount = min(3000, remaining)
            if amount:
                data["evidence"].append({"evidence_id": eid, "source_id": block["source_id"],
                                          **source_position(block), "text": block["text"][:amount],
                                         "total_chars": len(block["text"])})
                remaining -= len(block["text"][:amount])
                evidence_ids.add(eid)
        supplement_review(data, corpus, evidence_ids, scopes)
        # 独立上下文只知道哪些引文可以简写确认，不传递先前的裁决、理由或作者意见。
        if candidates := state.get("recheck_candidates", {}).get(target):
            offered = [int(i) for i in candidates if set(paragraph["citations"][int(i) - 1]["evidence_ids"])
                       <= {e["evidence_id"] for e in data["evidence"] if len(e["text"]) == e["total_chars"]}]
            if offered:
                data["recheck_citations"] = sorted(offered)
        # 仅呈现候选研究编号及支持原文，不把作者的判断传给审阅者。
        research = state["research"] or {}
        questions = {q["id"] for q in research.get("plan", {}).get("questions", [])
                     if q.get("chapter_id") == chapter}
        data["finding_candidates"] = [
            {"finding_id": item["id"], "evidence_ids": list(dict.fromkeys(
                ref["evidence_id"] for ref in item["evidence"] if ref["relation"] == "supports"))}
            for item in research.get("findings", [])
            if item["question_id"] in questions or any(ref["evidence_id"] in references for ref in item["evidence"])
        ]
    else:
        # 反向及全局检查有所有原材料入口，新来源加入时必须重查。
        scopes.append({"source_id": None, "query": "*"})
        data.update(chapters=[chapter for chapter in state["report"]["chapters"]
                              if kind == "global" or chapter["chapter_id"] == target],
                    question_scope=(state["research"] or {}).get("plan"),
                    writer_context_id=state.get("writer_context"))
        if kind == "global":
            data["comparison_candidates"] = comparison_candidates(state)
    return {"kind": kind, "target": target, "data": data,
            "footprint": {"evidence_ids": sorted(evidence_ids), "scopes": scopes, "reads": []}}


def issue_packet(conn, revision, state, kind, target):
    """默认领取下一项，允许显式补研究、修订或重新审阅既有对象。"""
    queued, targets = queue(state)
    kind = kind or ("report" if queued == "revision" else queued)
    if kind not in KINDS:
        raise ValueError("当前没有可领取的工作")
    expected = {"research": ["research"], "report": ["report"], "global": ["report"]}
    if state["report"]:
        expected.update(forward=list(paragraph_map(state["report"])),
                        reverse=[chapter["chapter_id"] for chapter in state["report"]["chapters"]])
    permitted = expected.get(kind, [])
    if kind == "report" and (not state["research"] or queued == "research"):
        raise ValueError("请先完成当前材料的研究")
    if kind in {"forward", "reverse", "global"} and queued in {"research", "report"}:
        raise ValueError("当前研究或正式稿未就绪")
    if kind == "global" and queued not in {"global", "delivery", "revision"}:
        raise ValueError("请先完成双向审阅")
    if not permitted:
        raise ValueError("当前阶段没有该类对象")
    target = target or next((item for item in targets if item in permitted and kind == queued), permitted[0])
    if target not in permitted:
        raise ValueError("目标不属于当前报告")
    packet = packet_data(state, kind, target)
    identifier = RunStore.issue(conn, revision, packet)
    return {"contract_version": VERSION, "packet_id": identifier, "revision": revision,
            **{key: packet[key] for key in ("kind", "target", "data")}}


def lookup(command, conn, revision, state, *, packet_id=None, evidence=None, neighbors=1, offset=0, limit=None, source_id=None, query=None):
    """按导航读取原文，并将主动读取和检索范围记入工作包。"""
    limit = limit if limit is not None else (12000 if command == "read" else 10)
    _, blocks = indexes(state["corpus"])
    packet = RunStore.packet(conn, packet_id, revision) if packet_id else None
    if command == "context":
        if not 0 <= neighbors <= 3:
            raise ValueError("邻文范围限于前后各三块")
        context = resolve_context(state["corpus"], evidence, neighbor_blocks=neighbors)
        response = {key: context[key] for key in ("evidence_id", "location", "locator", "section_path", "boundary", "limitations")}
        response["blocks"] = []
        remaining = 16000
        for block in [context["anchor"], *context["unit_blocks"], *context["context_blocks"]]:
            if remaining <= 0:
                break
            if any(item["evidence_id"] == block["block_id"] for item in response["blocks"]):
                continue
            fragment = block["text"][:remaining]
            response["blocks"].append({"evidence_id": block["block_id"], **source_position(block),
                                       "text": fragment, "total_chars": len(block["text"])})
            remaining -= len(fragment)
        evidence_ids = [item["evidence_id"] for item in response["blocks"]]
        if packet:
            packet["footprint"]["reads"] = sorted(set(packet["footprint"].get("reads", [])) | set(evidence_ids))
    elif command == "read":
        block = blocks.get(evidence)
        if block is None:
            raise ValueError("证据不存在")
        if not 0 <= offset <= len(block["text"]) or not 1 <= limit <= 20000:
            raise ValueError("原文分页偏移或长度超出范围")
        end = offset + limit
        response = {**block, "text": block["text"][offset:end], "offset": offset,
                    "total_chars": len(block["text"]), "next_offset": end if end < len(block["text"]) else None}
        evidence_ids = [evidence]
        if packet:
            packet["footprint"]["reads"] = sorted(set(packet["footprint"].get("reads", [])) | {evidence})
    else:
        ids = {source["source_id"] for source in state["corpus"]["sources"] if source["role"] == "reference"}
        if source_id is not None and source_id not in ids:
            raise ValueError("检索来源不属于当前参考材料")
        if not 1 <= limit <= 25 or not query.strip():
            raise ValueError("检索要求非空词及 1 至 25 条结果")
        candidates = {"sources": [s for s in state["corpus"]["sources"]
                                  if s["source_id"] in ids and (not source_id or s["source_id"] == source_id)]}
        entries = search_evidence(candidates, query, limit)
        for entry in entries:
            if path := blocks[entry["block_id"]].get("section_path"):
                entry["section_path"] = path
        evidence_ids = [entry["block_id"] for entry in entries]
        response = {"items": entries, "query": query, "source_id": source_id}
        if packet:
            mark = {"source_id": source_id, "query": query}
            if mark not in packet["footprint"]["scopes"]:
                packet["footprint"]["scopes"].append(mark)
    if packet:
        packet["footprint"]["evidence_ids"] = sorted(set(packet["footprint"]["evidence_ids"]) | set(evidence_ids))
        RunStore.trace(conn, packet_id, packet)
    return {"contract_version": VERSION, **response}


def apply_submission(payload, conn, revision, state):
    """工作结果与消耗凭据、事件同时落库。"""
    validate("submission", payload)
    packet = RunStore.packet(conn, payload["packet_id"], revision)
    kind, data = packet["kind"], payload["result"]
    validate({"research": "research", "report": "reportResult", "forward": "forward",
              "reverse": "reverse", "global": "reverse"}[kind], data)
    action = add_research if kind == "research" else add_report
    details = action(state, data) if kind in {"research", "report"} else register_audit(state, packet, data)
    if kind == "report" and "writer_context" in data:
        state["writer_context"] = data["writer_context"]
    RunStore.consume(conn, payload["packet_id"])
    RunStore.save(conn, revision + 1, state, "submitted_" + kind,
                  {"target": packet["target"], "packet_id": payload["packet_id"], "result": details,
                   "registered": data if kind in {"research", "report"} else details})
    return {"contract_version": VERSION, "registered": kind, "revision": revision + 1, "target": packet["target"]}


def check_current(state, store):
    """复核磁盘材料后给出当前门控，旧解析只能用于审阅稿。"""
    result = gate(state)
    if changed := changed_files(run_root(store, state), state["corpus"]):
        result["errors"].append({"code": "material_version_changed", "paths": changed})
        result["content_passed"] = False
    return result


