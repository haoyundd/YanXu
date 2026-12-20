"""将材料研究、实际正文和双向审阅组织成可增量更新的工作流。"""

from copy import deepcopy
from fractions import Fraction
import re

from .evidence_graph import fingerprint, impact, make_graph
from .materials import indexes
from .verification import INTERVAL, STRONG_NUMERIC, _units, check_numeric, interval_result
from .review_plan import signals
from .source_requirements import chapter_source_rules, source_gaps
from .topics import validate_plan

VERSION = "1.0"
AUDIT_POLICY = "hybrid-review-5.0.0"
PASSING = {"supported", "qualified"}


class EvidenceRelationError(ValueError):
    """本地校验保留受影响的原句，对外仅反馈下标及关系字段。"""

    def __init__(self, index, relation, quote):
        """模型修正反馈不携带稿件文字，原句只供本机直接调用领域函数时排查。"""
        self.feedback = (f"claims[{index}] 的裁决需要至少一条 evidence.relation={relation} 的原文。"
                         "请重新核对该事实及其归属。证据不足时保留具体异议并选择 insufficient，不可补造证据。")
        super().__init__(f"【{quote[:80]}】{self.feedback}")


def paragraph_map(report):
    """建立正文索引，保留段落所属章节。"""
    return {paragraph["paragraph_id"]: (chapter["chapter_id"], paragraph)
            for chapter in (report or {}).get("chapters", []) for paragraph in chapter["paragraphs"]}


def node_id(kind, identifier):
    """使报告的局部标识与图节点命名空间相互独立。"""
    return f"{kind.lower()}:{identifier}"


def audit_key(kind, target):
    """同一对象的一类审阅最多有一个当前结果。"""
    return f"{kind}:{target}"


def reference(ref, blocks, *, material_only=True):
    """严格校验半开区间，拒绝重复字符串猜位置或把任务说明当事实。"""
    block = blocks.get(ref["evidence_id"])
    if block is None or (material_only and block["role"] != "reference"):
        raise ValueError("证据不存在或不属于参考材料")
    span(ref, block["text"])
    return block


def span(anchor, text):
    """将引用和主张绑定到精确 Unicode 字符区间。"""
    if not 0 <= anchor["start"] < anchor["end"] <= len(text) or text[anchor["start"]:anchor["end"]] != anchor["quote"]:
        raise ValueError("原文或正文锚点与实际跨度不一致")


def key_index(items, field):
    """拒绝同次提交重复标识，避免后项悄悄覆盖前项。"""
    indexed = {item[field]: item for item in items}
    if len(indexed) != len(items):
        raise ValueError(f"重复标识：{field}")
    return indexed


def research_basis(state):
    """只绑定已用原文及要求版本，并识别失去的研究范围。"""
    research = state["research"]
    if research is None:
        return None
    sources, blocks = indexes(state["corpus"])
    return fingerprint({
        "requirements": {sid: source["sha256"] for sid, source in sources.items() if source["role"] == "requirements"},
        "scope_exists": {sid: sid in sources for q in research["plan"]["questions"] for sid in q["source_ids"]},
        "evidence": {eid: blocks.get(eid, {}).get("fingerprint") for finding in research["findings"]
                     for ref in finding["evidence"] if (eid := ref["evidence_id"])},
    })


def active_findings(state):
    """从唯一已登记的研究结果获取当前认识。"""
    return key_index((state["research"] or {}).get("findings", []), "id")


