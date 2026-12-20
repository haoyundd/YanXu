"""独立审阅的跨材料候选检索。候选只供补读，不能替代审阅判断。"""

from collections import Counter
from math import log1p
import re
import unicodedata

from .materials import source_position


_HAN = r"[\u3400-\u9fff]"
_WORD = re.compile(r"[a-z][a-z0-9_-]*|\d+(?:\.\d+)?%?(?:/\d+(?:\.\d+)?%?)*")
_EDGE = re.compile(r"[a-z0-9_.%/∶:]")
_QUALIFIER = re.compile(r"更正|修订|重算|对照|澄清|撤回|未能|尚未|局限|不一致|不代表|不包括|仅限|不可|不能|缺少")


def _normalize(text):
    """只对匹配副本折叠全角符号和汉字间换行，原文坐标始终在原字符串上计算。"""
    text = unicodedata.normalize("NFKC", text).casefold()
    # PDF 提取失败时可能出现字形编号，不能把它当成正文数值。
    if "(cid:" in text:
        text = re.sub(r"\(cid:\d+\)", " ", text)
    text = re.sub(rf"(?<={_HAN})\s+(?={_HAN})", "", text)
    return re.sub(r"(?<=\d)\s*[/∶:]\s*(?=\d)", "/", text)


def _query_terms(query):
    """中文短词兼顾召回，长词和完整比值提高区分度，数字不做子串匹配。"""
    terms = {}
    for part in re.findall(_HAN + "+", query):
        for n in (2, 4):
            for k in range(len(part) - n + 1):
                terms[part[k:k + n]] = 1.0
    for token in _WORD.findall(query):
        if "/" in token:
            terms[token] = 6.0
        elif "%" in token or "." in token:
            terms[token] = 2.5
        elif len(token) > 1:
            terms[token] = 1.5
    return terms


