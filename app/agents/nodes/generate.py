"""Answer generation and refusal nodes."""

from __future__ import annotations

import json
import logging
import re
import time

from pydantic import BaseModel, Field, ValidationError

from app.agents.state import AgentState
from app.agents.travel_amounts import quote_accommodation
from app.agents.travel_guidance import clarification_reply, seat_policy_reply
from app.agents.travel_safety import evidence_refusal, out_of_scope_reason, policy_evidence_issue
from app.core.enums import RetrievalStrategy
from app.core.exceptions import LLMOutputError, LLMProviderError
from app.prompts.answer import ANSWER_SYSTEM, ANSWER_USER, TRAVEL_ANSWER_SYSTEM
from app.providers.base import LLMProvider
from app.providers.fake import OfflineLLMProvider
from app.providers.json_parser import parse_model
from app.schemas.common import LatencyBreakdown, TokenUsage
from app.schemas.retrieval import Citation, RetrievedChunk

logger = logging.getLogger(__name__)


class AnswerPayload(BaseModel):
    answer: str
    citation_chunk_ids: list[str] = Field(default_factory=list)
    refused: bool = False


def _citations_for(chunks: list[RetrievedChunk], ids: set[str]) -> list[Citation]:
    return [
        Citation(
            document_id=chunk.document_id,
            title=chunk.title,
            chunk_id=chunk.chunk_id,
            section=chunk.section,
            clause_id=chunk.clause_id,
            policy_version=chunk.policy_version if chunk.clause_id else None,
        )
        for chunk in chunks
        if chunk.chunk_id in ids
    ]


def _answer_citations(state: AgentState, citation_ids: set[str]) -> list[Citation]:
    citations = {
        c.chunk_id: c for c in _citations_for(state.get("retrieved_chunks") or [], citation_ids)
    }
    for tool in state.get("tool_results") or []:
        if tool.name != "search_knowledge" or not tool.success:
            continue
        for item in tool.output.get("chunks") or []:
            chunk_id = item.get("chunk_id") if isinstance(item, dict) else None
            if (
                not isinstance(chunk_id, str)
                or chunk_id not in citation_ids
                or chunk_id in citations
            ):
                continue
            try:
                citations[chunk_id] = Citation.model_validate(item)
            except ValidationError:
                # Older tool results can contain only a title and excerpt.
                continue
    return list(citations.values())


