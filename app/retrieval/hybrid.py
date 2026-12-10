"""Hybrid retriever fusing BM25 and dense vectors with RRF."""

from __future__ import annotations

import logging
import re
import time

from app.core.exceptions import RetrievalError
from app.retrieval.bm25 import BM25Retriever
from app.retrieval.cache import RetrievalCache
from app.retrieval.fusion import reciprocal_rank_fusion
from app.retrieval.threshold import ThresholdRoute, prioritize
from app.retrieval.vector import VectorRetriever
from app.schemas.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)


def normalize_travel_query(query: str, *, expand_terms: bool = True) -> str:
    query = re.sub(r"退改签|退票|改签", "退改签", query)
    if not expand_terms:
        return query
    # Preserve the original request; add policy vocabulary only to the search text.
    aliases = (
        (r"发票", "票据"),
        (r"丢了|丢失|遗失", "丢失 重新获取"),
        (r"超期|超时|过期", "逾期 提交期限"),
    )
    additions = [term for pattern, term in aliases if re.search(pattern, query)]
    if (
        re.search(r"提交|递交|上交", query)
        and re.search(r"报销|申请", query)
        and re.search(r"(?:付款|打款)(?!凭证|证明|截图|记录|日期|日|金额)|到账|支付流程", query)
    ):
        additions.append("审批通过 支付流程")
    return " ".join([query, *additions])


class HybridRetriever:
    """BM25 + dense search, fused with RRF.

    Each retriever is allowed to fail independently. If both fail, raise.
    """

    def __init__(
        self,
        bm25: BM25Retriever,
        vector: VectorRetriever,
        *,
        rrf_k: int,
        use_dense: bool = True,
        cache: RetrievalCache | None = None,
        threshold_route: ThresholdRoute | None = None,
    ) -> None:
        self._bm25 = bm25
        self._vector = vector
        self._rrf_k = rrf_k
        self.dense_enabled = use_dense
        self._cache = cache
        self._threshold_route = threshold_route

    async def retrieve(self, query: str, *, top_k: int) -> list[RetrievedChunk]:
        if self._cache is not None:
            cached = await self._cache.get(query, top_k)
            if cached is not None:
                return self._reserve_threshold_slot(query, cached, top_k)
        started = time.perf_counter()
        lexical: list[RetrievedChunk] = []
        dense: list[RetrievedChunk] = []
        lexical_error: Exception | None = None
        dense_error: Exception | None = None
        try:
            lexical = self._bm25.search(query, top_k=top_k)
        except Exception as exc:  # BM25 is in-process; unexpected errors still isolated
            lexical_error = exc
            logger.exception("bm25_failed")
        if self.dense_enabled:
            try:
                dense = await self._vector.search(query, top_k=top_k)
            except Exception as exc:
                dense_error = exc
                logger.exception("vector_search_failed")
        if not lexical and not dense:
            raise RetrievalError("both lexical and dense retrievers failed") from (
                dense_error or lexical_error
            )
        fused = reciprocal_rank_fusion([lexical, dense], k=self._rrf_k)
        elapsed_ms = (time.perf_counter() - started) * 1000
        logger.info(
            "hybrid_retrieval_completed",
            extra={
                "top_k": top_k,
                "lexical": len(lexical),
                "dense": len(dense),
                "fused": len(fused),
                "latency_ms": round(elapsed_ms, 2),
            },
        )
        trimmed = fused[:top_k]
        if self._cache is not None:
            await self._cache.set(query, top_k, trimmed)
        return self._reserve_threshold_slot(query, trimmed, top_k)

    def _reserve_threshold_slot(
        self, query: str, chunks: list[RetrievedChunk], limit: int
    ) -> list[RetrievedChunk]:
        selected = self._threshold_route.match(query) if self._threshold_route else None
        return prioritize(chunks, selected, limit) if selected else chunks

    def expand_clause_references(
        self,
        chunks: list[RetrievedChunk],
        *,
        limit: int = 6,
        max_depth: int = 2,
        preserve_primary: bool = False,
    ) -> list[RetrievedChunk]:
        """Optionally protect reranked primary evidence before following references."""
        pending = [(chunk, 0) for chunk in chunks]
        seen: set[str] = set()
        expanded: list[RetrievedChunk] = []
        while pending and len(expanded) < limit:
            chunk, depth = pending.pop(0)
            if chunk.chunk_id in seen:
                continue
            seen.add(chunk.chunk_id)
            expanded.append(chunk)
            if not chunk.clause_id or depth >= max_depth:
                continue
            references = list(dict.fromkeys(re.findall(r"\b[A-Z]{2,8}-\d{3,6}\b", chunk.content)))
            resolved: list[tuple[RetrievedChunk, int]] = []
            for clause_id in references:
                for referenced in self._bm25.find_clause(
                    clause_id, policy_version=chunk.policy_version
                ):
                    referenced.source = "policy-reference"
                    resolved.append((referenced, depth + 1))
            if preserve_primary:
                pending.extend(resolved)
            else:
                pending[0:0] = resolved
        return expanded
