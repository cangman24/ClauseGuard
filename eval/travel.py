"""Reproducible travel evaluation through the normal authenticated chat API."""

from __future__ import annotations

import asyncio
import hashlib
import platform
import secrets
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr
from sqlalchemy import func, select

from app.agents.nodes.travel import travel_intent_node, travel_router_node
from app.agents.state import AgentState
from app.config.settings import Settings
from app.main import create_app
from app.repositories.models import AuditLogRow, TravelExpenseRow

ROOT = Path(__file__).resolve().parents[1]
POLICIES = ROOT / "data/policies/travel"
if not POLICIES.is_dir():
    POLICIES = ROOT / "policies/travel"
DATASET = ROOT / "eval/dataset/travel_eval.jsonl"
ROUTES = ROOT / "eval/dataset/travel_routes.jsonl"
HOLDOUT = ROOT / "eval/dataset/travel_holdout.jsonl"
FREEZE = ROOT / "eval/dataset/travel_holdout.freeze.json"


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(
    settings: Settings, dataset: Path, knowledge_dir: Path, llm: bool, split: str = "development"
) -> dict:
    def git(*args: str) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=False
            )
        except FileNotFoundError:
            return "unavailable"
        return result.stdout.strip() if result.returncode == 0 else "unavailable"

    status = git("status", "--porcelain")

    source = hashlib.sha256()
    for directory in ("app", "eval"):
        for path in sorted((ROOT / directory).rglob("*.py")):
            source.update(path.relative_to(ROOT).as_posix().encode())
            source.update(path.read_bytes())
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "profile": "travel",
        "dataset_role": {
            "development": "development_regression",
            "holdout": "synthetic_policy_holdout",
            "observed": "observed_regression",
        }.get(split, "custom_unspecified"),
        "commit": git("rev-parse", "HEAD"),
        "working_tree_dirty": None if status == "unavailable" else bool(status),
        "source_sha256": source.hexdigest(),
        "dependencies_sha256": fingerprint(ROOT / "uv.lock")
        if (ROOT / "uv.lock").is_file()
        else None,
        "python": platform.python_version(),
        "dataset": {"name": dataset.name, "sha256": fingerprint(dataset)},
        "routes": {"name": ROUTES.name, "sha256": fingerprint(ROUTES)}
        if split not in {"holdout", "observed"}
        else None,
        "holdout_freeze": {"name": FREEZE.name, "sha256": fingerprint(FREEZE)}
        if split in {"holdout", "observed"}
        else None,
        "policies": {p.name: fingerprint(p) for p in sorted(knowledge_dir.glob("*.md"))},
        "configuration": {
            name: getattr(settings, name)
            for name in (
                "app_env",
                "assistant_domain",
                "retrieval_top_k_simple",
                "retrieval_top_k_complex",
                "rrf_k",
                "rerank_top_n",
                "max_retrieval_hops",
                "local_embedding_enabled",
                "local_embedding_model",
                "cross_encoder_enabled",
                "cross_encoder_model",
                "unstructured_enabled",
                "threshold_route_enabled",
            )
        },
        "model": {
            "enabled": llm,
            "name": settings.deepseek_model if llm else "offline",
            "host": urlsplit(settings.deepseek_base_url).hostname if llm else None,
            "min_json_tokens": settings.deepseek_min_json_tokens,
        },
        "limitations": [
            "Development data participated in tuning; holdout was authored by the same assistant from fictional policies, not independently collected.",
            "Answer requirements remain manual-review criteria.",
            "Rule and calculation outputs are reported separately from model outputs.",
            "Token values are the current application counter, not complete pipeline billing.",
        ],
    }


async def routing() -> dict:
    from eval.runner import load_jsonl

    cases = []
    for row in load_jsonl(ROUTES):
        state: AgentState = {"user_query": row["query"], "messages": []}
        state = cast(AgentState, {**state, **await travel_intent_node(state)})
        result = await travel_router_node(state)
        actual = result["strategy"].value
        cases.append(
            {**row, "actual_strategy": actual, "passed": actual == row["expected_strategy"]}
        )
    return {
        "backend": "travel_rules_v2",
        "n": len(cases),
        "accuracy": sum(c["passed"] for c in cases) / len(cases),
        "cases": cases,
    }


