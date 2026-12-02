"""Reserve a result for an explicitly requested threshold with a unique heading match."""

import re
from collections import defaultdict

from app.schemas.retrieval import RetrievedChunk

_IDENTIFIER = re.compile(
    r"(?<![A-Za-z0-9_])(?=[A-Za-z0-9_]*[A-Za-z])(?=[A-Za-z0-9_]*[0-9])"
    r"[A-Za-z0-9_]+(?![A-Za-z0-9_])"
)
# Include informal amount questions such as 满多少能用.
_THRESHOLD_INTENT = re.compile(
    r"满\s*(?:多少(?!\s*(?:天|小时|件|次))|几\s*(?:块|元))|使用门槛|起用金额"
)


def _identifiers(text: str) -> set[str]:
    return {match.group().upper() for match in _IDENTIFIER.finditer(text)}


class ThresholdRoute:
    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        by_identifier: dict[str, list[RetrievedChunk]] = defaultdict(list)
        for chunk in chunks:
            for identifier in _identifiers(chunk.section or ""):
                by_identifier[identifier].append(chunk)
        self._by_identifier = dict(by_identifier)

    def match(self, query: str) -> RetrievedChunk | None:
        if not _THRESHOLD_INTENT.search(query):
            return None
        identifiers = _identifiers(query)
        if len(identifiers) != 1:
            return None
        matches = self._by_identifier.get(next(iter(identifiers)), [])
        return matches[0] if len(matches) == 1 else None


def prioritize(
    chunks: list[RetrievedChunk], first: RetrievedChunk, limit: int
) -> list[RetrievedChunk]:
    return [first, *(chunk for chunk in chunks if chunk.chunk_id != first.chunk_id)][:limit]
