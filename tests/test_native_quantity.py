"""用真实文本坐标验证量值编译，只补定位而不推测数值语义。"""

from copy import deepcopy
import unittest

from app.backend.research.verification import check_numeric, compile_cell_quantity, locate_quantity


class NativeQuantityTests(unittest.TestCase):
    """覆盖 PDF 空白、重复值、边界及明确错误锚点。"""

    def test_pdf_number_wrap_keeps_original_span_and_rejects_cut_digit(self):
        """连续正文的两位数被拆开，初次定位和回放都要覆盖断点两侧。"""
        text = "抽样结果显示，产能同比增长1\n8.5%。"
        block = {"text": text, "locator": {"kind": "pdf_page", "text_order": "content_stream"}}
        amount = {"value": "18.5", "unit": "%"}
        start, end = locate_quantity(text, amount, block=block)
        self.assertEqual(text[start:end], "1\n8.5%")
        spec = {"operation": "direct", "reported": {**amount, "start": 0, "end": 5},
                "inputs": [{**amount, "evidence_id": "e", "start": start, "end": end}]}
        self.assertEqual(check_numeric(spec, {"e": block}, "18.5%")["status"], "pass")
        with self.assertRaises(ValueError):
            locate_quantity(text, {"value": "8.5", "unit": "%"}, start + 2, end, block=block)
        spec["inputs"][0].update(start=start + 2, value="8.5")
        spec["reported"].update(end=4, value="8.5")
        self.assertEqual(check_numeric(spec, {"e": block}, "8.5%")["code"], "partial_quantity")

    def test_pdf_number_wrap_excludes_columns_ocr_and_plain_text(self):
        """表格、OCR、非 PDF 与跨段空行之间的数字不得拼接。"""
        locator = {"kind": "pdf_page", "text_order": "content_stream"}
        sentence = "当期下降3\n6%。"
        for text, meta in [(sentence, {}), (sentence, {**locator, "needs_ocr": True}),
                           (sentence, {**locator, "tables": [{"rows": [[sentence]]}]}),
                           ("2023\n6%。", locator), ("当期下降3\n\n6%。", locator)]:
            with self.subTest(text=text, meta=meta), self.assertRaises(ValueError):
                locate_quantity(text, {"value": "36", "unit": "%"}, block={"text": text, "locator": meta})

    def test_pdf_unit_line_breaks_preserve_original_span_and_numeric_check(self):
        """量值与复合英文单位中的换行可编译，核验仍读取原始字节对应文本。"""
        source = "USGS estimated 133\nbillion\ngallons\tper day in this category."
        declaration = {"value": "133", "unit": "billion gallons per day"}
        left, right = locate_quantity(source, declaration)
        self.assertEqual(source[left:right], "133\nbillion\ngallons\tper day")
        report = "133 Bgal/d"
        result = check_numeric({"operation": "unit_convert", "reported": {
            "start": 0, "end": len(report), "value": "133", "unit": "Bgal/d"},
            "inputs": [{"evidence_id": "e1", **declaration, "start": left, "end": right}]},
            {"e1": {"text": source}}, report)
        self.assertEqual(result["status"], "pass", result)

    def test_fullwidth_amount_has_original_unicode_coordinates(self):
        """全角数字和百分号只参与匹配，坐标指向未经改写的原文。"""
        source = "当年增长　２．５％，下一年另行估算。"
        left, right = locate_quantity(source, {"value": "2.5", "unit": "%"})
        self.assertEqual(source[left:right], "２．５％")
        self.assertEqual(left, source.index("２"))

    def test_alias_candidates_are_ambiguous_until_scope_is_selected(self):
        """同值的百分号和英文百分比均属候选，明确范围前不擅自选取。"""
        source = "One estimate is 9 percent; a second estimate is 9%."
        with self.assertRaisesRegex(ValueError, "多个同值"):
            locate_quantity(source, {"value": "9", "unit": "%"})
        stop = source.index(";")
        left, right = locate_quantity(source, {"value": "9", "unit": "%"}, 0, stop)
        self.assertEqual(source[left:right], "9 percent")

    def test_compound_units_are_not_shortened_to_another_unit(self):
        """不从毫秒、复合流量或货币数量级中截出不同量纲的前缀。"""
        cases = [("测得3 ms。", {"value": "3", "unit": "m"}),
                 ("平均3 mg/L。", {"value": "3", "unit": "mg"}),
                 ("收入1万元。", {"value": "1", "unit": "元"}),
                 ("收入1万亿元。", {"value": "1", "unit": "万元"})]
        for source, declaration in cases:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "没有与声明一致"):
                locate_quantity(source, declaration)

    def test_matching_number_is_not_taken_from_a_longer_number(self):
        """裸值和裁剪边界都不能把13%的一部分当作3%。"""
        for source, start in [("原文为13%。", 0), ("13%", 1)]:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "没有与声明一致"):
                locate_quantity(source, {"value": "3", "unit": "%"}, start)
        source = "原文为13%，另一项为3%。"
        left, right = locate_quantity(source, {"value": "3", "unit": "%"})
        self.assertEqual(left, source.rindex("3%"))
        self.assertEqual(source[left:right], "3%")

    def test_explicit_wrong_anchor_cannot_be_replaced_by_another_match(self):
        """用户或模型已声明错误坐标时直接失败，不能转移到同段另一个正确值。"""
        source = "上一年4%，本年3%。"
        wrong = source.index("4%")
        with self.assertRaisesRegex(ValueError, "量值不符"):
            locate_quantity(source, {"value": "3", "unit": "%", "start": wrong, "end": wrong + 2})
        correct = source.index("3%")
        with self.assertRaisesRegex(ValueError, "不在指定范围"):
            locate_quantity(source, {"value": "3", "unit": "%", "start": correct, "end": correct + 2},
                            0, source.index("，"))

    def test_locating_does_not_apply_a_unit_conversion_to_the_declared_value(self):
        """量值编译保持声明字面值，单位换算留给独立复算层。"""
        with self.assertRaisesRegex(ValueError, "没有与声明一致"):
            locate_quantity("引用中为1 Bgal/d。", {"value": "1000", "unit": "Mgal/d"})

    def test_neighboring_invalid_exponent_does_not_hide_a_valid_quantity(self):
        """邻文超界指数不会被选用，也不会阻止读取本次明确声明的合法量值。"""
        source = "无效示例1e999，实际记录为3%。"
        left, right = locate_quantity(source, {"value": "3", "unit": "%"})
        self.assertEqual(source[left:right], "3%")