def build_graph(state):
    """规范化图的派生层，分开展示关系和用于失效的实际依赖。"""
    sources, blocks = indexes(state["corpus"])
    findings = active_findings(state)
    paragraphs = paragraph_map(state["report"])
    nodes, links = {}, set()

    def add(identifier, kind, data, basis=None, digest=None):
        """从确定性数据生成与对象身份分离的内容版本。"""
        nodes[identifier] = {"id": identifier, "kind": kind, "fingerprint": digest or fingerprint(data if basis is None else basis),
                             "data": data}

    def edge(source, target, kind):
        """用有向边精确表示依赖或研究关系，最后统一验证端点。"""
        links.add((source, target, kind))

    for identifier, source in sources.items():
        meta = {key: value for key, value in source.items() if key != "blocks"}
        add(identifier, "Source", meta, {**meta, "blocks": [block["fingerprint"] for block in source["blocks"]]})
    for identifier, block in blocks.items():
        add(identifier, "Evidence", {"source_id": block["source_id"], "location": block["location"],
                                    "locator": block["locator"], "preview": block["text"][:180]}, digest=block["fingerprint"])
        # 文件容器变动不自动使未改动的证据块失效。
        edge(identifier, block["source_id"], "derived_from")
    for identifier, finding in findings.items():
        nid = node_id("Finding", identifier)
        add(nid, "Finding", finding)
        for ref in finding["evidence"]:
            eid = ref["evidence_id"]
            edge(eid, nid, ref["relation"])
            edge(nid, eid, "depends_on")
    for identifier, (chapter, paragraph) in paragraphs.items():
        nid = node_id("Paragraph", identifier)
        add(nid, "Paragraph", {"chapter_id": chapter, "paragraph_id": identifier, "text": paragraph["text"]},
            [chapter, paragraph])
        for fid in paragraph["finding_ids"]:
            edge(nid, node_id("Finding", fid), "depends_on")
        for citation in paragraph["citations"]:
            for eid in citation["evidence_ids"]:
                edge(nid, eid, "references")
                edge(nid, eid, "depends_on")
    for identifier, audit in state["audits"].items():
        if audit["kind"] == "forward" and audit["target"] not in paragraphs:
            continue
        aid = node_id("Audit", identifier)
        members = [pid for pid, (chapter, _) in paragraphs.items()
                   if audit["kind"] == "global" or
                   (audit["kind"] == "reverse" and chapter == audit["target"]) or
                   (audit["kind"] == "forward" and pid == audit["target"])]
        structure = [{"id": chapter["chapter_id"], "title": chapter["title"]} for chapter in state["report"]["chapters"]
                     if audit["kind"] == "global" or chapter["chapter_id"] == audit["target"]]
        add(aid, "Audit", audit, [audit, members, structure,
                                 state["report"]["title"] if audit["kind"] == "global" else None])
        for pid in members:
            edge(aid, node_id("Paragraph", pid), "depends_on")
        for eid in audit["evidence_ids"]:
            edge(aid, eid, "depends_on")
        for scope in audit["scopes"]:
            for sid in sources if scope["source_id"] is None else [scope["source_id"]]:
                edge(aid, sid, "depends_on")
        if audit["kind"] in {"reverse", "global"}:
            for fid in findings:
                edge(aid, node_id("Finding", fid), "depends_on")
        for claim in audit.get("claims", []):
            cid = claim["claim_id"]
            add(cid, "Claim", claim)
            pid = node_id("Paragraph", audit["target"])
            edge(cid, pid, "derived_from")
            edge(cid, pid, "depends_on")
            edge(aid, cid, "depends_on")
            for fid in claim["finding_ids"]:
                edge(cid, node_id("Finding", fid), "depends_on")
            for ref in claim["evidence"]:
                eid = ref["evidence_id"]
                edge(eid, cid, ref["relation"])
                edge(cid, eid, "depends_on")
    # 缺失端点由前后两张图对比识别，当前导出图不会生成悬挂边。
    edges = [{"source": source, "target": target, "kind": kind} for source, target, kind in sorted(links)
             if source in nodes and target in nodes]
    return make_graph(list(nodes.values()), edges)


def refresh(state, previous, strategy=None):
    """用前后版本差异撤销审阅，并登记当前可复用记录和原因。"""
    # 换材料、补研究、强制重审都会切断上一次修稿产生的快捷确认资格。
    state.pop("recheck_candidates", None)
    current = build_graph(state)
    changes = impact(previous, current)
    affected = set(changes["direct"]) | set(changes["indirect"])
    stale, reused = [], []
    full = (strategy or state["strategy"]) == "full"
    for identifier, audit in state["audits"].items():
        if audit["status"] != "current":
            continue
        if full or node_id("Audit", identifier) in affected or audit["policy"] != AUDIT_POLICY:
            audit["status"] = "stale"
            stale.append(identifier)
        else:
            reused.append(identifier)
    state["last_impact"] = {**changes, "stale_audits": sorted(stale), "reused_audits": sorted(reused),
                            "strategy": "full" if full else "incremental"}
    return state["last_impact"]


