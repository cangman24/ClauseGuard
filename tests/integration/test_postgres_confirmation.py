"""Real HTTP workers sharing a dedicated PostgreSQL verification database."""

import asyncio
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

URL = os.environ.get("TEST_POSTGRES_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="run python -m scripts.verify_postgres")


def sql(statement, **params):
    async def execute():
        engine = create_async_engine(URL)
        try:
            async with engine.begin() as db:
                result = await db.execute(text(statement), params)
                return result.scalar() if result.returns_rows else None
        finally:
            await engine.dispose()

    return asyncio.run(execute())


@pytest.fixture(scope="module")
def workers():
    assert (
        URL.rsplit("/", 1)[-1] == "clauseguard_verify"
    ), "dedicated verification database required"
    env = dict(
        os.environ,
        DATABASE_URL=URL,
        APP_ENV="production",
        ASSISTANT_DOMAIN="travel",
        KNOWLEDGE_DIR="data/policies/travel",
        TRAVEL_API_USERS='{"alice":"verify-alice","bob":"verify-bob"}',
        DEEPSEEK_API_KEY="",
        EMBEDDING_API_KEY="",
        LOCAL_EMBEDDING_ENABLED="false",
        CROSS_ENCODER_ENABLED="false",
        UNSTRUCTURED_ENABLED="false",
        REDIS_URL="",
        QDRANT_URL="",
        MCP_ENABLED="false",
        RATE_LIMIT_PER_MINUTE="10000",
    )
    for revision in ("head", "base", "head"):
        command = "downgrade" if revision == "base" else "upgrade"
        result = subprocess.run(
            [sys.executable, "-m", "alembic", command, revision],
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
    assert sql("select version_num from alembic_version") == "0003"
    processes = []
    endpoints = []

    def start(port):
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.asgi:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def ready(endpoint):
        for _ in range(80):
            try:
                if (
                    httpx.get(endpoint + "/api/v1/health", timeout=0.5, trust_env=False).status_code
                    == 200
                ):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        raise AssertionError("worker startup timeout")

    try:
        for _ in range(2):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            processes.append(start(port))
            endpoints.append(f"http://127.0.0.1:{port}")
            ready(endpoints[-1])

        def restart():
            processes[0].terminate()
            processes[0].wait(timeout=10)
            processes[0] = start(int(endpoints[0].rsplit(":", 1)[1]))
            ready(endpoints[0])

        yield endpoints, restart
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def post(endpoint, message="确认执行", user="alice", **fields):
    return httpx.post(
        endpoint + "/api/v1/chat",
        json={"message": message, **fields},
        headers={"Authorization": "Bearer verify-" + user},
        trust_env=False,
        timeout=20,
    )


def seed(expense):
    sql(
        "INSERT INTO travel_expenses (expense_id,user_id,city,nights,amount_cents,return_date,invoice_ready,status,version) VALUES (:id,'alice','上海',2,100000,'2026-12-01',true,'draft',1)",
        id=expense,
    )


def proposal(endpoint, expense):
    response = post(endpoint, "提交报销申请 " + expense)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["pending_action"]
    return dict(
        session_id=data["session_id"], confirm_action_id=data["pending_action"]["action_id"]
    )


def submitted(expense, expected=1):
    assert (
        sql(
            "SELECT count(*) FROM audit_logs WHERE action='submit_expense' AND payload::jsonb->>'expense_id'=:id",
            id=expense,
        )
        == expected
    )
    assert sql("SELECT status FROM travel_expenses WHERE expense_id=:id", id=expense) == (
        "submitted" if expected else "draft"
    )


def test_cross_worker_and_restart(workers):
    endpoints, restart = workers
    seed("EXP81001")
    p = proposal(endpoints[0], "EXP81001")
    submitted("EXP81001", 0)
    restart()
    assert post(endpoints[1], **p).status_code == 200
    submitted("EXP81001")
    assert post(endpoints[0], **p).status_code == 200
    submitted("EXP81001")


def test_parallel_proposals_submit_once(workers):
    endpoints, _ = workers
    for index in range(5):
        expense = f"EXP82{index:03d}"
        seed(expense)
        p = [proposal(endpoint, expense) for endpoint in endpoints]
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(
                pool.map(lambda i, p=p: post(endpoints[i % 2], **p[(i // 2) % 2]), range(8))
            )
        assert all(r.status_code == 200 and not r.json()["refused"] for r in responses)
        submitted(expense)
        assert sql("SELECT version FROM travel_expenses WHERE expense_id=:id", id=expense) == 2


def test_permissions_expiry_cancel_and_snapshot(workers):
    endpoints, _ = workers
    for index, kind in enumerate(("owner", "session", "expiry", "cancel", "snapshot")):
        expense = f"EXP8300{index}"
        seed(expense)
        p = proposal(endpoints[0], expense)
        if kind == "owner":
            response = post(endpoints[1], user="bob", **p)
        elif kind == "session":
            response = post(endpoints[1], confirm_action_id=p["confirm_action_id"])
        else:
            if kind == "expiry":
                sql(
                    "UPDATE travel_proposals SET expires_at=now()-interval '1 minute' WHERE action_id=:id",
                    id=p["confirm_action_id"],
                )
            elif kind == "cancel":
                response = post(
                    endpoints[1],
                    session_id=p["session_id"],
                    cancel_action_id=p["confirm_action_id"],
                )
                assert response.status_code == 200
            else:
                sql(
                    "UPDATE travel_expenses SET amount_cents=120000,version=version+1 WHERE expense_id=:id",
                    id=expense,
                )
            response = post(endpoints[1], **p)
        assert response.status_code >= 400 or response.json().get("refused")
        submitted(expense, 0)


def test_audit_failure_rolls_back_entire_submission(workers):
    endpoints, _ = workers
    expense = "EXP84001"
    seed(expense)
    p = proposal(endpoints[0], expense)
    sql(
        "CREATE FUNCTION verify_reject_audit() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'verification injected failure'; END $$"
    )
    sql(
        "CREATE TRIGGER verify_reject_audit BEFORE INSERT ON audit_logs FOR EACH ROW EXECUTE FUNCTION verify_reject_audit()"
    )
    try:
        assert post(endpoints[1], **p).status_code == 502
        submitted(expense, 0)
        assert (
            sql(
                "SELECT status FROM travel_proposals WHERE action_id=:id", id=p["confirm_action_id"]
            )
            == "pending"
        )
    finally:
        sql("DROP TRIGGER verify_reject_audit ON audit_logs")
        sql("DROP FUNCTION verify_reject_audit()")
    assert post(endpoints[0], **p).status_code == 200
    submitted(expense)
