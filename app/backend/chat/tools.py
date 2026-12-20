"""研序助手的只读工具。依据来自当前快照，查询、对照和审阅裁决分开标明。"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from .context import Selection, graph_object, overlap
from ..research.cross_source import cross_source_candidates
from ..research.evidence import resolve_context
from ..workspace import Snapshot


VERDICTS = {"supported": "有原文支持", "qualified": "在限定条件下成立", "contradicted": "存在原文反证",
            "insufficient": "依据不足", "unsupported": "原文不支持", "needs_human": "需要人工判断"}
OPERATIONS = {"direct": "直接对照", "sum": "求和", "difference": "差值", "ratio": "比值",
              "percent_change": "变化率", "product": "乘积", "mean": "平均", "percentage": "百分比"}
FORMATS = {"input_count", "invalid_spec", "invalid_span", "numeric_binding_missing", "partial_quantity"}


def clip(text, width=230):
    return text if len(text) <= width else text[:width].rstrip() + "…"


def is_modification(text):
    """询问修改理由、影响或如何阅读旧版不会被当成提交命令。"""
    return (not re.search("为什么|为何|是否|哪[些里]|不要|不必|不用|改了|改过|改动了|(?:更正|修改|修订)后", text)
            and bool(re.search(r"(?:^|请|帮我|需要|建议|提出|进行|把|将|给我|能否|可以|希望|重新|试着|只|一下|并|再|[，。 ])"
                               r"(?:改写|修改|修订|改成|更正|补充|重写|补入|调整|润色|纠正|删掉|改一下|替换)"
                               r"|(?:把|将).{1,70}?(?:改成|改为|改写|调整为|替换为)"
                               r"|(?:修改|修订|更正)建议|(?:报告|全稿|本章|这段|这句|这句话|正文|原句|选区)改", text)))


def related_limit(corpus, query, matches):
    """比较、归因和错数追问补读口径限制。只列有词语重合或紧邻命中段的原文。"""
    terms = {word[i:i+2] for word in re.findall(r"[\u3400-\u9fff]{2,}", query)
             for i in range(len(word)-1)} - {"问题", "情况", "数据", "原文", "其中", "根据", "资料"}
    if len(terms) < 3:
        return None
    ids = {m["evidence_id"] for m in matches[:3]}
    limits = re.compile(r"未能|未纳入|没有|未提供|尚未|另行|另由|不含|仅限|并非|未计|不能|不代表|不包含|无法|不包括")
    best = None
    weight = 0
    for source in corpus["sources"]:
        if source["role"] != "reference":
            continue
        blocks = source["blocks"]
        for i, block in enumerate(blocks):
            text = block["text"]
            if block["block_id"] in ids or not limits.search(text):
                continue
            pairs = [w for w in terms if w in text]
            adjacent = (i > 0 and blocks[i-1]["block_id"] in ids and
                        blocks[i-1].get("section_ids") == block.get("section_ids"))
            if len(pairs) < 2 and not (adjacent and re.match(r"两[项组]|这|上述|其[中余]|该", text)):
                continue
            # 同段同时提到比较双方、实验边界或两种口径时优先。长页只截取限制附近。
            start = max(0, limits.search(text).start() - 170)
            excerpt = text[start:start+340]
            overlap_count = sum(p in excerpt for p in pairs)
            if not adjacent and overlap_count < 2:
                continue
            # 同一测量段紧随的限制优先于无关文件中较多、但彼此重叠的泛词。
            score = min(4, overlap_count) + 4 * int(adjacent) + min(3, len(limits.findall(excerpt)))
            if score > weight:
                best = {"evidence_id": block["block_id"], "source_name": source["name"],
                        "location": block["location"], "text": excerpt, "start": start}
                weight = score
    return best


def direct_windows(corpus, query, number, values):
    """补齐稀疏小语料与单个数字检索。先在完整块上核对数字边界，再截取展示窗口。"""
    terms = {p[i:i+2] for p in re.findall(r"[\u3400-\u9fff]+", query) for i in range(len(p)-1)}
    terms -= {"问题", "材料", "数字", "这个", "出现", "其中", "更正", "数据"}
    scored = []
    for source in corpus["sources"]:
        if source["role"] != "reference":
            continue
        for block in source["blocks"]:
            raw = block["text"]
            # 全角数字、百分号在匹配副本上等长替换，偏移仍可回到原文。
            text = raw.translate(str.maketrans("０１２３４５６７８９．％", "0123456789.%"))
            hit = next((m.start() for m in re.finditer(number, text) if m.group() in values), None)
            overlaps = [text.find(t) for t in terms if t in text]
            if hit is None and len(overlaps) < 2:
                continue
            start = max(0, (hit if hit is not None else min(overlaps)) - 150)
            score = len(overlaps) + 4 * int(hit is not None)
            scored.append((score, {"evidence_id": block["block_id"], "source_name": source["name"],
                                   "location": block["location"], "text": raw[start:start+340], "start": start}))
    return [row for _, row in sorted(scored, key=lambda item: -item[0])[:8]]


def lookup(corpus, question):
    """分别检索原始数字和同一指标，保留不同数值、更正及分子分母，避免错数过滤掉反例。"""
    query = unicodedata.normalize("NFKC", question)
    query = re.sub(r"(哪些|什么|请问|是否|有没有|材料[里中]?|文档|提及|提到|讨论|涉及|关于|给出|帮我|"
                   r"查[询找]|检索原文|是多少|具体|请列出|根据|原文|核对|这项说法|请)", " ", query)[:350]
    number = r"(?<![\d.])\d+(?:\.\d+)?%?(?!\d|\.\d)"
    numbers = set(re.findall(number, query))
    original = cross_source_candidates(corpus, query, limit=8, max_chars=340)
    if not original or any(len(n) == 1 for n in numbers):
        original = direct_windows(corpus, query, number, numbers) + original
    topic = re.sub(number, " ", query)
    candidates = {}
    if numbers and re.search(r"[\u3400-\u9fff]{2}|[A-Za-z]{2}", topic):
        # 两路原文各占一半候选，使用登记块去重。同一问题的两个量值可以分属不同原文。
        other = cross_source_candidates(corpus, topic, limit=8, max_chars=340)
        for i in range(max(len(original), len(other))):
            for rows in (original, other):
                if i < len(rows):
                    candidates.setdefault(rows[i]["evidence_id"], rows[i])
    else:
        for row in original:
            candidates.setdefault(row["evidence_id"], row)
    found, hits = set(), []
    for row in candidates.values():
        raw = unicodedata.normalize("NFKC", row["text"])
        matched = numbers.intersection(re.findall(number, raw))
        if numbers and not matched:
            # 仅有相同单位、“是”“有”等泛词不能把附近数字当成相关材料。
            pairs = {a[i:i+2] for a in re.findall(r"[\u3400-\u9fff]+", topic)
                     for i in range(len(a)-1) if a[i:i+2] in raw}
            if len(pairs) < 2 and not any(w in raw for w in re.findall("[A-Za-z]{3,}", topic)):
                continue
        found.update(matched)
        hits.append(row)
        if len(hits) == 4:
            break
    causal = re.search("独立|单独|全部|差距|导致|归因|造成|取决于|影响了", query)
    comparison = re.search("相比|对照|提高|下降|上升|缩短|降低|一半", query)
    if causal or len(hits) < 4 and (numbers - found or comparison):
        limit = related_limit(corpus, topic, hits)
        if limit:
            hits = hits[:3] + [limit]
    found = {n for h in hits for n in re.findall(number, unicodedata.normalize("NFKC", h["text"]))}
    return hits, numbers - found


def relevant_claims(view, selected, message):
    """先取所指对象，随后才按已登记风险和关键词排序，禁止用待补查候选替代裁决。"""
    rows = []
    for cid, (pid, claim) in view.claims.items():
        if pid not in view.paragraphs:
            continue
        chapter = view.paragraphs[pid][0]
        if selected.claim_id and selected.claim_id != cid or selected.paragraph_id and selected.paragraph_id != pid:
            continue
        if selected.chapter_id and selected.chapter_id != chapter or not overlap(claim, selected.start, selected.end):
            continue
        ids = {ref["evidence_id"] for ref in claim.get("evidence", [])}
        if selected.evidence_ids and not (selected.paragraph_id or selected.claim_id) and not ids.intersection(selected.evidence_ids):
            continue
        score = {"contradicted": 8, "unsupported": 5, "insufficient": 4,
                 "needs_human": 3, "qualified": 1}.get(claim["verdict"], 0)
        if re.search("复算|计算|数字|数值|量值", message) and claim.get("numeric_results"):
            score += 12
        if re.search("独立|同源|转引", message) and re.search("独立|同源|转引|来源关系", claim["reason"]):
            score += 20
        if re.search("归属|新闻|评论", message) and re.search("归属|新闻|评论", claim["reason"]):
            score += 3
        for n in re.findall(r"\d+(?:\.\d+)?", message):
            if re.search(rf"(?<![\d.]){re.escape(n)}(?![\d.])", claim.get("quote", "")):
                score += 12
        rows.append((score, pid, claim))
    return sorted(rows, key=lambda r: -r[0])


class LocalAnswer:
    """按问题组合本地工具。来源卡片逐个核实原件，绝不从模型生成的字符串解析文件路径。"""

    def __init__(self, view: Snapshot, selected: Selection, text: str, chat_usage: dict):
        self.view, self.selected, self.text = view, selected, text.strip()
        self.chat_usage = chat_usage
        self.task = view.entry.store.get(view.entry.task_id)
        self.chapters = (view.report or {}).get("chapters", [])
        self.cards = {}
        self._verified = set()
        self.proposal = None
        self.intent = "local"
        self.ranked = relevant_claims(view, selected, self.text)

    def add(self, eid, relation, excerpt="", claim_id=None, paragraph_id=None, start=None):
        """同一原文优先保留审阅使用的角色。所有摘录、位置与引文 ID 在本机生成。"""
        block = self.view.blocks.get(eid)
        if not block or block["role"] != "reference" or len(self.cards) >= 8:
            return
        if eid in self.cards and self.cards[eid]["relation"] not in {"selected", "citation", "candidate"}:
            return
        sid = block["source_id"]
        if sid not in self._verified:
            self.view.source_path(sid)
            self._verified.add(sid)
        text = block["text"]
        if not excerpt or excerpt not in text:
            start = 0
            excerpt = text
        if start is None or text[start:start+len(excerpt)] != excerpt:
            start = text.index(excerpt)
        self.cards[eid] = {"evidence_id": eid, "source_id": sid, "name": block["source_name"],
                           "location": block["location"], "excerpt": excerpt[:420], "start": start,
                           "end": start + min(len(excerpt), 420), "relation": relation,
                           "claim_id": claim_id, "paragraph_id": paragraph_id}
        if block.get("locator", {}).get("kind") in {"sheet_row", "table_row"}:
            context = resolve_context(self.view.corpus, eid, neighbor_blocks=0)
            headers = [clip(b["text"], 260) for b in [*context["unit_blocks"], *context["context_blocks"]]
                       if b["block_id"] != eid]
            self.cards[eid]["headers"] = headers[:3]

    def add_claim(self, pid, claim):
        """引用裁决时沿用其实际原文与依据关系，不加入补查列表。"""
        for ref in claim.get("evidence", []):
            self.add(ref["evidence_id"], ref["relation"], ref.get("quote", ""), claim["claim_id"],
                     pid, ref.get("start"))

    def locate(self, pid, claim):
        """保留用户划选范围；仅在没有明确段落时将回答定位到找到的判断。"""
        chapter, _ = self.view.paragraphs[pid]
        if not self.selected.paragraph_id:
            self.selected = Selection(chapter_id=chapter, paragraph_id=pid, claim_id=claim["claim_id"])
        self.add_claim(pid, claim)

    def chapter_label(self, cid):
        return next((f"第{i}章《{ch['title']}》" for i, ch in enumerate(self.chapters, 1)
                     if ch["chapter_id"] == cid), "全稿")

    def scope_label(self):
        s = self.selected
        label = self.chapter_label(s.chapter_id)
        if s.paragraph_id:
            index = [pid for pid, (cid, _) in self.view.paragraphs.items() if cid == s.chapter_id].index(s.paragraph_id)
            label += f"第{index + 1}段"
        return label

    def budget(self):
        """任务、对话各用独立的结算字段，未结算预留不当成实扣。"""
        u = self.task.get("usage", {})
        limits = self.task.get("run_settings") or {}
        a = self.chat_usage
        values = [f"**科研执行**　{u.get('calls', 0):,} 次调用，{u.get('tokens', 0):,} Token。"]
        if limits.get("max_tokens") is not None:
            remaining = max(0, limits["max_tokens"] - u.get("tokens", 0) - u.get("reserved_tokens", 0))
            values.append(f"科研可用余额约 {remaining:,} Token。单次请求还需要预留输出空间。")
        if a.get("shared"):
            values.append(f"**研序对话**　{a['calls']} 次调用，已结算 {a['tokens']:,} Token。"
                          "模型解读与研究共用个人额度，不占本项研究预算。")
        else:
            values.append(f"**研序对话**　{a['calls']} / {a['max_calls']} 次调用，"
                          f"已结算 {a['tokens']:,} / {a['max_tokens']:,} Token。")
        if a["unsettled"]:
            values.append(f"另有 {a['unsettled']} 次未收到完整回执，暂留 {a['reserved']:,} Token。")
        return "\n\n".join(values)

    def progress(self):
        """只报告有效审阅和实际登记的 Word，避免预算暂停被误读为完成。"""
        v = self.view
        current = Counter(a["kind"] for a in v.audits if a.get("status") == "current")
        if v.historical:
            title = "正在查看历史正文。交付状态请以当前版本的回执为准。"
        elif v.delivery.get("delivered"):
            title = "报告已交付，内容检查和 Word 回读已通过。"
            title += "版面也已验收。" if v.delivery.get("layout_verified") else "版面尚未完成逐页验收。"
        elif v.delivery.get("delivery_kind") == "review":
            title = "已有可下载的 Word 审阅稿，尚未正式交付。"
        elif v.report:
            title = "已有登记正文，尚无可确认的正式交付。"
        elif self.task["status"] == "ready" and self.task.get("source_count"):
            title = "材料已解析，研究尚未启动。可以先核对材料和研究要求。"
        else:
            states = {"queued": "已排队", "running": "研究执行中", "paused": "已暂停", "failed": "执行失败",
                      "cancelled": "已取消", "incomplete": "尚未完成", "pausing": "正在暂停"}
            title = states.get(self.task["status"], "等待研究成果") + "，尚无已登记正文。"
        rows = [title]
        if v.report and not v.entry.legacy:
            rows.append(f"正向审阅 {current['forward']}/{len(v.paragraphs)} 段，"
                        f"反向审阅 {current['reverse']}/{len(self.chapters)} 章，"
                        + ("全局审阅已登记。" if current["global"] else "全局审阅尚无有效结果。"))
            if v.problems:
                rows.append(f"仍有 {len(v.problems)} 条检查记录待处理。同一句可能关联多条记录。")
            if not v.historical and self.task["status"] not in {"queued", "running"}:
                from ..workspace_routes import checkpoint_drafts
                draft = checkpoint_drafts(v)
                if draft["chapters"]:
                    rows.append(f"检查点另有 {len(draft['chapters'])} 章草稿，{len(draft['changes'])} 段文字变化，"
                                "尚未合并到登记稿。")
        if not v.historical and self.task.get("error"):
            rows.append("最近一次停止原因是" + self.task["error"].rstrip("。") + "。")
        if v.entry.readonly:
            rows.append("当前是只读回放，不会启动原研究。")
        return "\n\n".join(rows)

    def materials(self):
        coverage = self.view.source_coverage
        cited = coverage["cited"]
        other = coverage["files"] - coverage["references"]
        values = [f"上传了 **{coverage['files']} 份**材料，其中 {coverage['references']} 份是参考材料，"
                  f"{other} 份用于说明要求。"]
        if self.view.report:
            if self.view.state.get("past_materials_unavailable"):
                return "这个历史版本没有可核对的原件快照，无法确认引用数量。"
            values.append(f"这版正文实际引用 **{len(cited)} 份**参考材料，按文件去重。")
        rows = [f"- {s['name']}　" + ("任务要求" if s["role"] != "reference" else
                ("已引用" if s["name"] in cited else "未引用") if self.view.report else "参考材料")
                for s in self.view.sources.values()]
        return "\n\n".join([*values, "\n".join(rows)])

    def missing(self):
        """将原任务反审发现与当前规则重算分开展示。"""
        v = self.view
        if not v.report:
            return "还没有已登记的正文，暂时不能检查章节引文。"
        if not v.source_coverage["rules"]:
            return "未找到可逐章核对的必引材料规则，不能据此判断是否漏引。"
        gaps = v.source_coverage["missing"]
        if not gaps:
            return "按可识别的章级必引规则，未发现缺项。是否真实支持正文还需要逐句查证。"
        rows = []
        for g in gaps:
            names = "、".join(g["missing"])
            registered = [issue for a in v.audits if a["kind"] == "reverse" and a["target"] == g["target"]
                          and a.get("status") == "current" for issue in a.get("issues", [])
                          if any(Path(n).stem in issue["description"] for n in g["missing"])]
            label = "该章反审已提及此材料" if registered else "在该章反审记录中未找到同名提示"
            rows.append(f"- {self.chapter_label(g['target'])} · {names}。{label}。")
            for issue in registered[:1]:
                for eid in issue.get("evidence_ids", []):
                    if self.view.blocks.get(eid, {}).get("source_name") in g["missing"]:
                        self.add(eid, "review")
        title = "以下是按现有规则补查的结果，原任务记录保持原样。" if v.source_coverage["retrospective"] else "当前版本仍缺以下必引材料。"
        return title + "\n\n" + "\n".join(rows) + "\n\n应先核对表头、单位、适用范围和原始数据，再引用确实能支持结论的行。"

    def numbers(self):
        """只复述已登记的操作及确定性结果，缺少回执或输入格式错误不推断错数。"""
        selected = self.selected
        literal = re.findall(r"\d+(?:\.\d+)?", selected.selected_text or "")
        if not selected.paragraph_id and not selected.evidence_ids:
            literal = re.findall(r"\d+(?:\.\d+)?", re.sub(r"第\s*\d+\s*章", "", self.text))
            if not literal:
                return "请在正文里选中要核对的数字，或写出具体数值。我会查它所在句子的原始输入、单位和复算结果。"
        for _, pid, c in self.ranked:
            if not c.get("numeric_results") and not c.get("numeric"):
                continue
            rows = []
            numbers = c.get("numeric", [])
            for i, result in enumerate(c.get("numeric_results", [])):
                spec = numbers[i] if i < len(numbers) else {}
                number = result.get("reported_value", spec.get("reported", {}).get("value", ""))
                if literal and str(number) not in literal:
                    continue
                inputs = "、".join(str(item["value"]) + item["unit"] for item in spec.get("inputs", []))
                op = OPERATIONS.get(spec.get("operation"), spec.get("operation", "未记录操作"))
                unit = result.get("result_unit", spec.get("reported", {}).get("unit", ""))
                result_text = {"undetermined": "待核实", "fail": "核验未通过", "pass": "复算一致"}.get(result["status"], "结果未知")
                if result.get("code") in FORMATS:
                    result_text = "核验输入格式有误，无法据此认定数字错误"
                equation = f"正文 {number}{unit}，{op}" if number else op
                if inputs:
                    equation += f"，输入 {inputs}"
                if "computed_value" in result:
                    equation += f"，复算 {result['computed_value']}{unit}"
                rows.append(f"- {equation}。{result_text}。{result.get('message', '')}")
            if rows:
                self.locate(pid, c)
                return self.scope_label() + "的数值记录如下。\n\n" + "\n".join(rows[:6]) + "\n\n数值一致仍需另查来源、时间和统计口径。"
        return "这个范围没有能与该数字对应的完整复算记录。可以先定位原始表格和单位，再检查输入量与计算方法。"

    def judgment(self):
        """返回同一正文版本的审阅原判；无记录的历史版本只显示当时已留存的信息。"""
        if not self.ranked:
            if self.view.historical:
                return "此历史版本没有对应的有效审阅记录，无法沿用当前稿的判断。"
            if self.selected.paragraph_id:
                self.cited()
            return "没有找到这个范围的有效审阅判断。正文引文可供核对，不能据此认定已获支持。"
        _, pid, claim = self.ranked[0]
        self.locate(pid, claim)
        label = VERDICTS.get(claim["verdict"], claim["verdict"])
        return (f"**{self.scope_label()} · {label}**\n\n"
                f"“{clip(claim.get('quote') or claim['statement'])}”\n\n{claim['reason']}")

    def cited(self):
        """定位所选文字相交的行内引用，单纯引用不标记为支持。"""
        s = self.selected
        if s.paragraph_id:
            paragraph = self.view.paragraphs[s.paragraph_id][1]
            for item in paragraph.get("citations", []):
                if overlap(item, s.start, s.end):
                    for eid in item["evidence_ids"]:
                        self.add(eid, "citation", paragraph_id=s.paragraph_id)

    def summary(self):
        """分章读取研究认识，研究未完成时不将检索摘要编造成结论。"""
        s = self.selected
        if s.paragraph_id:
            self.cited()
            text = self.view.paragraphs[s.paragraph_id][1]["text"]
            return self.scope_label() + "的正文摘录如下。\n\n" + clip(s.selected_text or text, 500)
        research = self.view.state.get("research") or {}
        qids = {q["id"] for q in (research.get("plan") or {}).get("questions", [])
                if not s.chapter_id or q.get("chapter_id") == s.chapter_id}
        findings = [f for f in research.get("findings", []) if not s.chapter_id or f["question_id"] in qids]
        if findings:
            # 先覆盖不同问题，再用剩余篇幅补同一问题的细节。
            first = {}
            for f in findings:
                first.setdefault(f["question_id"], f)
            shown = list(first.values()) + [f for f in findings if f not in first.values()]
            values = []
            for f in shown[:7]:
                values.append(f"- {clip(f['statement'], 160)}")
                for ref in f["evidence"][:1]:
                    self.add(ref["evidence_id"], "finding", ref.get("quote", ""), start=ref.get("start"))
            return f"已登记 {len(findings)} 条相关研究发现，以下摘取各问题的要点。\n\n" + "\n".join(values)
        if self.chapters:
            return "当前版本的章节摘录如下。\n\n" + "\n".join(
                f"- {ch['title']}　{clip(ch['paragraphs'][0]['text'], 120)}" for ch in self.chapters
                if ch["paragraphs"] and (not s.chapter_id or ch["chapter_id"] == s.chapter_id))
        return "尚无已登记的研究发现。可以先检索材料，启动研究后再查看结论。"

    def problems(self):
        """拆开检查记录、关联位置和反证判断，展示最值得先查的原句。"""
        v = self.view
        if v.checks.get("record_missing"):
            return self.judgment() if self.ranked else "此版本没有留存完整的检查回执，不能确认问题总数。"
        if not v.problems:
            if v.checks.get("content_passed"):
                return "当前内容检查已通过。Word 回读和版面验收可以在报告中分别查看。"
            return "目前没有已登记的阻断问题，但仍有研究或审阅尚未完成。"
        positions = {p.get("target") for p in v.problems} & set(v.paragraphs)
        adverse = sum(c["verdict"] == "contradicted" for _, c in v.claims.values())
        formats = sum(i["code"] == "numeric_fail" and i.get("detail", {}).get("code") in FORMATS for i in v.problems)
        output = (f"有 **{len(v.problems)} 条待处理记录**，其中可定位到 {len(positions)} 个正文段落。"
                  f"审阅标明 {adverse} 条原文反证。同一句可以触发多项检查。")
        if formats:
            output += f"另有 {formats} 条数值核验输入格式问题，不能直接算作数字错误。"
        if self.ranked and self.ranked[0][2]["verdict"] in {"contradicted", "unsupported", "needs_human", "insufficient"}:
            output += "\n\n可先核对以下判断。\n\n" + self.judgment()
        else:
            issue = next((p for p in v.problems if (p.get("detail") or {}).get("description")), None)
            if issue:
                output += "\n\n" + clip(issue["detail"]["description"], 300)
                for eid in issue["detail"].get("evidence_ids", [])[:3]:
                    self.add(eid, "review")
        return output

    def compare(self):
        """逐份呈现选中片段的时间、明示量值与表头，不将词面差异推定为数据冲突。"""
        if len(self.selected.evidence_ids) < 2:
            return "请在材料页给两处相关原文勾选「加入对照」，再点「对照提问」。需要核对指标定义、对象、时段与分母。"
        self.intent = "explain"
        rows = ["**所选原文的口径对照**"]
        for i, eid in enumerate(self.selected.evidence_ids[:2], 1):
            ref = self.cards[eid]
            excerpt = ref["excerpt"]
            dates = list(dict.fromkeys(re.findall(r"(?:19|20)\d{2}年(?:\d{1,2}月)?", excerpt)))
            values = list(dict.fromkeys(re.findall(
                r"(?<![\d.])\d+(?:[.．]\d+)?\s*(?:个百分点|[%％]|毫秒|秒钟?|分钟|小时|千瓦时|公里|人次|(?:万|亿)?(?:美元|元|人|吨|次|件|卷|幅|班))", excerpt)))
            rows.append(f"**[{i}] {ref['name']} · {ref['location']}**")
            if ref.get("headers"):
                rows.append("表头或单位　" + clip(ref["headers"][0], 140))
            fields = ["、".join(group[:5]) for group in (dates, values) if group]
            if fields:
                rows.append("原文明示　" + "　".join(fields))
            rows.append(clip(excerpt, 205))
        rows.append("仅凭摘录不能断定口径一致。先对照统计对象和时间窗口，比例还须确认分子、分母及去重规则。")
        return "\n\n".join(rows)

    def independence(self):
        """只在存在来源链的已登记结论时引用，不能以文件名、相似度或文件数判断独立性。"""
        ids = {self.view.blocks[e]["source_id"] for e in self.selected.evidence_ids}
        named = {sid for sid, source in self.view.sources.items() if Path(source["name"]).stem in self.text}
        ids |= named
        for _, pid, c in self.ranked:
            if not re.search("独立采集|独立依据|同一数据|同源|转引|来源关系|同一来源|独立证据|同一调查", c["reason"]):
                continue
            paragraph = self.view.paragraphs[pid][1]
            sources = {self.view.blocks[e]["source_id"] for cite in paragraph["citations"]
                       for e in cite["evidence_ids"] if e in self.view.blocks}
            if ids and not ids.issubset(sources):
                continue
            if not ids and self.view.source_coverage["references"] > 2 and not self.selected.paragraph_id:
                continue
            self.locate(pid, c)
            self.cited()
            return "当前报告对来源关系的审阅记录如下。\n\n" + c["reason"] + "\n\n该判断只适用于所指材料和统计口径。"
        return ("现有记录不足以确认这两份材料是否构成独立依据。"
                "请核对原始数据发布者、采集批次及转引说明。对同一调查的摘要和转述不能重复计为独立样本。")

    def search(self, corpus=None):
        """仅取本任务的相关原文窗口。不把相似词、近似数字或未命中当成证据。"""
        matches, missing = lookup(corpus or self.view.corpus, self.text)
        if not matches:
            scope = "所选原件" if corpus else "当前任务的参考材料"
            return f"在{scope}中没有检索到充分依据。可以补充具体术语、时间、单位或原始文件再查。"
        for row in matches[:4]:
            self.add(row["evidence_id"], "candidate", row["text"], start=row["start"])
        names = list(dict.fromkeys(m["source_name"] for m in matches[:4]))
        warning = ("本轮摘录中没有检索到 " + "、".join(sorted(missing)) +
                   " 的直接记录，不能据此确认该数值。以下是同一主题的核对线索。\n\n" if missing else "")
        return (warning + "找到可对照的原文，来自" + "、".join(names) +
                "。以下是检索命中，是否支持结论还要结合上下文判断。\n\n" +
                "\n".join(f"- {m['source_name']} · {m['location']}　{clip(m['text'], 115)}" for m in matches[:3]))

    def node_answer(self):
        """图中发现、审阅、材料各自回答原有记录，避免跨节点拼接或把补查线索当成裁决。"""
        kind, item = graph_object(self.view, self.selected.graph_node_id)
        if is_modification(self.text):
            return "请先沿关联关系点开要调整的正文段落或章节，再提出修订，以便划定修改范围。"
        if kind == "source":
            if not re.search("概述这份材料|介绍这份材料|材料概况|这份材料主要", self.text):
                self.intent = "search"
                return self.search({"sources": [item]})
            self.intent = "explain"
            blocks = [b for b in item["blocks"] if b["text"].strip()]
            candidates = [b for b in blocks if len(b["text"].strip()) >= 36] or blocks
            for b in candidates[:3]:
                self.add(b["block_id"], "selected")
            return (f"**{item['name']}**　可读内容共 {len(blocks)} 处。\n\n"
                    + ("以下按原文顺序摘取开头内容，可继续在这份材料内检索。" if blocks else "未提取到可读文字，请打开原件核对。"))
        if kind == "finding":
            self.intent = "explain"
            for ref in item["evidence"][:4]:
                self.add(ref["evidence_id"], "finding", ref.get("quote", ""), start=ref.get("start"))
            paragraphs = [p for _, p in self.view.paragraphs.values() if item["id"] in p.get("finding_ids", [])]
            boundary = item.get("conditions")
            return ("**研究发现**\n\n" + item["statement"] +
                    ("\n\n适用条件　" + boundary if boundary else "") +
                    f"\n\n有 {len(paragraphs)} 段正文关联这一发现。下方列出研究阶段采用的原文。")
        kind = item["kind"]
        label = {"forward": "段落正向审阅", "reverse": "章节反向审阅", "global": "全局审阅"}[kind]
        rows = [f"**{label}**", item.get("reason", "")]
        for issue in item.get("issues", [])[:4]:
            rows.append("- " + issue["description"])
            for eid in issue.get("evidence_ids", []):
                self.add(eid, "review")
        if kind == "forward":
            counts = Counter(c["verdict"] for c in item["claims"])
            rows.append("，".join(f"{VERDICTS.get(v, v)} {count} 条" for v, count in counts.items()))
            for claim in item["claims"][:2]:
                self.add_claim(item["target"], claim)
        return "\n\n".join(r for r in rows if r)

    def propose(self):
        """产生建议和预计影响，既不写入正文也不启动研究。实际复审范围由登记后的依赖图决定。"""
        v, s = self.view, self.selected
        if not v.report:
            return "还没有已登记的正文。可以在研究启动前编辑目标和关注重点。"
        if v.historical:
            return "这是历史版本。可以查看当时的依据，修订建议请基于当前登记稿重新提出。"
        content = self.text
        if s.paragraph_id and self.ranked:
            _, pid, c = self.ranked[0]
            self.add_claim(pid, c)
            content += "\n请核对原句“" + clip(c["quote"], 210) + "”。审阅意见为" + clip(c["reason"], 300)
        elif s.paragraph_id:
            self.cited()
        missing = [file for g in v.source_coverage["missing"] if g["target"] == s.chapter_id for file in g["missing"]]
        if missing:
            content += "\n先核对" + "、".join(missing) + "的原始数据、表头与单位，再补入有直接依据的表述和引用。"
        if s.selected_text:
            content += "\n重点核对选中的内容“" + clip(s.selected_text) + "”。"
        content += "\n保留未受影响的原句与引用，不能核实的部分收窄结论或说明局限。"
        self.proposal = {"proposal_id": uuid4().hex, "task_id": v.entry.task_id,
                         "expected_report_revision": v.report_revision, "chapter_id": s.chapter_id,
                         "paragraph_id": s.paragraph_id, "instructions": content, "evidence_ids": list(self.cards)[:8],
                         "scope_label": self.scope_label(),
                         "can_submit": not v.entry.readonly and not v.historical and bool(v.report_revision),
                         "impact": "限定修改所选段落，可能触发该段、所在章节及全文复审。" if s.paragraph_id else (
                             "限定修改所选章节，可能触发改动段落、章节及全文复审。" if s.chapter_id else
                             "范围为整稿，建议尽量先选中需要修改的原句。")}
        return ("已整理出可编辑的修改建议。当前是只读档案，可复制建议，不能向原任务提交。" if v.entry.readonly
                else "已整理出修改建议。确认后才会启动科研模型，实际变化与复审范围以新稿登记为准。")

    def ask(self):
        """确定性问题本地作答；只有用户本轮明确选择模型且找到依据，才允许进一步解释。"""
        q, v, s = self.text, self.view, self.selected
        if re.search(r"(别的|其他|其它|上个|另一个|上一条|隔壁)(研究)?任务|跨任务|[0-9a-f]{32}/(evidence|source)", q):
            return "只能查询当前研究，无法读取其他任务的材料或会话。请先切换到对应任务。"
        for eid in re.findall(r"src:[A-Za-z0-9:_-]+", q):
            if eid not in v.blocks:
                return "在当前任务未找到该证据，无法跨任务读取。"
        explicit_search = re.search("查找原文|核对原文|请查证|请核对|查一下原文|原文检索|检索材料|核实这项|查找依据", q)
        if explicit_search and not s.paragraph_id:
            if s.graph_node_id:
                return self.node_answer()
            self.intent = "search"
            return self.search()
        if re.search(r"token|用量|调用了|调用多少|预算|额度|消耗|花费", q, re.I):
            self.selected = Selection()
            return self.budget()
        if re.search("进度|做到|到哪|阶段|完成了吗|完成了没|完成了么|完成情况|研究完成|(?:启动|开始)了[没吗么]|暂停|停止|为什么.*交付|能否交付|能交付|状态|当前工作", q):
            self.selected = Selection()
            return self.progress()
        if re.search("多少[份个条种篇]*(?:参考)?(?:材料|来源|文件|文献)|几[份个篇].*(材料|来源|文献)|材料(数量|清单|有哪些)|上传了什么|引用了几|有哪[几些]份?(?:参考)?(?:材料|文献|文件)[？?]?$", q):
            self.selected = Selection()
            return self.materials()
        if re.search("研究要求|研究目标|研究主题|关注重点|任务要求|研究范围|研究方向|研究目的", q) and not v.report:
            return (f"**{self.task['title']}**\n\n" + (self.task.get("instructions") or "尚未补充文字要求。")
                    + f"\n\n正文目标至少 {self.task['min_chars']:,} 个汉字。建议先明确研究时段、比较对象、关键指标与资料边界。"
                    + ("首次启动前可在概览中编辑。" if self.task["status"] == "ready" and not v.entry.readonly else ""))
        if re.search("必引|漏引|遗漏.*材料|哪些章.*(缺|漏)", q) and not is_modification(q):
            self.selected = Selection()
            return self.missing()
        if re.search("修订后|改动了|复审范围|复用|改了什么|影响范围", q):
            if len(v.history) < 2 or v.historical:
                return "当前版本没有可对照的完整修订影响记录。检查点草稿不算正式修订。"
            impact = v.state.get("last_impact", {})
            return (f"最近一次登记变更关联 {len(impact.get('stale_audits', []))} 项失效审阅，"
                    f"复用了 {len(impact.get('reused_audits', []))} 项审阅。实际完成情况可在审计页核对。")
        if s.graph_node_id:
            return self.node_answer()
        for eid in s.evidence_ids:
            self.add(eid, "selected")
        if is_modification(q):
            self.intent = "proposal"
            return self.propose()
        if re.search("复算|验算|计算|怎么算|数值核验|数字.*(核验|算|错)|算错", q):
            return self.numbers()
        if re.search("独立依据|独立证据|独立来源|独立采集|同源|是否独立|转引|来源关系|相互独立", q):
            return self.independence()
        if not s.paragraph_id and re.search("口径.*(?:一致|差异|相同|不同)|(?:对比|比较|对照).*口径|两(?:份|处).*差异", q):
            return self.compare()
        if re.search("分歧|冲突|矛盾|不同意见|观点差异", q) and not s.paragraph_id:
            self.intent = "explain"
            opposed = [row for row in self.ranked if any(r["relation"] == "contradicts" for r in row[2]["evidence"])]
            if opposed:
                self.ranked = opposed
                return "审阅中发现以下材料与正文的冲突。是否属于材料之间的分歧还要核对各自口径。\n\n" + self.judgment()
            return "未找到已登记的对立证据关系，不能据此判断各材料完全一致。"
        if not s.chapter_id and not s.evidence_ids and re.search("问题|待核|风险|错误|审阅|审计|反证|不支持", q):
            return self.problems()
        if re.search("总结|概述|主要讨论|讲了什么|主要发现|研究发现|研究结论|核心观点|主要内容", q):
            self.intent = "explain"
            return self.summary()
        if s.paragraph_id or s.chapter_id or s.evidence_ids:
            self.intent = "explain"
            if s.evidence_ids and not s.paragraph_id and not re.search("审阅|判断|反证|支持|质疑", q):
                return "已定位以下参考原文。可从卡片回查上下文和表头。\n\n" + "\n".join(
                    f"- {c['name']} · {c['location']}　{clip(c['excerpt'], 160)}" for c in self.cards.values())
            return self.judgment()
        self.intent = "search"
        return self.search()

    def result(self):
        text = self.ask()
        return {"text": text, "citations": list(self.cards.values()), "proposal": self.proposal,
                "selection": self.selected.model_dump(exclude_none=True), "intent": self.intent,
                "report_revision": self.view.report_revision, "mode": "local"}
