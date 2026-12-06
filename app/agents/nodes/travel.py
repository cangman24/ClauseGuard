"""Travel policy routing rules and the current business-tool capability boundary."""

import re

from app.agents.state import AgentState
from app.agents.travel_policy import (
    clarification_topic,
    continue_policy_query,
    missing_travel_fields,
)
from app.agents.travel_safety import out_of_scope_reason
from app.config.settings import Settings
from app.core.enums import IntentLabel, QueryComplexity, RetrievalStrategy
from app.core.exceptions import InvalidRequestError
from app.core.request_scope import get_db_session
from app.repositories.travel_repository import TravelRepository
from app.schemas.agent import ComplexityResult, IntentResult
from app.tools.base import ToolContext
from app.tools.registry import ToolRegistry


def travel_strategy(query: str) -> RetrievalStrategy:
    """Choose a travel path without using the e-commerce intent overlay."""
    text = query.strip().lower()
    if re.fullmatch(r"(你好|您好|hi|hello|谢谢|再见)[!！。.\s]*", text):
        return RetrievalStrategy.DIRECT
    if out_of_scope_reason(text):
        return RetrievalStrategy.REFUSE
    explicit_action = any(cue in text for cue in ("帮我提交", "帮我保存", "帮我撤回", "帮我取消"))
    status_query = bool(re.search(r"(查询|查一下|查看|查查).*(报销|申请).*(状态|进度)", text))
    policy_question = any(cue in text for cue in ("怎么", "如何", "能否", "需要", "规则", "条件"))
    expense_action = (
        bool(re.search(r"EXP[0-9]{5,}", text, re.I))
        and any(cue in text for cue in ("查", "状态", "进度", "提交"))
        and not policy_question
    )
    if (
        expense_action
        or ("报销" in text and (explicit_action or status_query))
        or (
            any(cue in text for cue in ("提交报销申请", "保存报销草稿", "撤回报销申请"))
            and not policy_question
        )
    ):
        return RetrievalStrategy.AGENT
    if not any(
        cue in text
        for cue in (
            "差旅",
            "出差",
            "报销",
            "交通",
            "高铁",
            "二等座",
            "一等座",
            "商务座",
            "机票",
            "酒店",
            "住宿",
            "返程",
            "票据",
            "发票",
            "缺票",
            "出票",
            "报备",
            "补票",
            "退票",
            "改签",
            "退改签",
            "车票",
            "行程",
            "支付截图",
            "订单截图",
        )
    ):
        return RetrievalStrategy.REFUSE
    if (
        any(
            cue in text
            for cue in (
                "超过",
                "超期",
                "逾期",
                "超标",
                "补批",
                "报备",
                "补票",
                "缺票",
                "一等座",
                "商务座",
                "只有",
                "又",
                "同时",
                "抬头不对",
                "没有审批",
                "没有超标审批",
            )
        )
        or len(re.findall(r"(?:住宿|发票|返程|审批|票据|期限)", text)) >= 2
    ):
        return RetrievalStrategy.MULTI
    return RetrievalStrategy.SINGLE


async def travel_intent_node(state: AgentState) -> dict:
    query = continue_policy_query(state["user_query"], state.get("messages") or [])
    strategy = (
        RetrievalStrategy.AGENT
        if state.get("confirm_action_id") or state.get("cancel_action_id")
        else travel_strategy(query)
    )
    label = {
        RetrievalStrategy.DIRECT: IntentLabel.GREETING,
        RetrievalStrategy.REFUSE: IntentLabel.OUT_OF_SCOPE,
        RetrievalStrategy.AGENT: IntentLabel.BUSINESS_ACTION,
    }.get(strategy, IntentLabel.FAQ_POLICY)
    return {
        "travel_policy_query": query,
        "travel_clarification_topic": clarification_topic(query),
        "travel_missing_fields": (
            missing_travel_fields(query)
            if strategy in {RetrievalStrategy.SINGLE, RetrievalStrategy.MULTI}
            else []
        ),
        "intent": IntentResult(
            label=label,
            confidence=1.0,
            rationale="travel_rules_v2",
            prompt_version="travel_rules_v2",
        ),
    }


async def travel_router_node(state: AgentState) -> dict:
    strategy = (
        RetrievalStrategy.AGENT
        if state.get("confirm_action_id") or state.get("cancel_action_id")
        else travel_strategy(state.get("travel_policy_query") or state["user_query"])
    )
    complexity = {
        RetrievalStrategy.DIRECT: QueryComplexity.SIMPLE,
        RetrievalStrategy.SINGLE: QueryComplexity.SINGLE_HOP,
        RetrievalStrategy.MULTI: QueryComplexity.MULTI_HOP,
        RetrievalStrategy.AGENT: QueryComplexity.TOOL_REQUIRED,
        RetrievalStrategy.REFUSE: QueryComplexity.OUT_OF_SCOPE,
    }[strategy]
    return {
        "strategy": strategy,
        "query_complexity": complexity,
        "complexity": ComplexityResult(
            strategy=strategy,
            complexity=complexity,
            confidence=1.0,
            rationale="travel_rules_v2",
        ),
    }


async def travel_tool_node(
    state: AgentState, *, registry: ToolRegistry, settings: Settings
) -> dict:
    context = ToolContext(
        user_id=state["user_id"],
        session_id=state["session_id"],
        trace_id=state["trace_id"],
        confirmed_action_id=state.get("confirm_action_id"),
    )
    repository = TravelRepository(get_db_session())
    cancel_action_id = state.get("cancel_action_id")
    if cancel_action_id:
        proposal = await repository.proposal(cancel_action_id, context)
        if proposal.status == "executed":
            raise InvalidRequestError("该提案已经执行，不能取消。")
        proposal.status = "cancelled"
        return {"final_answer": "已取消本次提交提案，报销单保持原状态。", "citations": []}
    if context.confirmed_action_id:
        proposal = await repository.proposal(context.confirmed_action_id, context)
        result = await registry.get("submit_expense").run(
            {"expense_id": proposal.expense_id}, context
        )
        return {
            "final_answer": f"报销单 {proposal.expense_id} 已提交，当前待审核，尚不代表审批通过或支付。",
            "pending_action": None,
            "tool_results": [result],
            "citations": [],
        }

    query = state["user_query"]
    if any(cue in query for cue in ("保存", "撤回", "取消")):
        return {
            "final_answer": "当前已开通报销单查询和确认提交，保存、撤回与取消工具尚未开通。",
            "citations": [],
        }
    matches = list(dict.fromkeys(re.findall(r"EXP[0-9]{5,}", query.upper())))
    if len(matches) != 1:
        return {"final_answer": "请提供一个明确的报销单号，例如 EXP10001。", "citations": []}
    expense_id = matches[0]
    if "提交" in query:
        pending = await repository.propose(
            expense_id, context, settings.travel_confirmation_ttl_seconds
        )
        return {"final_answer": pending.summary, "pending_action": pending, "citations": []}
    result = await registry.get("get_expense").run({"expense_id": expense_id}, context)
    status = "草稿" if result.output["status"] == "draft" else "已提交，待审核"
    return {
        "final_answer": f"报销单 {expense_id} 当前状态：{status}，金额 {result.output['amount_cents'] / 100:.2f} 元。",
        "tool_results": [result],
        "citations": [],
    }