async def generate_node(state: AgentState, llm: LLMProvider) -> dict:
    started = time.perf_counter()
    chunks = state.get("retrieved_chunks") or []
    missing = state.get("travel_missing_fields") or []
    if state.get("assistant_domain") == "travel" and state.get("strategy") in {
        RetrievalStrategy.SINGLE,
        RetrievalStrategy.MULTI,
    }:
        if out_of_scope_reason(state.get("travel_policy_query") or state["user_query"]):
            return await refuse_node(state)
        if not missing and (issue := policy_evidence_issue(chunks)):
            return evidence_refusal(issue)
    if missing:
        reply = clarification_reply(
            state.get("travel_policy_query") or state["user_query"],
            missing,
            state.get("travel_clarification_topic"),
            chunks,
        )
        return {
            "final_answer": reply.answer,
            "citations": _citations_for(chunks, reply.chunk_ids),
            "refused": False,
            "extra": {"answer_origin": "policy_clarification", "policy_guidance": reply.audit},
        }
    if (
        state.get("assistant_domain") == "travel"
        and state.get("strategy") == RetrievalStrategy.DIRECT
    ):
        return {
            "final_answer": "你好，我可以帮你查询差旅交通、住宿、票据和报销时限政策。",
            "extra": {"answer_origin": "greeting_rule"},
            "citations": [],
        }
    tools = state.get("tool_results") or []
    if tools and all(not tool.success for tool in tools):
        return {
            "final_answer": "暂时无法查到相关业务数据，请核对订单号或稍后重试。",
            "citations": [],
        }
    pending = state.get("pending_action")
    if (state.get("extra") or {}).get("missing_order_id"):
        return {"final_answer": "请提供要处理的订单号，确认后我才能继续。", "citations": []}
    if pending:
        answer = pending.summary
        latency = state.get("latency") or LatencyBreakdown()
        latency.llm_ms = (time.perf_counter() - started) * 1000
        return {
            "final_answer": answer,
            "citations": [],
            "refused": False,
            "latency": latency,
        }
    if state.get("assistant_domain") == "travel" and state.get("strategy") in {
        RetrievalStrategy.SINGLE,
        RetrievalStrategy.MULTI,
    }:
        guidance = seat_policy_reply(
            state.get("travel_policy_query") or state["user_query"], chunks
        )
        if guidance is not None:
            return {
                "final_answer": guidance.answer,
                "citations": _citations_for(chunks, guidance.chunk_ids),
                "refused": False,
                "extra": {
                    "answer_origin": "deterministic_policy_guidance",
                    "policy_guidance": guidance.audit,
                },
            }
        quote = quote_accommodation(state.get("travel_policy_query") or state["user_query"], chunks)
        if quote is not None:
            return {
                "final_answer": quote.answer,
                "citations": [
                    Citation(
                        document_id=chunk.document_id,
                        title=chunk.title,
                        chunk_id=chunk.chunk_id,
                        section=chunk.section,
                        clause_id=chunk.clause_id,
                        policy_version=chunk.policy_version,
                    )
                    for chunk in chunks
                    if chunk.chunk_id in quote.chunk_ids
                ],
                "refused": False,
                "extra": {
                    "answer_origin": "deterministic_calculation"
                    if quote.calculated
                    else "amount_clarification",
                    "amount_calculation": quote.audit,
                },
            }
    evidence = (
        "\n\n".join(f"[{c.chunk_id}] {c.title}\n{c.content}" for c in chunks[:6]) or "(无检索结果)"
    )
    tool_text = json.dumps([t.model_dump() for t in tools], ensure_ascii=False) if tools else "(无)"
    intent = state.get("intent")
    strategy = state.get("strategy") or RetrievalStrategy.DIRECT
    if isinstance(llm, OfflineLLMProvider):
        answer, citation_ids = _offline_answer(state)
        citations = _answer_citations(state, citation_ids)
        return {
            "final_answer": answer,
            "citations": citations,
            "refused": False,
            "extra": {"answer_origin": "offline_extract"},
        }
    messages = [
        {
            "role": "system",
            "content": TRAVEL_ANSWER_SYSTEM
            if state.get("assistant_domain") == "travel"
            else ANSWER_SYSTEM,
        },
        {
            "role": "user",
            "content": ANSWER_USER.format(
                query=state.get("travel_policy_query") or state["user_query"],
                intent=intent.label.value if intent else "unknown",
                strategy=strategy.value,
                evidence=evidence,
                tool_results=tool_text,
            ),
        },
    ]
    origin = "model_generation"
    try:
        response = await llm.generate(
            messages,
            temperature=0.2,
            max_tokens=700,
            response_format={"type": "json_object"},
        )
        payload = parse_model(response.content, AnswerPayload)
        usage = response.usage
    except (LLMProviderError, LLMOutputError) as exc:
        logger.warning("answer_generation_fallback", extra={"error_code": exc.error_code.value})
        if state.get("assistant_domain") == "travel":
            fallback, fallback_ids = _offline_answer(state, model_configured=True)
            payload = AnswerPayload(answer=fallback, citation_chunk_ids=list(fallback_ids))
        else:
            payload = AnswerPayload(
                answer=_extractive_fallback(state["user_query"], evidence, tool_text),
                citation_chunk_ids=[chunks[0].chunk_id] if chunks else [],
            )
        usage = TokenUsage()
        origin = "generation_fallback"
    citations = _answer_citations(state, set(payload.citation_chunk_ids))
    latency = state.get("latency") or LatencyBreakdown()
    latency.llm_ms = (time.perf_counter() - started) * 1000
    prev_usage = state.get("token_usage") or TokenUsage()
    merged = TokenUsage(
        prompt_tokens=prev_usage.prompt_tokens + usage.prompt_tokens,
        completion_tokens=prev_usage.completion_tokens + usage.completion_tokens,
        total_tokens=prev_usage.total_tokens + usage.total_tokens,
    )
    return {
        "final_answer": payload.answer,
        "citations": citations,
        "refused": payload.refused,
        "latency": latency,
        "token_usage": merged,
        "extra": {"answer_origin": origin},
    }


async def refuse_node(state: AgentState) -> dict:
    return {
        "extra": {"answer_origin": "scope_rule"},
        "final_answer": (
            "当前演示政策只覆盖境内员工差旅，现有资料没有覆盖你的问题。请向财务确认对应规则。"
            if state.get("assistant_domain") == "travel"
            else "这个问题超出电商客服范围，我无法协助。如需购物、订单、物流或售后帮助，请换个问题。"
        ),
        "refused": True,
        "citations": [],
    }