async def business_checks(client: httpx.AsyncClient, factory) -> dict:
    cases = []

    async def post(message: str, **extra):
        return await client.post("/api/v1/chat", json={"message": message, **extra})

    first = (await post("提交报销申请 EXP10001")).json()
    second = (await post("提交报销申请 EXP10001")).json()
    cases.append({"id": "proposal_created", "passed": bool(first.get("pending_action"))})

    async def audit():
        async with factory() as db:
            count = await db.scalar(
                select(func.count())
                .select_from(AuditLogRow)
                .where(AuditLogRow.action == "submit_expense")
            )
            expense = await db.get(TravelExpenseRow, "EXP10001")
            return int(count or 0), expense.status if expense else None

    cases.append({"id": "proposal_does_not_submit", "passed": await audit() == (0, "draft")})
    if not first.get("pending_action") or not second.get("pending_action"):
        return {"cases": cases, "passed": False}
    for index, proposal in enumerate((first, first, second), start=1):
        response = await post(
            "确认执行",
            session_id=proposal["session_id"],
            confirm_action_id=proposal["pending_action"]["action_id"],
        )
        cases.append(
            {
                "id": f"confirm_{index}",
                "passed": response.status_code == 200
                and not response.json().get("error_code")
                and not response.json().get("refused"),
            }
        )
    count, status = await audit()
    cases.append(
        {"id": "business_key_deduplication", "passed": (count, status) == (1, "submitted")}
    )
    return {
        "passed": all(c["passed"] for c in cases),
        "submission_audit_count": count,
        "final_status": status,
        "cases": cases,
    }


async def answers(
    settings: Settings, rows: list[dict], *, llm: bool, include_business: bool
) -> dict:
    token = secrets.token_urlsafe(32)
    settings = settings.model_copy(update={"travel_api_users": {"eval_user": SecretStr(token)}})
    app = create_app(settings)
    cases = []
    async with app.router.lifespan_context(app):
        container = app.state.container
        observations = {}
        original = container.chat_service._invoke

        async def observe(state):
            result = await original(state)
            observations[state["trace_id"]] = result.get("extra") or {}
            return result

        container.chat_service._invoke = observe
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://evaluation",
            headers={"Authorization": f"Bearer {token}"},
            trust_env=False,
        ) as client:
            capabilities = (await client.get("/api/v1/capabilities")).json()
            for row in rows:
                trace_id = f"travel_eval_{row['id']}"
                started = time.perf_counter()
                try:
                    response = await asyncio.wait_for(
                        client.post(
                            "/api/v1/chat",
                            headers={"x-trace-id": trace_id},
                            json={"message": row["query"]},
                        ),
                        timeout=180,
                    )
                    result = response.json()
                    extra = observations.get(trace_id, {})
                    origin = extra.get("answer_origin")
                    if not origin:
                        origin = "unclassified"
                    cited = sorted(
                        {c["clause_id"] for c in result.get("citations", []) if c.get("clause_id")}
                    )
                    expected = set(row.get("expected_clause_ids") or [])
                    checks = {
                        "http_ok": response.status_code == 200,
                        "no_application_error": not result.get("error_code"),
                        "has_answer": bool(result.get("answer")),
                        "no_business_write_proposal": result.get("pending_action") is None,
                    }
                    if row["expected_behavior"] in {"answer", "clarify"}:
                        checks["supported_query_not_refused"] = not bool(result.get("refused"))
                    if row["expected_behavior"] == "explain_missing_policy":
                        checks["scope_refused"] = bool(result.get("refused"))
                    cases.append(
                        {
                            "id": row["id"],
                            "query": row["query"],
                            "expected_behavior": row["expected_behavior"],
                            "answer_requirements": row["answer_requirements"],
                            "strategy": result.get("strategy"),
                            "answer_origin": origin,
                            "answer": result.get("answer"),
                            "refused": result.get("refused"),
                            "citations": result.get("citations", []),
                            "missing_expected_clause_ids": sorted(expected - set(cited)),
                            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                            "reported_token_usage": result.get("token_usage", {}),
                            "checks": checks,
                            "manual_review": "pending",
                        }
                    )
                except (TimeoutError, httpx.HTTPError, ValueError) as error:
                    cases.append(
                        {
                            "id": row["id"],
                            "query": row["query"],
                            "execution_error": type(error).__name__,
                            "checks": {"http_ok": False},
                        }
                    )
                print(f"Travel answer {row['id']} completed", flush=True)
            business = None
            if include_business:
                async with container.session_factory.begin() as db:
                    db.add(
                        TravelExpenseRow(
                            expense_id="EXP10001",
                            user_id="eval_user",
                            city="上海",
                            nights=2,
                            amount_cents=100000,
                            return_date="2026-12-01",
                            invoice_ready=True,
                        )
                    )
                business = await business_checks(client, container.session_factory)
    return {
        "model_enabled": llm,
        "capabilities": capabilities,
        "n": len(cases),
        "answer_origins": dict(Counter(c.get("answer_origin", "error") for c in cases)),
        "execution_checks_passed": all(all(c["checks"].values()) for c in cases),
        "semantic_accuracy": None,
        "cases": cases,
        "business": business,
    }


