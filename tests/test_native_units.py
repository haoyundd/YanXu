"""核对原生数值层的百分比、美制水量和明确币种数量级。"""

from decimal import Decimal
import unittest

from app.backend.research.evidence import _unit
from app.backend.research.verification import _units, check_numeric, locate_quantity


class NativeUnitTests(unittest.TestCase):
    """使用完整量值锚点验证转换，避免靠同值或模糊单位放行。"""

    @staticmethod
    def _check(source_text, source_value, source_unit, reported_text, reported_value, reported_unit):
        """将单个完整原文量值转换到正文量值，字符范围由测试宿主计算。"""
        return check_numeric({"operation": "unit_convert",
            "reported": {"start": 0, "end": len(reported_text), "value": reported_value, "unit": reported_unit},
            "inputs": [{"evidence_id": "e1", "start": 0, "end": len(source_text),
                        "value": source_value, "unit": source_unit}]}, {"e1": {"text": source_text}}, reported_text)

    def test_percent_aliases_keep_percentage_points_separate(self):
        """英语 percent 与百分号同值，百分点保持独立统计意义。"""
        for unit in ("percent", "per cent", "Percent", "％", "%"):
            self.assertEqual(_unit(unit), ("dimensionless", Decimal(".01")))
        result = self._check("9 percent", "9", "percent", "9%", "9", "%")
        self.assertEqual(result["status"], "pass", result)
        self.assertNotEqual(_units("percent"), _units("percentage points"))

    def test_usgs_water_rate_aliases_have_exact_magnitudes(self):
        """Bgal/d 是十亿美制加仑/日，1 Bgal/d 等于1000 Mgal/d和10亿美制加仑/日。"""
        base = Decimal(".003785411784")
        for unit in ("Bgal/d", "Bgal/day", "billion gallons per day", "十亿美制加仑/日"):
            self.assertEqual(_unit(unit), ("volume_rate", base * Decimal("1000000000")))
        for unit in ("Mgal/d", "Mgal/day", "million gallons per day", "百万美制加仑/日"):
            self.assertEqual(_unit(unit), ("volume_rate", base * Decimal("1000000")))
        self.assertEqual(_unit("亿美制加仑/日"), ("volume_rate", base * Decimal("100000000")))
        result = self._check("322 billion gallons per day", "322", "billion gallons per day",
                             "3220亿美制加仑/日", "3220", "亿美制加仑/日")
        self.assertEqual(result["status"], "pass", result)
        result = self._check("1 Bgal/d", "1", "Bgal/d", "1000 Mgal/d", "1000", "Mgal/d")
        self.assertEqual(result["status"], "pass", result)

    def test_us_liquid_gallon_converts_to_liters_without_rounding(self):
        """231立方英寸的美制液体加仑转换为精确的3.785411784升。"""
        result = self._check("1 USgal/d", "1", "USgal/d", "3.785411784 L/d", "3.785411784", "L/d")
        self.assertEqual(result["status"], "pass", result)
        self.assertEqual(result["computed_value"], "3.785411784")

    def test_unspecified_or_imperial_gallon_is_not_treated_as_us(self):
        """未说明的 gallon 和英制加仑保持独立，不能借美制别名通过换算。"""
        for unit in ("gal/d", "gallons per day", "加仑/日", "亿加仑/日", "英制加仑/日", "mgal/d"):
            self.assertTrue(_unit(unit)[0].startswith("opaque:"))
        result = self._check("1英制加仑/日", "1", "英制加仑/日", "1美制加仑/日", "1", "美制加仑/日")
        self.assertEqual(result["code"], "incompatible_units")
        result = self._check("1 gal/d", "1", "gal/d", "1 USgal/d", "1", "USgal/d")
        self.assertEqual(result["code"], "incompatible_units")

    def test_financial_magnitudes_preserve_currency(self):
        """万、亿和万亿仅改变数量级，不执行隐含汇率换算。"""
        result = self._check("2万亿美元", "2", "万亿美元", "20000亿美元", "20000", "亿美元")
        self.assertEqual(result["status"], "pass", result)
        result = self._check("2万亿元", "2", "万亿元", "20000亿元", "20000", "亿元")
        self.assertEqual(result["status"], "pass", result)
        for currency, dimension in (("美元", "USD"), ("人民币元", "CNY"), ("欧元", "EUR"), ("日元", "JPY"), ("港元", "HKD")):
            self.assertEqual(_unit("万" + currency), ("currency:" + dimension, Decimal("10000")))
        result = self._check("1万美元", "1", "万美元", "10000元", "10000", "元")
        self.assertEqual(result["code"], "incompatible_units")


