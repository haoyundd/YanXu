"""保留同一表和原文边界的证据回查。"""

from __future__ import annotations

import re
from decimal import Decimal


def _boundary(locator: dict) -> dict:
    """根据原文定位信息限定相邻证据，避免跨表、跨工作表拼接。"""
    kind = locator.get("kind", "paragraph")
    if kind == "table_row":
        return {"kind": kind, "table": locator.get("table")}
    if kind == "sheet_row":
        return {"kind": kind, "sheet": locator.get("sheet")}
    if kind == "paragraph" and locator.get("markdown_header"):
        return {"kind": kind, "markdown_header": locator["markdown_header"]}
    if kind in {"footnotes", "endnotes", "header_footer"}:
        return {"kind": kind, "part": locator.get("part")}
    return {"kind": kind}


def resolve_context(corpus: dict, evidence_id: str, *, neighbor_blocks: int = 1) -> dict:
    """回传原文锚点、来源及相邻全文，表格上下文始终保留同表表头。"""
    if type(neighbor_blocks) is not int or neighbor_blocks < 0:
        raise ValueError("neighbor_blocks 必须是非负整数。")
    for source in corpus.get("sources", []):
        blocks = source.get("blocks", [])
        for anchor_index, anchor in enumerate(blocks):
            if anchor.get("block_id") != evidence_id:
                continue
            if source.get("role") == "requirements":
                raise ValueError("需求文件只能约束任务，不能作为事实证据回查。")
            boundary = _boundary(anchor.get("locator", {}))
            # 只在连续的同一边界内取邻块，防止同名文本表头在别处出现时串表。
            left = right = anchor_index
            while left > 0 and _boundary(blocks[left - 1].get("locator", {})) == boundary:
                left -= 1
            while right + 1 < len(blocks) and _boundary(blocks[right + 1].get("locator", {})) == boundary:
                right += 1
            indices = set(range(max(left, anchor_index - neighbor_blocks),
                                min(right, anchor_index + neighbor_blocks) + 1))
            if boundary["kind"] == "table_row":
                indices.add(left)
            elif boundary["kind"] == "sheet_row":
                header_row = anchor.get("locator", {}).get("header_row")
                indices.update(index for index in range(left, right + 1)
                               if blocks[index].get("locator", {}).get("row") == header_row)
                # 同工作表内明确的单位声明也保留原文，不仅保留命中行的数值。
                indices.update(index for index in range(left, right + 1)
                               if re.search(r"单位\s*[:：]", blocks[index].get("text", "")))
            elif boundary.get("markdown_header"):
                indices.add(left)
            context_blocks = [dict(blocks[index]) for index in sorted(indices)]
            # Word 表前紧邻的单位段独立回传，不将它误标成同表数据行。
            unit_blocks = []
            if boundary["kind"] == "table_row":
                cursor = left - 1
                while cursor >= 0 and blocks[cursor].get("locator", {}).get("kind") == "paragraph":
                    candidate = blocks[cursor]
                    if not candidate.get("text", "").strip():
                        cursor -= 1
                        continue
                    if re.search(r"单位\s*[:：]", candidate.get("text", "")):
                        unit_blocks.append(dict(candidate))
                    break
            result = {"evidence_id": evidence_id, "source_id": source.get("source_id"),
                      "source_name": source.get("name"), "path": source.get("path"),
                      "sha256": source.get("sha256"), "role": source.get("role", "reference"),
                      "location": anchor.get("location"), "text": anchor.get("text", ""),
                      "locator": dict(anchor.get("locator", {})), "anchor": dict(anchor),
                      "context_blocks": context_blocks, "unit_blocks": unit_blocks,
                      "boundary": boundary, "limitations": list(source.get("limitations", []))}
            # 导航路径只辅助定位；原文仍须由模型实际阅读，不能据目录声称已核验。
            from .navigation import original_read_hint
            result["section_path"] = list(anchor.get("section_path", []))
            result["read_original"] = original_read_hint(source, anchor)
            result["context_text"] = "\n\n".join(
                f"{block.get('location', '')}\n{block.get('text', '')}"
                for block in unit_blocks + context_blocks)
            return result
    raise KeyError(f"证据不存在：{evidence_id}")