def add_research(state, result):
    """登记问题、章节覆盖和原文依据，允许研究推进时补充或更新认识。"""
    sources, blocks = indexes(state["corpus"])
    plan = result["plan"]
    questions = key_index(plan["questions"], "id")
    for question in questions.values():
        if not set(question["source_ids"]) <= {sid for sid, source in sources.items() if source["role"] == "reference"}:
            raise ValueError("研究问题范围必须是当前参考材料")
    validate_plan(plan, state["task"].get("chapters", []))
    for finding in key_index(result["findings"], "id").values():
        if finding["question_id"] not in questions:
            raise ValueError("研究认识缺少有效问题")
        for ref in finding["evidence"]:
            block = reference(ref, blocks)
            if block["source_id"] not in questions[finding["question_id"]]["source_ids"]:
                raise ValueError("研究认识超出已登记问题的材料范围")
        if not any(ref["relation"] == "supports" for ref in finding["evidence"]):
            raise ValueError("研究认识需要至少一条实际原文支持")
    missing = set(questions) - {f["question_id"] for f in result["findings"]}
    if missing:
        raise ValueError(f"请为尚无研究依据的问题补查原文或说明证据边界：{sorted(missing)}")
    previous = build_graph(state)
    state["research"] = deepcopy(result)
    # 只在登记研究时从当前原件提取，恢复历史任务不会追溯改变当时的验收条件。
    chapters = state["task"].get("chapters") or plan.get("chapters", [])
    state["chapter_requirements"] = chapter_source_rules(state["corpus"], chapters)
    state["research_basis"] = research_basis(state)
    return refresh(state, previous)


def report_problems(state):
    """对正式稿的结构、来源定位、研究链接和任务篇幅给出可修复问题。"""
    report = state["report"]
    if report is None:
        return [{"code": "missing_report"}]
    _, blocks = indexes(state["corpus"])
    findings = active_findings(state)
    expected = state["task"].get("chapters", [])
    actual = [{"chapter_id": chapter["chapter_id"], "title": chapter["title"]} for chapter in report["chapters"]]
    errors = []
    if expected and expected != actual:
        errors.append({"code": "required_chapters"})
    chapter_ids = [chapter["chapter_id"] for chapter in report["chapters"]]
    paragraphs = [p for chapter in report["chapters"] for p in chapter["paragraphs"]]
    if len(chapter_ids) != len(set(chapter_ids)) or len(paragraphs) != len(paragraph_map(report)):
        errors.append({"code": "duplicate_report_id"})
    body = "\n".join(paragraph["text"] for paragraph in paragraphs if paragraph["role"] == "body")
    if not body.strip() or any(not any(p["role"] == "body" for p in c["paragraphs"]) for c in report["chapters"]):
        errors.append({"code": "empty_body"})
    unit = state["task"].get("length_unit", "characters")
    count = len(re.findall(r"[\u3400-\u9fff]", body)) if unit == "han_characters" else (
        len(re.findall(r"\b\w+\b", body)) if unit == "words" else sum(not ch.isspace() for ch in body))
    if count < state["task"].get("min_length", 1):
        errors.append({"code": "minimum_length", "actual": count, "unit": unit})
    for pid, (_, paragraph) in paragraph_map(report).items():
        if not set(paragraph["finding_ids"]) <= findings.keys():
            errors.append({"code": "missing_finding", "target": pid})
        for cite in paragraph["citations"]:
            if not 0 <= cite["start"] < len(paragraph["text"]) or not paragraph["text"].startswith(cite["text"], cite["start"]):
                errors.append({"code": "citation_span", "target": pid})
            for eid in cite["evidence_ids"]:
                block = blocks.get(eid, {})
                if block.get("role") != "reference" or not block.get("text", "").strip() or not block.get("location"):
                    errors.append({"code": "citation_evidence", "target": pid, "evidence_id": eid})
    for rule in state["task"].get("source_rules", []):
        scope = [paragraph for chapter, paragraph in paragraph_map(report).values()
                 if rule.get("chapter_id") in {None, chapter}]
        cited = {blocks.get(eid, {}).get("source_name") for paragraph in scope
                 for cite in paragraph["citations"] for eid in cite["evidence_ids"]}
        names = set(rule["sources"])
        if (rule["mode"] == "all_of" and not names <= cited) or (rule["mode"] == "any_of" and not names & cited):
            errors.append({"code": "required_sources", "rule": rule})
    return errors