class QuantityCompilationTests(unittest.TestCase):
    """编译模型明确选择的数值，全部结果仍使用原文字符坐标。"""

    def test_sentence_literal_is_trimmed_to_one_quantity(self):
        """已选整句中的明确量值可裁成纯数字及单位，不改写数值。"""
        text = "Withdrawals for thermoelectric power were 133 Bgal/d in 2015."
        left, right = locate_quantity(text, {"value": "133", "unit": "Bgal/d"})
        self.assertEqual(text[left:right], "133 Bgal/d")
        text = "灌溉取水增加 2%，其余条件见原件。"
        left, right = locate_quantity(text, {"value": "2", "unit": "%"})
        self.assertEqual(text[left:right], "2%")

    def test_aliases_and_original_fullwidth_coordinates(self):
        """单位别名可编译，全角字符仍返回原件位置。"""
        text = "Total withdrawals declined 9 percent."
        left, right = locate_quantity(text, {"value": "9", "unit": "%"})
        self.assertEqual(text[left:right], "9 percent")
        text = "在原件中记录增长２％，请回查。"
        left, right = locate_quantity(text, {"value": "2", "unit": "%"})
        self.assertEqual(text[left:right], "２％")

    def test_repeated_candidates_require_a_narrower_explicit_region(self):
        """多个同值量值不取首个，调用者缩小到选定范围后才能绑定。"""
        text = "方案一为3%，方案二同样为3%。"
        with self.assertRaisesRegex(ValueError, "多个同值"):
            locate_quantity(text, {"value": "3", "unit": "%"})
        second = text.rindex("3%")
        self.assertEqual(locate_quantity(text, {"value": "3", "unit": "%"}, second, second + 2),
                         (second, second + 2))

    def test_cropped_number_inside_thirteen_percent_is_never_a_candidate(self):
        """13%的后半部分不能被当成3%，越界裁字同样拒绝。"""
        text = "13 percent，其后才是3 percent。"
        left, right = locate_quantity(text, {"value": "3", "unit": "%"})
        self.assertEqual(left, text.rindex("3 percent"))
        self.assertEqual(text[left:right], "3 percent")
        with self.assertRaisesRegex(ValueError, "没有与声明一致"):
            locate_quantity("13%", {"value": "3", "unit": "%"}, 1, 3)

    def test_longest_complete_unit_prevents_shortened_unit_matches(self):
        """亿元不能缩成无量纲数，ms也不能缩成m。"""
        for text, declared in (("收入为9亿元。", {"value": "9", "unit": "1"}),
                               ("耗时3 ms。", {"value": "3", "unit": "m"}),
                               ("容量3 mg/L。", {"value": "3", "unit": "1"})):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "没有与声明一致"):
                locate_quantity(text, declared)
        text = "收入为9万亿元。"
        left, right = locate_quantity(text, {"value": "9", "unit": "万亿元"})
        self.assertEqual(text[left:right], "9万亿元")

    def test_existing_anchor_is_checked_without_searching_another_location(self):
        """显式错误坐标即报错，不跳到同段别处的正确数量。"""
        text = "第一批4%，第二批3%。"
        wrong = text.index("4%")
        with self.assertRaisesRegex(ValueError, "量值不符"):
            locate_quantity(text, {"value": "3", "unit": "%", "start": wrong, "end": wrong + 2})
        correct = text.index("3%")
        self.assertEqual(locate_quantity(text, {"value": "3", "unit": "%", "start": correct, "end": correct + 2}),
                         (correct, correct + 2))
        with self.assertRaisesRegex(ValueError, "不在指定范围"):
            locate_quantity(text, {"value": "3", "unit": "%", "start": correct, "end": correct + 2}, 0, wrong + 2)

    def test_missing_value_inside_the_declared_region_is_not_found_elsewhere(self):
        """本范围没有的量值即失败，不跨到相邻语句补值。"""
        text = "该段记录3%。另一段记录9%。"
        with self.assertRaisesRegex(ValueError, "没有与声明一致"):
            locate_quantity(text, {"value": "9", "unit": "%"}, 0, text.index("。") + 1)