class NativeCellQuantityTests(unittest.TestCase):
    """原始单元格和表头共同证明值与单位，不以同值替代明确错误的来源。"""

    @staticmethod
    def block(*cells):
        """构建与实际 Excel 行证据相同的定位结构。"""
        return {"text": "回查原表", "locator": {"kind": "sheet_row", "sheet": "调研数据表", "row": 74,
                                               "cells": list(cells)}}

    def test_real_row_structure_compiles_unique_amount_and_header(self):
        """真实74行的1478万元只能对应H74的研发投入，不能对应其他列。"""
        block = self.block({"coordinate": "A74", "header": "序号", "value": "73", "number_format": "General"},
                           {"coordinate": "H74", "header": "年研发投入(万元)", "value": "1478", "number_format": "General"},
                           {"coordinate": "I74", "header": "市场预期(亿元)", "value": "1478", "number_format": "General"})
        declared = {"evidence_id": "row74", "value": "1478", "unit": "万元"}
        original = deepcopy((block, declared))
        anchor = compile_cell_quantity(block, declared)
        self.assertEqual(anchor, {"cell": "H74", "unit_start": 6, "unit_end": 8})
        result = check_numeric({"operation": "direct", "reported": {
            "start": 0, "end": 6, "value": "1478", "unit": "万元"},
            "inputs": [{**declared, **anchor}]}, {"row74": block}, "1478万元")
        self.assertEqual(result["status"], "pass", result)
        self.assertEqual((block, declared), original)

    def test_two_cells_of_same_amount_and_unit_remain_ambiguous(self):
        """同一行两列都为1478万元时必须要求调用方指定单元格。"""
        block = self.block({"coordinate": "H74", "header": "年研发投入(万元)", "value": "1478"},
                           {"coordinate": "I74", "header": "年营业收入(万元)", "value": "1478"})
        with self.assertRaisesRegex(ValueError, "多个同值同单位单元格"):
            compile_cell_quantity(block, {"value": "1478", "unit": "万元"})

    def test_explicit_cell_only_fills_missing_header_coordinates(self):
        """已指定H74时仅补该表头单位位置，错误的I74不会被改到H74。"""
        block = self.block({"coordinate": "H74", "header": "年研发投入(万元)", "value": "1478"},
                           {"coordinate": "I74", "header": "市场预期(亿元)", "value": "376"})
        anchor = compile_cell_quantity(block, {"cell": "H74", "value": "1478", "unit": "万元"})
        self.assertEqual(anchor, {"cell": "H74", "unit_start": 6, "unit_end": 8})
        with self.assertRaisesRegex(ValueError, "数值与声明量值不符"):
            compile_cell_quantity(block, {"cell": "I74", "value": "1478", "unit": "万元"})
        with self.assertRaisesRegex(ValueError, "不存在唯一"):
            compile_cell_quantity(block, {"cell": "J74", "value": "1478", "unit": "万元"})

    def test_explicit_wrong_header_anchor_is_not_replaced(self):
        """已有单位坐标不匹配时失败，不能在同表头里重找正确的万元。"""
        block = self.block({"coordinate": "H74", "header": "年研发投入(万元)", "value": "1478"})
        with self.assertRaisesRegex(ValueError, "定位与量值单位不符"):
            compile_cell_quantity(block, {"cell": "H74", "value": "1478", "unit": "万元",
                                          "unit_start": 0, "unit_end": 2})

    def test_existing_text_anchor_is_never_changed_to_a_cell(self):
        """明确字符定位属于另一种定位方式，调用表格补全时直接拒绝覆盖。"""
        block = self.block({"coordinate": "H74", "header": "投入(万元)", "value": "1478"})
        with self.assertRaisesRegex(ValueError, "已有字符定位不能改写"):
            compile_cell_quantity(block, {"value": "1478", "unit": "万元", "start": 1, "end": 5})

    def test_percent_format_and_inline_quantity_supply_their_own_unit(self):
        """百分比格式和带完整单位的原始单元格无需从别列借单位。"""
        percent = self.block({"coordinate": "D7", "header": "同比", "value": "0.03", "number_format": "0.00%"})
        self.assertEqual(compile_cell_quantity(percent, {"value": "3", "unit": "%"}), {"cell": "D7"})
        inline = self.block({"coordinate": "H74", "header": "投入", "value": "1478万元"})
        self.assertEqual(compile_cell_quantity(inline, {"value": "1478", "unit": "万元"}), {"cell": "H74"})

    def test_missing_header_unit_or_formula_cache_is_not_invented(self):
        """裸数字没有表头单位或公式缓存时不推测其金额、倍率或结果。"""
        for cell in ({"coordinate": "H74", "header": "年研发投入", "value": "1478"},
                     {"coordinate": "H74", "header": "投入(万元)", "formula": "=SUM(H1:H73)", "cached_value": None},
                     {"coordinate": "H74", "header": "投入(万元)", "value": "1478", "number_format": "0.0%;[Red]-0.0%"}):
            with self.subTest(cell=cell), self.assertRaises(ValueError):
                compile_cell_quantity(self.block(cell), {"value": "1478", "unit": "万元"})

    def test_header_unit_is_not_taken_from_a_longer_or_compound_unit(self):
        """元不能从万元中截取，万元也不能从万元每人中截取。"""
        for header, unit in (("投入(万元)", "元"), ("投入(百万元)", "万元"),
                             ("投入(万元/人)", "万元"), ("投入(万元每人)", "万元"), ("长度(mm)", "m")):
            with self.subTest(header=header), self.assertRaises(ValueError):
                compile_cell_quantity(self.block({"coordinate": "H74", "header": header, "value": "1478"}),
                                      {"value": "1478", "unit": unit})
        with self.assertRaisesRegex(ValueError, "截断了完整单位"):
            compile_cell_quantity(self.block({"coordinate": "H74", "header": "投入(万元)", "value": "1478"}),
                                  {"cell": "H74", "value": "1478", "unit": "元", "unit_start": 4, "unit_end": 5})

    def test_repeated_header_unit_requires_an_explicit_unit_scope(self):
        """重复表头单位不能任选一次，已有精确单位范围可明确消歧。"""
        header = "本年(万元)，上年(万元)"
        block = self.block({"coordinate": "H74", "header": header, "value": "1478"})
        with self.assertRaisesRegex(ValueError, "多个相同单位"):
            compile_cell_quantity(block, {"value": "1478", "unit": "万元"})
        at = header.index("万元")
        self.assertEqual(compile_cell_quantity(block, {"cell": "H74", "value": "1478", "unit": "万元",
                                                       "unit_start": at, "unit_end": at + 2}),
                         {"cell": "H74", "unit_start": at, "unit_end": at + 2})


if __name__ == "__main__":
    unittest.main()
