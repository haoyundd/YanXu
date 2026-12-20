"""章节来源要求的肯定句、材料身份、歧义和边界回归。"""

import copy
import unittest

from app.backend.research.source_requirements import CitationLabels, chapter_source_rules, source_gaps
from app.backend.research.research_workflow import AUDIT_POLICY, chapter_source_problems


def source(name, *lines, role="reference"):
    """用原生语料的最小字段模拟 DOCX 的段落及 PDF 的页内换行。"""
    return {"name": name, "role": role, "blocks": [{"text": line} for line in lines]}


class ChapterSourceRequirementsTests(unittest.TestCase):
    """核验只将任务明确给出的来源约束写入真实计划章节。"""

    def setUp(self):
        """故意打乱计划顺序，章序与内部标识没有任何对应关系。"""
        self.chapters = [{"chapter_id": "cost-B", "title": "第二章　部署成本"},
                         {"chapter_id": "market-A", "title": "市场规模"}]
        self.docs = [source("区域白皮书节选.pdf"), source("本地新闻集.docx"), source("项目清单.xlsx")]

    def extract(self, *lines):
        """无论需求材料排在什么位置，都以登记的 reference 文件名为准。"""
        requirements = source("委托要求.docx", *lines, role="requirements")
        return chapter_source_rules({"sources": [*self.docs, requirements]}, self.chapters)

    def test_source_labels_are_removed_only_for_the_bound_files(self):
        """正文数字区间、他源标签与自由文字原样保留，后续引文随去重正确移位。"""
        refs = [source("original.pdf", "欢迎阅读《气候观测：站点实录》。"), source("气温数据.xlsx", "表头")]
        for index, ref in enumerate(refs):
            ref["blocks"][0]["block_id"] = f"e{index}"
        labels = CitationLabels({"sources": refs})
        left = "区间[0,1][气候观测文献，第3页]。"
        right = "复测[气候观测，第4页][气温数据，第2行]。"
        paragraph = {"text": left + "概述。" + right, "citations": [
            {"text": left, "start": 0, "evidence_ids": ["e0"]},
            {"text": right, "start": len(left) + 3, "evidence_ids": ["e1"]}]}
        labels.clean_draft(paragraph)
        self.assertEqual(paragraph["text"], "区间[0,1]。概述。复测[气候观测，第4页]。")
        for cite in paragraph["citations"]:
            self.assertTrue(paragraph["text"].startswith(cite["text"], cite["start"]))
        saved = copy.deepcopy(paragraph)
        labels.clean_draft(paragraph)
        self.assertEqual(paragraph, saved)

    def test_bound_short_ids_are_not_exported_as_duplicate_tags(self):
        """只移除整组编号与已登记证据一致的标注，保留缺证编号与普通方括号。"""
        aliases = {"D1:p2": "a", "D2:page7": "b", "D3:p4": "c"}
        body = "实测[D1:p2；D2:page7]。预测[D1:p2；D3:p4]。区间[2,3]。"
        paragraph = {"text": body, "citations": [{"text": body, "start": 0, "evidence_ids": ["a", "b"]}]}
        CitationLabels({"sources": []}, resolve_id=aliases.get).clean_draft(paragraph)
        self.assertEqual(paragraph["text"], "实测。预测[D1:p2；D3:p4]。区间[2,3]。")

    def test_full_requirement_text_and_real_chapter_ids(self):
        """第 20 块以外仍可识别条件，且统计数据后的内容不会误拆成来源。"""
        lines = ["说明"] * 24 + ["第一章 市场规模", "说明增长率。须引用白皮书或新闻集中的数据和结论。",
                               "第２章 部署成本\n必须引用白皮书、新闻集和项目清单中的统计数据。"]
        self.assertEqual(self.extract(*lines), [
            {"chapter_id": "market-A", "mode": "any_of", "sources": ["区域白皮书节选.pdf", "本地新闻集.docx"]},
            {"chapter_id": "cost-B", "mode": "all_of",
             "sources": ["区域白皮书节选.pdf", "本地新闻集.docx", "项目清单.xlsx"]}])

    def test_self_title_and_quote_containing_conjunction(self):
        """中文自称的书名可映射外文文件，只在正文提及书名的材料不得抢占别名。"""
        self.docs.extend([source("book.pdf", *(["目录"] * 13), "前言\n欢迎阅读《站点手册：进阶指南》。"),
                          source("节能与维护.docx", "相关研究见《站点手册》。")])
        self.assertEqual(self.extract("第二章 部署成本", "本章须引用站点手册文献与《节能与维护》中的数据。"),
                         [{"chapter_id": "cost-B", "mode": "all_of", "sources": ["book.pdf", "节能与维护.docx"]}])
        self.assertEqual(self.extract("第二章 部署成本", "须引用进阶指南。"), [])

    def test_unique_file_only_no_fallback_to_mentions(self):
        """两个尾名相同的候选、仅有外部转引或名称未解时都不建立部分规则。"""
        self.docs.append(source("全国白皮书.pdf", "介绍了海港统计册。参见《海港统计册》。"))
        for names in ("白皮书", "海港统计册", "新闻集和未知材料", "新闻集或未知材料", "委托要求"):
            with self.subTest(names=names):
                self.assertEqual(self.extract("第一章 市场规模", f"须引用{names}。"), [])
        self.assertEqual(self.extract("第一章 市场规模", "须引用全国白皮书.pdf。")[0]["sources"], ["全国白皮书.pdf"])

    def test_soft_negative_and_ambiguous_statements_are_not_compulsory(self):
        """一般建议、条件、不明确的多组逻辑都保留给审阅者。"""
        for statement in ("建议引用新闻集。", "无须引用新闻集。", "并非必须引用新闻集。",
                          "若讨论市场，须引用新闻集。", "须引用新闻集和项目清单或白皮书。",
                          "必须同时引用新闻集或白皮书。", "示例：\n须引用新闻集。",
                          "须引用新闻集中的数据或白皮书中的统计。", "须引用项目清单中的记录，若无则省略。"):
            with self.subTest(statement=statement):
                self.assertEqual(self.extract("第一章 市场规模", statement), [])

    def test_chapter_scope_stops_at_next_title_or_source(self):
        """忽略未匹配章节及下一文件的独立说明，重复的明确规则只登记一次。"""
        doc = source("安排.docx", "部署成本", "须引用项目清单。须引用项目清单。",
                     "第四章 其他", "须引用新闻集。", "第一章 市场规模", "四、注意事项",
                     "须引用新闻集。", "第一章 市场规模", role="requirements")
        doc["blocks"][0]["paragraph_style"] = "Heading 2"
        corpus = {"sources": [doc, source("附记.docx", "须引用新闻集。", role="requirements"), *self.docs]}
        before = copy.deepcopy(corpus)
        self.assertEqual(chapter_source_rules(corpus, self.chapters), [
            {"chapter_id": "cost-B", "mode": "all_of", "sources": ["项目清单.xlsx"]}])
        self.assertEqual(before, corpus)
        self.chapters.append({"chapter_id": "C", "title": "部署成本"})
        self.assertEqual(chapter_source_rules(corpus, self.chapters), [])

    def test_any_of_and_all_of_work_on_actual_body(self):
        """任选组和全选组分开判断，不把同一篇其他章节的来源算进来。"""
        rules = self.extract("第一章 市场规模", "须引用白皮书或新闻集。", "第二章 部署成本",
                             "须引用新闻集与项目清单。")
        self.assertEqual(list(source_gaps(rules, "market-A", {"本地新闻集.docx"})), [])
        gap, = source_gaps(rules, "cost-B", {"本地新闻集.docx"})
        self.assertEqual(gap["missing"], ["项目清单.xlsx"])

    def test_only_current_fact_support_within_same_citation_counts(self):
        """文件名出现在文中、加到无关引文或仅作反证都不能满足必引要求。"""
        rules = self.extract("第二章 部署成本", "须引用项目清单。")
        ref = {"evidence_id": "row", "relation": "contradicts"}
        claim = {"kind": "fact", "verdict": "supported", "evidence": [ref], "start": 0, "end": 2}
        p = {"role": "body", "paragraph_id": "p", "text": "甲项。乙项。",
             "citations": [{"start": 3, "text": "乙项。", "evidence_ids": ["row"]}]}
        state = {"corpus": {"sources": [{"name": "项目清单.xlsx", "role": "reference",
                                          "blocks": [{"block_id": "row"}]}]},
                 "report": {"chapters": [{"chapter_id": "cost-B", "paragraphs": [p]}]},
                 "audits": {"forward:p": {"status": "current", "policy": AUDIT_POLICY, "claims": [claim]}}}
        self.assertEqual(chapter_source_problems(state), [])  # 旧任务按原有条件验收。
        state["chapter_requirements"] = rules
        self.assertEqual(chapter_source_problems(state)[0]["code"], "required_sources")
        ref["relation"] = "supports"
        self.assertTrue(chapter_source_problems(state))
        claim.update(start=3, end=5)
        self.assertEqual(chapter_source_problems(state), [])
        p["role"] = "heading"
        self.assertTrue(chapter_source_problems(state))
