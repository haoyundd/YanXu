"""跨材料补查只提供可回查原文，验证候选排序、选区与任务边界。"""

import copy
import json
import unittest

from app.backend.research.cross_source import cross_source_candidates


def source(name, *texts, role="reference"):
    """构造与原生解析结果同构的简短材料，块 ID 与内容无关。"""
    blocks = [{"block_id": f"{name}-{i}", "text": text, "section_ids": ["first"],
               "location": f"第{i}段", "locator": {"kind": "paragraph"}} for i, text in enumerate(texts)]
    return {"source_id": name, "name": name, "role": role, "blocks": blocks}


class CrossSourceTests(unittest.TestCase):
    """不预设任何审阅标签，只检验能否补充足以查证的候选片段。"""

    def test_scope_ratio_and_replay_order(self):
        """首次引用只含单一配比时，优先补出另一材料中含同组配比的对照实验。"""
        table = source("记录", "配方按 14/4/2 与 12/5/3 分组做对照。",
                       "表头：配方 | 时长（分）\n原文：| 14/4/2 | 13 |")
        table["blocks"][1]["locator"]["markdown_header"] = ["配方", "时长（分）"]
        corpus = {"sources": [source("要求", "配方仅有14/4/2一种方案。", role="requirements"),
                              source("旧稿", "配方仅有14/4/2一种方案。", role="draft"),
                              source("消息", "配方采用14/4/2。", "配方只有一种方案。"),
                              source("意见", "配方是否只有一种方案？"), table]}
        original = copy.deepcopy(corpus)
        query = "配方仅有１４：４：２一种方案。"
        rows = cross_source_candidates(corpus, query, ["消息-0"])
        self.assertEqual(rows[0]["source_id"], "记录")
        self.assertIn("14/4/2", rows[0]["text"])
        self.assertTrue(all(r["source_name"] in {"消息", "记录", "意见"} for r in rows))
        self.assertFalse(any("verdict" in r or r["evidence_id"] == "消息-0" for r in rows))
        self.assertEqual(rows, cross_source_candidates(json.loads(json.dumps(corpus)), query, ["消息-0"]))
        self.assertEqual(corpus, original)

    def test_long_pdf_has_exact_offsets(self):
        """长页末尾的归属能命中，返回坐标对应包含原始换行和全角数字的原文。"""
        text = "背景介绍。" * 280 + "均衡模\n式处理１８４条，供应方公布。" + "附件。" * 24
        pdf = source("长页", text)
        pdf["blocks"][0]["locator"] = {"kind": "pdf_page", "page": 1}
        corpus = {"sources": [pdf, source("短文", "均衡模式的说明。")]}
        row, = cross_source_candidates(corpus, "均衡模式处理184条，归属待核。", limit=1, max_chars=80)
        self.assertIn("均衡模\n式处理１８４条", row["text"])
        self.assertIn("供应方", row["text"])
        self.assertEqual(row["total_chars"], len(text))
        self.assertLessEqual(len(row["text"]), 80)
        self.assertEqual(text[row["start"]:row["end"]], row["text"])
        self.assertEqual(row["passage_id"], f"span:{row['start']}:{row['end']}")

    def test_repeated_sheet_rows_do_not_displace_other_sources(self):
        """同表的重复列名及逐字复述只占一个位置，保留独立说明。"""
        sheet = source("表格", *(f"表头：抽检比例 | 单位编号\n第{i}行抽检比例为30%。" for i in range(100)))
        for row in sheet["blocks"]:
            row["locator"] = {"kind": "sheet_row", "sheet": "项目", "header_row": 1}
        corpus = {"sources": [sheet, source("测量", "抽检比例为30%。", "抽检比例为30%。"),
                              source("补充", "更正后的抽检比例为32%。")]}
        rows = cross_source_candidates(corpus, "抽检比例为30%")
        self.assertCountEqual([r["source_name"] for r in rows], ["表格", "测量", "补充"])

    def test_question_supplements_its_answer_without_crossing_sections(self):
        """问答分段时，补读同节答复的原文，不跳到下一次访谈或重复已经引用的答复。"""
        doc = source("访谈", "问　开通时间确定了吗？", "答　还有若干条件未满足。")
        corpus = {"sources": [doc]}
        row, = cross_source_candidates(corpus, "开通时间", ["访谈-0"])
        self.assertEqual((row["evidence_id"], row["text"]), ("访谈-1", doc["blocks"][1]["text"]))
        self.assertEqual(cross_source_candidates(corpus, "开通时间", ["访谈-0", "访谈-1"]), [])
        doc["blocks"][1]["section_ids"] = ["second"]
        self.assertEqual(cross_source_candidates(corpus, "开通时间", ["访谈-0"]), [])

    def test_whole_numeric_terms_and_empty_queries(self):
        """数值后缀不能单独命中，不返回不相关片段来凑数。"""
        corpus = {"sources": [source("实验", "测得125%和18/3/7，其他项无资料。", "附注 (cid:1242)")]}
        for query in ("25%", "8/3/7", "", "。", "无关内容", "1242"):
            with self.subTest(query=query):
                self.assertEqual(cross_source_candidates(corpus, query, max_chars=6), [])
        self.assertEqual(cross_source_candidates(corpus, "125%", max_chars=0), [])
        self.assertEqual(cross_source_candidates(corpus, "125%", limit=0), [])
