from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from eval.integrated_v2.fixture import prepare, HERE, digest
from src.xinjue.application.orchestrator import intake, read_commit, load


class IntegratedTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "source"
        self.root = self.repo.parent / "tasks"
        self.base = prepare(self.repo)

    def create(self, mode, edit=False, goal="核对差旅制度"):
        return intake(goal, mode, HERE / "full", self.repo, edit, self.root)

    def test_routes(self):
        for mode, actions in dict(library=["read_library"], coding=["read_commit", "repair_copy"],
                                  integrated=["read_library", "read_commit", "repair_copy"],
                                  review=["read_library", "read_commit"]).items():
            task = self.create(mode, True)
            self.assertEqual(task["actions"], actions)
            self.assertEqual(load(self.root, task["task_id"])[1], task)

    def test_clarify(self):
        for task in (self.create(None), self.create("coding"), self.create("integrated", True, "只读"),
                     intake("检查", "review", root=self.root)):
            self.assertEqual(task["status"], "clarify")
            self.assertFalse(task["actions"])
        self.assertFalse(self.root.exists())

    def test_read_only(self):
        def snapshot():
            return {p: digest(p.read_bytes()) for p in self.repo.rglob("*") if p.is_file()}
        (self.repo / "expense.py").write_bytes(b"local change")
        before = snapshot()
        task = self.create("review")
        self.assertEqual(task["baseline"], self.base)
        self.assertIn("def route", read_commit(task)["expense.py"][0])
        self.assertEqual(before, snapshot())

    def test_web_cli_shared(self):
        from fastapi.testclient import TestClient
        from src.xinjue.interfaces.web import create_app
        from src.xinjue.application.service import AgentService
        from src.xinjue.application.orchestrator import status, run
        task = self.create("review")
        key = task["task_id"]
        app = create_app(AgentService(data_root=self.root / "data"), integrated_root=self.root)
        with TestClient(app, base_url="http://localhost") as client:
            url = "/api/integrated/" + key
            self.assertEqual(client.get(url).json(), status(self.root, key))
            self.assertEqual(client.post(url+"/stop", headers={"x-xinjue-action":"local"}).json()["status"],
                             "stop_requested")
            self.assertEqual(run(self.root, key)["status"], "stopped")

    def test_replay(self):
        from eval.integrated_v2.fixture import patch
        from src.xinjue.application.verification import verify
        from src.xinjue.application.coding_workspace import create_workspace, git
        from src.xinjue.application.coding_repair import workspace_version
        for limit in (600, 500):
            task = self.create("integrated", True)
            suite = HERE / "cases.json"
            task.update(suite=str(suite), suite_hash=digest(suite.read_bytes()), rules={"R01": {}, "R02": {}})
            directory = self.root / task["task_id"]
            repo = Path(create_workspace(self.repo, self.base, directory / "coding")["workspace"])
            delta = patch(limit)
            git(repo, "apply", "-", stdin=delta)
            path = directory / "candidate.patch"
            path.write_bytes(delta)
            task["repairs"].append(dict(patch_path=str(path), repair_id="example",
                                        workspace_version=workspace_version(repo, self.base)))
            result = verify(directory, task)
            self.assertTrue(result["public"]["ok"])
            self.assertEqual(result["passed"], limit == 500)
            self.assertEqual(result["failed"], ["R01"] if limit == 600 else [])
            self.assertEqual(result["cases"][2]["passed"], limit == 500)


    def test_conflict_decision(self):
        from src.xinjue.application.requirements import extract, documents, validate
        from src.xinjue.application.orchestrator import invalid

        library = self.root.parent / "policy"
        library.mkdir()
        source = library / "rules.md"
        source.write_bytes(b"R01: standard 20 kg\nR02: express 10 kg or 15 kg?\n")
        task = intake("检查", "review", library, self.repo, root=self.root)

        def ask(prompt, data):
            rows = [dict(id=key, path="rules.md", start=i, end=i, version="V1", unit="kg",
                         subject="parcel", exception="none", expected="accept", condition="<=20")
                    for i, key in enumerate(("R01", "R02"), 1)]
            if data["decisions"]:
                rows[0]["condition"] = "changed by model"
                rows[1]["condition"] = "<=15"
            else:
                rows[1].update(condition="未知", question="10 or 15 kg?")
            return dict(rules=rows)

        extract(task, ask)
        self.assertEqual(task["status"], "clarify")
        self.assertEqual(list(task["questions"]), ["R02"])
        original = task["rules"]["R01"]
        task["answers"] = {"R02": dict(text="15 kg")}
        extract(task, ask)
        self.assertEqual(task["rules"]["R01"], original)
        self.assertEqual(task["rules"]["R02"]["decision"], task["answers"]["R02"])
        self.assertFalse(task["questions"])
        with self.assertRaises(ValueError):
            validate([dict(original, end=99)], documents(library), {})
        source.write_bytes(b"R01: new\n")
        self.assertEqual(invalid(task), ["library"])

    def test_writer_lock(self):
        from src.xinjue.application.coding_delivery import repair_lock, RepairBusy
        from src.xinjue.application.orchestrator import run
        task = self.create("review")
        with repair_lock(self.root / task["task_id"]):
            with self.assertRaises(RepairBusy):
                run(self.root, task["task_id"])

    def test_already_correct_and_resume(self):
        from unittest.mock import patch as mock
        from types import SimpleNamespace
        import json
        from eval.integrated_v2.fixture import patch
        from src.xinjue.application.coding_workspace import git
        from src.xinjue.application.orchestrator import run, save, status
        git(self.repo, "apply", "-", stdin=patch(500))
        git(self.repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qam", "correct")
        task = self.create("integrated", True, "按制度修复")
        key = task["task_id"]
        task["rules"] = {"R01": {}, "R02": {}}
        task["questions"] = {}
        task["findings"] = {k: dict(matches=True) for k in task["rules"]}
        task["status"] = "located_pending"
        save(self.root / key, task)
        audit = dict(checks={k: dict(supported=True, reason="matches") for k in task["rules"]})

        def review(*args, **kwargs):
            status(self.root, key, stop=True)
            return response

        response = SimpleNamespace(message=SimpleNamespace(content=json.dumps(audit)))
        with mock("src.xinjue.models.openai_chat.chat", side_effect=review):
            result = run(self.root, key, suite=HERE / "cases.json")
        self.assertEqual(result["status"], "stopped")
        with mock("src.xinjue.models.openai_chat.chat", return_value=response):
            result = run(self.root, key, resume=True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["patch"], "")
        self.assertEqual(len(result["repairs"]), 1)
        self.assertEqual(len(result["verification"]), 2)
        Path(result["repairs"][0]["patch_path"]).write_bytes(b"changed")
        self.assertEqual(status(self.root, key)["status"], "stale")

    def test_auto_route_requires_authorization(self):
        from src.xinjue.application.orchestrator import route
        self.assertEqual(route("根据制度修复程序", None, self.repo), "integrated")
        self.assertEqual(route("只读检查，不要修改", True, self.repo), "review")
        self.assertEqual(route("修复测试", None, self.repo), "coding")
        self.assertEqual(route("解释最新制度", True, None), "library")
        self.assertEqual(self.create("auto", False, "根据制度修复程序")["status"], "clarify")

    def test_sparse_evidence(self):
        from src.xinjue.application.requirements import validate
        docs = {"a":dict(lines={150:"R01",152:"R02"},sha256="x")}
        row = dict(path="a",id="R01",start=150,end=152)
        with self.assertRaises(ValueError):
            validate([row],docs,{})
        row["end"] = 150
        self.assertEqual(validate([row],docs,{})["R01"]["quote"],"R01")

    def test_web_preview_and_answer(self):
        from fastapi.testclient import TestClient
        from src.xinjue.interfaces.web import create_app
        from src.xinjue.application.service import AgentService
        from src.xinjue.application.orchestrator import save
        from unittest.mock import patch
        app = create_app(AgentService(data_root=self.root / "data"), integrated_root=self.root)
        with patch("src.xinjue.application.orchestrator.run") as execute:
            with TestClient(app,base_url="http://localhost",headers={"x-xinjue-action":"local"}) as client:
                task = client.post("/api/integrated",json=dict(goal="根据制度修复报销程序",edit=True,
                    repo=str(self.repo),library=str(HERE / "full"))).json()
                self.assertTrue(task["generate"])
                execute.assert_not_called()
                key = task["task_id"]
                task.update(status="clarify", questions={"R02":"谁能进入专项？"})
                save(self.root / key,task)
                url = "/api/integrated/"+key+"/answer"
                self.assertEqual(client.post(url,json={"rule":"R01","answer":"无"}).status_code,400)
                self.assertTrue(client.post(url,json={"rule":"R02","answer":"已批准人员"}).json()["running"])
            execute.assert_called_once_with(self.root,key,answer=("R02","已批准人员"),resume=False)
