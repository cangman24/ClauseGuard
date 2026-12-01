"""Document reranking over fused retrieval results."""

from __future__ import annotations

from app.providers.base import RerankProvider
from app.retrieval.threshold import ThresholdRoute, prioritize
from app.schemas.retrieval import RetrievedChunk


class DocumentReranker:
    def __init__(
        self, provider: RerankProvider, *, threshold_route: ThresholdRoute | None = None
    ) -> None:
        self._provider = provider
        self._threshold_route = threshold_route

    async def rerank(
        self,
        query: str,
        chunks: list[RetrievedChunk],
        *,
        top_n: int,
    ) -> list[RetrievedChunk]:
        if not chunks:
            return []
        documents = [chunk.content for chunk in chunks]
        ranked = await self._provider.rerank(query, documents, top_n=min(top_n, len(chunks)))
        results: list[RetrievedChunk] = []
        for new_rank, (original_index, score) in enumerate(ranked, start=1):
            chunk = chunks[original_index].model_copy(deep=True)
            chunk.score = score
            chunk.rank = new_rank
            chunk.source = "rerank"
            results.append(chunk)
        selected = self._threshold_route.match(query) if self._threshold_route else None
        if selected:
            candidate = next(
                (chunk for chunk in chunks if chunk.chunk_id == selected.chunk_id), None
            )
            if candidate is not None:
                prioritized = next(
                    (chunk for chunk in results if chunk.chunk_id == selected.chunk_id), candidate
                )
                ordered = prioritize(results, prioritized, top_n)
                return [
                    chunk.model_copy(
                        update={
                            "rank": rank,
                            "source": "threshold_heading"
                            if chunk.chunk_id == selected.chunk_id
                            else "rerank",
                        }
                    )
                    for rank, chunk in enumerate(ordered, start=1)
                ]
        return results