def _unit(unit: object) -> tuple[str, Decimal]:
    """提供明确的单位维度和基准倍率；未知单位仅与原样同单位兼容。"""
    if not isinstance(unit, str):
        raise ValueError("fact.unit 必须保留原始单位字符串。")
    unit = unit.strip()
    if unit.casefold() in {"未知", "待确认", "未提供", "unknown", "n/a", "?", "？"}:
        raise ValueError("输入事实单位未知，不能补猜单位后运算。")
    known = {
        "": ("dimensionless", "1"), "ratio": ("dimensionless", "1"), "倍": ("dimensionless", "1"),
        "%": ("dimensionless", ".01"), "％": ("dimensionless", ".01"),
        "元": ("currency:CNY", "1"), "万元": ("currency:CNY", "10000"),
        "亿元": ("currency:CNY", "100000000"), "人民币元": ("currency:CNY", "1"),
        "CNY": ("currency:CNY", "1"), "RMB": ("currency:CNY", "1"),
        "美元": ("currency:USD", "1"), "USD": ("currency:USD", "1"),
        "欧元": ("currency:EUR", "1"), "EUR": ("currency:EUR", "1"),
        "日元": ("currency:JPY", "1"), "JPY": ("currency:JPY", "1"),
        "港元": ("currency:HKD", "1"), "HKD": ("currency:HKD", "1"),
        "秒": ("time", "1"), "毫秒": ("time", ".001"), "分钟": ("time", "60"),
        "min": ("time", "60"), "小时": ("time", "3600"), "h": ("time", "3600"),
        "天": ("time", "86400"), "d": ("time", "86400"),
        "米": ("length", "1"), "千米": ("length", "1000"), "厘米": ("length", ".01"),
        "毫米": ("length", ".001"), "克": ("mass", ".001"), "千克": ("mass", "1"),
        "公斤": ("mass", "1"), "吨": ("mass", "1000"), "t": ("mass", "1000"),
    }
    if unit in known:
        dimension, scale = known[unit]
        return dimension, Decimal(scale)
    if unit.casefold() in {"percent", "per cent"}:
        return "dimensionless", Decimal(".01")
    # 中文金额数量级只作用于明确币种，不把不同货币或裸“万/亿”互相换算。
    money = re.fullmatch(r"(万亿|亿|万)(人民币元|美元|欧元|日元|港元|元)", unit)
    if money:
        magnitude, currency = money.groups()
        dimension, _ = known[currency]
        return dimension, Decimal({"万": "10000", "亿": "100000000", "万亿": "1000000000000"}[magnitude])
    # USGS 的 Bgal/d、Mgal/d 分别为十亿、百万美制液体加仑/日。
    # https://pubs.usgs.gov/publication/cir1441
    flow_aliases = {
        "Bgal/d": "1000000000", "Bgal/day": "1000000000",
        "Mgal/d": "1000000", "Mgal/day": "1000000",
        "billion gallons per day": "1000000000", "million gallons per day": "1000000",
        "USgal/d": "1", "US gal/d": "1", "U.S. gal/d": "1",
        "US gallons per day": "1", "U.S. gallons per day": "1",
        "美制加仑/日": "1", "美制加仑/天": "1",
        "百万美制加仑/日": "1000000", "亿美制加仑/日": "100000000",
        "十亿美制加仑/日": "1000000000",
    }
    if unit in flow_aliases:
        # 以立方米/日为基准。NIST 美制液体加仑=231立方英寸，精确为0.003785411784立方米。
        # https://www.nist.gov/system/files/documents/2024/01/14/NIST%20HB%2044%202024%20Appendix%20C%20General%20Tables%20of%20Units%20of%20Measurement.pdf
        return "volume_rate", Decimal(".003785411784") * Decimal(flow_aliases[unit])
    if unit in {"m3/d", "m³/d", "m3/day", "立方米/日", "立方米/天"}:
        return "volume_rate", Decimal("1")
    if unit in {"L/d", "L/day", "升/日", "升/天"}:
        return "volume_rate", Decimal(".001")
    # SI 前缀的大小写有含义，如 ms 与 Ms 不可混为一谈。
    bases = {"m": ("length", "1"), "s": ("time", "1"), "g": ("mass", ".001"),
             "A": ("current", "1"), "K": ("temperature", "1"), "mol": ("substance", "1"),
             "cd": ("luminous_intensity", "1"), "Hz": ("frequency", "1"), "N": ("force", "1"),
             "Pa": ("pressure", "1"), "J": ("energy", "1"), "W": ("power", "1"),
             "V": ("voltage", "1"), "C": ("charge", "1"), "Ω": ("resistance", "1"),
             "F": ("capacitance", "1"), "H": ("inductance", "1"), "T": ("magnetic_flux_density", "1")}
    prefixes = {"": "1", "da": "10", "h": "100", "k": "1000", "M": "1000000", "G": "1000000000",
                "d": ".1", "c": ".01", "m": ".001", "u": ".000001", "µ": ".000001", "μ": ".000001",
                "n": ".000000001", "p": ".000000000001"}
    for base, (dimension, base_scale) in sorted(bases.items(), key=lambda item: -len(item[0])):
        if unit.endswith(base) and unit[:-len(base)] in prefixes:
            return dimension, Decimal(base_scale) * Decimal(prefixes[unit[:-len(base)]])
    return f"opaque:{unit}", Decimal("1")