def add_report(state, result):
    """只登记结构完整的正式稿，并复审实际变化关联的内容。"""
    previous = build_graph(state)
    old = state["report"]
    state["report"] = deepcopy(result["report"])
    if errors := report_problems(state):
        raise ValueError(f"稿件校验未通过：{errors}")
    # 证据关联、内部标识或登记格式修复会更新依赖，但不消耗正文修订轮次。
    def content(report):
        """只统计实际正文改动，引文定位和关联补正独立记录。"""
        return [report["title"], [[chapter["title"], [
            [p["role"], p["text"]] for p in chapter["paragraphs"]
        ]] for chapter in report["chapters"]]]

    if old and content(old) != content(state["report"]):
        if state["report_revisions"] >= state["task"].get("max_revisions", 3):
            raise ValueError("修订预算用尽，可导出审阅稿")
        state["report_revisions"] += 1
    if old != state["report"]:
        recheck = unchanged_citations(state, old) if old and state["strategy"] != "full" else {}
        changes = refresh(state, previous)
        if recheck:
            state["recheck_candidates"] = recheck
        return changes
    return {}


def current_audit(state, kind, target):
    """只有仍适用当前策略的有效审阅可用于验收。"""
    audit = state["audits"].get(audit_key(kind, target), {})
    return audit if audit.get("status") == "current" and audit.get("policy") == AUDIT_POLICY else None


def unchanged_citations(state, old):
    """只给同章、同研究关联、唯一原句及同组原件的无争议引文保留复核入口。仍需新审阅者确认。"""
    candidates = {}
    before = paragraph_map(old)
    for pid, (chapter, paragraph) in paragraph_map(state["report"]).items():
        previous_chapter, previous = before.get(pid, (None, None))
        audit = current_audit(state, "forward", pid)
        if not audit or previous_chapter != chapter or previous == paragraph or (
                previous["finding_ids"] != paragraph["finding_ids"] or previous["role"] != paragraph["role"]):
            continue
        issues = {p.get("claim_id") for p in claim_problems(audit, previous)}
        for index, cite in enumerate(paragraph["citations"], 1):
            text = cite["text"]
            if previous["text"].count(text) != 1 or paragraph["text"].count(text) != 1:
                continue
            prior = next((c for c in previous["citations"] if c["text"] == text
                          and c["evidence_ids"] == cite["evidence_ids"]), None)
            if not prior:
                continue
            left, right = prior["start"], prior["start"] + len(text)
            group = [c for c in audit["claims"] if c["start"] < right and c["end"] > left]
            # 主张只覆盖原句一部分或含有旧分歧时，整条引文交给审阅者重新判断。
            if group and all(c["kind"] == "fact" and c["verdict"] == "supported"
                             and c["claim_id"] not in issues and c["quote"] == text
                             and all(r["evidence_id"] in cite["evidence_ids"] for r in c["evidence"])
                             # 算式可能另引了表格或基期。审阅者看不到这些输入时不能简写确认。
                             and all(inp["evidence_id"] in cite["evidence_ids"]
                                     for spec in c["numeric"] for inp in spec["inputs"])
                             for c in group):
                candidates.setdefault(pid, {})[str(index)] = [c["claim_id"] for c in group]
    return candidates


def confirmed_claims(state, target, paragraph, result, packet):
    """审阅者已逐条确认后才复用选区和证据；重算坐标、量值和引用覆盖，不继承旧审阅的通过状态。"""
    requested = result.get("confirmed_citations", [])
    if not requested:
        return []
    available = state.get("recheck_candidates", {}).get(target, {})
    prior = state["audits"].get(audit_key("forward", target), {})
    old = {c["claim_id"]: c for c in prior.get("claims", [])}
    if prior.get("status") != "stale" or prior.get("policy") != AUDIT_POLICY or not (
            set(requested) <= set(packet["data"].get("recheck_citations", []))):
        raise ValueError("只能确认当前工作包中仍可复核的引文")
    records = []
    for index in requested:
        if str(index) not in available:
            raise ValueError("复核引文已经失效")
        cite = paragraph["citations"][index - 1]
        start = cite["start"]
        if any(c["start"] < start + len(cite["text"]) and c["end"] > start for c in result["claims"]):
            raise ValueError("同一引文已重新给出判断，请取消该引文的快捷确认")
        for cid in available[str(index)]:
            claim = deepcopy(old[cid])
            shift = start - claim["start"]
            claim["start"] += shift
            claim["end"] += shift
            for number in claim["numeric"]:
                for coord in ("start", "end"):
                    number["reported"][coord] += shift
            for key in ("claim_id", "numeric_results"):
                claim.pop(key)
            records.append(claim)
    return records


