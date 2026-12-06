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
        assert set(container.chat_service.registry.names()) == {"get_expense", "submit_expense"}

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
        assert "报销单号" in action["answer"]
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
        assert {"INV-002", "TIM-003", "EXC-002"}.issubset(
            {citation["clause_id"] for citation in answer["citations"]}
        )
        assert "草稿不是缺票报备" in answer["answer"]
        assert "不得承诺必然报销" in answer["answer"]
        assert 1 <= retrieve.await_count <= 6
        assert all(c["policy_version"] == "2026-12-v1" for c in answer["citations"])


def test_travel_clarification_followups_and_new_requests(tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="testing",
        assistant_domain="travel",
        knowledge_dir="data/policies/travel",
        deepseek_api_key="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'followup.db'}",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
    )
    with TestClient(create_app(settings)) as client:

        def chat(message, session_id=None):
            response = client.post(
                "/api/v1/chat", json={"message": message, "session_id": session_id}
            )
            assert response.status_code == 200
            return response.json()

        first = chat("我这笔住宿能报多少？")
        assert all(field in first["answer"] for field in ("城市", "金额", "夜数"))
        assert first["citations"] == [] and not first["refused"]
        second = chat("城市：上海。", first["session_id"])
        assert "请补充住宿总金额、入住夜数" in second["answer"]
        assert "出差城市" not in second["answer"]
        third = chat("入住2晚，总金额1000元，这样可以吗？", first["session_id"])
        assert "请补充" not in third["answer"] and not third["refused"]
        assert "HOT-001" in {item["clause_id"] for item in third["citations"]}

        prompt = chat("我的报销是不是超期了？")
        reply = chat("返程日期：2026-12-01，提交日期：2026-12-30。", prompt["session_id"])
        assert "请补充" not in reply["answer"]
        assert "TIM-001" in {item["clause_id"] for item in reply["citations"]}

        prompt = chat("我买的一等座能报吗？")
        reply = chat("是因公且不是紧急公务，我没有超标审批。", prompt["session_id"])
        assert "请补充" not in reply["answer"]
        assert "EXC-001" in {item["clause_id"] for item in reply["citations"]}

        prompt = chat("我这笔住宿能报多少？")
        refused = chat("海外出差酒店能报多少？", prompt["session_id"])
        assert refused["refused"] and refused["citations"] == []
        action = chat("帮我提交报销申请", prompt["session_id"])
        assert action["strategy"] == "agent" and "报销单号" in action["answer"]

        process = chat("我只有订单截图，补票也超期了，报销还有什么补救流程？")
        assert "EXC-002" in {item["clause_id"] for item in process["citations"]}
        assert "请补充" not in process["answer"]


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
