"""Original real-model failures replayed through the normal offline chat API."""

import pytest
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="testing",
        assistant_domain="travel",
        knowledge_dir="data/policies/travel",
        deepseek_api_key="",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'reliability.db'}",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
    )
    with TestClient(create_app(settings)) as value:
        yield value


@pytest.mark.parametrize(
    "query",
    [
        "临时改成线上会议导致退票，退票费能报销吗？",
        "公司取消线下会议，机票退票费能报销吗？",
        "公务安排改变导致改签，改签费可以报销吗？",
        "个人临时更改行程产生的改签费能报销吗？",
    ],
)
def test_refund_and_reschedule_share_the_policy_vocabulary(client, query):
    response = client.post("/api/v1/chat", json={"message": query})
    assert response.status_code == 200
    result = response.json()
    assert "TRN-003" in {item["clause_id"] for item in result["citations"]}
    assert "直属负责人确认" in result["answer"]
    assert "个人原因" in result["answer"]


def test_original_hotel_failure_and_approval_followup(client):
    response = client.post(
        "/api/v1/chat", json={"message": "去上海住了两晚，每晚600元，没有超标审批，可以报销多少？"}
    )
    assert response.status_code == 200
    result = response.json()
    assert "可申请1000元，自付200元" in result["answer"]
    assert {"HOT-001", "HOT-002"}.issubset({item["clause_id"] for item in result["citations"]})
    prompt = client.post(
        "/api/v1/chat", json={"message": "我在上海住宿两晚，共1200元，可以报销多少？"}
    ).json()
    assert "请补充超标审批情况" in prompt["answer"]
    followup = client.post(
        "/api/v1/chat", json={"message": "没有超标审批。", "session_id": prompt["session_id"]}
    ).json()
    assert "可申请1000元，自付200元" in followup["answer"]


@pytest.mark.parametrize(
    "query",
    [
        "我把报销申请提交了，是不是就可以收到付款？",
        "报销申请提交后多久能到账？",
    ],
)
def test_submission_does_not_establish_payment_approval(client, query):
    response = client.post("/api/v1/chat", json={"message": query})
    assert response.status_code == 200
    result = response.json()
    assert result["refused"] is False
    assert any(
        citation["clause_id"] == "EXC-003" and citation["policy_version"] == "2026-12-v1"
        for citation in result["citations"]
    )
    assert "提交申请和审批通过为不同状态" in result["answer"]
    assert "只有审批通过后才能进入支付流程" in result["answer"]


def test_invoice_correction_survives_payment_vocabulary_and_reference_expansion(client):
    response = client.post(
        "/api/v1/chat",
        json={"message": "准备提交报销，付款凭证的发票抬头错了该怎么处理？"},
    )
    assert response.status_code == 200
    result = response.json()
    assert "INV-003" in {item["clause_id"] for item in result["citations"]}
    assert "联系开票方更正或重开" in result["answer"]
    assert "不得手工修改票面内容" in result["answer"]
