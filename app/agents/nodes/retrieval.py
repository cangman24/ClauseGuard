"""Document retrieval node."""

from __future__ import annotations

import time

from app.agents.state import AgentState
from app.config.settings import Settings
from app.core.enums import RetrievalStrategy
from app.retrieval.hybrid import HybridRetriever, normalize_travel_query
from app.retrieval.query_rewrite import QueryRewriter
from app.retrieval.reranker import DocumentReranker
from app.retrieval.self_rag import SelfRAGLoop
from app.schemas.common import LatencyBreakdown
from app.schemas.retrieval import RetrievedChunk


async def retrieval_node(
    state: AgentState,
    *,
    retriever: HybridRetriever,
    reranker: DocumentReranker,
    rewriter: QueryRewriter,
    self_rag: SelfRAGLoop,
    settings: Settings,
) -> dict:
    started = time.perf_counter()
    # Search expansions help recall; reranking and sufficiency must assess the user question.
    original_query = state.get("travel_policy_query") or state["user_query"]
    query = original_query
    if settings.assistant_domain == "travel":
        # The policy uses 退改签 for both refunding and changing a ticket.
        query = normalize_travel_query(query)
    strategy = state.get("strategy")
    top_k = (
        settings.retrieval_top_k_complex
        if strategy == RetrievalStrategy.MULTI
        else settings.retrieval_top_k_simple
    )
    if settings.assistant_domain == "travel":
        top_k = max(top_k, settings.retrieval_top_k_complex)
    if strategy == RetrievalStrategy.MULTI and not state.get("travel_missing_fields"):
        chunks = (
            await self_rag.retrieve(query, top_k=top_k, question=original_query)
            if settings.assistant_domain == "travel"
            else await self_rag.retrieve(query, top_k=top_k)
        )
        rewritten = [query]
    else:
        suggestions = [] if settings.assistant_domain == "travel" else await rewriter.rewrite(query)
        rewritten = list(dict.fromkeys([query, *suggestions]))[:2]
        by_id: dict[str, RetrievedChunk] = {}
        for search_query in rewritten:
            for candidate in await retriever.retrieve(search_query, top_k=top_k):
                by_id.setdefault(candidate.chunk_id, candidate)
        chunks = await reranker.rerank(
            original_query if settings.assistant_domain == "travel" else query,
            list(by_id.values()),
            top_n=settings.rerank_top_n,
        )
    if settings.assistant_domain == "travel":
        chunks = retriever.expand_clause_references(chunks, limit=6)
    latency = state.get("latency") or LatencyBreakdown()
    latency.retrieval_ms = (time.perf_counter() - started) * 1000
    return {"retrieved_chunks": chunks, "rewritten_queries": rewritten, "latency": latency}