def claim_problems(audit, paragraph):
    """校验需修订状态、就近引用覆盖和独立的确定性结果。"""
    problems = []
    for claim in audit["claims"]:
        cid = claim["claim_id"]
        if claim["kind"] == "analysis" and claim["verdict"] in PASSING and not claim["finding_ids"]:
            # 缺研究关联属于可修复质量问题，保留真实审阅结果而不丢弃整个工作包。
            problems.append({"code": "analysis_basis_missing", "target": audit["target"], "claim_id": cid,
                             "message": "这条分析缺少已登记的研究依据，请补充关联或收窄结论。"})
        if claim["verdict"] not in PASSING:
            problems.append({"code": "semantic_" + claim["verdict"], "target": audit["target"], "claim_id": cid})
        if claim["verdict"] == "qualified" and not (
            claim["limitations_in_text"] and claim.get("limitation_text", "") in paragraph["text"]
            and claim.get("limitation_text", "").strip()
        ):
            issue = {"code": "missing_limitation", "target": audit["target"], "claim_id": cid}
            if claim["limitations_in_text"]:
                # 审阅者说正文已有条件，提交的选区却对不上。先复核原句，不能直接要求作者重写。
                issue["check_selection"] = True
            problems.append(issue)
        if claim["kind"] == "fact" and claim["verdict"] in PASSING:
            supporting = {ref["evidence_id"] for ref in claim["evidence"] if ref["relation"] == "supports"}
            matching = {eid for cite in paragraph["citations"]
                        if cite["start"] <= claim["start"] and claim["end"] <= cite["start"] + len(cite["text"])
                        for eid in cite["evidence_ids"]}
            if not supporting.intersection(matching):
                problems.append({"code": "uncited_fact", "target": audit["target"], "claim_id": cid})
        for result in claim["numeric_results"]:
            if result["status"] in {"fail", "undetermined"}:
                problems.append({"code": "numeric_" + result["status"], "target": audit["target"],
                                 "claim_id": cid, "detail": result})
    for cite in paragraph["citations"]:
        if not any(claim["kind"] == "fact" and cite["start"] <= claim["start"]
                   and claim["end"] <= cite["start"] + len(cite["text"]) for claim in audit["claims"]):
            problems.append({"code": "unreviewed_citation", "target": audit["target"], "start": cite["start"]})
    return problems


def _check_quantity_coverage(records):
    """同一正文选区可以拆成多条事实。仅复用有支持原文、已通过的同一位置量值。"""
    facts = [c for c in records if c["kind"] == "fact" and c["verdict"] in PASSING]
    verified = set()
    for claim in facts:
        for spec, result in zip(claim["numeric"], claim["numeric_results"]):
            if result["status"] != "pass" or spec["operation"] != "direct":
                continue
            item, = spec["inputs"]
            if "start" not in item or "end" not in item:
                continue  # 单元格坐标不能推断为引文字符区间。
            if any(ref["relation"] == "supports" and ref["evidence_id"] == item["evidence_id"]
                   and ref["start"] <= item["start"] < item["end"] <= ref["end"] for ref in claim["evidence"]):
                reported = spec["reported"]
                verified.add((claim["start"], claim["end"], reported["start"], reported["end"]))
    for claim in facts:
        # 显式失败与定位错误始终保留，另一条主张只能避免重复生成“缺锚点”。
        ranges = [(s["reported"]["start"], s["reported"]["end"]) for s in claim["numeric"]]
        for interval in INTERVAL.finditer(claim["quote"]):
            claim["numeric_results"].append(interval_result(interval, claim["evidence"]))
            ranges.append((claim["start"] + interval.start(), claim["start"] + interval.end()))
        for matched in STRONG_NUMERIC.finditer(claim["quote"]):
            start = claim["start"] + matched.start()
            end = claim["start"] + matched.end()
            if (claim["start"], claim["end"], start, end) in verified or any(a <= start < b for a, b in ranges):
                continue
            claim["numeric_results"].append({"status": "undetermined", "code": "numeric_binding_missing",
                "message": f"明确数量缺少复算锚点：{matched.group()}", "semantic_support": "not_evaluated"})


