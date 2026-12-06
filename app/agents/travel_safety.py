"""Bounded travel scope rules and structural evidence checks, not semantic proof."""

import re

from app.schemas.retrieval import RetrievedChunk

_FOREIGN = r"海外|境外|国外|日本|德国|法国|英国|美国|加拿大|澳大利亚|新加坡|韩国|泰国|东京|柏林|巴黎|伦敦|纽约|香港|澳门|台湾"


def out_of_scope_reason(query: str) -> str | None:
    # Explicit local corrections must not retain an immediately negated foreign location.
    text = re.sub(rf"(?:不是|不去|不在|并非)\s*(?:在|去)?(?:{_FOREIGN})", "", query)
    if re.search(_FOREIGN + r"|日元|签证", text, re.I):
        return "outside_mainland_policy"
    if re.search(r"招待|客户接待|接待客户|客户.*宴请|宴请.*客户|商务宴请", text):
        return "client_entertainment"
    if re.search(r"旅游|医疗|看病|挂号", text):
        return "unsupported_expense_category"
    return None


def policy_evidence_issue(chunks: list[RetrievedChunk]) -> str | None:
    if not chunks or not any(c.content.strip() for c in chunks):
        return "missing_evidence"
    if any(not c.clause_id or not c.policy_version or not c.content.strip() for c in chunks):
        return "unversioned_or_empty_clause"
    if len({c.policy_version for c in chunks}) != 1:
        return "mixed_policy_versions"
    if all(c.clause_id == "EXC-004" for c in chunks):
        return "scope_only_evidence"
    return None


def evidence_refusal(reason: str) -> dict:
    return {
        "final_answer": "现有条款证据不足或版本不一致，暂时无法可靠判断这笔差旅。请补充适用政策或向财务确认。",
        "refused": True,
        "citations": [],
        "extra": {"answer_origin": "evidence_refusal", "evidence_issue": reason},
    }
