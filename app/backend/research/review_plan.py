"""按原文完整度与可疑论断分配正审的补查机会。所有段落仍须独立审阅。"""

import re

from .cross_source import cross_source_candidates


# 对“所有材料均未提供”一类论断，当前段落的引文无法证明全库不存在反例。
_GAP = re.compile(r"未(?:见|找到|给出|查到|提供|披露|涉及|覆盖)|缺(?:乏|少)|没有(?:给出|提供|披露)|"
                  r"(?<![非不])(?:只|仅)(?:有(?!当|\s*\d)|见|提供|覆盖|涉及|给出)|唯一|尚无|\b(?:only|no evidence)\b", re.I)
_COMPARE = re.compile(r"矛盾|不一致|归属|分歧|冲突|更正|最[高低优大小]|推算|必然|导致|"
                      r"(?:高于|低于|超过|不足|至少|至多)\s*\d|\d+(?:\.\d+)?\s*(?:倍|[x×]|/\d+)")
_QUANTITY = re.compile(r"\d[\d,.]*\s*(?:[%％]|万|亿|[美欧]元|毫?秒|分钟|小时|千克|公里|[a-z]+/)", re.I)


def signals(text):
    """只从正文提取可解释的查证信号，信号本身没有支持或反驳含义。"""
    return [name for name, pattern in (("absence", _GAP), ("comparison", _COMPARE), ("quantity", _QUANTITY))
            if pattern.search(text)]


def review_plan(paragraph, evidence):
    """全量随包的简单事实直接审阅；比较、数值及多源论断可补查，原文缺失时保留分页读取。"""
    flags = signals(paragraph["text"])
    cited = {eid for cite in paragraph["citations"] for eid in cite["evidence_ids"]}
    present = {item["evidence_id"] for item in evidence if len(item["text"]) == item["total_chars"]}
    if len({item["source_id"] for item in evidence}) > 1:
        flags.append("multiple_sources")
    if not cited or not cited <= present:
        flags.append("incomplete")
    if "incomplete" in flags or "absence" in flags:
        mode, turns = "investigate", 3 if "incomplete" in flags else 2
    elif flags:
        mode, turns = "compare", 1
    else:
        mode, turns = "direct", 0
    return {"mode": mode, "signals": flags, "lookup_turns": turns}


def supplement_review(data, corpus, evidence_ids, scopes):
    """主动查一处高风险陈述，记录检索范围及返回的原文块，让材料变化触发增量复审。"""
    paragraph = data["paragraph"]
    plan = data["review_plan"] = review_plan(paragraph, data["evidence"])
    if plan["mode"] == "direct":
        return
    if not any(key in plan["signals"] for key in ("absence", "comparison", "quantity", "incomplete")):
        return
    # 一段中可能有不同主题。优先查最需反证的单句，避免次要内容淹没真正的比较对象。
    def relevance(text):
        """缺失断言优先，其次为带数字的比较，以及只出现数字的陈述。"""
        return sum({"absence": 4, "comparison": 2, "quantity": 1}[tag] for tag in signals(text))

    candidates = [part for part in re.split(r"[。！？；;\n]", paragraph["text"]) if part.strip()]
    query = max(candidates, key=relevance, default=paragraph["text"])
    if not relevance(query):
        query = paragraph["text"]
    cited = {item["evidence_id"] for item in data["evidence"]}
    extra = cross_source_candidates(corpus, query, cited, limit=3, max_chars=360)
    # 记录查无结果的范围，同样需要在新材料加入后重新检查。
    scopes.append({"source_id": None, "query": query})
    data["comparison_evidence"] = extra
    evidence_ids.update(item["evidence_id"] for item in extra)
