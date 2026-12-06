"""Self-RAG faithfulness check and answer self-correction."""

from __future__ import annotations

from app.agents.nodes.generate import (
    AnswerPayload,
    _answer_citations,
    _extractive_fallback,
    _offline_answer,
)
from app.agents.state import AgentState
from app.agents.travel_safety import evidence_refusal, policy_evidence_issue
from app.core.enums import RetrievalStrategy
from app.core.exceptions import LLMOutputError, LLMProviderError
from app.guardrails.hallucination import FaithfulnessChecker, FaithfulnessResult
from app.observability.metrics import HALLUCINATION_FLAGS
from app.prompts.faithfulness import SELF_CORRECT_SYSTEM, SELF_CORRECT_USER
from app.providers.base import LLMProvider
from app.providers.fake import OfflineLLMProvider
from app.providers.json_parser import parse_model
from app.schemas.retrieval import RetrievedChunk


async def self_correct_answer(
    *,
    llm: LLMProvider,
    checker: FaithfulnessChecker,
    query: str,
    answer: str,
    chunks: list[RetrievedChunk],
    tool_results_text: str,
    first_result: FaithfulnessResult,
) -> tuple[str, FaithfulnessResult, bool]:
    """LLM rewrite once, then extractive fallback. Returns (answer, judge, corrected)."""
    evidence = (
        "\n\n".join(f"[{c.chunk_id}] {c.title}\n{c.content}" for c in chunks[:6]) or "(无检索结果)"
    )
    try:
        response = await llm.generate(
            [
                {"role": "system", "content": SELF_CORRECT_SYSTEM},
                {
                    "role": "user",
                    "content": SELF_CORRECT_USER.format(
                        query=query,
                        answer=answer,
                        critique=first_result.rationale
                        or ",".join(first_result.hallucinated_spans),
                        evidence=evidence,
                        tool_results=tool_results_text or "(无)",
                    ),
                },
            ],
            temperature=0.0,
            max_tokens=500,
            response_format={"type": "json_object"},
        )
        rewritten = parse_model(response.content, AnswerPayload).answer
        judged = await checker.check(
            query=query,
            answer=rewritten,
            chunks=chunks,
            tool_results_text=tool_results_text,
        )
        if judged.supported:
            return rewritten, judged, True
    except (LLMProviderError, LLMOutputError):
        pass
    patched = _extractive_fallback(query, evidence, tool_results_text)
    judged = await checker.check(
        query=query,
        answer=patched,
        chunks=chunks,
        tool_results_text=tool_results_text,
    )
    return patched, judged, True


async def faithfulness_node(
    state: AgentState, checker: FaithfulnessChecker, llm: LLMProvider
) -> dict:
    answer = state.get("final_answer") or ""
    if (
        state.get("refused")
        or state.get("pending_action")
        or state.get("travel_missing_fields")
        or (state.get("extra") or {}).get("missing_order_id")
        or (
            state.get("assistant_domain") == "travel"
            and (state.get("extra") or {}).get("answer_origin")
            in {
                "deterministic_calculation",
                "amount_clarification",
                "deterministic_policy_guidance",
            }
        )
    ):
        return {}
    chunks = state.get("retrieved_chunks") or []
    tools = state.get("tool_results") or []
    if state.get("assistant_domain") == "travel" and state.get("strategy") in {
        RetrievalStrategy.SINGLE,
        RetrievalStrategy.MULTI,
    }:
        if issue := policy_evidence_issue(chunks):
            return evidence_refusal(issue)
        citations = state.get("citations") or []
        by_id = {c.chunk_id: c for c in chunks}
        if not citations or any(
            c.chunk_id not in by_id
            or c.clause_id != by_id[c.chunk_id].clause_id
            or c.policy_version != by_id[c.chunk_id].policy_version
            for c in citations
        ):
            return evidence_refusal("missing_or_invalid_citation")
        chunks = [by_id[c.chunk_id] for c in citations]
    if isinstance(llm, OfflineLLMProvider) or state.get("strategy") == RetrievalStrategy.DIRECT:
        return {}
    if state.get("strategy") in {RetrievalStrategy.SINGLE, RetrievalStrategy.MULTI} and not chunks:
        return {
            "final_answer": "现有资料不足，暂时无法可靠回答。请补充具体商品或政策信息。",
            "citations": [],
            "refused": True,
        }
    tool_text = str([t.model_dump() for t in tools])
    query = state.get("travel_policy_query") or state["user_query"]
    result = await checker.check(
        query=query,
        answer=answer,
        chunks=chunks,
        tool_results_text=tool_text,
    )
    extra = {
        **(state.get("extra") or {}),
        "faithfulness": result.model_dump(),
        "self_corrected": False,
    }
    if result.supported:
        return {"extra": extra}
    HALLUCINATION_FLAGS.inc()
    if result.rationale == "checker_unavailable":
        extra["answer_origin"] = "validation_fallback"
        fallback_answer, citation_ids = _offline_answer(state, model_configured=True)
        citations = _answer_citations(state, citation_ids)
        return {
            "final_answer": fallback_answer,
            "citations": citations,
            "extra": extra,
        }
    patched, judged, corrected = await self_correct_answer(
        llm=llm,
        checker=checker,
        query=query,
        answer=answer,
        chunks=chunks,
        tool_results_text=tool_text,
        first_result=result,
    )
    extra = {
        **(state.get("extra") or {}),
        "faithfulness": judged.model_dump(),
        "self_corrected": corrected,
        "answer_origin": "self_correction_pipeline"
        if corrected
        else (state.get("extra") or {}).get("answer_origin", "unclassified"),
    }
    if not judged.supported:
        extra["answer_origin"] = "evidence_refusal"
        return {
            "final_answer": "现有证据不足，暂时无法给出可靠答复。请补充信息或转人工。",
            "citations": [],
            "refused": True,
            "extra": extra,
        }
    return {"final_answer": patched, "extra": extra}
