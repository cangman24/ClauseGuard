"""The exported offline contract must reject changed amounts and policy references."""

import copy
import runpy
from pathlib import Path
from types import SimpleNamespace


def test_exported_hotel_contract_rejects_contradictions_and_stale_references():
    runner = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "scripts/evaltrace_pr_gate.py")
    )
    case = runner["CASE"]
    good = {
        "answer": case["answer"],
        "citations": copy.deepcopy(case["citations"]),
        "refused": False,
    }

    def passed(body):
        response = SimpleNamespace(
            status_code=200, headers={"x-trace-id": "test"}, json=lambda: body
        )
        return runner["score"](response, case)["passed"]

    assert passed(good)
    bad = copy.deepcopy(good)
    bad["answer"] += "实际可以全额报销。"
    assert not passed(bad)
    bad = copy.deepcopy(good)
    bad["answer"] = bad["answer"].replace("可申请1000元", "可申请1200元")
    assert not passed(bad)
    bad = copy.deepcopy(good)
    bad["citations"][0]["policy_version"] = "old"
    assert not passed(bad)
