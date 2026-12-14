"""Live task-center smoke run using only synthetic inputs."""
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
from src.xinjue.application.service import AgentService
from src.xinjue.interfaces.web import create_app
from .fixture import HERE, prepare


def main():
    batch = HERE.parents[1] / "eval_runs" / "integrated_v2" / uuid4().hex
    library = batch / "library"
    library.mkdir(parents=True)
    (library / "policy.md").write_bytes((HERE / "full/policy.md").read_bytes())
    (library / "archive.txt").write_bytes(b"Other department: office furniture inventory.\n"*1300)
    repo = batch / "source"
    prepare(repo)
    server = create_app(AgentService(data_root=batch / "data"), integrated_root=batch / "tasks")
    headers = {"x-xinjue-action": "local"}
    with TestClient(server, base_url="http://localhost", headers=headers) as client:
        result = client.post("/api/integrated", json=dict(
            goal="根据差旅制度修复一类城市住宿普通和专项审批，返回 free 免审批、review 需审批、special 专项。",
            repo=str(repo), library=str(library), edit=True)).json()
        assert result["mode"] == "integrated" and result["status"] == "ready", result
        url = "/api/integrated/" + result["task_id"]
        print(batch, result["task_id"], flush=True)
        client.post(url + "/run", json={}).raise_for_status()
        start = monotonic()
        while monotonic()-start < 200:
            sleep(1)
            result = client.get(url).json()
            print(result["status"], result.get("calls"), flush=True)
            if not result.get("running"):
                break
        print(result.get("error"), result.get("questions"), result.get("generated_cases"))
        assert result["status"] == "self_checked"
        assert set(result["rules"]) == {"R01", "R02"}
        assert "R02" in result["rules"]["R02"]["quote"]
        cases = result["generated_cases"]["cases"]
        assert all(type(row["args"][0]) is int for row in cases)
        assert {499,500,501} <= {row["args"][0] for row in cases if row["rule"] == "R01"}
        assert result["investigation"]["reads"] and result["verification"][-1]["passed"]


if __name__ == "__main__":
    main()
