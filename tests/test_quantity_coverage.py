"""同一选区内逐事实审阅时，只共享已验过的正文数量位置。"""

from unittest import TestCase

from app.backend.research.research_workflow import claim_records


class CoverageTests(TestCase):
    body = "甲组为20%，乙组为30%。"

    def fact(self, name, value):
        """两份独立原件各自只支持同一长句中的一项。"""
        raw = name + "组为" + value + "%"
        start = self.body.index(value)
        amount = {"value": value, "unit": "%"}
        return {"start": 0, "end": len(self.body), "quote": self.body, "kind": "fact", "verdict": "supported",
                "evidence": [{"evidence_id": name, "relation": "supports", "start": 0, "end": len(raw), "quote": raw}],
                "finding_ids": [], "numeric": [{"operation": "direct",
                    "inputs": [{**amount, "start": 3, "end": 6, "evidence_id": name}],
                    "reported": {**amount, "start": start, "end": start + 3}}]}

    def results(self, *facts):
        """走正式登记入口，不预填任何核验结果。"""
        blocks = {key: {"text": text, "role": "reference"} for key, text in
                  [("甲", "甲组为20%"), ("乙", "乙组为30%"), ("丙", "丙组为25%")]}
        records = claim_records({"task": {}, "research": None}, "p", {"text": self.body}, facts, blocks)
        return [[r["code"] for r in c["numeric_results"]] for c in records]

    def test_reuse_exact_span_both_directions(self):
        first, second = self.fact("甲", "20"), self.fact("乙", "30")
        for pair in [(first, second), (second, first)]:
            self.assertEqual(self.results(*pair), [["numeric_consistent"], ["numeric_consistent"]])
        self.assertIn("numeric_binding_missing", self.results(first)[0])

    def test_mismatch_or_unrelated_selection_never_covers(self):
        first, second = self.fact("甲", "20"), self.fact("乙", "30")
        second["numeric"][0]["inputs"][0].update(evidence_id="丙", value="25")
        errors = self.results(first, second)
        self.assertIn("numeric_mismatch", errors[1])
        self.assertIn("numeric_binding_missing", errors[0])
        second = self.fact("乙", "30")
        second["evidence"][0].update(quote="乙组", end=2)
        self.assertIn("numeric_binding_missing", self.results(first, second)[0])

    def test_overlapping_claim_or_explicit_failure_stays_open(self):
        first, second = self.fact("甲", "20"), self.fact("乙", "30")
        second.update(quote=self.body[7:], start=7)
        self.assertIn("numeric_binding_missing", self.results(first, second)[0])
        first["binding_errors"] = [{"status": "undetermined", "code": "numeric_binding_invalid"}]
        self.assertIn("numeric_binding_invalid", self.results(first, self.fact("乙", "30"))[0])
