"""为审阅者已选择的事实及其支持引文补充可确定的算式，不改变标签或覆盖显式错误。"""

import re

from .verification import (
    INTERVAL, NUMBER, STRONG_NUMERIC, _normalize, _span, check_numeric, compile_cell_quantity,
    interval_result, locate_quantity, pdf_year_cells,
)


_DIRECT = STRONG_NUMERIC


def verified_direct_interval(claim: dict, spec: dict) -> bool:
    """仅将原文和正文均已整段选中的直接区间交回区间核验，不把区间当作单个十进制数。"""
    if (claim["kind"] != "fact" or claim["verdict"] not in {"supported", "qualified"}
            or spec.get("operation") != "direct" or len(spec["inputs"]) != 1
            or spec.keys() - {"operation", "reported", "inputs"}):
        return False
    reported, source = spec["reported"], spec["inputs"][0]
    if (reported.keys() - {"value", "unit", "literal"}
            or source.keys() - {"value", "unit", "literal", "passage_id", "evidence_id"}):
        return False  # 不丢弃显式坐标、计算范围或精度声明。
    matches = [m for m in INTERVAL.finditer(claim["quote"]) if m[0] == reported.get("literal")]
    declared = INTERVAL.fullmatch(reported["value"] + reported["unit"])
    if len(matches) != 1 or not declared or matches[0].groups() != declared.groups():
        return False
    # 单值输入有时只填首端。必须同时选中同一支持引文的完整区间，不能从两处拼接。
    if (source["unit"] != reported["unit"] or declared[2] not in {None, reported["unit"]}
            or source["value"] not in {declared[1], reported["value"]}):
        return False
    passage = source.get("passage_id")
    refs = [ref for ref in claim["evidence"] if ref["relation"] == "supports"
            and ref["evidence_id"] == source["evidence_id"]
            and (passage is None or passage == f"span:{ref['start']}:{ref['end']}")]
    if len(refs) != 1 or len(list(INTERVAL.finditer(refs[0]["quote"]))) != 1:
        return False
    result = interval_result(matches[0], refs)
    if result["status"] != "pass":
        return False
    offset = result["start"] - refs[0]["start"]
    return source.get("literal") == refs[0]["quote"][offset:result["end"] - refs[0]["start"]]


def unique_quantity_start(text: str, literal: str) -> int | None:
    """只消除数字内部的假重复，例如“占25%与5%”中的后一个 5%。不改写字面或猜选真实重号。"""
    if not literal or not re.fullmatch(rf"{NUMBER}(?:\s*[%a-zA-Z/\u3400-\u9fff]{{1,15}})?", _normalize(literal)):
        return None
    found = None
    for match in re.finditer(re.escape(literal), text):
        try:
            _span(text, *match.span())
        except ValueError:
            continue
        if found is not None:
            return None
        found = match.start()
    return found


def _labelled_rate(quote, matched, source, left, right):
    """重复百分数只在指标和比较词逐字对应、在两边都唯一的情况下按标签消歧。"""
    label = re.search(r"[\u3400-\u9fff]{4,16}$", quote[:matched.start()])
    if label is None or not matched.group().endswith(("%", "％")):
        return None
    phrase = label.group() + matched.group()
    # 只接受数字与百分号之间的版面空白，不能拼接分散在两行中的数字。
    marked = re.compile(re.escape(label.group()) + r"(" + re.escape(matched.group()[:-1].rstrip()) + r"\s*[%％])")
    matches = list(marked.finditer(source, left, right))
    if quote.count(phrase) != 1 or len(matches) != 1:
        return None
    return matches[0].span(1)


def _column_matches(headers, index, before):
    """正文点名比较列时，拒绝把另一列的同单位数值当作该列结果。"""
    if not 0 <= index < len(headers):
        return False
    # 括号内列出对照数值时，外层的序列长度、年份等分组列并不指代括号内的量。
    clause = re.split(r"[，。；、：,;:\n（(]", before)[-1]
    mentioned = set()
    for column, header in enumerate(headers):
        label = re.split("[（(]", header)[0].strip()
        abbreviation = re.match(r"[A-Za-z]{2,}", label)
        if (label and label in clause) or (abbreviation and abbreviation.group() in clause):
            mentioned.add(column)
    return not mentioned or index in mentioned