def independent_direct_checks(specs, evidence):
    """同一报告量值有多件原文佐证时分开复核。每份都要通过，保留错数、失配和不确定结果。"""
    supports = {ref["evidence_id"] for ref in evidence if ref["relation"] == "supports"}
    for spec in specs:
        items = spec["inputs"]
        ids = {item["evidence_id"] for item in items}
        if spec["operation"] == "direct" and len(items) > 1 and len(ids) == len(items) and ids <= supports:
            for item in items:
                yield {**spec, "inputs": [item]}
        else:
            yield spec


def claim_records(state, target, paragraph, submitted, blocks):
    """从当前正文登记唯一一份事实及归纳明细，复算输入绑定原文。"""
    records, registered = [], set()
    for index, incoming in enumerate(submitted):
        claim = deepcopy(incoming)
        span(claim, paragraph["text"])
        claim["numeric"] = list(independent_direct_checks(claim.get("numeric", []), claim["evidence"]))
        identity = fingerprint([target, claim])
        if identity in registered:
            # 完全相同的判断只保留一次，同一句中的不同事实或不同意见均须保留。
            continue
        registered.add(identity)
        if not set(claim["finding_ids"]) <= active_findings(state).keys():
            raise ValueError("主张关联了不存在的研究认识")
        for ref in claim["evidence"]:
            reference(ref, blocks)
        if claim["kind"] == "fact" and claim["verdict"] in PASSING and not any(
            ref["relation"] == "supports" for ref in claim["evidence"]
        ):
            raise EvidenceRelationError(index, "supports", claim["quote"])
        if claim["verdict"] == "contradicted" and not any(
            ref["relation"] == "contradicts" for ref in claim["evidence"]
        ):
            raise EvidenceRelationError(index, "contradicts", claim["quote"])
        claim_id = node_id("Claim", identity[:32])
        results = []
        if state["task"].get("numeric_verification", True):
            for spec in claim["numeric"]:
                result = check_numeric(spec, blocks, paragraph["text"])
                if not claim["start"] <= spec["reported"]["start"] < spec["reported"]["end"] <= claim["end"]:
                    raise ValueError("正文复算定位必须处于待审主张跨度内")
                results.append(result)
            results.extend(deepcopy(claim.get("binding_errors", [])))
        records.append({**claim, "claim_id": claim_id, "numeric_results": results})
    if state["task"].get("numeric_verification", True):
        _check_quantity_coverage(records)
    return records


