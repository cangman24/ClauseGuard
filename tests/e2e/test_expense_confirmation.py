"""Persisted proposals, trusted ownership and business submission idempotency."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config.settings import Settings
from app.core.time import utcnow
from app.main import create_app
from app.repositories.db import create_engine, create_session_factory, init_schema
from app.repositories.models import AuditLogRow, TravelExpenseRow, TravelProposalRow


@pytest.fixture
def config(tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="testing",
        assistant_domain="travel",
        knowledge_dir="data/policies/travel",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'business.db'}",
        deepseek_api_key="",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
        travel_api_users={"alice": "alice-test-token", "bob": "bob-test-token"},
    )

    async def seed():
        engine = create_engine(settings)
        await init_schema(engine)
        try:
            async with create_session_factory(engine).begin() as db:
                for expense_id, user_id in (("EXP10001", "alice"), ("EXP10002", "bob")):
                    db.add(
                        TravelExpenseRow(
                            expense_id=expense_id,
                            user_id=user_id,
                            city="上海",
                            nights=2,
                            amount_cents=100000,
                            return_date="2026-12-01",
                            invoice_ready=True,
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(seed())
    return settings


def chat(client, message, user="alice", **extra):
    return client.post(
        "/api/v1/chat",
        headers={"Authorization": f"Bearer {user}-test-token"},
        json={"message": message, **extra},
    )


def inspect_db(config, *, action_id=None, change=None):
    async def inspect():
        engine = create_engine(config)
        try:
            async with create_session_factory(engine).begin() as db:
                if action_id and change:
                    proposal = await db.get(TravelProposalRow, action_id)
                    if change == "expire":
                        proposal.expires_at = utcnow() - timedelta(seconds=1)
                    if change == "amount":
                        expense = await db.get(TravelExpenseRow, "EXP10001")
                        expense.amount_cents += 100
                count = await db.scalar(
                    select(func.count())
                    .select_from(AuditLogRow)
                    .where(AuditLogRow.action == "submit_expense")
                )
                expense = await db.get(TravelExpenseRow, "EXP10001")
                return count, expense.status
        finally:
            await engine.dispose()

    return asyncio.run(inspect())


def test_proposal_survives_restart_and_deduplicates_business_key(config):
    with TestClient(create_app(config)) as client:
        first = chat(client, "帮我提交报销申请 EXP10001").json()
        second = chat(client, "帮我提交报销申请 EXP10001").json()
        assert first["pending_action"]["arguments"] == {"expense_id": "EXP10001"}
        assert "1000.00" in first["pending_action"]["summary"]
        assert inspect_db(config) == (0, "draft")

    with TestClient(create_app(config)) as client:
        for proposal in (first, first, second):
            result = chat(
                client,
                "确认执行",
                session_id=proposal["session_id"],
                confirm_action_id=proposal["pending_action"]["action_id"],
            )
            assert result.status_code == 200
            assert result.json()["pending_action"] is None
            assert "已提交" in result.json()["answer"]
        assert inspect_db(config) == (1, "submitted")
        assert "待审核" in chat(client, "查询报销单 EXP10001 状态").json()["answer"]


def test_identity_session_and_expiry_checks(config, monkeypatch):
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(AppStatus, "should_exit_event", None)
    with TestClient(create_app(config)) as client:
        assert client.post("/api/v1/chat", json={"message": "你好"}).status_code == 401
        assert chat(client, "查询报销单 EXP10002 状态", user_id="bob").status_code == 400
        pending = chat(client, "提交报销申请 EXP10001").json()
        action_id = pending["pending_action"]["action_id"]
        assert (
            chat(
                client,
                "确认执行",
                user="bob",
                user_id="alice",
                session_id=pending["session_id"],
                confirm_action_id=action_id,
            ).status_code
            == 401
        )
        assert (
            chat(
                client, "确认执行", session_id="wrong-session", confirm_action_id=action_id
            ).status_code
            == 400
        )
        inspect_db(config, action_id=action_id, change="expire")
        result = chat(
            client, "确认执行", session_id=pending["session_id"], confirm_action_id=action_id
        )
        assert result.status_code == 400
        stream = client.post(
            "/api/v1/chat/stream",
            headers={"Authorization": "Bearer alice-test-token"},
            json={
                "message": "确认执行",
                "session_id": pending["session_id"],
                "confirm_action_id": action_id,
            },
        )
        events = [
            json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")
        ]
        answer = next(e["data"] for e in events if e.get("event") == "answer")
        assert answer["error_code"] and "过期" in answer["answer"]
        assert inspect_db(config) == (0, "draft")


def test_changed_snapshot_requires_new_proposal(config):
    with TestClient(create_app(config)) as client:
        pending = chat(client, "提交报销申请 EXP10001").json()
        action_id = pending["pending_action"]["action_id"]
        inspect_db(config, action_id=action_id, change="amount")
        result = chat(
            client, "确认执行", session_id=pending["session_id"], confirm_action_id=action_id
        )
        assert result.status_code == 400
        assert "草稿已变更" in result.json()["message"]
        assert inspect_db(config) == (0, "draft")


def test_concurrent_confirmations_submit_once(config):
    with TestClient(create_app(config)) as client:
        proposals = [chat(client, "提交报销申请 EXP10001").json() for _ in range(2)]

        def confirm(i):
            pending = proposals[i % 2]
            return chat(
                client,
                "确认执行",
                session_id=pending["session_id"],
                confirm_action_id=pending["pending_action"]["action_id"],
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(confirm, range(4)))
        assert all(r.status_code == 200 and "已提交" in r.json()["answer"] for r in responses)
        assert inspect_db(config) == (1, "submitted")


def test_production_has_no_implicit_demo_identity(config):
    config.app_env = "production"
    config.travel_api_users = {}
    with TestClient(create_app(config)) as client:
        assert (
            client.post("/api/v1/chat", json={"message": "提交报销申请 EXP10001"}).status_code
            == 401
        )


def test_cancelled_proposal_cannot_be_confirmed(config):
    with TestClient(create_app(config)) as client:
        pending = chat(client, "提交报销申请 EXP10001").json()
        action_id = pending["pending_action"]["action_id"]
        cancelled = chat(
            client, "取消提交", session_id=pending["session_id"], cancel_action_id=action_id
        )
        assert cancelled.status_code == 200
        assert "已取消" in cancelled.json()["answer"]
        assert (
            chat(
                client, "确认执行", session_id=pending["session_id"], confirm_action_id=action_id
            ).status_code
            == 400
        )
        assert inspect_db(config) == (0, "draft")


def test_failed_turn_rolls_back_submission_and_can_retry(config, monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("simulated persistence failure")

    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        pending = chat(client, "提交报销申请 EXP10001").json()
        service = client.app.state.container.chat_service
        original = service._persist
        monkeypatch.setattr(service, "_persist", fail)
        failed = chat(
            client,
            "确认执行",
            session_id=pending["session_id"],
            confirm_action_id=pending["pending_action"]["action_id"],
        )
        assert failed.status_code == 500
        assert inspect_db(config) == (0, "draft")
        monkeypatch.setattr(service, "_persist", original)
        retry = chat(
            client,
            "确认执行",
            session_id=pending["session_id"],
            confirm_action_id=pending["pending_action"]["action_id"],
        )
        assert retry.status_code == 200
        assert inspect_db(config) == (1, "submitted")
