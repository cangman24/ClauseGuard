"""Business arithmetic must be independent of model arithmetic and self-judging."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.agents.nodes.faithfulness import faithfulness_node
from app.agents.nodes.generate import generate_node
from app.agents.travel_amounts import quote_accommodation
from app.core.enums import DocumentCategory, RetrievalStrategy
from app.providers.base import LLMResponse
from app.retrieval.chunking import chunk_markdown


@pytest.fixture
def policy():
    path = Path("data/policies/travel/travel_accommodation.md")
    return chunk_markdown(
        path.read_text(encoding="utf-8"),
        document_id="accommodation",
        title="住宿",
        category=DocumentCategory.FAQ,
        source=str(path),
    )


@pytest.mark.parametrize(
    ("query", "total", "payable", "self_paid"),
    [
        ("去上海住了两晚，每晚600元，没有超标审批，可以报销多少？", 120000, 100000, 20000),
        ("去上海住了三晚，每晚650元，没有超标审批，可以报销多少？", 195000, 150000, 45000),
        ("去成都住两晚，每晚380元，没有超标审批，可以报销多少？", 76000, 70000, 6000),
        ("城市：上海，住宿2晚，总金额800元，可以报销多少？", 80000, 80000, 0),
        ("城市：上海，住宿1晚，总金额99.99元，可以报销多少？", 9999, 9999, 0),
        ("去成都住两晚，每晚333.33元，可以报销多少？", 66666, 66666, 0),
        (
            "去上海住两晚，每晚600元，已取得超标审批，获批总金额1100元，可以报销多少？",
            120000,
            110000,
            10000,
        ),
        ("城市：上海，住宿2晚，总金额0元，可以报销多少？", 0, 0, 0),
        (
            "去上海住两晚，每晚600元，总金额1200元，没有超标审批，可以报销多少？",
            120000,
            100000,
            20000,
        ),
    ],
)
def test_amounts_obey_actual_cost_policy_limit_and_conservation(
    policy, query, total, payable, self_paid
):
    result = quote_accommodation(query, policy)
    assert result is not None and result.calculated
    assert result.audit["actual_cents"] == total
    assert result.audit["payable_cents"] == payable
    assert result.audit["self_paid_cents"] == self_paid
    assert total == payable + self_paid
    assert result.audit["invariant_verified"] is True


@pytest.mark.parametrize(
    ("query", "needed"),
    [
        ("去上海住两晚，每晚600元，可以报销多少？", "超标审批"),
        ("去上海住两晚，每晚600元，已取得超标审批，可以报销多少？", "获批住宿总金额"),
        ("去上海住两晚，每晚600元，总金额1300元，没有超标审批，可以报销多少？", "总金额应等于"),
        ("去上海住零晚，总金额1000元，可以报销多少？", "入住夜数"),
        ("去上海住0晚，总金额1000元，可以报销多少？", "入住夜数"),
        ("去上海住两晚，总金额-1000元，可以报销多少？", "非负"),
        ("去上海住两晚，总金额999.999元，可以报销多少？", "两位小数"),
        ("去上海和北京住两晚，总金额1000元，可以报销多少？", "每个城市"),
        ("去上海住两晚，总金额1000元，含迷你吧费用，可以报销多少？", "分项明细"),
        ("不是上海，在合肥住两晚，总金额1000元，可以报销多少？", "当前住宿城市"),
        ("去东京住两晚，总金额1000元，可以报销多少？", "境内城市"),
        ("去上海住1.5晚，总金额1000元，可以报销多少？", "整数入住夜数"),
        ("去上海住-2晚，总金额1000元，可以报销多少？", "整数入住夜数"),
        ("两人去上海住两晚，总金额2000元，可以报销多少？", "每人每间房"),
        ("去上海住两晚，总金额1000元，另有餐费100元，可以报销多少？", "分项明细"),
        ("去上海住两晚，总金额100美元，可以报销多少？", "人民币住宿金额"),
    ],
)
def test_ambiguous_or_invalid_bill_is_not_silently_calculated(policy, query, needed):
    result = quote_accommodation(query, policy)
    assert result is not None and not result.calculated
    assert "请补充" in result.answer and needed in result.answer
    assert "payable_cents" not in result.audit


def test_amount_limit_comes_from_retrieved_policy_not_a_hardcoded_example(policy):
    changed = [
        chunk.model_copy(update={"content": chunk.content.replace("500 元", "450 元")})
        for chunk in policy
    ]
    result = quote_accommodation("去上海住两晚，每晚600元，没有超标审批，可以报销多少？", changed)
    assert result is not None and result.calculated
    assert result.audit["payable_cents"] == 90000
    assert result.audit["self_paid_cents"] == 30000


def test_exception_policy_must_have_the_same_version(policy):
    changed = [
        chunk.model_copy(update={"policy_version": "other-version"})
        if chunk.clause_id == "HOT-002"
        else chunk
        for chunk in policy
    ]
    result = quote_accommodation("去上海住两晚，每晚600元，没有超标审批，可以报销多少？", changed)
    assert result is not None and not result.calculated
    assert result.audit["reason"] == "missing_same_version_exception_policy"


@pytest.mark.asyncio
async def test_replay_wrong_model_math_and_permissive_judge_cannot_change_quote(policy):
    llm = AsyncMock()
    llm.generate.return_value = LLMResponse(
        '{"answer":"可申请1000元，自付400元","citation_chunk_ids":[]}'
    )
    state = {
        "user_query": "去上海住了两晚，每晚600元，没有超标审批，可以报销多少？",
        "assistant_domain": "travel",
        "strategy": RetrievalStrategy.MULTI,
        "retrieved_chunks": policy,
    }
    result = await generate_node(state, llm)
    assert "可申请1000元，自付200元" in result["final_answer"]
    assert result["extra"]["answer_origin"] == "deterministic_calculation"
    llm.generate.assert_not_awaited()
    checker = AsyncMock()
    checker.check.side_effect = AssertionError(
        "A model judge must not override verified arithmetic"
    )
    assert await faithfulness_node({**state, **result}, checker, llm) == {}
    checker.check.assert_not_awaited()