def _extractive_fallback(query: str, evidence: str, tool_text: str) -> str:
    if evidence and evidence != "(无检索结果)":
        first_chunk = re.split(r"\n\n\[[^\]\n]+\] ", evidence, maxsplit=1)[0]
        content = first_chunk.split("\n", 1)[-1].strip()
        snippet = content[:240].rstrip()
        if len(content) > 240:
            snippet += "…"
        quoted = "\n".join(f"> {line}" for line in snippet.splitlines())
        return f"暂时无法生成完整答复。相关资料节选：\n\n{quoted}\n\n请以原文为准。"
    if tool_text and tool_text != "(无)":
        return "已查询到系统数据，但暂时无法可靠地整理答复。请稍后重试或转人工。"
    return "暂时无法基于现有信息给出可靠答复，请补充相关信息或转人工。"


def _offline_answer(state: AgentState, *, model_configured: bool = False) -> tuple[str, set[str]]:
    """Use only retrieved text or whitelisted tool fields for a fallback answer."""
    reason = "模型暂未完成回答校验" if model_configured else "当前未配置生成模型"
    strategy = state.get("strategy")
    if strategy == RetrievalStrategy.DIRECT:
        return "你好，我可以帮你查看商品政策、订单、物流和售后问题。", set()

    for result in reversed(state.get("tool_results") or []):
        if not result.success:
            continue
        data = result.output
        if result.name == "cancel_order":
            return f"订单 {data.get('order_id', '')} 已取消。", set()
        if result.name == "create_refund_request":
            return f"订单 {data.get('order_id', '')} 的退款申请已提交，尚不代表款项到账。", set()
        if result.name == "create_return_request":
            return f"订单 {data.get('order_id', '')} 的退货申请已提交，尚不代表退款完成。", set()
        if result.name == "get_order":
            status = {
                "created": "待支付",
                "paid": "已支付",
                "shipped": "已发货",
                "delivered": "已签收",
                "cancelled": "已取消",
                "refunding": "退款中",
                "refunded": "已退款",
            }.get(str(data.get("status")), "未知")
            return f"订单 {data.get('order_id', '')} 当前状态：{status}。", set()
        if result.name == "track_shipment":
            events = data.get("events") or []
            latest = events[-1] if events else None
            label = (
                {"warehouse": "仓库处理中", "in_transit": "运输中", "delivered": "已签收"}.get(
                    str(latest.get("status")), "状态未知"
                )
                if isinstance(latest, dict)
                else "暂无物流轨迹"
            )
            return f"订单 {data.get('order_id', '')} 的物流状态：{label}。", set()
        if result.name == "get_refund_status":
            refunds = data.get("refunds") or []
            if not refunds:
                return "这笔订单暂未查询到退款申请记录。", set()
            first = refunds[0]
            if isinstance(first, dict):
                return (
                    f"查询到退款单 {first.get('refund_id', '')}，当前状态：{first.get('status', '未知')}。",
                    set(),
                )
        if result.name == "search_knowledge":
            found = data.get("chunks") or []
            if found and isinstance(found[0], dict):
                item = found[0]
                title = str(item.get("title") or "相关政策")
                excerpt = str(item.get("content") or "").strip()[:260]
                chunk_id = item.get("chunk_id")
                return (
                    f"{reason}。找到《{title}》中的资料节选，请核对原文：\n\n> {excerpt}",
                    {chunk_id} if isinstance(chunk_id, str) else set(),
                )

    chunks = state.get("retrieved_chunks") or []
    if (
        chunks
        and state.get("assistant_domain") == "travel"
        and strategy in {RetrievalStrategy.SINGLE, RetrievalStrategy.MULTI}
    ):
        excerpts = []
        for chunk in chunks[:6]:
            content = chunk.content.strip()
            excerpt = content[:320] + ("…" if len(content) > 320 else "")
            excerpts.append(f"【{chunk.clause_id or chunk.title}】\n> {excerpt}")
        return (
            reason + "，以下是相关条款摘录，请结合适用条件核对：\n\n" + "\n\n".join(excerpts),
            {chunk.chunk_id for chunk in chunks[:6]},
        )
    if chunks:
        chunk = chunks[0]
        excerpt = chunk.content.strip()[:260]
        return (
            f"{reason}，以下是《{chunk.title}》的资料节选，请核对原文：\n\n> {excerpt}",
            {chunk.chunk_id},
        )
    return (
        "当前无法可靠回答这个问题。请补充相关信息，或联系人工客服。",
        set(),
    )
