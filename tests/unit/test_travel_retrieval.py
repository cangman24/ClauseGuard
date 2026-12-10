"""Retrieval degradation and frozen-data integrity, without tuning on holdout results."""

import json
import re
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.main import create_app
from app.retrieval.hybrid import HybridRetriever, normalize_travel_query
from app.schemas.retrieval import RetrievedChunk
from eval.runner import load_jsonl
from eval.travel import DATASET, FREEZE, HOLDOUT, POLICIES, fingerprint, run


@pytest.mark.asyncio
@pytest.mark.parametrize("use_dense", [False, True])
async def test_dense_search_is_optional_and_real_vectors_remain_available(use_dense):
    chunk = RetrievedChunk(
        chunk_id="lexical", document_id="policy", title="policy", content="evidence", score=1
    )
    bm25 = Mock()
    bm25.search.return_value = [chunk]
    vector = Mock()
    vector.search = AsyncMock(return_value=[chunk])
    result = await HybridRetriever(bm25, vector, rrf_k=60, use_dense=use_dense).retrieve(
        "query", top_k=3
    )
    assert result[0].chunk_id == "lexical"
    assert vector.search.await_count == int(use_dense)


def test_policy_query_expansion_preserves_original_and_legacy_mode():
    query = "电子发票丢了，报销超期怎么办？"
    expanded = normalize_travel_query(query)
    assert query in expanded
    assert "票据" in expanded and "丢失" in expanded and "逾期" in expanded
    assert normalize_travel_query(query, expand_terms=False) == query


def test_payment_state_expansion_keeps_submission_material_questions_unchanged():
    query = "报销申请提交后多久能到账？"
    assert normalize_travel_query(query) == query + " 审批通过 支付流程"
    assert normalize_travel_query(query, expand_terms=False) == query
    for unrelated in ("提交报销需要支付记录吗？", "报销申请的提交期限是什么？"):
        assert normalize_travel_query(unrelated) == unrelated


def test_frozen_holdout_integrity_and_policy_labels():
    freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
    assert fingerprint(HOLDOUT) == freeze["sha256"]
    assert {p.name: fingerprint(p) for p in POLICIES.glob("*.md")} == freeze["policy_sha256"]
    rows = load_jsonl(HOLDOUT)
    assert len(rows) == freeze["n"] == len({r["id"] for r in rows}) == 30
    assert not {r["query"] for r in rows} & {r["query"] for r in load_jsonl(DATASET)}
    clauses = {
        clause
        for p in POLICIES.glob("*.md")
        for clause in re.findall(r"^## ([A-Z]+-[0-9]+)", p.read_text(encoding="utf-8"), re.M)
    }
    assert {c for r in rows for c in r["expected_clause_ids"]} <= clauses
    assert sum(r["case_type"] == "unsupported" for r in rows) == 6


@pytest.mark.asyncio
async def test_holdout_tampering_fails_before_evaluation(monkeypatch, tmp_path):
    changed = tmp_path / "holdout.jsonl"
    changed.write_bytes(HOLDOUT.read_bytes() + b"\n")
    monkeypatch.setattr("eval.travel.HOLDOUT", changed)
    with pytest.raises(ValueError, match="has changed"):
        await run(task="retrieval", llm=False, dataset=changed, split="holdout")


@pytest.mark.parametrize(
    "query,expected",
    [
        ("电子发票丢了，重新下载后可以报吗？", {"INV-004"}),
        ("2026年12月1日返程，最晚哪天提交报销？", {"TIM-001", "TIM-004"}),
    ],
)
def test_single_policy_questions_keep_supporting_clause_citations(tmp_path, query, expected):
    settings = Settings(
        _env_file=None,
        app_env="testing",
        assistant_domain="travel",
        knowledge_dir=str(POLICIES),
        deepseek_api_key="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'case.db'}",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        qdrant_url="",
        redis_url="",
    )
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/v1/chat", json={"message": query})
        assert response.status_code == 200
        assert expected <= {c["clause_id"] for c in response.json()["citations"]}
        assert client.get("/api/v1/capabilities").json()["retriever"] == "bm25"


@pytest.mark.parametrize("query", ["上交报销材料后是否立刻打款？", "报销申请提交后什么时候打款？"])
def test_payment_action_aliases_add_policy_terms(query):
    assert "审批通过 支付流程" in normalize_travel_query(query)


@pytest.mark.parametrize("noun", ["凭证", "证明", "截图", "记录", "日期", "金额"])
def test_payment_document_alias_does_not_add_payment_state(noun):
    query = f"上交报销材料，打款{noun}需要更正吗？"
    assert "审批通过 支付流程" not in normalize_travel_query(query)
