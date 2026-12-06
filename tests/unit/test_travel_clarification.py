"""Policy-derived staged questions, known facts, and bounded expense dates."""

from datetime import date
from pathlib import Path

import pytest

from app.agents import travel_policy
from app.agents.travel_guidance import clarification_reply, seat_policy_reply
from app.agents.travel_policy import (
    EXPENSE_DATE_FIELD,
    SEAT_APPROVAL_FIELD,
    SEAT_EMERGENCY_FIELD,
    SEAT_PURPOSE_FIELD,
    continue_policy_query,
    expense_elapsed_days,
    missing_travel_fields,
)
from app.core.enums import DocumentCategory
from app.retrieval.chunking import chunk_markdown
from app.schemas.chat import ChatMessage


@pytest.fixture
def policies():
    chunks = []
    for name in ("travel_transport", "travel_exceptions", "travel_invoices", "travel_deadlines"):
        path = Path("data/policies/travel") / (name + ".md")
        chunks.extend(
            chunk_markdown(
                path.read_text(encoding="utf-8"),
                document_id=name,
                title=name,
                category=DocumentCategory.FAQ,
                source=str(path),
            )
        )
    return chunks


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("我买的一等座能报吗？", [SEAT_PURPOSE_FIELD, SEAT_APPROVAL_FIELD]),
        ("我因公买了一等座能报吗？", [SEAT_APPROVAL_FIELD]),
        ("我买的一等座已取得超标审批，能报吗？", [SEAT_PURPOSE_FIELD]),
        ("我因公买了一等座，没有超标审批，能报吗？", [SEAT_EMERGENCY_FIELD]),
        ("我因公买了一等座，昨天发生费用，没有超标审批，能报吗？", ["是否属于紧急公务"]),
        ("我因紧急公务买了一等座，没有超标审批，能报吗？", [EXPENSE_DATE_FIELD]),
        ("紧急公务买了高铁一等座，前天发生费用，只有普通出差审批，能报吗？", []),
        ("我因公买了一等座，超标审批还在审批中，能报吗？", []),
        ("我因公买了一等座，超标审批未通过，能报吗？", []),
        ("我因公买了一等座，已取得超标审批，能报吗？", []),
        ("我因私买了一等座，没有超标审批，能报吗？", []),
        ("我这笔住宿费能报多少？", ["出差城市", "住宿总金额", "入住夜数"]),
        ("这张发票抬头不对，还赶得上报销吗？", ["实际返程日期", "计划或实际提交日期"]),
        ("我的酒店发票抬头不对，2026-12-01返程，还赶得上报销吗？", ["计划或实际提交日期"]),
        ("这张发票抬头不对，提交日期：2026-12-31，还赶得上报销吗？", ["实际返程日期"]),
        (
            "这张发票抬头不对，发票日期：2026-12-01，还赶得上报销吗？",
            ["实际返程日期", "计划或实际提交日期"],
        ),
        ("这张发票抬头不对，2026-12-01返程，2026-12-31提交，还赶得上报销吗？", []),
    ],
)
def test_only_missing_and_currently_relevant_fields_are_asked(query, expected):
    assert missing_travel_fields(query) == expected


@pytest.mark.parametrize(
    ("query", "days"),
    [
        ("今天发生费用", 0),
        ("昨天发生费用", 1),
        ("前天发生费用", 2),
        ("大前天发生费用", 3),
        ("4天前发生费用", 4),
        ("费用是昨天发生的", 1),
        ("前天返程", None),
        ("费用发生日期：2026-12-02", 2),
        ("费用发生日期：2026-12-05", None),
        ("费用发生日期：2026-02-30", None),
    ],
)
def test_expense_date_does_not_borrow_the_return_date(monkeypatch, query, days):
    monkeypatch.setattr(travel_policy, "_today_cst", lambda: date(2026, 12, 4))
    assert expense_elapsed_days(query) == days


@pytest.mark.parametrize(("days", "within"), [(2, True), (3, True), (4, False)])
def test_emergency_window_uses_known_days_and_policy(policies, days, within):
    query = f"我因紧急公务买了一等座，{days}天前发生费用，只有普通出差审批，能报吗？"
    reply = seat_policy_reply(query, policies)
    assert reply is not None
    assert reply.audit["within_window"] is within
    assert "请补充" not in reply.answer
    if within:
        assert "部门负责人和财务" in reply.answer
    else:
        assert "超过条款" in reply.answer and "向财务确认" in reply.answer
    assert "不能承诺报销" in reply.answer


def test_expense_window_is_read_from_policy(policies):
    changed = [
        chunk.model_copy(update={"content": chunk.content.replace("3 个自然日", "2 个自然日")})
        for chunk in policies
    ]
    result = seat_policy_reply(
        "紧急公务买了一等座，大前天发生费用，只有普通出差审批，能报吗？", changed
    )
    assert result is not None and result.audit["window_days"] == 2
    assert result.audit["within_window"] is False


def test_invoice_correction_note_has_sources(policies):
    reply = clarification_reply(
        "这张发票抬头不对，还赶得上报销吗？",
        ["实际返程日期", "计划或实际提交日期"],
        "invoice_deadline",
        policies,
    )
    assert "更正或重开" in reply.answer and "保留草稿" in reply.answer
    assert "不得手工修改" in reply.answer
    assert len(reply.chunk_ids) == 2


def test_new_subject_is_not_swallowed_as_a_seat_field_reply():
    history = [
        ChatMessage(role="user", content="我买的一等座能报吗？"),
        ChatMessage(
            role="assistant",
            content="为核对这笔差旅，请补充是否为公务出行、超标审批情况。一等座超出标准。",
        ),
    ]
    query = "我因公买机票200元，能报吗？"
    assert continue_policy_query(query, history) == query


def test_bare_date_fills_a_single_requested_date_but_not_two_dates():
    first = "这张发票抬头不对，2026-12-01返程，还赶得上报销吗？"
    history = [
        ChatMessage(role="user", content=first),
        ChatMessage(role="assistant", content="为核对这笔差旅，请补充计划或实际提交日期。"),
    ]
    combined = continue_policy_query("2026-12-31。", history)
    assert "提交日期：2026-12-31" in combined
    assert missing_travel_fields(combined) == []
    history = [
        ChatMessage(role="user", content="这张发票抬头不对，还赶得上报销吗？"),
        ChatMessage(
            role="assistant", content="为核对这笔差旅，请补充实际返程日期、计划或实际提交日期。"
        ),
    ]
    combined = continue_policy_query("2026-12-31。", history)
    assert missing_travel_fields(combined) == ["实际返程日期", "计划或实际提交日期"]
