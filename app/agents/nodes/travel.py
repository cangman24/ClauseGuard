"""Travel policy routing rules and the current business-tool capability boundary."""

import re

from app.agents.state import AgentState
from app.core.enums import IntentLabel, QueryComplexity, RetrievalStrategy
from app.schemas.agent import ComplexityResult, IntentResult


def travel_strategy(query: str) -> RetrievalStrategy:
    """Choose a travel path without using the e-commerce intent overlay."""
    text = query.strip().lower()
    if re.fullmatch(r"(你好|您好|hi|hello|谢谢|再见)[!！。.\s]*", text):
        return RetrievalStrategy.DIRECT
    if any(
        cue in text
        for cue in ("海外", "境外", "日本", "日元", "签证", "招待", "旅游", "医疗", "看病", "挂号")
    ):
        return RetrievalStrategy.REFUSE
    explicit_action = any(cue in text for cue in ("帮我提交", "帮我保存", "帮我撤回", "帮我取消"))
    status_query = bool(re.search(r"(查询|查一下|查看|查查).*(报销|申请).*(状态|进度)", text))
    policy_question = any(cue in text for cue in ("怎么", "如何", "能否", "需要", "规则", "条件"))
    if ("报销" in text and (explicit_action or status_query)) or (
        any(cue in text for cue in ("提交报销申请", "保存报销草稿", "撤回报销申请"))
        and not policy_question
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
                "超标",
                "补批",
                "报备",
                "补票",
                "缺票",
                "一等座",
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
    strategy = travel_strategy(state["user_query"])
    label = {
        RetrievalStrategy.DIRECT: IntentLabel.GREETING,
        RetrievalStrategy.REFUSE: IntentLabel.OUT_OF_SCOPE,
        RetrievalStrategy.AGENT: IntentLabel.BUSINESS_ACTION,
    }.get(strategy, IntentLabel.FAQ_POLICY)
    return {
        "intent": IntentResult(
            label=label,
            confidence=1.0,
            rationale="travel_rules_v1",
            prompt_version="travel_rules_v1",
        )
    }


async def travel_router_node(state: AgentState) -> dict:
    strategy = travel_strategy(state["user_query"])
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
            rationale="travel_rules_v1",
        ),
    }


async def travel_tool_node(state: AgentState) -> dict:
    return {
        "final_answer": "当前尚未开通报销状态查询、草稿保存和申请提交工具，暂时无法执行这项操作。你可以先询问政策条件和所需材料。",
        "pending_action": None,
        "citations": [],
        "tool_results": [],
    }