def _source_anchors(block, left, right, claim, matched, declared):
    """在单条选区内定位。同值歧义交给调用方保留为待核验，绝不绕到未引用的行、列或页。"""
    source, quote = block["text"], claim["quote"]
    before = quote[:matched.start()]
    locator = block.get("locator") or {}
    if cells := locator.get("cells"):
        headers = [c.get("header") or "" for c in cells]
        # Excel 坐标来自整行元数据，选区未覆盖整行时不能以整行替代被引用的部分。
        if left == 0 and right == len(source):
            try:
                anchor = compile_cell_quantity(block, declared)
            except ValueError as exc:
                if getattr(exc, "code", None) != "quantity_not_found":
                    raise
            else:
                column = next(i for i, cell in enumerate(cells) if cell.get("coordinate") == anchor["cell"])
                if _column_matches(headers, column, before):
                    yield anchor
                return
        # 一格内的多项文字参数使用原文坐标，不从坐标号、表头、公式或选区外借数。
        for column, cell in enumerate(cells):
            value = cell.get("value")
            if cell.get("formula") or not isinstance(value, str) or not _DIRECT.search(value):
                continue
            marker = f"{cell['coordinate']}（{headers[column]}）="
            if source.count(marker + value) != 1 or not _column_matches(headers, column, before):
                continue
            at = source.index(marker + value) + len(marker)
            lo, hi = max(left, at), min(right, at + len(value))
            if lo >= hi:
                continue
            try:
                start, end = locate_quantity(source, declared, lo, hi, block=block)
            except ValueError as exc:
                if getattr(exc, "code", None) == "quantity_ambiguous":
                    raise
                continue
            yield {"start": start, "end": end}
        return
    repeated = declared["unit"] == "%" and sum(
        m.group() == matched.group() for m in _DIRECT.finditer(quote)) > 1
    try:
        start, end = locate_quantity(source, declared, left, right, block=block)
        if repeated and _labelled_rate(quote, matched, source, left, right) != (start, end):
            return
    except ValueError as exc:
        if getattr(exc, "code", None) == "quantity_ambiguous":
            rate = _labelled_rate(quote, matched, source, left, right)
            if not rate:
                raise
            start, end = rate
        else:
            start = end = None
    if start is not None:
        if headers := locator.get("markdown_header"):
            index = source[source.rfind("\n", 0, start) + 1:start].count("|") - 1
            if start < source.find("原文：") or not _column_matches(headers, index, before):
                return
        if declared["unit"] == "倍":
            # 只认明示倍数列，或两侧量值前有相同的限定词。区间端点和推算出的倍数留给正式算式。
            if before.endswith(("到", "至", "～", "~")):
                return
            if not source[start:end].endswith("x") and not (
                    source[start:end].endswith("倍") and len(before) >= 2 and source[left:start].endswith(before[-2:])):
                return
        yield {"start": start, "end": end}
    years = re.findall(r"(?<![0-9])([0-9]{4})年", re.split(r"[，。；,;\n]", before)[-1])
    if len(years) == 1:
        for first, last, anchor in pdf_year_cells(block):
            if left <= first and last <= right and anchor["scope"]["period"] == years[0]:
                yield anchor


def direct_quantities(claim: dict, body: str, blocks: dict[str, dict]) -> list[dict]:
    """返回正文中尚未绑定、能在已选支持证据内唯一复算的量值。显式算式、错误、标签均原样保留。"""
    if claim["kind"] != "fact" or claim["verdict"] not in {"supported", "qualified"}:
        return []
    quote, offset = claim["quote"], claim["start"]
    if not body.startswith(quote, offset):
        return []
    additions = []
    intervals = list(INTERVAL.finditer(quote))
    for matched in _DIRECT.finditer(quote):
        if any(interval.start() <= matched.start() < interval.end() for interval in intervals):
            continue  # 区间按完整的一对端点核验，不生成截断的标量。
        start, end = offset + matched.start(), offset + matched.end()
        if any(s["reported"]["start"] < end and start < s["reported"]["end"] for s in claim["numeric"]):
            continue
        literal = _normalize(matched.group())
        number = re.match(NUMBER, literal)
        if not number:
            continue
        declared = {"value": number.group(), "unit": literal[number.end():].strip()}
        reported = {**declared, "start": start, "end": end}
        candidates = []
        for ref in claim["evidence"]:
            key = ref["evidence_id"]
            block = blocks.get(key)
            if ref["relation"] != "supports" or not block or block.get("role", "reference") != "reference":
                continue
            left, right = ref["start"], ref["end"]
            if not 0 <= left < right <= len(block["text"]) or (
                    "quote" in ref and block["text"][left:right] != ref["quote"]):
                continue
            try:
                for anchor in _source_anchors(block, left, right, claim, matched, declared):
                    item = {"evidence_id": key, **declared, **anchor}
                    spec = {"operation": "direct", "reported": dict(reported), "inputs": [item]}
                    result = check_numeric(spec, blocks, body)
                    # 同一字面量的严格与含等号边界不符时保留算式，使门控能明确给出反例。
                    if spec not in candidates and result["code"] in {"numeric_consistent", "numeric_bound_mismatch"}:
                        candidates.append(spec)
            except ValueError as exc:
                if getattr(exc, "code", None) == "quantity_ambiguous":
                    # 不能因另一条引文中有单一候选而忽略本条引文中的多解。
                    candidates.clear()
                    break
        # 每个来源各有唯一位置时分别复核；同一证据块多处同值仍不猜选。
        if len({spec["inputs"][0]["evidence_id"] for spec in candidates}) == len(candidates):
            additions.extend(candidates)
    return additions
