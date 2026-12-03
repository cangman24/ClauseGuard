"""Markdown chunking with stable chunk identifiers."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from app.core.enums import DocumentCategory
from app.retrieval.cleaning import normalize_text
from app.schemas.retrieval import RetrievedChunk

_HEADING = re.compile(r"^#{1,3}\s+(.*)$")
CLAUSE_HEADING = re.compile(r"^([A-Z]{3}-\d{3})\s+")
_POLICY_VERSION = re.compile(r"^政策版本[：:]\s*([^\s。]+)", re.MULTILINE)
_DOCUMENT_TITLE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
MAX_CHUNK_CHARS = 500
OVERLAP_CHARS = 60


def stable_chunk_id(document_id: str, chunk_index: int) -> str:
    """IDs are deterministic across ingest runs so citations stay stable."""
    return f"{document_id}_{chunk_index:02d}"


def document_id_from_path(path: Path, *, root: Path | None = None) -> str:
    stem = path.stem.lower().replace(" ", "_")
    # IDs must be independent of the checkout location (Windows, Linux, Docker).
    # Prefer the path relative to the knowledge root; filename is the stable fallback.
    identity_path = path.relative_to(root) if root is not None else Path(path.name)
    identity = identity_path.as_posix().lower()
    digest = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:8]
    return f"{stem}_{digest}"


def chunk_markdown(
    text: str,
    *,
    document_id: str,
    title: str,
    category: DocumentCategory,
    source: str,
    policy_version: str = "v1",
) -> list[RetrievedChunk]:
    sections = _split_sections(text)
    chunks: list[RetrievedChunk] = []
    clause_sections = [s for s in sections if CLAUSE_HEADING.match(s[0])]
    if clause_sections:
        sections = clause_sections
        version_match = _POLICY_VERSION.search(text)
        if version_match:
            policy_version = version_match[1]
        title_match = _DOCUMENT_TITLE.search(text)
        if title_match:
            title = title_match[1].strip()
    seen_clauses: set[str] = set()
    chunk_index = 0
    for section_title, body in sections:
        clause_match = CLAUSE_HEADING.match(section_title)
        clause_id = clause_match[1] if clause_match else None
        if clause_id:
            if clause_id in seen_clauses:
                raise ValueError(f"Duplicate clause ID: {clause_id}")
            seen_clauses.add(clause_id)
        for part_index, piece in enumerate(_window(body, MAX_CHUNK_CHARS, OVERLAP_CHARS)):
            content = normalize_text(piece, join_hard_breaks=True)
            if not content:
                continue
            chunks.append(
                RetrievedChunk(
                    chunk_id=(
                        f"{document_id}_{clause_id}_{policy_version}_{part_index:02d}"
                        if clause_id
                        else stable_chunk_id(document_id, chunk_index)
                    ),
                    clause_id=clause_id,
                    document_id=document_id,
                    title=title,
                    content=content,
                    score=0.0,
                    category=category,
                    section=normalize_text(section_title, join_hard_breaks=False) or section_title,
                    chunk_index=chunk_index,
                    policy_version=policy_version,
                    metadata={"source": source, "parser": "markdown"},
                    source="ingest",
                )
            )
            chunk_index += 1
    return chunks


def _split_sections(text: str) -> list[tuple[str, str]]:
    lines = text.splitlines()
    sections: list[tuple[str, str]] = []
    current_title = "body"
    buffer: list[str] = []
    for line in lines:
        heading = _HEADING.match(line)
        if heading:
            if buffer:
                sections.append((current_title, "\n".join(buffer)))
                buffer = []
            current_title = heading.group(1).strip()
        else:
            buffer.append(line)
    if buffer:
        sections.append((current_title, "\n".join(buffer)))
    return sections or [("body", text)]


def _window(text: str, size: int, overlap: int) -> list[str]:
    cleaned = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(cleaned) <= size:
        return [cleaned] if cleaned else []
    pieces: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(len(cleaned), start + size)
        pieces.append(cleaned[start:end])
        if end == len(cleaned):
            break
        start = max(end - overlap, start + 1)
    return pieces
