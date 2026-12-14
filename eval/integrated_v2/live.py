"""Exercise extraction using only synthetic inputs."""
from pathlib import Path
import json

from src.xinjue.application.requirements import extract
from src.xinjue.models.openai_chat import review_chat


def ask(prompt, data):
    return json.loads(review_chat([dict(role="system", content=prompt),
                                   dict(role="user", content=json.dumps(data, ensure_ascii=False))],
                                  [], max_output_tokens=3000).message.content)


if __name__ == "__main__":
    for variant in ("full", "incomplete"):
        task = dict(library=str(Path(__file__).parent / variant), goal="按制度修复普通及专项差旅审批")
        extract(task, ask)
        print(variant, task["questions"], task["rules"].keys())
        assert set(task["rules"]) == {"R01", "R02"}
        assert set(task["questions"]) == ({"R02"} if variant == "incomplete" else set())
        if task["questions"]:
            original = task["rules"]["R01"]
            task["answers"] = {"R02": {"text": "还不清楚"}}
            extract(task, ask)
            assert "R02" in task["questions"]
            task["answers"] = {"R02": {"text": "已获专项批准人员一律走专项流程，优先于普通金额规则。"}}
            extract(task, ask)
            print(task["questions"], task["rules"]["R02"]["expected"])
            assert not task["questions"] and task["rules"]["R01"] == original