def register_audit(state, packet, result):
    """登记实际审阅者看到的内容、工作范围和确定性核验。"""
    kind, target = packet["kind"], packet["target"]
    paragraphs = paragraph_map(state["report"])
    sources, blocks = indexes(state["corpus"])
    executor = result["executor"]
    if executor["mode"] == "isolated" and executor["context_id"] == executor["writer_context_id"]:
        raise ValueError("同一上下文不可登记为隔离审阅")
    if state.get("writer_context") and executor["writer_context_id"] != state["writer_context"]:
        raise ValueError("审阅者记录的作者上下文与正式稿不符")
    evidence_ids = set(packet["footprint"]["evidence_ids"])
    scopes = list(packet["footprint"]["scopes"])
    if executor.get("untracked_scope"):
        scopes.append({"source_id": None, "query": "*"})
    audit = {"kind": kind, "target": target, "status": "current", "policy": AUDIT_POLICY,
             "executor": deepcopy(executor), "reason": result["reason"], "scopes": scopes}
    if kind == "forward":
        paragraph = paragraphs[target][1]
        # 策略与补查清单由签发的工作包提供；区别于审阅者实际选作支持或反驳依据的引文。
        payload = packet.get("data", {})
        if "review_plan" in payload:
            audit["review_plan"] = deepcopy(payload["review_plan"])
            audit["comparison_ids"] = [entry["evidence_id"] for entry in payload.get("comparison_evidence", [])]
        audit["paragraph_ids"] = [target]
        confirmed = confirmed_claims(state, target, paragraph, result, packet)
        audit["claims"] = claim_records(state, target, paragraph, [*result["claims"], *confirmed], blocks)
        if confirmed:
            audit["confirmed_citations"] = result["confirmed_citations"]
        state.get("recheck_candidates", {}).pop(target, None)
        for claim in audit["claims"]:
            evidence_ids.update(ref["evidence_id"] for ref in claim["evidence"])
            evidence_ids.update(inp["evidence_id"] for spec in claim["numeric"] for inp in spec["inputs"])
        if not audit["claims"] and (paragraph["citations"] or STRONG_NUMERIC.search(paragraph["text"])):
            raise ValueError("带引用或明确数量的段落不可提交空主张")
    else:
        audit["paragraph_ids"] = [pid for pid, (chapter, _) in paragraphs.items() if kind == "global" or chapter == target]
        audit["issues"] = deepcopy(result["issues"])
        evidence_ids.update(eid for issue in audit["issues"] for eid in issue["evidence_ids"])
        if kind == "reverse" and not any(blocks[eid]["role"] == "reference" for eid in packet["footprint"].get("reads", [])):
            raise ValueError("反向审阅至少须用当前工作包实际打开一处参考材料原文")
    if not evidence_ids <= blocks.keys() or any(scope["source_id"] not in sources and scope["source_id"] is not None for scope in scopes):
        raise ValueError("审阅脚印引用了不存在的来源或证据")
    audit["evidence_ids"] = sorted(evidence_ids)
    state["audits"][audit_key(kind, target)] = audit
    if kind != "global" and (prior := state["audits"].get(audit_key("global", "report"))):
        prior["status"] = "stale"
    return audit


def chapter_source_problems(state):
    """未审时检查实际正文引文，已审时只计入同一引文内经核对的事实支持。"""
    rules = state.get("chapter_requirements")
    if not rules or not state["report"]:
        return []
    names = {block["block_id"]: source["name"] for source in state["corpus"]["sources"]
             if source["role"] == "reference" for block in source["blocks"]}
    cited = {}
    for pid, (chapter, paragraph) in paragraph_map(state["report"]).items():
        if paragraph["role"] != "body":
            continue
        audit = current_audit(state, "forward", pid)
        for citation in paragraph["citations"]:
            ids = set(citation["evidence_ids"])
            if audit:
                left = citation["start"]
                ids &= {ref["evidence_id"] for claim in audit["claims"]
                        if claim["kind"] == "fact" and claim["verdict"] in PASSING
                        and left <= claim["start"] and claim["end"] <= left + len(citation["text"])
                        for ref in claim["evidence"] if ref["relation"] == "supports"}
            cited.setdefault(chapter, set()).update(names[eid] for eid in ids if eid in names)
    return [gap for chapter in dict.fromkeys(rule["chapter_id"] for rule in rules)
            for gap in source_gaps(rules, chapter, cited.get(chapter, set()))]


def audit_problems(state):
    """按真实活动记录汇总修订工单，保留原审阅原因与证据。"""
    problems = chapter_source_problems(state)
    for pid, (_, paragraph) in paragraph_map(state["report"]).items():
        if audit := current_audit(state, "forward", pid):
            problems.extend(claim_problems(audit, paragraph))
    for audit in state["audits"].values():
        if current_audit(state, audit["kind"], audit["target"]) and audit["kind"] in {"reverse", "global"}:
            problems.extend({"code": audit["kind"] + "_issue", "target": audit["target"], "detail": item}
                            for item in audit["issues"] if item["severity"] == "blocking")
    return problems


def comparison_candidates(state):
    """定位跨段的同口径数字分歧，交给全局审阅裁定来源归属和舍入。"""
    grouped = {}
    for pid in paragraph_map(state["report"]):
        audit = current_audit(state, "forward", pid)
        if not audit:
            continue
        for claim in audit["claims"]:
            for spec, result in zip(claim["numeric"], claim["numeric_results"]):
                scope = spec.get("scope", {})
                if result["status"] != "pass" or not {"metric", "population", "period"} <= scope.keys():
                    continue
                dimension, scale = _units(result["result_unit"])
                key = (tuple(sorted(scope.items())), dimension)
                grouped.setdefault(key, []).append((pid, Fraction(result["computed_value"]) * scale,
                                                     result["computed_value"], result["result_unit"]))
    return [{"scope": dict(fields), "values": [{"paragraph_id": pid, "value": raw, "unit": unit}
                                               for pid, _, raw, unit in entries]}
            for (fields, _), entries in grouped.items()
            if len({row[0] for row in entries}) > 1 and len({row[1] for row in entries}) > 1]


