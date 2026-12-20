"""离线验证自动算式只能取自当前正文和支持证据的交集。"""

from copy import deepcopy
import unittest

from app.backend.research.numeric_recovery import direct_quantities, unique_quantity_start
from app.backend.research.verification import check_numeric


def recover(body, block, *, left=0, right=None):
    """给当前正文绑定一段实际原文，量值位置全由待测程序生成。"""
    ref = {"relation": "supports", "evidence_id": "s", "start": left,
           "end": len(block["text"]) if right is None else right, "quote": block["text"][left:right]}
    claim = {"kind": "fact", "verdict": "supported", "quote": body, "start": 0, "numeric": [], "evidence": [ref]}
    return direct_quantities(claim, body, {"s": block})


class NumericRecoveryTests(unittest.TestCase):
    """用错列、假重复、错年、越界、指标歧义等反例约束自动补齐行为。"""

    def test_exact_literal_boundaries(self):
        """同一数字作为更长数字的后缀时忽略该假候选，保留真实歧义。"""
        text = "样本甲25%，乙5%，丙0%，丁80%。"
        self.assertEqual(unique_quantity_start(text, "5%"), text.rindex("5%"))
        self.assertEqual(unique_quantity_start(text, "0%"), text.index("0%"))
        for line in ("15%", "5.5%", "-5%", "5%与5%", "25%和35%"):
            self.assertIsNone(unique_quantity_start(line, "5%"))
        self.assertIsNone(unique_quantity_start("实测3秒/token。", "3秒"))

    def test_summary_unit_comes_from_adjacent_label_and_is_checked_again(self):
        """汇总数与单位分列时保留两个坐标，错行、冲突表头、截短单位或事后替换均须失败。"""
        label = {"coordinate": "A7", "header": "序号", "value": "平均支出（万元）"}
        value = {"coordinate": "B7", "header": "名称", "value": "92"}
        block = {"text": "A7（序号）=平均支出（万元） | B7（名称）=92",
                 "locator": {"kind": "sheet_row", "cells": [label, value]}}
        body = "表尾平均支出为92万元。"
        spec, = recover(body, block)
        item, = spec["inputs"]
        self.assertEqual((item["unit_cell"], item["cell"]), ("A7", "B7"))
        self.assertEqual(check_numeric(spec, {"s": block}, body)["status"], "pass")
        for key, wrong in (("unit_cell", "A8"), ("unit_start", 6), ("unit_end", 6)):
            edited = deepcopy(spec)
            edited["inputs"][0][key] = wrong
            self.assertNotEqual(check_numeric(edited, {"s": block}, body)["status"], "pass")
        for field, wrong in (("coordinate", "C7"), ("coordinate", "B8"), ("header", "资金(亿元)")):
            edited = deepcopy(block)
            edited["locator"]["cells"][1][field] = wrong
            self.assertEqual(recover(body, edited), [])
        label["value"] = "平均支出（亿元）"
        self.assertNotEqual(check_numeric(spec, {"s": block}, body)["status"], "pass")

    def test_sheet_text_values_keep_original_subspans(self):
        """同一单元格中的两个量值可回查，不能从未选区域、表头或公式文本提取。"""
        cell = {"coordinate": "C3", "header": "指标", "value": "加速4倍，利用率73%"}
        block = {"text": "表头：目标80%\nC3（指标）=加速4倍，利用率73%", "locator": {"cells": [cell]}}
        body = "加速4倍，利用率73%。"
        self.assertEqual(len(recover(body, block)), 2)
        self.assertEqual(len(recover(body, block, right=block["text"].index("73%"))), 1)
        self.assertEqual(recover("目标为80%。", block), [])
        cell["formula"] = "=A3"
        self.assertEqual(recover(body, block), [])

    def test_markdown_numeric_column_with_explicit_label(self):
        """对应列和倍数可以同时自动复算，错列、错单位和只选表头不行。"""
        headers = ["组别", "常规 (tok/s)", "并行 (tok/s)", "实际加速比"]
        text = f"表头：{' | '.join(headers)}\n原文：| 甲 | 43 | 86 | 2x |"
        block = {"text": text, "locator": {"kind": "paragraph", "markdown_header": headers}}
        body = "常规为43 tok/s，并行为86 tok/s，加速比2倍。"
        result = recover(body, block)
        self.assertEqual([s["reported"]["value"] for s in result], ["43", "86", "2"])
        for spec in result:
            self.assertEqual(check_numeric(spec, {"s": block}, body)["status"], "pass")
        self.assertEqual(recover("常规为86 tok/s，并行为43 tok/s。", block), [])
        self.assertEqual(recover(body, block, right=text.index("原文")), [])
        self.assertEqual(recover("常规为43秒。", block), [])
        self.assertEqual(recover("另一个变量为2倍。", {"text": "表达式为2x。"}), [])
        self.assertEqual(recover("成本为基期的2倍。", {"text": "同比增长2倍。"}), [])

    def test_condition_column_does_not_capture_a_parenthetical_comparison(self):
        """条件列在括号外，耗时对照在括号内。错列仍需拒绝，逐字转述倍数可从同一上下文核验。"""
        headers = ["序列长度", "原始耗时 (秒/token)", "优化耗时 (秒/token)"]
        block = {"text": f"表头：{' | '.join(headers)}\n原文：| 64 | 0.74 | 0.041 |",
                 "locator": {"kind": "paragraph", "markdown_header": headers}}
        self.assertEqual(len(recover("序列长度64时加速（0.74秒/token降至0.041秒/token）。", block)), 2)
        self.assertEqual(recover("序列长度64时加速（原始耗时0.041秒/token）。", block), [])
        self.assertEqual(len(recover("远低于论文声称的12倍。", {"text": "本次实测低于论文声称的12倍。"})), 1)

    def test_pdf_year_table_is_reverified_on_replay(self):
        """要求正文年份、页文字、识别出来的表格和同列单位一致，重放时不得采信旧坐标。"""
        rows = [["年份", "产值（亿元）", "备注"], ["2024", "38", "年度"], ["2026（预计）", "52", "测算"]]
        text = "表一\n" + "\n".join(" ".join(row) for row in rows) + "\n资料来源见附页。"
        block = {"text": text, "locator": {"kind": "pdf_page", "tables": [{"headers": rows[0], "rows": rows}]}}
        body = "2026年预计达52亿元。"
        spec, = recover(body, block)
        item, = spec["inputs"]
        self.assertEqual(text[item["start"]:item["end"]], "52")
        self.assertEqual(text[item["unit_start"]:item["unit_end"]], "亿元")
        self.assertEqual(check_numeric(spec, {"s": block}, body)["status"], "pass")
        for wrong in ("2026年为38亿元。", "2024年为52亿元。", "2026年为52万元。", "为52亿元。"):
            self.assertEqual(recover(wrong, block), [])
        self.assertEqual(recover(body, block, left=text.index("2024")), [])
        self.assertEqual(recover(body, block, right=text.index("测算")), [])
        self.assertEqual(recover(body, {**block, "text": text + "\n" + text}), [])
        for changed in ({**block, "text": text.replace("亿元", "万元")}, {"text": text}):
            self.assertNotEqual(check_numeric(spec, {"s": changed}, body)["status"], "pass")
        altered = deepcopy(spec)
        altered["inputs"][0]["unit_start"] += 1
        self.assertNotEqual(check_numeric(altered, {"s": block}, body)["status"], "pass")

    def test_repeated_rate_requires_distinct_labels(self):
        """相同数值的不同指标按逐字限定词定位，数字中间的断行不自动拼接。"""
        body = "同比增速超过70%，行业合计占比超过70%。"
        text = "行业合计占比超过70%。同比增速超过70\n%。"
        specs = recover(body, {"text": text})
        self.assertEqual([s["inputs"][0]["start"] for s in specs], [text.rindex("70"), text.index("70")])
        self.assertEqual(recover("超过70%。", {"text": text}), [])
        self.assertEqual(recover("同比增速超过70%。", {"text": "同比增速超过7\n0%。"}), [])
        self.assertEqual(len(recover(body, {"text": "同比增速超过70%。"})), 1)
        self.assertEqual(recover("数值为7%。", {"text": "7%和7%。"}), [])

    def test_stricter_bound_remains_a_failing_formula(self):
        """字面量相同但比较端点变严时保留原算式，让门控能向作者反馈具体问题。"""
        body = "完成比例不足10%。"
        block = {"text": "完成比例未超过10%。"}
        spec, = recover(body, block)
        self.assertEqual(check_numeric(spec, {"s": block}, body)["code"], "numeric_bound_mismatch")

    def test_excel_does_not_expand_selection(self):
        """不从未被选择的 Excel 行内容借数据，不把同一行另一列的值当成目标值。"""
        cells = [{"coordinate": "C2", "value": "52", "header": "研发(万元)"},
                 {"coordinate": "D2", "value": "30", "header": "采购(万元)"}]
        block = {"text": "研发(万元) 52 | 采购(万元) 30", "locator": {"kind": "sheet_row", "cells": cells}}
        spec, = recover("采购为30万元。", block)
        self.assertEqual(spec["inputs"][0]["cell"], "D2")
        self.assertEqual(recover("采购为30万元。", block, right=10), [])
        self.assertEqual(recover("采购为52万元。", block), [])

    def test_prior_results_and_ambiguity_are_preserved(self):
        """支持标签、旧算式与错误由审阅者提供，不自动改动；另一出处有歧义时也不补。"""
        quote = "测量结果为3秒。"
        ref = {"relation": "supports", "evidence_id": "s", "start": 0, "end": len(quote)}
        claim = {"kind": "fact", "verdict": "qualified", "start": 0, "quote": quote, "numeric": [],
                 "evidence": [ref], "binding_errors": [{"code": "numeric_binding_invalid"}]}
        original = deepcopy(claim)
        blocks = {"s": {"text": quote}, "t": {"text": quote * 2}}
        created = direct_quantities(claim, quote, blocks)
        self.assertEqual(len(created), 1)
        self.assertEqual(claim, original)
        self.assertEqual(direct_quantities({**claim, "numeric": created}, quote, blocks), [])
        self.assertEqual(direct_quantities({**claim, "verdict": "contradicted"}, quote, blocks), [])
        self.assertEqual(direct_quantities({**claim, "kind": "analysis"}, quote, blocks), [])
        self.assertEqual(direct_quantities(claim, quote, {"s": {"text": quote, "role": "requirements"}}), [])
        claim["evidence"].append({**ref, "evidence_id": "t", "end": 2 * len(quote)})
        self.assertEqual(direct_quantities(claim, quote, blocks), [])