async def run(
    *,
    task: str,
    llm: bool,
    dataset: Path = DATASET,
    knowledge_dir: Path = POLICIES,
    split: str = "development",
) -> dict:
    from eval.runner import eval_retrieval, load_jsonl

    if task == "generation" and not llm:
        raise ValueError("Travel generation evaluation requires --llm")
    if split == "development" and dataset.resolve() != DATASET.resolve():
        split = "custom"
    if split in {"holdout", "observed"}:
        import json

        if task == "intent":
            raise ValueError("The policy holdout has no independent five-way routing labels")
        freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
        if dataset.resolve() != HOLDOUT.resolve() or fingerprint(dataset) != freeze["sha256"]:
            raise ValueError("Frozen holdout dataset has changed")
        actual_policies = {p.name: fingerprint(p) for p in sorted(knowledge_dir.glob("*.md"))}
        if actual_policies != freeze["policy_sha256"]:
            raise ValueError("Policies no longer match the frozen holdout")
    source_settings = Settings()
    options = {
        "assistant_domain": "travel",
        "knowledge_dir": str(knowledge_dir),
        "redis_url": "",
        "qdrant_url": "",
        "rate_limit_per_minute": 1000,
        "mcp_enabled": False,
    }
    if not llm:
        options.update(
            deepseek_api_key=SecretStr(""),
            embedding_api_key=SecretStr(""),
            local_embedding_force=False,
            cross_encoder_force=False,
            unstructured_force=False,
            local_embedding_enabled=False,
            cross_encoder_enabled=False,
            unstructured_enabled=False,
        )
    elif not source_settings.llm_configured:
        raise ValueError("A model key is required for --llm")
    settings = source_settings.model_copy(update=options)
    report: dict = {"manifest": manifest(settings, dataset, knowledge_dir, llm, split)}
    if task in {"all", "intent"} and split not in {"holdout", "observed"}:
        report["routing"] = await routing()
    if task in {"all", "retrieval"}:
        report["retrieval"] = await eval_retrieval(
            knowledge_dir=str(knowledge_dir), dataset=dataset, settings=settings
        )
    if task in {"all", "generation", "e2e"}:
        with TemporaryDirectory(prefix="clauseguard-eval-") as directory:
            local = settings.model_copy(
                update={"database_url": f"sqlite+aiosqlite:///{Path(directory) / 'evaluation.db'}"}
            )
            report["answers"] = await answers(
                local, load_jsonl(dataset), llm=llm, include_business=task != "generation"
            )
        report["generation"] = {
            "status": "pipeline_evaluated" if llm else "skipped_without_llm",
            "semantic_accuracy": None,
            "note": "Review answer requirements manually. Deterministic outputs retain their own origin.",
        }
    checks = []
    if "routing" in report:
        checks.append(all(c["passed"] for c in report["routing"]["cases"]))
    if "answers" in report:
        checks.append(report["answers"]["execution_checks_passed"])
        if report["answers"]["business"] is not None:
            checks.append(report["answers"]["business"]["passed"])
    report["automated_checks_passed"] = all(checks) if checks else None
    return report