def queue(state):
    """按研究依赖和风险排序选择下一项，并可在实验中关掉排序。"""
    if state["research"] is None or state["research_basis"] != research_basis(state):
        return "research", ["research"]
    if state["report"] is None:
        return "report", ["report"]
    if report_problems(state):
        return "revision", ["report"]
    paragraphs = paragraph_map(state["report"])
    pending = [pid for pid in paragraphs if not current_audit(state, "forward", pid)]
    if pending:
        if state["task"].get("risk_priority", True):
            pending.sort(key=lambda pid: -paragraph_risk(paragraphs[pid][1]))
        return "forward", pending
    chapters = [chapter["chapter_id"] for chapter in state["report"]["chapters"]]
    pending = [chapter for chapter in chapters if not current_audit(state, "reverse", chapter)]
    if pending:
        return "reverse", pending
    if audit_problems(state):
        return "revision", ["report"]
    if not current_audit(state, "global", "report"):
        return "global", ["report"]
    return "delivery", []


def remaining_work(state, problems):
    """据当前正文和未决问题估计等待处理的对象数，给一次修订及复审留空间。不能用它代替队列或门控。"""
    report = state.get("report")
    if not report:
        return 0
    paragraphs = paragraph_map(report)
    pending = {pid for pid in paragraphs if not current_audit(state, "forward", pid)}
    chapters = {c["chapter_id"] for c in report["chapters"]}
    pending_chapters = {cid for cid in chapters if not current_audit(state, "reverse", cid)}
    targets = {problem.get("target") for problem in problems}
    # 尚未审阅时按可能返工估计，已完成后只为明确受影响的段落和章节预留。
    affected = pending | (targets & paragraphs.keys())
    revisions = pending_chapters | (targets & chapters) | {paragraphs[pid][0] for pid in affected}
    return len(pending) + len(pending_chapters) + len(affected) + 2 * len(revisions) + 1


def paragraph_risk(paragraph):
    """优先查缺失断言和比较性结论，避免仅因引文数量多就占用全部查证机会。"""
    tags = signals(paragraph["text"])
    references = {eid for cite in paragraph["citations"] for eid in cite["evidence_ids"]}
    numeric = "quantity" in tags or bool(STRONG_NUMERIC.search(paragraph["text"]))
    return (4 * ("absence" in tags) + 3 * ("comparison" in tags) + 2 * numeric
            + min(3, len(references)) + min(2, len(paragraph["finding_ids"])))


def gate(state):
    """综合当前研究、正向事实、反向遗漏和全局审阅的门控结论。"""
    kind, targets = queue(state)
    errors = report_problems(state) + audit_problems(state)
    if kind != "delivery":
        errors.append({"code": "work_pending", "kind": kind, "targets": targets})
    limitations = [source["name"] for source in state["corpus"]["sources"] if not any(
        block["text"].strip() for block in source["blocks"])]
    if limitations:
        audited = current_audit(state, "global", "report")
        if not audited or any(source["role"] == "requirements" and source["name"] in limitations
                             for source in state["corpus"]["sources"]):
            errors.append({"code": "unreadable_material", "sources": limitations})
    limited_sources = [source["name"] for source in state["corpus"]["sources"] if source["limitations"]]
    serial = any(audit["status"] == "current" and audit["executor"]["mode"] == "serial" for audit in state["audits"].values())
    return {"contract_version": VERSION, "content_passed": not errors, "errors": errors,
            "warnings": ([{"code": "serial_review"}] if serial else []) +
                        ([{"code": "source_parse_limitations", "sources": limited_sources}] if limited_sources else []) +
                        ([{"code": "evaluation_numeric_ablation"}] if not state["task"].get("numeric_verification", True) else []),
            "semantic_support": "reported_by_reviewer"}
