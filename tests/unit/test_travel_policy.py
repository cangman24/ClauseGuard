"""Personal eligibility prompts must not block general policy explanations."""

from unittest.mock import Mock

import pytest

from app.agents.travel_policy import (
    CLARIFICATION_PREFIX,
    continue_policy_query,
    missing_travel_fields,
)
from app.retrieval.bm25 import BM25Retriever
from app.retrieval.hybrid import HybridRetriever
from app.schemas.chat import ChatMessage
from app.schemas.retrieval import RetrievedChunk


@pytest.mark.parametrize(
    ("query", "missing"),
    [
        ("我这笔住宿能报多少？", ["出差城市", "住宿总金额", "入住夜数"]),
        ("我在上海住宿2晚共1000元，能报多少？", []),
        ("我的住宿城市：成都，总金额800元，能报多少？", ["入住夜数"]),
        ("我这笔住宿在上海共1000元能报多少？", ["入住夜数"]),
        ("这笔差旅报销是否已逾期？", ["实际返程日期", "计划或实际提交日期"]),
        ("我2026-12-01返程，2026-12-30提交，是否超期？", []),
        ("我返程日期：2026年12月1日，报销是否超期？", ["计划或实际提交日期"]),
        ("我只有订单截图，补票也超期了，报销还有什么补救流程？", []),
        ("我一等座需要什么材料？", []),
        ("住宿报销标准是什么？", []),
        ("我一等座需要审批吗？", []),
        ("我一等座已经取得超标审批，能报吗？", ["是否为公务出行"]),
        ("我商务座没有超标审批，能报吗？", ["是否为公务出行"]),
        ("我商务座已取得出差审批，能报吗？", ["是否已取得超标审批或申请补批，以及审批结果"]),
        ("我一等座审批怎么办，能报吗？", []),
        ("我一等座审批结果如何，能报吗？", []),
    ],
)
def test_missing_fields_distinguish_eligibility_from_process(query, missing):
    assert missing_travel_fields(query) == missing


def clarification_history():
    return [
        ChatMessage(role="user", content="我这笔住宿能报多少？"),
        ChatMessage(
            role="assistant", content=CLARIFICATION_PREFIX + "出差城市、住宿总金额、入住夜数。"
        ),
    ]


def test_partial_replies_retain_only_the_current_clarification_chain():
    history = clarification_history()
    first_reply = "城市：上海。"
    combined = continue_policy_query(first_reply, history)
    assert missing_travel_fields(combined) == ["住宿总金额", "入住夜数"]
    history += [
        ChatMessage(role="user", content=first_reply),
        ChatMessage(role="assistant", content=CLARIFICATION_PREFIX + "住宿总金额、入住夜数。"),
    ]
    combined = continue_policy_query("入住2晚，共1000元，这样可以吗？", history)
    assert "城市：上海" in combined
    assert missing_travel_fields(combined) == []


@pytest.mark.parametrize(
    "query",
    [
        "帮我提交报销申请 EXP10001",
        "海外出差酒店能报多少？",
        "我买机票1000元能报吗？",
        "查询报销单 EXP10001 状态",
        "我高铁二等座200元能报吗？",
    ],
)
def test_new_requests_do_not_inherit_the_previous_hotel_question(query):
    assert continue_policy_query(query, clarification_history()) == query


def test_policy_references_keep_versions_split_clauses_and_terminate_cycles():
    def chunk(identity, clause, content, version="v1"):
        return RetrievedChunk(
            chunk_id=identity,
            document_id="travel",
            title="Policy",
            content=content,
            score=1.0,
            clause_id=clause,
            policy_version=version,
        )

    root = chunk("a", "INV-002", "票据流程见 TIM-003；未知引用 NOPE-999。")
    corpus = [
        root,
        chunk("b", "TIM-003", "逾期流程见 EXC-002。"),
        chunk("c", "EXC-002", "循环引用 INV-002。"),
        chunk("c-split", "EXC-002", "最终仍需财务审核。"),
        chunk("wrong-version", "TIM-003", "不得混入其他版本。", "v2"),
    ]
    retriever = HybridRetriever(BM25Retriever(corpus), Mock(), rrf_k=60)
    result = retriever.expand_clause_references([root], limit=10, max_depth=5)
    assert [item.chunk_id for item in result] == ["a", "b", "c", "c-split"]
    assert len(retriever.expand_clause_references([root], limit=2)) == 2
    assert [item.chunk_id for item in retriever.expand_clause_references([root], max_depth=0)] == [
        "a"
    ]
    assert all(item.policy_version == "v1" for item in result)
    assert all(item.source == "hybrid" for item in corpus)


def test_reference_expansion_preserves_ranked_primary_evidence_within_the_same_budget():
    def chunk(identity, content):
        return RetrievedChunk(
            chunk_id=identity,
            document_id="travel",
            title="policy",
            score=1.0,
            content=content,
            clause_id=identity,
            policy_version="v1",
        )

    primary = [
        chunk("EXC-003", "材料状态"),
        chunk("TRN-002", "见 INV-001"),
        chunk("TIM-003", "见 TIM-001 和 EXC-002"),
        chunk("TIM-002", "见 EXC-002"),
        chunk("INV-003", "联系开票方更正或重开"),
    ]
    refs = [
        chunk("INV-001", "有效票据"),
        chunk("TIM-001", "提交期限"),
        chunk("EXC-002", "人工复核"),
    ]
    retriever = HybridRetriever(BM25Retriever(primary + refs), Mock(), rrf_k=60)
    result = retriever.expand_clause_references(primary, limit=6, preserve_primary=True)
    assert [item.chunk_id for item in result[:5]] == [item.chunk_id for item in primary]
    assert len(result) == 6
    assert result[-1].clause_id == "INV-001"
