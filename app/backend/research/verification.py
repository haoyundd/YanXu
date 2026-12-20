"""核对已定位的数字和声明式计算。算术结果独立于语义事实审阅。"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from .evidence import _unit


OPERATIONS = {"direct", "sum", "mean", "difference", "ratio", "percentage_change", "min", "max", "unit_convert"}
SCOPE_FIELDS = ("metric", "population", "period", "denominator")
NUMBER = r"[+\-]?(?:[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+\-]?[0-9]+)?"
_MEASURE = r"(?:[%％]|万亿?美元|亿美元|万亿元|亿元|万元|美元|倍|tok/s|毫秒|分钟|小时|秒/token|秒|千克|公里|mg/L|Mgal/d|Bgal/d|gal/d)"
STRONG_NUMERIC = re.compile(rf"{NUMBER}\s*{_MEASURE}")
INTERVAL = re.compile(rf"(?<![\d.+\-])({NUMBER})\s*({_MEASURE})?\s*(?:至|到|[~～–—-])\s*({NUMBER})\s*({_MEASURE})")
QUANTITY = re.compile(rf"(?P<number>{NUMBER})(?:\s*(?P<unit>[^0-9\s.,+\-][\s\S]{{0,39}}))?\Z")
SIMPLE_EXCEL_PERCENT = re.compile(r"[0#]+(?:\.[0#]+)?%\Z")


class _CheckError(ValueError):
    """区分已验证失败与现有材料无法判定的情况。"""

    def __init__(self, code: str, message: str, *, status: str = "fail") -> None:
        """携带稳定结果码供质量门控和评测使用。"""
        super().__init__(message)
        self.code = code
        self.status = status


def _normalize(value: str) -> str:
    """折叠全角数字、计量标记和常见 Unicode 负号。"""
    return unicodedata.normalize("NFKC", value).replace("−", "-")


def _decimal(value: str) -> Fraction:
    """以有理数保留十进制精度，并限制数字长度和指数范围。"""
    if not isinstance(value, str):
        raise _CheckError("invalid_value", "数值必须使用十进制字符串")
    value = _normalize(value).strip()
    if len(value) > 100 or re.fullmatch(NUMBER, value) is None:
        raise _CheckError("invalid_value", "数值不是受支持的十进制表示")
    try:
        number = Decimal(value.replace(",", ""))
    except InvalidOperation as error:
        raise _CheckError("invalid_value", "数值无法解释为十进制") from error
    if abs(number.as_tuple().exponent) > 200 or abs(number.adjusted()) > 200:
        raise _CheckError("invalid_value", "数值指数超出支持范围")
    return Fraction(number)


def _units(unit: str) -> tuple[str, Fraction]:
    """复用单位换算表，并区分比例、百分比与百分点。"""
    if not isinstance(unit, str) or not unit.strip() or len(unit) > 40:
        raise _CheckError("missing_unit", "声明必须提供单位，无量纲使用 1 或 ratio")
    # PDF 可在完整单位中换行或使用不间断空格，归一化不改变实际锚点。
    unit = re.sub(r"\s+", " ", _normalize(unit).strip())
    if unit in {"pp", "p.p.", "百分点", "个百分点", "percentage point", "percentage points"}:
        return "percentage_point", Fraction(1, 100)
    if unit in {"1", "ratio"}:
        return "dimensionless", Fraction(1)
    try:
        dimension, scale = _unit(unit)
    except ValueError as error:
        raise _CheckError("unknown_unit", str(error), status="undetermined") from error
    return dimension, Fraction(scale)


def _quantity(value: str) -> tuple[Fraction, tuple[str, Fraction]]:
    """读取范围内的完整量值，不从同段其他位置搜同一数字。"""
    if not isinstance(value, str):
        raise _CheckError("invalid_quantity", "量值定位必须指向文本")
    match = QUANTITY.fullmatch(_normalize(value).strip())
    if match is None:
        raise _CheckError("invalid_quantity", "定位范围必须恰好覆盖一个数字及其单位")
    number, unit = match.group("number", "unit")
    return _decimal(number), _units(unit or "1")


def _span(text: str, start: int, end: int, *, quantity: bool = True) -> str:
    """读取完整的半开字符范围，拒绝从长数字或单位中间截出子串。"""
    if (not isinstance(text, str) or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(text)):
        raise _CheckError("invalid_span", "原文或正文字符范围无效")
    if quantity:
        # 以实际量值边缘检查连续字符，范围前后空格不能隐藏量值续写。
        selected = text[start:end]
        start += len(selected) - len(selected.lstrip())
        end -= len(selected) - len(selected.rstrip())
        if start >= end:
            raise _CheckError("invalid_span", "量值定位不能只包含空白")
        previous = _normalize(text[start - 1]) if start else ""
        following = _normalize(text[end]) if end < len(text) else ""
        next_character = _normalize(text[end + 1]) if end + 1 < len(text) else ""
        before_previous = _normalize(text[start - 2]) if start > 1 else ""
        # 小数点和千位分隔符可延续裸数字；量值已有单位时，逗号后的数字可以是下一个陈述。
        numeric_only = re.fullmatch(NUMBER, _normalize(text[start:end])) is not None
        if (previous and (previous[-1].isdigit() or previous[-1] in "+-."
                          or (previous[-1] == "," and before_previous.isdigit()))
                or following and (following[0].isdigit() or following[0] in "%/·^°"
                                  or (numeric_only and following[0] in ".," and next_character.isdigit())
                                  or following[0].isascii() and following[0].isalpha())):
            raise _CheckError("partial_quantity", "字符范围截断了数字或单位")
    return text[start:end]


def _row_label(cells, cell):
    """识别两格相邻的“指标（单位）｜数值”行。普通数据列、有明确列单位或不相邻的格子不借用行标签。"""
    if len(cells) != 2 or cells[1] is not cell:
        return None
    label = cells[0]
    text = label.get("value")
    if label.get("formula") or not isinstance(text, str) or not re.fullmatch(r".+[（(][^()（）]+[）)]\s*", text):
        return None
    header = cell.get("header") or ""
    if re.search(r"[()（）%％/\[\]]", header):
        return None
    from openpyxl.utils.cell import coordinate_to_tuple
    try:
        row, col = coordinate_to_tuple(label["coordinate"])
        if coordinate_to_tuple(cell["coordinate"]) != (row, col + 1):
            return None
    except (KeyError, ValueError, TypeError):
        return None
    return label


def _cell_quantity(block: dict, item: dict) -> tuple[Fraction, tuple[str, Fraction]]:
    """从精确单元格、可用的公式缓存及定位后的表头取得量值。"""
    locator = block.get("locator") or {}
    cells = locator.get("cells", [])
    coordinate = item.get("cell")
    if not isinstance(coordinate, str) or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]*", coordinate):
        raise _CheckError("invalid_cell", "请输入大写的 Excel 单元格坐标")
    matches = [cell for cell in cells if cell.get("coordinate") == coordinate]
    if len(matches) != 1:
        raise _CheckError("cell_not_found", "证据块中不存在唯一所指单元格")
    cell = matches[0]
    if "unit_cell" in item:
        label = _row_label(cells, cell)
        if not label or item["unit_cell"] != label["coordinate"]:
            raise _CheckError("invalid_anchor", "同行单位须定位到紧邻数值的原始指标单元格")
        # 回放时重验完整单位，不能把万元中的元当作本行单位。
        if _row_unit_anchor(label, item) != {k: item.get(k) for k in ("unit_cell", "unit_start", "unit_end")}:
            raise _CheckError("invalid_anchor", "单位位置与同行指标不符")
    value = cell.get("cached_value") if cell.get("formula") else cell.get("value")
    if value is None or isinstance(value, bool):
        raise _CheckError("cell_value_missing", "单元格没有可核对的数字或公式缓存", status="undetermined")
    value = str(value)
    number, unit = _quantity(value)
    if re.fullmatch(NUMBER, _normalize(value).strip()) is None:
        return number, unit
    # 简单百分比格式表示底层比例值。复杂自定义样式由宿主回查，程序不猜显示规则。
    number_format = cell.get("number_format") or ""
    if SIMPLE_EXCEL_PERCENT.fullmatch(number_format):
        return number * 100, _units("%")
    if "%" in number_format:
        raise _CheckError("cell_format_unresolved", "复杂百分比单元格的显示口径需要回查原表", status="undetermined")
    if "unit_start" in item or "unit_end" in item:
        header = label["value"] if "unit_cell" in item else cell.get("header")
        declared = _span(header, item.get("unit_start"), item.get("unit_end"), quantity=False)
        return number, _units(declared)
    if _units(item.get("unit")) != _units("1"):
        raise _CheckError("cell_unit_unbound", "纯数字单元格的单位须定位到表头或明示的百分比格式", status="undetermined")
    return number, unit


def _markdown_units(text: str, block: dict | None) -> dict[int, tuple[int, str]]:
    """把 DOCX 文本表格的量值起点映射到原文终点和同列单位，不改写文本或虚构 Excel 坐标。"""
    if not block or not isinstance(block.get("locator"), dict):
        return {}
    locator = block["locator"]
    headers = locator.get("markdown_header")
    if (locator.get("kind") != "paragraph" or not isinstance(headers, list) or len(headers) < 2
            or not all(isinstance(h, str) for h in headers) or block.get("text") != text):
        return {}
    prefix = f"表头：{' | '.join(headers)}\n原文："
    if not text.startswith(prefix):
        return {}
    units = {}
    # 仅接受完整行。列数不符、转义分隔符或未注明单位时，不按相邻列推测。
    for row in re.finditer(r"(?m)^[ \t]*\|([^\r\n]*)\|[ \t]*\r?$", text[len(prefix):]):
        cells = row.group(1).split("|")
        if len(cells) != len(headers) or r"\|" in row.group():
            continue
        offset = len(prefix) + row.start(1)
        for header, cell in zip(headers, cells):
            value = cell.strip()
            left = offset + len(cell) - len(cell.lstrip())
            offset += len(cell) + 1
            unit = re.search(r"\(([^()]+)\)$", _normalize(header).strip())
            if unit and unit.group(1).strip() and re.fullmatch(NUMBER, _normalize(value)):
                units[left] = (left + len(value), unit.group(1).strip())
            elif header.endswith(("加速比", "提升倍数")) and re.fullmatch(rf"{NUMBER}x", value):
                units[left] = (left + len(value), "倍")
    return units


def pdf_year_cells(block: dict, scope: dict | None = None):
    """只接受 PDF 几何表格与页文本逐行一致、且含单一带单位指标的年度表，保留值与单位的字符坐标。"""
    if scope is not None and not isinstance(scope, dict):
        return
    locator = block.get("locator") or {}
    if locator.get("kind") != "pdf_page" or locator.get("needs_ocr"):
        return
    text = block["text"]
    for table in locator.get("tables", []):
        headers, rows = table.get("headers", []), table.get("rows", [])
        if (len(headers) not in {2, 3} or headers[0] not in {"年份", "年度"}
                or len(headers) == 3 and headers[2] != "备注"
                or len(rows) < 2 or rows[0] != headers
                or any(len(row) != len(headers) or not all(isinstance(c, str) and c.strip() for c in row)
                       for row in rows)):
            continue
        unit = re.fullmatch(r"[^()（）]+[（(]([^()（）]+)[）)]", headers[1])
        years = [re.fullmatch(r"([0-9]{4})年?(?:（[^（）]+）|\([^()]+\))?", row[0]) for row in rows[1:]]
        if not unit or not all(years) or len({y[1] for y in years}) != len(years):
            continue
        # 页上必须有且仅有一处完整表格。缺列、断行或表格分散时不能跨行推测单位。
        lines = [" ".join(row) for row in rows]
        literal = "\n".join(lines)
        at = text.find(literal)
        if (at < 0 or text.count(literal) != 1 or at and text[at - 1] != "\n"
                or at + len(literal) < len(text) and text[at + len(literal)] != "\n"):
            continue
        unit_start = at + len(headers[0]) + 1 + unit.start(1)
        cursor = at + len(lines[0]) + 1
        for year, row, line in zip(years, rows[1:], lines[1:]):
            left = cursor + len(row[0]) + 1
            cursor += len(line) + 1
            # 保留审阅者声明的指标与总体。年份允许整格原文（含“预计”），不能移动到其他行。
            period = (scope or {}).get("period", year[1])
            if period in (year[1], year[1] + "年", row[0]) and re.fullmatch(NUMBER, row[1]):
                yield at, cursor - 1, {"start": left, "end": left + len(row[1]),
                                      "unit_start": unit_start, "unit_end": unit_start + len(unit[1]),
                                      "scope": {**(scope or {}), "period": period}}


def compile_pdf_year_quantity(block, item, ranges, literal, before):
    """年度表的显式引文要同时覆盖表头与目标行，正文年份和原文选区只能对应一个量值。"""
    if not literal or {"start", "end", "unit_start", "unit_end", "cell"}.intersection(item):
        return None
    years = re.findall(r"(?<![0-9])([0-9]{4})年", re.split(r"[，。；,;\n]", before)[-1])
    if len(years) != 1:
        return None
    text = block["text"]
    candidates = []
    for first, last, anchor in pdf_year_cells(block, item.get("scope")):
        if anchor["scope"]["period"][:4] != years[0]:
            continue
        for left, right in ranges:
            if not (0 <= left <= first < last <= right <= len(text)) or text.count(literal, left, right) != 1:
                continue
            pos = text.index(literal, left, right)
            if pos <= anchor["start"] < anchor["end"] <= pos + len(literal):
                candidates.append(anchor)
                break
    if len(candidates) != 1:
        return None
    anchor, = candidates
    _bound_quantity({**item, **anchor}, text=text, block=block)
    return anchor


def _pdf_number_wraps(text: str, block: dict | None) -> frozenset[int]:
    """识别 PDF 连续正文中被硬换行拆开的量值。只记断点，不改写原页或合并表格列。"""
    locator = (block or {}).get("locator") or {}
    if (locator.get("kind") != "pdf_page" or locator.get("needs_ocr") or
            locator.get("text_order") != "content_stream" or not text or text != block.get("text")):
        return frozenset()
    # 换行两端须为数字，前面有连续中文叙述，后面有明确计量单位和句读。
    # 表中换行、相邻数列、页码以及跨段空行均不推断为同一数字。
    pattern = rf"[\u3400-\u9fff]{{2}}[0-9]+(\n)[0-9]+(?:\.[0-9]+)?{_MEASURE}(?=[，。；、）])"
    cells = [str(cell) for tab in locator.get("tables", []) for row in tab.get("rows", []) for cell in row]
    return frozenset(m.start(1) for m in re.finditer(pattern, text)
                     if not any(m.group() in cell for cell in cells))


def _quantity_at(text, left, right, wraps):
    """定位与复算共用同一组页内断点，避免把后一行的尾数单独当作一项观测。"""
    literal = _span(text, left, right)
    if wraps:
        first = left + len(literal) - len(literal.lstrip())
        last = right - len(literal) + len(literal.rstrip())
        if first - 1 in wraps or last in wraps:
            raise _CheckError("partial_quantity", "字符范围截断了跨行数字")
        literal = "".join(ch for i, ch in enumerate(literal, left) if i not in wraps)
    return _quantity(literal)


def _bound_quantity(item: dict, text: str | None = None, block: dict | None = None, *,
                    report_unit: str | None = None) -> tuple[Fraction, tuple[str, Fraction]]:
    """使声明、定位后的原文字面数值和单位彼此相符。"""
    if not isinstance(item, dict):
        raise _CheckError("invalid_spec", "量值声明必须是对象")
    declared = _decimal(item.get("value")), _units(item.get("unit"))
    if block is not None and "cell" in item:
        if "start" in item or "end" in item:
            raise _CheckError("invalid_anchor", "字符范围和单元格定位必须二选一")
        original = _cell_quantity(block, item)
    else:
        original = _quantity_at(text, item.get("start"), item.get("end"), _pdf_number_wraps(text, block))
        literal = text[item["start"]:item["end"]]
        left = item["start"] + len(literal) - len(literal.lstrip())
        if block and (block.get("locator") or {}).get("kind") == "pdf_page" and (
                "unit_start" in item or "unit_end" in item):
            # PDF 表格使用页内绝对坐标。回放时重新比对几何表格、年份、表头和数据行。
            if not any(all(item.get(k) == v for k, v in anchor.items())
                       for _, _, anchor in pdf_year_cells(block, item.get("scope"))):
                raise _CheckError("invalid_anchor", "表头单位、年份和量值须指向同一 PDF 表格的对应位置")
            unit = _span(text, item["unit_start"], item["unit_end"], quantity=False)
            original = original[0], _units(unit)
        column = _markdown_units(text, block).get(left)
        if column and column[0] == left + len(literal.strip()):
            if "unit_start" in item or "unit_end" in item:
                raise _CheckError("invalid_anchor", "文本表格的单位由同列表头确定，不能另指 Excel 表头坐标")
            # 原文和声明均为 x 时仍先核对原值。只有明确的倍数列可与正文的“倍”互认。
            if literal.rstrip().endswith("x") and item["unit"] != "倍":
                if item["unit"] == "x" and original == declared and report_unit == "倍":
                    return declared[0], _units("倍")
            else:
                original = original[0], _units(column[1])
    if original != declared:
        raise _CheckError("anchor_value_mismatch", "声明数字或单位与精确定位处的量值不符")
    return declared


def locate_quantity(text: str, declared: dict, start: int = 0, end: int | None = None, *,
                    block: dict | None = None) -> tuple[int, int]:
    """在显式范围内编译唯一的完整量值坐标，保留模型声明的数值及单位。"""
    if not isinstance(text, str) or not isinstance(declared, dict):
        raise _CheckError("invalid_spec", "量值编译需要原文和数值声明")
    end = len(text) if end is None else end
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
        raise _CheckError("invalid_span", "量值检索范围无效")
    expected = _decimal(declared.get("value")), _units(declared.get("unit"))
    # 明确给定的坐标优先原样核验，不能通过另找一个同值来掩盖错误引用。
    if "start" in declared or "end" in declared:
        left, right = declared.get("start"), declared.get("end")
        if type(left) is not int or type(right) is not int or not start <= left < right <= end:
            raise _CheckError("invalid_span", "已声明量值坐标不在指定范围内")
        _bound_quantity(declared, text=text, block=block)
        return left, right

    # 归一化仅用于找数字起点，映射保留全角数字等字符在原始正文中的真实坐标。
    normalized, positions = [], []
    wraps = _pdf_number_wraps(text, block)
    for index in range(start, end):
        if index in wraps:
            continue
        value = _normalize(text[index])
        normalized.append(value)
        positions.extend([index] * len(value))
    shadow = "".join(normalized)
    candidates = set()
    columns = _markdown_units(text, block)
    for matched in re.finditer(NUMBER, shadow):
        try:
            same_value = _decimal(matched.group()) == expected[0]
        except _CheckError:
            # 邻文中的超界数值不属于当前声明，不阻断当前范围的其他合法候选。
            continue
        if not same_value:
            continue
        left, number_end = positions[matched.start()], positions[matched.end() - 1] + 1
        if left in columns:
            # 在审阅者选定的范围内按同列单位查找，绝不将有单位的裸数字回退为无量纲。
            right, unit = columns[left]
            if right <= end and right == number_end and _units(unit) == expected[1]:
                candidates.add((left, right))
            elif right <= end and text[left:right].endswith("x") and declared["unit"] in {"x", "倍"}:
                candidates.add((left, right))
            continue
        parsed = {}
        # 契约单位最长40字符。逐个候选末端交给原有完整量值解析器，避免猜测单位。
        for cursor in range(number_end, min(end, number_end + 80) + 1):
            right = cursor
            while right > left and text[right - 1].isspace():
                right -= 1
            if right in parsed:
                continue
            try:
                quantity = _quantity_at(text, left, right, wraps)
            except _CheckError:
                continue
            # 只有已识别的单位或声明的同一未知单位能形成候选，后续仍须唯一匹配。
            if quantity[1][0].startswith("opaque:") and quantity[1] != expected[1]:
                continue
            if right == number_end:
                following = text[right:].lstrip()
                if following and re.match(r"[A-Za-z\u3400-\u9fff%％/·^°]", following[0]):
                    # 例如3秒或3 mg/L不能在单位前被裁为无量纲3。
                    continue
            parsed[right] = quantity
        if parsed:
            # 优先最长完整单位，例如万元与元、percent与裸数字，不能用前缀绕过单位。
            right = max(parsed)
            if parsed[right] == expected:
                candidates.add((left, right))
    if len(candidates) != 1:
        code = "quantity_ambiguous" if candidates else "quantity_not_found"
        message = "指定范围存在多个同值同单位量值，请缩小范围" if candidates else "指定范围没有与声明一致的完整量值"
        raise _CheckError(code, message)
    return next(iter(candidates))


def _header_unit_anchor(header: str, declared: dict) -> dict:
    """在一个真实表头内绑定完整单位，已给出的定位只核验不替换。"""
    expected = _units(declared.get("unit"))

    def complete(left: int, right: int) -> bool:
        """拒绝更长计量单位的片段，保留表头中的正常汉字字段名称。"""
        previous = _normalize(header[left - 1]) if left else ""
        following = _normalize(header[right]) if right < len(header) else ""
        if (previous and previous[-1] in "/·^十百千万亿兆每" or following and following[0] in "/·^²³每"
                or previous and previous[-1].isascii() and previous[-1].isalnum()
                or following and following[0].isascii() and following[0].isalnum()):
            return False
        for outer_left in range(max(0, left - 40), left + 1):
            for outer_right in range(right, min(len(header), right + 40) + 1):
                if (outer_left, outer_right) == (left, right):
                    continue
                try:
                    dimension, scale = _units(header[outer_left:outer_right])
                except _CheckError:
                    continue
                if not dimension.startswith("opaque:") and (dimension, scale) != expected:
                    return False
        return True

    if "unit_start" in declared or "unit_end" in declared:
        left, right = declared.get("unit_start"), declared.get("unit_end")
        selected = _span(header, left, right, quantity=False)
        if _units(selected) != expected:
            raise _CheckError("anchor_value_mismatch", "已声明表头定位与量值单位不符")
        if not complete(left, right):
            raise _CheckError("partial_quantity", "已声明表头定位截断了完整单位")
        return {"unit_start": left, "unit_end": right}
    unit = declared["unit"]
    candidates = []
    for match in re.finditer(re.escape(unit), header):
        left, right = match.span()
        # 英文单位及复合单位不可截短，中文则再排除万元、美元等完整单位的子串。
        if complete(left, right):
            candidates.append({"unit_start": left, "unit_end": right})
    if len(candidates) != 1:
        code = "quantity_ambiguous" if candidates else "cell_unit_unbound"
        message = "表头存在多个相同单位，请指定单位范围" if candidates else "表头没有唯一完整的声明单位"
        raise _CheckError(code, message, status="undetermined")
    return candidates[0]


def _row_unit_anchor(label, declared):
    """单位必须完整对应行标签结尾的括号内容，保留与数字分开的单元格位置。"""
    text = label["value"]
    anchor = _header_unit_anchor(text, declared)
    start, end = anchor["unit_start"], anchor["unit_end"]
    if not text[:start].rstrip().endswith(("(", "（")) or text[end:].strip() not in (")", "）"):
        raise _CheckError("cell_unit_unbound", "需使用汇总指标标出的完整单位", status="undetermined")
    return {"unit_cell": label["coordinate"], **anchor}


def compile_cell_quantity(block: dict, declared: dict) -> dict:
    """编译唯一同值且单位可核对的单元格，返回可合并的坐标字段而不改动声明。"""
    if not isinstance(block, dict) or not isinstance(declared, dict):
        raise _CheckError("invalid_spec", "单元格量值编译需要证据块和数值声明")
    if "start" in declared or "end" in declared:
        raise _CheckError("invalid_anchor", "已有字符定位不能改写为单元格定位")
    expected = _decimal(declared.get("value")), _units(declared.get("unit"))
    locator = block.get("locator") or {}
    cells = locator.get("cells", []) if isinstance(locator, dict) else []
    if not isinstance(cells, list):
        raise _CheckError("cell_not_found", "证据块没有可核对的单元格记录")

    def compile_one(cell: dict, *, explicit: bool) -> dict:
        """先保留既定单元格，再补足可唯一定位的单位，最后复用原量值核验。"""
        coordinate = cell.get("coordinate")
        anchor = {"cell": coordinate}
        item = {**declared, **anchor}
        value = cell.get("cached_value") if cell.get("formula") else cell.get("value")
        header = cell.get("header") or ""
        if not isinstance(header, str):
            raise _CheckError("cell_unit_unbound", "单元格表头不是可定位的文本", status="undetermined")
        has_header_anchor = "unit_start" in declared or "unit_end" in declared
        if "unit_cell" in declared:
            label = _row_label(cells, cell)
            if not label or label["coordinate"] != declared["unit_cell"]:
                raise _CheckError("invalid_anchor", "已指定的单位单元格与当前数值不对应")
            anchor.update(_row_unit_anchor(label, declared))
            has_header_anchor = True
        elif has_header_anchor:
            anchor.update(_header_unit_anchor(header, declared))
        plain_number = (value is not None and not isinstance(value, bool)
                        and re.fullmatch(NUMBER, _normalize(str(value)).strip()) is not None)
        percent_format = SIMPLE_EXCEL_PERCENT.fullmatch(cell.get("number_format") or "") is not None
        if value is None or isinstance(value, bool):
            raise _CheckError("cell_value_missing", "单元格没有可核对的数字或公式缓存", status="undetermined")
        actual_value, _ = _quantity(str(value))
        if plain_number and percent_format:
            actual_value *= 100
        if actual_value != expected[0]:
            raise _CheckError("anchor_value_mismatch", "单元格数值与声明量值不符")
        # 自动选择裸数值时必须能说明单位来源，不能将带万元表头的列当作无量纲数。
        if plain_number and not percent_format and not has_header_anchor:
            if not explicit or expected[1] != _units("1"):
                label = _row_label(cells, cell)
                if label:
                    anchor.update(_row_unit_anchor(label, declared))
                else:
                    anchor.update(_header_unit_anchor(header, declared))
        item.update(anchor)
        _bound_quantity(item, block=block)
        return anchor

    if "cell" in declared:
        coordinate = declared["cell"]
        selected = [cell for cell in cells if isinstance(cell, dict) and cell.get("coordinate") == coordinate]
        if len(selected) != 1:
            # 复用原核验器给出无效坐标、重号或不存在的具体原因，不换到其它单元格。
            _bound_quantity(declared, block=block)
            raise _CheckError("cell_not_found", "证据块中不存在唯一所指单元格")
        return compile_one(selected[0], explicit=True)

    candidates, ambiguous_header = [], None
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        try:
            anchor = compile_one(cell, explicit=False)
        except _CheckError as error:
            if error.code == "quantity_ambiguous":
                ambiguous_header = error
            continue
        candidates.append(anchor)
    if len(candidates) != 1:
        if candidates:
            raise _CheckError("quantity_ambiguous", "证据块存在多个同值同单位单元格，请指定单元格", status="undetermined")
        if ambiguous_header:
            raise ambiguous_header
        raise _CheckError("quantity_not_found", "证据块没有与声明一致且单位明确的唯一单元格", status="undetermined")
    return candidates[0]


def _check_scope(operation: str, scopes: list[dict], units: list[str], result_scope: dict) -> None:
    """比较显式统计口径。跨时期变化和分子分母允许相应字段不同。"""
    if any(not isinstance(scope, dict) or any(key not in SCOPE_FIELDS or not isinstance(value, str)
                                             or not value.strip() for key, value in scope.items())
           for scope in [*scopes, result_scope]):
        raise _CheckError("invalid_scope", "统计口径应使用约定的非空文字字段")
    required = set()
    if len(scopes) > 1:
        required.update({"metric", "population", "period"})
        if operation == "ratio" or any(_units(unit) in {_units("%"), _units("pp")} for unit in units):
            required.add("denominator")
    unequal_allowed = {"period"} if operation == "percentage_change" else {"metric"} if operation == "ratio" else set()
    for field in SCOPE_FIELDS:
        provided = {scope[field].strip() for scope in [*scopes, result_scope] if field in scope}
        if field not in unequal_allowed and len(provided) > 1:
            raise _CheckError("scope_mismatch", f"已声明的统计口径不一致（{field}）")
    missing = sorted(field for field in required if any(field not in scope for scope in scopes))
    if missing:
        raise _CheckError("scope_incomplete", "跨量值计算缺少统计口径（" + ", ".join(missing) + "）", status="undetermined")


def _calculate(operation: str, quantities: list[tuple[Fraction, tuple[str, Fraction]]],
               result_unit: tuple[str, Fraction]) -> Fraction:
    """使用精确有理数执行白名单运算，明确分母及百分点规则。"""
    if operation in {"direct", "unit_convert", "difference", "ratio", "percentage_change"}:
        expected = 1 if operation in {"direct", "unit_convert"} else 2
        if len(quantities) != expected:
            raise _CheckError("input_count", f"{operation} 必须提供 {expected} 个输入量值")
    dimensions = {unit[0] for _, unit in quantities}
    if len(dimensions) != 1:
        raise _CheckError("incompatible_units", "输入量值的单位量纲不兼容")
    dimension = next(iter(dimensions))
    canonical = [value * unit[1] for value, unit in quantities]
    output_dimension, scale = result_unit
    if operation in {"ratio", "percentage_change"}:
        if output_dimension != "dimensionless" or operation == "percentage_change" and scale != Fraction(1, 100):
            raise _CheckError("incompatible_units", "比例必须使用比例单位，百分比变化必须使用 %")
        if canonical[1] == 0:
            raise _CheckError("zero_denominator", "分母或基期为零")
        ratio = canonical[0] / canonical[1]
        return (ratio - 1 if operation == "percentage_change" else ratio) / scale
    is_point_difference = operation == "difference" and dimension == "dimensionless" and output_dimension == "percentage_point"
    if output_dimension != dimension and not is_point_difference:
        raise _CheckError("incompatible_units", "计算结果的单位量纲与输入不符")
    if operation == "difference" and any(unit[1] == Fraction(1, 100) and unit[0] == "dimensionless" for _, unit in quantities):
        if not is_point_difference:
            raise _CheckError("percentage_point_required", "百分比的绝对差值须以百分点报告")
    if operation in {"direct", "unit_convert"}:
        answer = canonical[0]
    elif operation == "difference":
        answer = canonical[0] - canonical[1]
    elif operation == "min":
        answer = min(canonical)
    elif operation == "max":
        answer = max(canonical)
    else:
        answer = sum(canonical, Fraction(0))
        if operation == "mean":
            answer /= len(canonical)
    return answer / scale


def _round(value: Fraction, places: int) -> Fraction:
    """精确执行十进制 ROUND_HALF_UP，负数中点也向远离零的方向舍入。"""
    scale = Fraction(10) ** places
    scaled = abs(value) * scale
    whole, remainder = divmod(scaled.numerator, scaled.denominator)
    rounded = whole + (2 * remainder >= scaled.denominator)
    return Fraction(rounded if value >= 0 else -rounded) / scale


def _output_number(value: Fraction) -> str:
    """输出可直接阅读的有限小数，循环小数保留精确分子分母。"""
    remaining = value.denominator
    twos = fives = 0
    while remaining % 2 == 0:
        remaining //= 2
        twos += 1
    while remaining % 5 == 0:
        remaining //= 5
        fives += 1
    if remaining != 1 or not max(twos, fives):
        return str(value)
    places = max(twos, fives)
    scaled = abs(value.numerator) * 10 ** places // value.denominator
    integral, fraction = divmod(scaled, 10 ** places)
    sign = "-" if value < 0 else ""
    return f"{sign}{integral}.{fraction:0{places}d}"


_BOUNDS = {
    "未超过": "<=", "不超过": "<=", "不高于": "<=", "至多": "<=", "≤": "<=", "<=": "<=",
    "小于": "<", "不足": "<", "低于": "<", "少于": "<", "<": "<",
    "不少于": ">=", "不低于": ">=", "至少": ">=", "≥": ">=", ">=": ">=",
    "高于": ">", "大于": ">", "超过": ">", ">": ">",
}
_BOUND_PATTERN = re.compile(r"(?<![不未非])(" + "|".join(map(re.escape, _BOUNDS)) + r")$")


def interval_result(match, evidence):
    """对照同一条支持原文中的完整区间，不能用单个端点或来自不同证据的两端拼成佐证。"""
    def pair(hit):
        """保留左右端点的顺序和各自单位，缺省的左端单位取同一区间的末尾单位。"""
        return (_decimal(hit[1]), _units(hit[2] or hit[4]), _decimal(hit[3]), _units(hit[4]))

    outcome = {"status": "undetermined", "code": "numeric_interval_unverified",
               "message": "请核对区间两端及单位：" + match[0], "semantic_support": "not_evaluated"}
    try:
        target = pair(match)
        for ref in evidence:
            if ref["relation"] != "supports":
                continue
            for hit in INTERVAL.finditer(ref["quote"]):
                if pair(hit) == target:
                    return {**outcome, "status": "pass", "code": "numeric_interval_consistent",
                            "message": "同处原文的区间两端和单位一致", "reported_value": match[0],
                            "evidence_id": ref["evidence_id"], "start": ref["start"] + hit.start(),
                            "end": ref["start"] + hit.end()}
    except _CheckError:
        return outcome
    return outcome


def _bound_before(text, at):
    """仅识别紧邻量值、方向明确的比较词，未知表述留给语义审阅。"""
    prefix = "".join(_normalize(text[max(0, at - 12):at]).split())
    found = _BOUND_PATTERN.search(prefix)
    return found.group(1) if found else None


def _check_direct_bound(spec, evidence, paragraph):
    """同一个量值直接转述时不能颠倒方向或擅自排除端点，宽化为含等号仍成立。"""
    source = spec["inputs"][0]
    if "start" not in source:
        return  # 单元格坐标无相邻正文，不能借用同表其他格子的比较词。
    before = _bound_before(evidence[source["evidence_id"]]["text"], source["start"])
    after = _bound_before(paragraph, spec["reported"]["start"])
    if not before or not after:
        return
    original, actual = _BOUNDS[before], _BOUNDS[after]
    if original[0] != actual[0] or len(original) > len(actual):
        raise _CheckError("numeric_bound_mismatch", f"原文为“{before}”，正文为“{after}”，比较方向或是否包含端点不符")


def check_numeric(value_spec: dict, evidence: dict, paragraph_text: str) -> dict:
    """返回有据可复算的数字结果，明确区分失败、未判定与语义状态。"""
    result = {"status": "fail", "code": "invalid_spec", "message": "数字核验声明无效",
              "semantic_support": "not_evaluated"}
    try:
        if not isinstance(value_spec, dict) or not isinstance(evidence, dict):
            raise _CheckError("invalid_spec", "数字核验声明和证据索引必须是对象")
        operation, inputs = value_spec.get("operation"), value_spec.get("inputs")
        if not isinstance(operation, str) or operation not in OPERATIONS or not isinstance(inputs, list) or not inputs:
            raise _CheckError("invalid_spec", "请提供受支持的 operation 和非空 inputs")
        reported_spec = value_spec.get("reported")
        reported, result_unit = _bound_quantity(reported_spec, text=paragraph_text)
        result.update(reported_value=reported_spec["value"], result_unit=reported_spec["unit"])
        quantities = []
        for item in inputs:
            evidence_id = item.get("evidence_id") if isinstance(item, dict) else None
            block = evidence.get(evidence_id) if isinstance(evidence_id, str) else None
            if not isinstance(block, dict):
                raise _CheckError("evidence_missing", "量值引用的证据块不存在")
            if block.get("role") == "requirements":
                raise _CheckError("invalid_evidence_role", "任务要求材料不能作为事实来源")
            quantities.append(_bound_quantity(item, text=block.get("text"), block=block,
                                              report_unit=reported_spec["unit"]))
        exact = _calculate(operation, quantities, result_unit)
        result["computed_value"] = _output_number(exact)
        compared = exact
        if "rounding" in value_spec:
            rounding = value_spec["rounding"]
            if (not isinstance(rounding, dict) or set(rounding) != {"decimal_places"}
                    or type(rounding["decimal_places"]) is not int or not -48 <= rounding["decimal_places"] <= 48):
                raise _CheckError("invalid_rounding", "舍入只接受 -48 至 48 的 decimal_places")
            compared = _round(exact, rounding["decimal_places"])
        result["compared_value"] = _output_number(compared)
        if compared != reported:
            raise _CheckError("numeric_mismatch", "正文数字与定位后的来源值或复算值不一致")
        if operation == "direct" and exact == reported:
            _check_direct_bound(value_spec, evidence, paragraph_text)
        _check_scope(operation, [item.get("scope", {}) for item in inputs],
                     [item["unit"] for item in inputs], value_spec.get("scope", {}))
        return {**result, "status": "pass", "code": "numeric_consistent", "message": "字面定位、单位及复算一致"}
    except _CheckError as error:
        return {**result, "status": error.status, "code": error.code, "message": str(error)}
