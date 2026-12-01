"""Exercise the original chat graph on both sides of the threshold setting."""

import re

from fastapi.testclient import TestClient

from app.config.settings import clear_settings_cache
from app.main import create_app


def test_coupon_threshold_changes_the_answer_and_citation_only_when_enabled(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    queries = ("NEW10满多少能用", "秒杀能用NEW10吗能不能叠加PLUS运费券")
    runs = {}
    try:
        for enabled in ("false", "true"):
            monkeypatch.setenv("THRESHOLD_ROUTE_ENABLED", enabled)
            clear_settings_cache()
            with TestClient(create_app()) as client:
                payloads = []
                for query in queries:
                    response = client.post(
                        "/api/v1/chat", json={"message": query, "user_id": "threshold-test"}
                    )
                    assert response.status_code == 200
                    assert response.json()["trace_id"] == response.headers["x-trace-id"]
                    payloads.append(response.json())
                runs[enabled] = payloads
    finally:
        clear_settings_cache()

    baseline, control = runs["false"]
    repaired, preserved_control = runs["true"]
    assert not re.search(r"满\s*99\s*减\s*10", baseline["answer"])
    assert re.search(r"满\s*99\s*减\s*10", repaired["answer"])
    assert len(repaired["citations"]) == 1
    assert repaired["citations"][0]["title"] == "coupons"
    assert repaired["citations"][0]["section"] == "新客券 NEW10"
    for field in ("answer", "citations", "intent", "strategy"):
        assert preserved_control[field] == control[field]
