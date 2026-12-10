"""Observed payment and material neighbors; known gaps stay visible as strict xfails."""

import json
import unicodedata
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config.settings import Settings
from app.main import create_app

SUITE = json.loads(
    Path("eval/dataset/submission_neighbors_observed.json").read_text(encoding="utf-8")
)


RESOLVED = {"p05", "p06"}


class KnownCoverageGap(AssertionError):
    """A valid response lacks the known unresolved excerpt or citation."""


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    settings = Settings(
        _env_file=None,
        app_env="testing",
        assistant_domain="travel",
        knowledge_dir="data/policies/travel",
        database_url=f"sqlite+aiosqlite:///{tmp_path_factory.mktemp('context') / 'test.db'}",
        deepseek_api_key="",
        embedding_api_key="",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
    )
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            case,
            id=case["id"],
            marks=pytest.mark.xfail(
                strict=True,
                raises=KnownCoverageGap,
                reason="Known candidate/rerank coverage gap outside this fix",
            )
            if case["id"] in set(SUITE["known_unresolved"]) - RESOLVED
            else (),
        )
        for case in SUITE["cases"]
    ],
)
def test_observed_policy_excerpt_and_indexed_citation(client, case):
    response = client.post("/api/v1/chat", json={"message": case["query"]})
    assert response.status_code == 200
    body = response.json()
    assert not body["refused"] and not body["error_code"] and body["pending_action"] is None
    statement_present = normalized(case["required_statement"]) in normalized(body["answer"])
    indexed = client.app.state.container.retriever._bm25.find_clause(
        case["required_clause"], policy_version=SUITE["policy_version"]
    )
    valid = {(c.document_id, c.chunk_id, c.clause_id, c.policy_version) for c in indexed}
    citation_present = any(
        (c["document_id"], c["chunk_id"], c["clause_id"], c["policy_version"]) in valid
        for c in body["citations"]
    )

    if case["id"] in set(SUITE["known_unresolved"]) - RESOLVED and not (
        statement_present and citation_present
    ):
        raise KnownCoverageGap("Previously observed policy excerpt/citation gap")
    assert statement_present and citation_present


def test_multihop_invoice_correction_uses_original_question(client):
    response = client.post(
        "/api/v1/chat", json={"message": "准备提交报销，付款凭证的发票抬头不对该怎么处理？"}
    )
    body = response.json()
    assert response.status_code == 200 and body["strategy"] == "multi"
    assert not body["refused"]
    assert "更正或重开" in body["answer"]
    assert any(c["clause_id"] == "INV-003" for c in body["citations"])


@pytest.mark.parametrize(
    "case",
    json.loads(Path("eval/dataset/p05_validation_20261210.json").read_text(encoding="utf-8"))[
        "cases"
    ],
    ids=lambda c: c["id"],
)
def test_p05_observed_validation_regression(client, case):
    response = client.post("/api/v1/chat", json={"message": case["query"]})
    body = response.json()
    assert (
        response.status_code == 200
        and not body["refused"]
        and not body["error_code"]
        and body["pending_action"] is None
    )
    assert normalized(case["required_statement"]) in normalized(body["answer"])
    indexed = client.app.state.container.retriever._bm25.find_clause(
        case["required_clause"], policy_version="2026-12-v1"
    )
    valid = {(c.document_id, c.chunk_id, c.clause_id, c.policy_version) for c in indexed}
    assert any(
        (c["document_id"], c["chunk_id"], c["clause_id"], c["policy_version"]) in valid
        for c in body["citations"]
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            case,
            id=case["id"],
            marks=pytest.mark.xfail(
                strict=True,
                raises=KnownCoverageGap,
                reason="Observed first-validation coverage gap",
            )
            if case["id"] in {"s02", "s03"}
            else (),
        )
        for case in json.loads(
            Path("eval/dataset/p06_section_validation_20261210.json").read_text(encoding="utf-8")
        )["cases"]
    ],
)
def test_p06_first_validation_observed_regression(client, case):
    response = client.post("/api/v1/chat", json={"message": case["query"]})
    body = response.json()
    assert (
        response.status_code == 200
        and not body["refused"]
        and not body["error_code"]
        and body["pending_action"] is None
    )
    indexed = client.app.state.container.retriever._bm25.find_clause(
        case["required_clause"], policy_version="2026-12-v1"
    )
    valid = {(c.document_id, c.chunk_id, c.clause_id, c.policy_version) for c in indexed}
    ok = normalized(case["required_statement"]) in normalized(body["answer"]) and any(
        (c["document_id"], c["chunk_id"], c["clause_id"], c["policy_version"]) in valid
        for c in body["citations"]
    )
    if case["id"] in {"s02", "s03"} and not ok:
        raise KnownCoverageGap("Observed status or accommodation materials gap")
    assert ok
