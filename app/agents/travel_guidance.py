"""Evidence-backed clarification context and bounded seat-policy conclusions."""

import re
from dataclasses import dataclass

from app.agents.travel_policy import CLARIFICATION_PREFIX, clarification_topic, seat_facts
from app.schemas.retrieval import RetrievedChunk


@dataclass(frozen=True)
class PolicyReply:
    answer: str
    chunk_ids: set[str]
    audit: dict[str, str | int | bool]


def _without_version(text: str) -> str:
    return re.sub(r"^条款版本[:：][^。]+。", "", text).strip()


def clarification_reply(
    query: str, fields: list[str], topic: str | None, chunks: list[RetrievedChunk]
) -> PolicyReply:
    answer = CLARIFICATION_PREFIX + "、".join(fields) + "。"
    ids = set()
    if topic == "seat":
        clause = next((chunk for chunk in chunks if chunk.clause_id == "TRN-001"), None)
        if clause:
            sentences = re.split(r"(?<=[。])", _without_version(clause.content))
            selected = [part for part in sentences if re.search(r"一等座|商务座|出差审批", part)]
            if selected:
                answer += "\n\n政策说明：" + "".join(selected) + "（TRN-001）"
                ids.add(clause.chunk_id)
    elif topic == "invoice_deadline":
        clause = next((chunk for chunk in chunks if chunk.clause_id == "INV-003"), None)
        if clause:
            answer += "\n\n票据规则：" + _without_version(clause.content) + "（INV-003）"
            ids.add(clause.chunk_id)
            deadline = next(
                (
                    chunk
                    for chunk in chunks
                    if chunk.clause_id == "TIM-001"
                    and chunk.policy_version == clause.policy_version
                ),
                None,
            )
            if deadline:
                answer += "\n\n时限规则：" + _without_version(deadline.content) + "（TIM-001）"
                ids.add(deadline.chunk_id)
    return PolicyReply(answer, ids, {"topic": topic or "generic", "kind": "clarification"})


def seat_policy_reply(query: str, chunks: list[RetrievedChunk]) -> PolicyReply | None:
    if clarification_topic(query) != "seat":
        return None
    standard = next((chunk for chunk in chunks if chunk.clause_id == "TRN-001"), None)
    if standard is None:
        return None
    if (
        "一等座和商务座超出标准" not in standard.content
        or "出差审批不等于超标审批" not in standard.content
    ):
        return None
    facts = seat_facts(query)
    if facts.business is False:
        return PolicyReply(
            "当前条款覆盖员工因公差旅；你已说明是因私出行，现有资料没有支持这笔费用报销的依据，请向财务确认。（TRN-001）",
            {standard.chunk_id},
            {"business": False, "kind": "seat_scope"},
        )
    exception = next(
        (
            chunk
            for chunk in chunks
            if chunk.clause_id == "EXC-001" and chunk.policy_version == standard.policy_version
        ),
        None,
    )
    if facts.business is not True or exception is None:
        return None
    reviewers = re.search(r"取得(.{1,40}?)的超标审批", exception.content)
    window = re.search(r"费用发生后\s*(\d+)\s*个自然日内申请补批", exception.content)
    if reviewers is None or window is None:
        return None
    prefix = "一等座和商务座超出普通席别标准，普通出差审批不等于超标审批。（TRN-001）"
    audit: dict[str, str | int | bool] = {
        "business": True,
        "approval": facts.approval or "unknown",
        "kind": "seat_policy",
    }
    if facts.approval == "approved":
        answer = (
            prefix
            + "你已说明取得超标审批；若该审批覆盖本次席别和费用，可按获批范围申请。仍需核验票据与后续审核，不代表已支付。（EXC-001）"
        )
    elif facts.approval == "pending":
        answer = (
            prefix
            + "你已说明申请尚在审批中；申请或补批不代表已批准，请等待审批结果，不能据此承诺报销。（EXC-001）"
        )
    elif facts.approval == "rejected":
        answer = (
            prefix
            + "你已说明超标审批未通过，当前没有获批依据；请向财务确认后续处理，不能承诺报销。（EXC-001）"
        )
    elif facts.approval == "absent" and facts.emergency is False:
        answer = (
            prefix
            + f"你已说明不是紧急公务。现有规则要求事前取得{reviewers[1]}的超标审批；条款中的事后补批针对紧急公务，不能直接套用，请向财务确认后续处理。（EXC-001）"
        )
    elif facts.approval == "absent" and facts.emergency is True and facts.elapsed_days is not None:
        days = int(window[1])
        audit.update(
            elapsed_days=facts.elapsed_days,
            window_days=days,
            within_window=facts.elapsed_days <= days,
        )
        if facts.elapsed_days <= days:
            answer = (
                prefix
                + f"按你已提供的费用发生时间，距发生费用{facts.elapsed_days}个自然日，仍在紧急公务费用发生后{days}个自然日内的补批申请窗口。可向{reviewers[1]}申请补批；提交申请不代表已批准，未获批不能承诺报销。（EXC-001）"
            )
        else:
            answer = (
                prefix
                + f"按你已提供的费用发生时间，已过{facts.elapsed_days}个自然日，超过条款中紧急公务{days}个自然日的补批申请窗口。现有规则没有自动延长依据，请向财务确认，不能承诺报销。（EXC-001）"
            )
    else:
        return None
    return PolicyReply(answer, {standard.chunk_id, exception.chunk_id}, audit)
