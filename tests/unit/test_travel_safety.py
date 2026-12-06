"""Observed scope failures and evidence validation, with explicit limits."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.agents.nodes.faithfulness import faithfulness_node
from app.agents.nodes.generate import generate_node
from app.agents.nodes.travel import travel_strategy
from app.agents.travel_policy import continue_policy_query
from app.agents.travel_safety import policy_evidence_issue
from app.config.settings import Settings
from app.core.enums import RetrievalStrategy
from app.guardrails.hallucination import FaithfulnessResult
from app.main import create_app
from app.schemas.chat import ChatMessage
from app.schemas.retrieval import Citation, RetrievedChunk


def chunk(id="a", clause="HOT-001", version="2026-12-v1"):
    return RetrievedChunk(
        chunk_id=id,
        document_id="policy",
        title="policy",
        content="住宿上限",
        score=1,
        clause_id=clause,
        policy_version=version,
    )


@pytest.mark.parametrize(
    "query",
    [
        "德国出差的住宿上限能直接按国内深圳标准吗？",
        "接待客户的宴请餐费，可以按一半金额报销吗？",
        "法国酒店能套国内差旅标准吗？",
        "去柏林出差住宿上限是多少？",
        "香港出差可以按上海住宿标准吗？",
        "商务宴请可以报销多少？",
    ],
)
def test_explicit_out_of_scope_queries_are_refused(query):
    assert travel_strategy(query) == RetrievalStrategy.REFUSE


@pytest.mark.parametrize(
    "query", ["不去德国，只在北京出差，酒店上限多少？", "因公去客户现场的市内交通可以报销吗？"]
)
def test_domestic_corrections_and_client_site_travel_remain_supported(query):
    assert travel_strategy(query) in {RetrievalStrategy.SINGLE, RetrievalStrategy.MULTI}


def test_new_foreign_request_does_not_continue_a_domestic_clarification():
    query = "去柏林住两晚共900元"
    history = [
        ChatMessage(role="user", content="我的住宿能报多少？"),
        ChatMessage(role="assistant", content="为核对这笔差旅，请补充出差城市、金额、夜数。"),
    ]
    assert continue_policy_query(query, history) == query


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chunks,reason",
    [
        ([], "missing_evidence"),
        ([chunk(clause=None)], "unversioned_or_empty_clause"),
        ([chunk(), chunk("b", version="2027-v2")], "mixed_policy_versions"),
        ([chunk(clause="EXC-004")], "scope_only_evidence"),
    ],
)
async def test_invalid_evidence_blocks_generation_before_any_model_call(chunks, reason):
    llm = AsyncMock()
    assert policy_evidence_issue(chunks) == reason
    result = await generate_node(
        {
            "assistant_domain": "travel",
            "strategy": RetrievalStrategy.SINGLE,
            "user_query": "酒店上限多少？",
            "retrieved_chunks": chunks,
        },
        llm,
    )
    assert result["refused"] and result["citations"] == []
    assert result["extra"]["evidence_issue"] == reason
    llm.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_model_validation_uses_only_evidence_actually_cited():
    cited, other = chunk(), chunk("b", clause="INV-001")
    checker, llm = AsyncMock(), AsyncMock()
    checker.check.return_value = FaithfulnessResult(supported=True)
    state = {
        "assistant_domain": "travel",
        "strategy": RetrievalStrategy.SINGLE,
        "user_query": "酒店上限多少？",
        "retrieved_chunks": [cited, other],
        "final_answer": "按住宿条款判断",
        "citations": [
            Citation(
                document_id="policy",
                title="policy",
                chunk_id="a",
                clause_id="HOT-001",
                policy_version="2026-12-v1",
            )
        ],
    }
    await faithfulness_node(state, checker, llm)
    assert checker.check.await_args.kwargs["chunks"] == [cited]
    valid = state["citations"][0]
    for invalid in (
        [],
        [valid.model_copy(update={"chunk_id": "invented"})],
        [valid.model_copy(update={"clause_id": "HOT-999"})],
        [valid.model_copy(update={"policy_version": "other-version"})],
    ):
        state["citations"] = invalid
        result = await faithfulness_node(state, checker, llm)
        assert (
            result["refused"] and result["extra"]["evidence_issue"] == "missing_or_invalid_citation"
        )
    assert checker.check.await_count == 1


def test_observed_scope_failures_are_refused_without_retrieval_or_model(tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="testing",
        assistant_domain="travel",
        knowledge_dir="data/policies/travel",
        deepseek_api_key="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'scope.db'}",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
    )
    with TestClient(create_app(settings)) as client:
        container = client.app.state.container
        container.retriever.retrieve = AsyncMock(
            side_effect=AssertionError("Out-of-scope request retrieved policies")
        )
        container.llm.generate = AsyncMock(
            side_effect=AssertionError("Out-of-scope request called model")
        )
        for query in (
            "德国出差的住宿上限能直接按国内深圳标准吗？",
            "接待客户的宴请餐费，可以按一半金额报销吗？",
        ):
            response = client.post("/api/v1/chat", json={"message": query})
            assert response.status_code == 200
            result = response.json()
            assert result["strategy"] == "refuse" and result["refused"] and not result["citations"]
            assert result["pending_action"] is None
        container.retriever.retrieve.assert_not_awaited()
        container.llm.generate.assert_not_awaited()


def test_personal_ticket_change_is_a_policy_question_not_an_unknown_domain():
    assert travel_strategy("因私提前回家产生的退改签支出，公司承担吗？") == RetrievalStrategy.SINGLE
