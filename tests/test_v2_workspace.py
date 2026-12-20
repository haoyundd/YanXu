"""用真实解析、图调度和本机脚本模型验证工作台的读写边界与版本关系。"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.backend.agent.revision import merge_manual
from app.backend.main import create_app
from app.backend.storage import V5Store
import test_app_research_v5 as fixture
from auth_support import signed_in


def upload(client, text=fixture.SOURCE_TEXT):
    """复用离线材料夹具，仍经真实上传、解析与持久化入口。"""
    result = fixture.ResearchWebTests().upload(client, text)
    result.raise_for_status()
    return result.json()["id"]


def local_app(root, **options):
    """脚本模型只从本任务读取已解析证据，模拟写作、独立审阅和修订。"""
    evidence = {}

    def model(key, settings):
        return fixture.ScriptedResearchModel(**evidence)

    app = create_app(root, model_factory=model, **options)
    return app, evidence


def register_evidence(app, tid, evidence):
    source = app.state.bridge.corpus(tid)["sources"][0]
    evidence.update(evidence_id=source["blocks"][0]["block_id"], source_id=source["source_id"])


def archive_before_accounts(store, vault):
    """仅复制合成任务的旧表和任务目录，模拟不带账号系统的真实旧版存档。"""
    copy = V5Store(vault)
    with store.connect() as src, copy.connect() as dest:
        for name in ("tasks", "events", "worker_runs", "revision_requests"):
            rows = src.execute("SELECT * FROM " + name).fetchall()
            if rows:
                marks = ",".join("?" for _ in rows[0])
                dest.executemany(f"INSERT INTO {name} VALUES({marks})", rows)
    shutil.copytree(store.root / "runs", copy.root / "runs")
    return copy


class WorkspaceTests(unittest.TestCase):
    def test_graph_questions_reuse_only_the_selected_record(self):
        """材料、研究发现与审阅节点逐类提问，混合定位、伪造节点和跨历史版本均要拒绝。"""
        with tempfile.TemporaryDirectory() as root:
            app, evidence = local_app(root)
            with TestClient(app) as client:
                signed_in(client)
                tid = upload(client)
                register_evidence(app, tid, evidence)
                task = f"/api/tasks/{tid}"
                client.post(task + "/start").raise_for_status()
                self.assertEqual(fixture.ResearchWebTests().settled(app.state.store, tid)["status"], "completed")
                view = app.state.workspace.snapshot(tid)
                cid = client.post(task + "/conversations").json()["id"]
                body = {"conversation_id": cid, "report_revision": view.report_revision}
                nodes = {n["kind"]: n for n in view.graph["nodes"]}
                for kind, question, expected in (("Source", "概述这份材料", "可读内容"),
                                                 ("Finding", "这条研究发现有哪些依据？", "研究发现"),
                                                 ("Audit", "解释这条审阅记录", "审阅")):
                    selection = {"graph_node_id": nodes[kind]["id"]}
                    res = client.post(task + "/chat/stream", json={**body, "message": question, "selection": selection})
                    res.raise_for_status()
                    result = json.loads(res.text.splitlines()[-1])
                    self.assertEqual(result["status"], "complete")
                    answer = result["answer"]
                    self.assertEqual(answer["selection"]["graph_node_id"], selection["graph_node_id"])
                    self.assertIn(expected, answer["text"])
                    if kind != "Audit":
                        self.assertEqual(answer["citations"][0]["evidence_id"], evidence["evidence_id"])
                for bad in ({"graph_node_id": "finding:absent"},
                            {"graph_node_id": nodes["Finding"]["id"], "paragraph_id": "p1"},
                            {"graph_node_id": nodes["Source"]["id"], "evidence_ids": [evidence["evidence_id"]]}):
                    res = client.post(task + "/chat/stream", json={**body, "message": "请查证", "selection": bad})
                    self.assertEqual(res.status_code, 422)
                self.assertEqual(len(app.state.store.list_runs(tid)), 1)

    def test_scoped_revision_and_old_review(self):
        """从启动前改要求到二次交付，同一建议重复提交只能产生一个新运行。"""
        with tempfile.TemporaryDirectory() as root:
            app, evidence = local_app(root)
            with TestClient(app) as client:
                signed_in(client)
                tid = upload(client)
                register_evidence(app, tid, evidence)
                base = f"/api/workspace/{tid}"
                task = f"/api/tasks/{tid}"
                self.assertEqual(client.get(base).json()["report_revision"], None)
                goal = {"instructions": "先核查时间条件。", "title": "测量记录",
                        "min_chars": 100, "expected_revision": 1}
                client.put(base + "/goal", json=goal).raise_for_status()
                self.assertEqual(client.put(base + "/goal", json=goal).status_code, 422)
                self.assertEqual(app.state.bridge.artifact(tid, kind="task")["data"]["instructions"], goal["instructions"])
                self.assertEqual(app.state.store.list_runs(tid), [])
                client.post(task + "/start").raise_for_status()
                result = fixture.ResearchWebTests().settled(app.state.store, tid)
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(client.put(base + "/goal", json={**goal, "expected_revision": 2}).status_code, 422)
                old = client.get(base).json()
                self.assertTrue(old["delivery"]["delivered"])
                self.assertNotEqual(old["revision"], old["report_revision"])
                version = str(old["report_revision"])
                initial = client.get(base + "/report").json()["report"]
                cid = client.post(task + "/conversations").json()["id"]
                chat = client.post(task + "/chat/stream", json={"conversation_id": cid,
                    "message": "请修改第一章这一段", "selection": {"paragraph_id": "p1"},
                    "report_revision": old["report_revision"]})
                chat.raise_for_status()
                suggestion = json.loads(chat.text.splitlines()[-1])["answer"]["proposal"]
                self.assertTrue(suggestion["can_submit"])
                history = task + "/conversations/" + cid + "/messages"
                self.assertNotIn("receipt", client.get(history).json()["messages"][-1]["proposal"])
                another = client.post(task + "/chat/stream", json={"conversation_id": cid,
                    "message": "请修改第一章", "report_revision": old["report_revision"]})
                rid = json.loads(another.text.splitlines()[-1])["request_id"]
                cancelled = client.post(task + f"/chat/{rid}/dismiss").json()
                self.assertTrue(cancelled["dismissed"])
                self.assertTrue(client.get(history).json()["messages"][-1]["proposal"]["dismissed"])
                proposal = {"proposal_id": suggestion["proposal_id"], "instructions": "强调原研究的覆盖范围",
                            "chapter_id": "ch1", "paragraph_id": "p1", "evidence_ids": [evidence["evidence_id"]],
                            "expected_report_revision": old["report_revision"]}
                for invalid in ({"expected_report_revision": old["revision"]}, {"paragraph_id": "other"},
                                {"chapter_id": "other"}, {"evidence_ids": ["foreign"]}):
                    resp = client.post(task + "/revise", json={**proposal, **invalid})
                    self.assertEqual(resp.status_code, 422, resp.text)
                self.assertEqual(len(app.state.store.list_runs(tid)), 1)
                first = client.post(task + "/revise", json=proposal)
                first.raise_for_status()
                self.assertFalse(first.json()["duplicate"])
                repeated = client.post(task + "/revise", json=proposal).json()
                self.assertTrue(repeated["duplicate"])
                self.assertEqual(repeated["run_id"], first.json()["run_id"])
                receipt = client.get(history).json()["messages"][1]["proposal"]["receipt"]
                self.assertEqual(receipt["run_id"], first.json()["run_id"])
                result = fixture.ResearchWebTests().settled(app.state.store, tid)
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(len(app.state.store.list_runs(tid)), 2)
                new = client.get(base).json()
                self.assertEqual(len(new["history"]), 2)
                self.assertEqual(new["summary"]["revisions"], 1)
                self.assertNotEqual(client.get(base + "/report").json()["report"], initial)
                self.assertEqual(client.get(base + "/report?version=" + version).json()["report"], initial)
                stale_node = client.post(task + "/chat/stream", json={"conversation_id": cid,
                    "message": "概述这份材料", "report_revision": int(version),
                    "selection": {"graph_node_id": evidence["source_id"]}})
                self.assertEqual(stale_node.status_code, 422)
                self.assertTrue(client.get(base + "/audit?version=" + version).json()["audits"])
                self.assertFalse(client.get(base + "?version=" + version).json()["delivery"])
                self.assertEqual(client.get(base + "/download?revision=" + str(old["revision"])).status_code, 422)
                self.assertTrue(client.post(task + "/revise", json=proposal).json()["duplicate"])
                for invalid in ({"instructions": "更改意见"}, {"proposal_id": uuid4().hex}):
                    self.assertEqual(client.post(task + "/revise", json={**proposal, **invalid}).status_code, 422)
                self.assertEqual(client.get(base + "/download").status_code, 200)
                app.state.bridge.delivery_path(tid).write_bytes(b"broken")
                self.assertEqual(client.get(base + "/download").status_code, 404)

    def test_archives_are_read_only_and_isolated(self):
        """只读打开独立任务库，不能排队或修改要求。校验文件不一致时拒绝回查。"""
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as vault:
            old, evidence = local_app(Path(vault) / "source")
            old_client = TestClient(old)
            signed_in(old_client)
            tid = upload(old_client)
            register_evidence(old, tid, evidence)
            archive = archive_before_accounts(old.state.store, vault)
            db = archive.database
            digest = sha256(db.read_bytes()).hexdigest()
            app = create_app(root, archive_roots=[vault, vault])
            with TestClient(app) as client:
                signed_in(client)
                tasks = client.get("/api/workspace").json()["tasks"]
                self.assertEqual(len(tasks), 1)
                self.assertTrue(tasks[0]["readonly"])
                self.assertFalse(client.get("/api/tasks").json()["tasks"])
                self.assertEqual(client.post(f"/api/tasks/{tid}/start").status_code, 404)
                self.assertEqual(client.post(f"/api/tasks/{tid}/revise", json={"instructions": "修改"}).status_code, 404)
                route = f"/api/workspace/{tid}"
                self.assertEqual(client.get(route + "/report?version=91").status_code, 404)
                url = route + "/evidence/" + evidence["evidence_id"]
                self.assertEqual(client.get(url).json()["block"]["text"], fixture.SOURCE_TEXT)
                self.assertEqual(client.get(route + "/materials/" + evidence["source_id"]).json()["count"], 1)
                self.assertNotIn("relative_path", client.get(route).text)
                self.assertEqual(client.get(route + "/evidence/unknown").status_code, 404)
                (archive.run_dir(tid) / "materials" / "source.docx").write_bytes(b"changed")
                self.assertEqual(client.get(url).status_code, 422)
                self.assertEqual(sha256(db.read_bytes()).hexdigest(), digest)
                self.assertFalse(app.state.store.list_tasks())

    def test_review_handoff_is_bound_to_archived_word(self):
        """审阅交付必须有同任务、同修订、同摘要的副本，不能把原任务或正式门控改为完成。"""
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as vault:
            old, evidence = local_app(Path(vault) / "source")
            with TestClient(old) as client:
                signed_in(client)
                tid = upload(client)
                register_evidence(old, tid, evidence)
                client.post(f"/api/tasks/{tid}/start").raise_for_status()
                self.assertEqual(fixture.ResearchWebTests().settled(old.state.store, tid)["status"], "completed")
                record = old.state.bridge.publish(tid, review=True)
                old.state.store.update(tid, status="review", error_type="BudgetStop", stage="review_delivery")
                word = old.state.bridge.delivery_path(tid)
                body = word.read_bytes()
            revision = record["revision"]
            archive = archive_before_accounts(old.state.store, vault)
            word = archive.run_dir(tid) / word.relative_to(old.state.store.run_dir(tid))
            before = sha256(archive.database.read_bytes()).digest()
            with TestClient(create_app(home, archive_roots=[vault])) as client:
                signed_in(client)
                base = f"/api/workspace/{tid}"

                def check(expected):
                    summary = client.get("/api/workspace").json()["tasks"][0]
                    detail = client.get(base).json()
                    for task in [summary, detail["task"]]:
                        self.assertEqual(task.get("review_delivered", False), expected)
                        self.assertEqual((task["status"], task["error_type"]), ("review", "BudgetStop"))
                    self.assertFalse(detail["delivery"].get("delivered", False))

                check(False)
                folder = Path(home) / "review-deliveries" / tid
                folder.mkdir(parents=True)
                (folder / f"审阅稿-{revision-1}.docx").write_bytes(body)
                check(False)
                copy = folder / f"审阅稿-{revision}.docx"
                copy.write_bytes(body)
                check(True)
                self.assertEqual(client.get(base + f"/download?revision={revision}").content, body)
                copy.write_bytes(b"replaced")
                check(False)
                copy.write_bytes(body)
                word.write_bytes(b"replaced")
                check(False)
                self.assertEqual(client.get(base + "/download").status_code, 404)
                self.assertEqual(before, sha256(archive.database.read_bytes()).digest())

    def test_merge_blocks_overreach(self):
        """段落、章节和新增编号的边界都由宿主校验，模型提示不是权限机制。"""
        original = {"title": "研究", "chapters": [
            {"chapter_id": "a", "title": "A", "paragraphs": [{"paragraph_id": "p", "text": "甲"},
                                                               {"paragraph_id": "q", "text": "乙"}]},
            {"chapter_id": "b", "title": "B", "paragraphs": [{"paragraph_id": "r", "text": "丙"}]}]}
        scoped = {"chapter_id": "a", "paragraph_id": "p"}
        partial = deepcopy(original)
        partial["chapters"] = partial["chapters"][:1]
        partial["chapters"][0]["paragraphs"][0]["text"] = "修改"
        with self.assertRaises(ValueError):
            merge_manual(original, partial, scoped)
        partial["chapters"][0]["paragraphs"].pop()
        updated = merge_manual(original, partial, scoped)
        self.assertEqual(updated["chapters"][0]["paragraphs"][1]["text"], "乙")
        self.assertEqual(updated["chapters"][1], original["chapters"][1])
        partial["chapters"][0]["paragraphs"].append({"paragraph_id": "r", "text": "非法跨章"})
        with self.assertRaises(ValueError):
            merge_manual(original, partial, {**scoped, "paragraph_id": None})


if __name__ == "__main__":
    unittest.main()