def _matches(text, han, tokens, width):
    """只为查询中的词统计命中。长页先缩小词表，再在有重叠的原文窗口中定位。"""
    body = _normalize(text)
    phrases = {word for word in han if word in body}
    symbols = tokens.intersection(_WORD.findall(body)) if tokens else set()
    if not phrases and not symbols:
        return
    if len(text) <= width:
        yield 0, len(text), phrases | symbols
        return
    for offset in range(0, len(text), max(1, width // 2)):
        start = min(offset, len(text) - width)
        end = start + width
        part = _normalize(text[start:end])
        hits = {word for word in phrases if word in part}
        if symbols:
            # 不可把窗口左边截断的 125% 当成 25%，也不可把右边截断的 2025 当成 20。
            for m in _WORD.finditer(part):
                if ((not m.start() and start and _EDGE.match(_normalize(text[start - 1])))
                        or (m.end() == len(part) and end < len(text) and _EDGE.match(_normalize(text[end])))):
                    continue
                if m.group() in symbols:
                    hits.add(m.group())
        if hits:
            yield start, end, hits
        if end == len(text):
            break


def _section(block):
    """仅使用解析器保留的章节身份，避免将不同章节里的表格混成同一组。"""
    return tuple(block.get("section_ids") or block.get("section_path") or ())


def _score_blocks(corpus, terms, excluded, max_chars):
    """按原文块内查询词的区分度打分，每块保留一个窗口，不缓存任务原文。"""
    han = {word for word in terms if not word.isascii()}
    tokens = set(terms) - han
    windows, frequency, seen_sources = [], Counter(), set()
    table_terms = {}
    total = 0
    for source in corpus["sources"]:
        if source.get("role") != "reference":
            continue
        blocks = source["blocks"]
        for ix, block in enumerate(blocks):
            raw = block["text"]
            if not raw.strip():
                continue
            if block["block_id"] in excluded:
                seen_sources.add(source["source_id"])
            total += 1
            # 每个证据块只参与一次文档频率计数，长页不会因窗口重叠改变词权重。
            found = set()
            for start, end, hit in _matches(raw, han, tokens, max_chars):
                found.update(hit)
                windows.append((source, ix, start, end, sorted(hit)))
            loc = block.get("locator", {})
            if _section(block) and (loc.get("markdown_header") or loc.get("kind") == "table_row"):
                table_terms.setdefault((source["source_id"], _section(block)), set()).update(found)
            frequency.update(found)
    weights = {k: v * log1p(total / (frequency[k] + 1)) for k, v in terms.items()}
    best, headings = {}, {}
    for source, ix, start, end, words in windows:
        block = source["blocks"][ix]
        key = block["block_id"]
        text = block["text"][start:end]
        score = sum(weights[word] for word in words)
        # 只重排正文已经命中的窗口。章节标题帮助区分原始研究与附录转述，不拼入证据原文。
        section = tuple(block.get("section_path") or ())
        if section:
            if section not in headings:
                title = _normalize(" ".join(section))
                labels = {word for word in han if word in title}
                labels.update(word for word in _WORD.findall(title) if word in tokens and word[0].isalpha())
                headings[section] = sum(weights[word] for word in sorted(labels))
            score += headings[section]
        # 当结论和同节对照表反复出现相同量值、配比或长词时，优先选入实验记录。
        shared = table_terms.get((source["source_id"], _section(block)), set())
        if any(w in shared and (w in tokens or len(w) >= 4) for w in words):
            score *= 1.8
        if _QUALIFIER.search(text):
            score *= 1.15
        if key not in best or score > best[key][0]:
            best[key] = score, source, ix, start, end
    return best, seen_sources


def _rank(best, seen_sources, excluded, max_chars):
    """结合已读来源和相邻原文修正排序，不跨文件转移分数。"""
    ranked = []
    for score, source, ix, start, end in best.values():
        blocks = source["blocks"]
        block = blocks[ix]
        # 访谈常把提问和回答分段。转向紧随的同节答复，仍使用答复自己的证据标识。
        if re.match(r"^问[：:\s]", block["text"]) and ix + 1 < len(blocks):
            following = blocks[ix + 1]
            if re.match(r"^答[：:\s]", following["text"]) and _section(following) == _section(block):
                ix, block = ix + 1, following
                start, end = 0, min(max_chars, len(block["text"]))
        if block["block_id"] in excluded:
            continue
        if source["source_id"] in seen_sources:
            score *= 0.65
        # 同一节内承接前句的说明常省略主题词。仅提升本身也命中查询的段落。
        if _section(block):
            neighbors = [b for b in blocks[max(0, ix - 1):ix + 2]
                         if b is not block and _section(b) == _section(block)]
            score += 0.25 * max((best.get(b["block_id"], (0,))[0] for b in neighbors), default=0)
            if block.get("paragraph_style", "").startswith("Heading"):
                score *= 0.25
        ranked.append((score, source, ix, start, end))

    return sorted(ranked, key=lambda r: -r[0])


def cross_source_candidates(corpus, query, exclude_ids=(), *, limit=3, max_chars=400):
    """按主张跨原件找待核实片段，排除本次已读块，保留稳定原文定位。"""
    if not query.strip() or limit <= 0 or max_chars <= 0:
        return []
    terms = _query_terms(_normalize(query))
    if not terms:
        return []
    excluded = set(exclude_ids)
    best, seen_sources = _score_blocks(corpus, terms, excluded, max_chars)
    ranked = _rank(best, seen_sources, excluded, max_chars)
    if not ranked:
        return []
    # 合并同表的重复行、同块转引和逐字复述，过弱的命中不用于凑足候选数。
    distinct, tables, used, excerpts = [], set(), set(), set()
    # 长句偶然共享“数据”等词的机会更大。按查询词数量提高最低得分，同时保留短词精确查证。
    threshold = max(ranked[0][0] / 4, min(30, 0.3 * len(terms)))
    for row in ranked:
        score, source, ix, start, end = row
        if score < threshold:
            break
        block = source["blocks"][ix]
        text = block["text"][start:end]
        if block["block_id"] in used or text in excerpts:
            continue
        loc = block.get("locator", {})
        if loc.get("kind") == "sheet_row":
            table = (source["source_id"], loc.get("sheet"), loc.get("header_row"))
            if table in tables:
                continue
            tables.add(table)
        distinct.append(row)
        used.add(block["block_id"])
        excerpts.add(text)
    result, selected = [], Counter()
    while distinct and len(result) < limit:
        # 同一来源的后续候选需有更强匹配。相同时保持原件和块的登记顺序。
        index = max(range(len(distinct)), key=lambda i: distinct[i][0] / (1 + selected[distinct[i][1]["source_id"]]))
        _, source, ix, start, end = distinct.pop(index)
        block = source["blocks"][ix]
        text = block["text"][start:end]
        selected[source["source_id"]] += 1
        result.append({"evidence_id": block["block_id"], "source_id": source["source_id"],
                       "source_name": source["name"], **source_position(block), "text": text,
                       "start": start, "end": end, "passage_id": f"span:{start}:{end}",
                       "total_chars": len(block["text"])})
    return result
