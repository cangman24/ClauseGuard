"""Keep cross-province redirection grounded in the shipping policy."""

import pytest
from fastapi.testclient import TestClient

from app.config.settings import clear_settings_cache
from app.main import create_app


@pytest.mark.parametrize(
    "question",
    [
        "已经有运单号了还能改到外省吗",
        "快递已经揽收，能改去其他省吗",
    ],
)
def test_cross_province_redirection_explains_the_policy_and_cites_it(monkeypatch, question):
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("MCP_ENABLED", "false")
    clear_settings_cache()
    try:
        with TestClient(create_app()) as client:
            response = client.post(
                "/api/v1/chat", json={"message": question, "user_id": "shipping-policy-test"}
            )
    finally:
        clear_settings_cache()

    assert response.status_code == 200
    body = response.json()
    assert body["strategy"] == "agent"
    assert "不能跨省" in body["answer"]
    assert "同城" in body["answer"]
    assert [(item["title"], item["section"]) for item in body["citations"]] == [
        ("shipping_address", "已揽收"),
    ]
    assert body["trace_id"] == response.headers["x-trace-id"]
