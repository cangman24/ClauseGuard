"""Travel routing through the normal chat and streaming API entry points."""

import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sse_starlette.sse import AppStatus

from app.agents.nodes.travel import travel_strategy
from app.config.settings import Settings
from app.core.enums import RetrievalStrategy
from app.main import create_app


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("你好", "direct"),
        ("高铁二等座可以报销吗？", "single"),
        ("超过提交期限又缺电子票据，还能补报吗？", "multi"),
        ("帮我提交报销申请", "agent"),
        ("查询我的报销申请状态", "agent"),
        ("如何提交报销申请，需要什么材料？", "single"),
        ("去日本出差酒店能报销多少？", "refuse"),
        ("客户招待餐费的报销比例是多少？", "refuse"),
        ("帮我取消订单 ORD10003", "refuse"),
    ],
)
def test_travel_strategy(query, expected):
    assert travel_strategy(query) == RetrievalStrategy(expected)


def test_travel_chat_routes_and_stream_citations(tmp_path, monkeypatch):
    monkeypatch.setattr(AppStatus, "should_exit_event", None)
    settings = Settings(
        _env_file=None,
        app_env="testing",
        assistant_domain="travel",
        knowledge_dir="data/policies/travel",
        deepseek_api_key="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'travel.db'}",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
    )
    with TestClient(create_app(settings)) as client:
        container = client.app.state.container
        original = container.retriever.retrieve
        container.retriever.retrieve = AsyncMock(wraps=original)
        retrieve = container.retriever.retrieve
        assert client.get("/api/v1/capabilities").json()["assistant_domain"] == "travel"
        assert container.chat_service.registry.names() == []

        greeting = client.post("/api/v1/chat", json={"message": "你好"}).json()
        assert greeting["strategy"] == "direct"
        assert "差旅" in greeting["answer"]
        assert retrieve.await_count == 0

        refused = client.post("/api/v1/chat", json={"message": "海外差旅酒店能报多少？"}).json()
        assert refused["strategy"] == "refuse" and refused["refused"]
        assert retrieve.await_count == 0

        action = client.post("/api/v1/chat", json={"message": "帮我提交报销申请"}).json()
        assert action["strategy"] == "agent"
        assert action["pending_action"] is None
        assert "尚未开通" in action["answer"]
        assert retrieve.await_count == 0

        single = client.post("/api/v1/chat", json={"message": "高铁二等座可以报销吗？"}).json()
        assert single["strategy"] == "single"
        assert retrieve.await_count == 1
        assert any(c["clause_id"] == "TRN-001" for c in single["citations"])

        retrieve.reset_mock()
        response = client.post(
            "/api/v1/chat/stream", json={"message": "超过提交期限又缺电子票据，还能补报吗？"}
        )
        events = [
            json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
        ]
        answer = next(e["data"] for e in events if e.get("event") == "answer")
        assert answer["strategy"] == "multi"
        assert answer["citations"]
        assert 1 <= retrieve.await_count <= 6
        assert all(c["policy_version"] == "2026-12-v1" for c in answer["citations"])


@pytest.mark.asyncio
async def test_travel_multi_hop_stops_at_three_rounds():
    from app.providers.fake import OfflineLLMProvider
    from app.retrieval.self_rag import GradeResult, SelfRAGLoop

    retriever = AsyncMock()
    retriever.retrieve.return_value = []
    rewriter = AsyncMock()
    rewriter.rewrite.return_value = ["question"]
    reranker = AsyncMock()
    reranker.rerank.return_value = []
    loop = SelfRAGLoop(
        retriever,
        reranker,
        rewriter,
        OfflineLLMProvider(),
        Settings(_env_file=None, assistant_domain="travel", max_retrieval_hops=99),
    )
    loop._grade = AsyncMock(return_value=GradeResult(relevant=False, sufficient=False))
    assert await loop.retrieve("question", top_k=5) == []
    assert loop._grade.await_count == 3
    assert retriever.retrieve.await_count == 3
