"""Clause ingestion, stable identities, and API citation regression checks."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.nodes.generate import generate_node
from app.config.settings import Settings
from app.core.enums import DocumentCategory, RetrievalStrategy
from app.main import create_app
from app.providers.fake import OfflineLLMProvider
from app.retrieval.chunking import chunk_markdown
from app.retrieval.unstructured_parser import parse_path
from app.schemas.retrieval import Citation, RetrievedChunk


def split(text):
    return chunk_markdown(
        text,
        document_id="travel",
        title="fallback",
        category=DocumentCategory.FAQ,
        source="policy.md",
    )


def test_clause_identity_survives_reordering_and_changes_with_version():
    header = "# Policy\n政策版本：2026-12-v1\n"
    first = "## TRN-001 Seats\nSecond class only.\n"
    second = "## TRN-002 Receipts\nValid receipts required.\n"
    original = split(header + first + second)
    reordered = split(header + second + first)
    assert {c.clause_id: c.chunk_id for c in original} == {
        c.clause_id: c.chunk_id for c in reordered
    }
    assert len(original) == 2
    assert all(c.title == "Policy" and c.policy_version == "2026-12-v1" for c in original)
    revised = split((header + first).replace("2026-12-v1", "2026-12-v2"))
    assert revised[0].chunk_id != original[0].chunk_id
    with pytest.raises(ValueError, match="Duplicate clause"):
        split(header + first + first)


def test_explicit_markdown_clauses_keep_metadata_with_optional_parser_enabled(tmp_path):
    path = tmp_path / "policy.md"
    path.write_text(
        "# Policy\n政策版本：2026-12-v1\n## TRN-001 Seats\nSecond class.", encoding="utf-8"
    )
    chunks = parse_path(
        path,
        document_id="doc",
        title="file",
        category=DocumentCategory.FAQ,
        settings=Settings(_env_file=None, unstructured_force=True),
        partition_fn=lambda _: [],
    )
    assert len(chunks) == 1
    assert chunks[0].clause_id == "TRN-001"
    assert chunks[0].policy_version == "2026-12-v1"


@pytest.mark.asyncio
async def test_clause_fields_reach_normal_answer_citations():
    chunk = split("# Policy\n政策版本：2026-12-v1\n## TRN-001 Seats\nSecond class.")[0]
    result = await generate_node(
        {"user_query": "Seats?", "strategy": RetrievalStrategy.SINGLE, "retrieved_chunks": [chunk]},
        OfflineLLMProvider(),
    )
    citation = result["citations"][0]
    assert citation.clause_id == "TRN-001"
    assert citation.policy_version == "2026-12-v1"
    legacy = Citation(document_id="old", chunk_id="old_00", title="Old")
    assert legacy.clause_id is None and legacy.policy_version is None
    assert RetrievedChunk.model_validate(chunk.model_dump()).clause_id == "TRN-001"


def test_travel_retrieval_api_and_admin_permission(tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="testing",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'api.db'}",
        knowledge_dir=str(Path("data/policies/travel")),
        deepseek_api_key="",
        local_embedding_enabled=False,
        cross_encoder_enabled=False,
        unstructured_enabled=False,
        redis_url="",
        qdrant_url="",
        admin_api_token="test-admin",
    )
    with TestClient(create_app(settings)) as client:
        assert (
            client.post("/api/v1/admin/retrieve", json={"query": "高铁二等座"}).status_code == 401
        )
        response = client.post(
            "/api/v1/admin/retrieve",
            headers={"x-admin-token": "test-admin"},
            json={"query": "TRN-001 高铁二等座", "top_k": 5},
        )
        assert response.status_code == 200
        chunks = response.json()
        assert any(c["clause_id"] == "TRN-001" for c in chunks)
        assert all(c["policy_version"] == "2026-12-v1" for c in chunks)


def test_identical_clause_text_keeps_distinct_policy_versions():
    from app.retrieval.cleaning import dedupe_chunks

    first = split("# Policy\n政策版本：v1\n## TRN-001 Seats\nSecond class.")[0]
    revised = first.model_copy(update={"policy_version": "v2", "chunk_id": "revised"})
    assert len(dedupe_chunks([first, revised])) == 2


def test_qdrant_roundtrip_preserves_clause_fields():
    from types import SimpleNamespace

    from app.retrieval.vector import QdrantVectorStore, VectorRecord

    chunk = split("# Policy\n政策版本：v1\n## TRN-001 Seats\nSecond class.")[0]

    class Client:
        def get_collections(self):
            return SimpleNamespace(collections=[SimpleNamespace(name="travel")])

        def upsert(self, *, collection_name, points):
            self.points = points

        def search(self, **kwargs):
            return [
                SimpleNamespace(payload=self.points[0].payload, id=self.points[0].id, score=1.0)
            ]

    store = QdrantVectorStore("http://unused", "travel", 2)
    store._client = Client()
    store.upsert([VectorRecord(chunk=chunk, embedding=[1.0, 0.0])])
    hit = store.search([1.0, 0.0], top_k=1)[0]
    assert hit.clause_id == chunk.clause_id
    assert hit.policy_version == chunk.policy_version
