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
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'staged.db'}",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
    )
    with TestClient(create_app(settings)) as value:
        yield value


def ask(client, query, session=None):
    response = client.post("/api/v1/chat", json={"message": query, "session_id": session})
    assert response.status_code == 200
    return response.json()


def first_question(response):
    return response["answer"].split("。", 1)[0]


def test_t010_known_facts_do_not_prompt_again(client):
    result = ask(client, "紧急公务买了高铁一等座，前天发生费用，只有普通出差审批，能报吗？")
    assert "2个自然日" in result["answer"] and "仍在" in result["answer"]
    assert "请补充" not in result["answer"]
    assert {"TRN-001", "EXC-001"}.issubset({row["clause_id"] for row in result["citations"]})


def test_seat_questions_are_staged_and_remember_replies(client):
    first = ask(client, "我买的一等座能报吗？")
    assert "公务出行" in first_question(first) and "审批结果" in first_question(first)
    assert "一等座" in first["answer"] and "超出标准" in first["answer"]
    assert "费用发生日期" not in first_question(first)
    second = ask(client, "我没有超标审批。", first["session_id"])
    assert "公务出行" in first_question(second)
    assert "审批结果" not in first_question(second)
    third = ask(client, "是因公出行。", first["session_id"])
    assert "是否属于紧急公务" in first_question(third)
    assert "审批结果" not in first_question(third)
    final = ask(client, "属于紧急公务，昨天发生费用。", first["session_id"])
    assert "请补充" not in final["answer"] and "仍在" in final["answer"]


def test_approved_seat_does_not_request_emergency_or_expense_date(client):
    first = ask(client, "我买的一等座能报吗？")
    result = ask(client, "是因公出行，超标审批已通过。", first["session_id"])
    assert "请补充" not in result["answer"]
    assert "已说明取得超标审批" in result["answer"]


def test_invoice_dates_are_asked_once_and_context_survives_invoice_words(client):
    first = ask(client, "这张发票抬头不对，还赶得上报销吗？")
    assert "实际返程日期" in first_question(first) and "提交日期" in first_question(first)
    assert "更正或重开" in first["answer"] and "不得手工修改" in first["answer"]
    second = ask(client, "实际返程日期：2026-12-01，发票已重开。", first["session_id"])
    assert "提交日期" in first_question(second) and "返程日期" not in first_question(second)
    final = ask(client, "拟提交日期：2026-12-31。", first["session_id"])
    assert not final["answer"].startswith("为核对这笔差旅，请补充")


def test_hotel_only_asks_approval_after_overspend(client):
    first = ask(client, "我这笔住宿费能报多少？")
    assert all(word in first_question(first) for word in ("城市", "金额", "夜数"))
    assert "审批" not in first_question(first)
    result = ask(client, "城市：上海，入住2晚，总金额800元。", first["session_id"])
    assert "可申请800元" in result["answer"] and "请补充" not in result["answer"]


def test_only_missing_submission_date_can_be_a_bare_reply(client):
    first = ask(client, "这张发票抬头不对，2026-12-01返程，还赶得上报销吗？")
    result = ask(client, "2026-12-31。", first["session_id"])
    assert not result["answer"].startswith("为核对这笔差旅，请补充")
