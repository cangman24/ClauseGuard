"""Deterministic missing-field checks for individual travel-policy questions."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.agents.travel_safety import out_of_scope_reason
from app.schemas.chat import ChatMessage

CLARIFICATION_PREFIX = "为核对这笔差旅，请补充"
SEAT_PURPOSE_FIELD = "是否为公务出行"
SEAT_APPROVAL_FIELD = "是否已取得超标审批或申请补批，以及审批结果"
SEAT_EMERGENCY_FIELD = "是否属于紧急公务（如是，请提供费用发生日期）"
EXPENSE_DATE_FIELD = "费用发生日期（含年份，或说明几天前发生）"


@dataclass(frozen=True)
class SeatFacts:
    business: bool | None
    approval: str | None
    emergency: bool | None
    elapsed_days: int | None


def _latest_boolean(query: str, pattern: str) -> bool | None:
    found = list(re.finditer(pattern, query))
    return found[-1].lastgroup == "yes" if found else None


def _today_cst() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


def expense_elapsed_days(query: str) -> int | None:
    absolute = r"\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?"
    matches = list(
        re.finditer(
            rf"(?:费用发生(?:日期|时间)?|发生费用(?:日期|时间)?|费用日期)\s*[:：是为]?\s*({absolute})|"
            rf"({absolute})\s*(?:发生|产生|支付|支出)(?:了)?(?:费用)?",
            query,
        )
    )
    if matches:
        value = next(group for group in matches[-1].groups() if group)
        try:
            result = (_today_cst() - date(*map(int, re.findall(r"\d+", value)))).days
        except ValueError:
            return None
        return result if result >= 0 else None
    relative = r"大前天|前天|昨天|今天|\d+(?:个自然日|天)前"
    matches = list(
        re.finditer(
            rf"({relative})\s*(?:发生|产生|支付|支出|付款)|费用(?:是|在)?\s*({relative})", query
        )
    )
    if matches:
        value = next(group for group in matches[-1].groups() if group)
    elif len(query.splitlines()) > 1 and re.fullmatch(
        rf"(?:{relative})[。.\s]*", query.splitlines()[-1]
    ):
        value = query.splitlines()[-1].rstrip("。 .")
    else:
        return None
    known = {"今天": 0, "昨天": 1, "前天": 2, "大前天": 3}
    digits = re.search(r"\d+", value)
    return known[value] if value in known else int(digits[0]) if digits else None


def seat_facts(query: str) -> SeatFacts:
    business = _latest_boolean(
        query,
        r"(?P<no>不是因公|非公务|因私|私人出行|个人出行)|"
        r"(?P<yes>因公|公务|公差|出差审批|工作安排|公司安排)",
    )
    emergency = _latest_boolean(
        query, r"(?P<no>非紧急公务|不是紧急公务|不属于紧急公务|普通公务)|(?P<yes>紧急公务)"
    )
    approvals = list(
        re.finditer(
            r"(?P<absent>(?:没有|未取得|未获|无)超标审批|只有(?:普通)?出差审批|仅有(?:普通)?出差审批|未申请补批)|"
            r"(?P<rejected>超标审批(?:未通过|不通过|被拒|已拒绝)|(?:未通过|被拒的)超标审批|补批未通过)|"
            r"(?P<approved>(?:已取得|已获|已有|已经取得|已通过|已获得)超标审批|"
            r"超标审批(?:已|已经)?(?:通过|获批)|补批(?:已)?(?:通过|获批))|"
            r"(?P<pending>超标审批(?:还在|正在|尚在)?(?:审批中|待审批|待批)|已申请补批|补批中)",
            query,
        )
    )
    return SeatFacts(
        business,
        approvals[-1].lastgroup if approvals else None,
        emergency,
        expense_elapsed_days(query),
    )


def clarification_topic(query: str) -> str | None:
    if re.search(r"政策|规则|标准|上限|流程|手续|材料|如何|怎么|需要.*审批", query):
        return None
    if (
        re.search(r"一等座|商务座", query)
        and re.search(r"我|这笔|这次|这趟|买|乘坐|紧急公务", query)
        and re.search(r"能报|报销|可以报|能否|可否", query)
    ):
        return "seat"
    if (
        re.search(r"发票|票据", query)
        and re.search(r"抬头不对|抬头.{0,3}(?:错误|有误)|金额.{0,3}(?:错误|有误)", query)
        and re.search(r"赶得上|来得及|超期|逾期|期限|还.*报销", query)
    ):
        return "invoice_deadline"
    return None


def continue_policy_query(query: str, history: list[ChatMessage]) -> str:
    """Continue explicit clarification replies while keeping new requests separate."""
    if out_of_scope_reason(query):
        return query
    if not history or not history[-1].content.startswith(CLARIFICATION_PREFIX):
        return query
    requested = history[-1].content
    question = requested.split("。", 1)[0]
    bare_date = re.fullmatch(r"\s*(\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?)[。.\s]*", query)
    if bare_date and "、" not in question and "是否" not in question:
        for label in ("实际返程日期", "费用发生日期", "提交日期"):
            if label in question:
                query = f"{label}：{bare_date[1]}"
                break
    if "一等座" in requested and re.search(r"机票|二等座|酒店|住宿|订单", query):
        return query
    structured_reply = (
        (
            "日期" in requested
            and bool(
                re.search(
                    r"(?:返程|提交|费用发生)(?:日期)?\s*[:：是为]|费用(?:是|在)?(?:前天|昨天|今天)|\d{4}[-年/]",
                    query,
                )
            )
        )
        or (
            "费用发生" in requested
            and bool(re.fullmatch(r"(?:大前天|前天|昨天|今天|\d+天前)[。.\s]*", query))
        )
        or (
            bool(re.search(r"公务|审批", requested))
            and bool(re.search(r"因公|公务|因私|超标审批|补批", query))
        )
    )
    if re.search(r"帮我|查询|查一下|提交报销|保存|取消|撤回|海外|境外|日本|签证|报销单", query):
        return query
    reply = re.sub(r"(?:这样|那么|那)?(?:可以吗|对吗|能报吗)[?？。\s]*$", "", query)
    if not structured_reply and re.search(
        r"[?？]|如何|怎么|能否|帮我|查询|提交报销|保存|取消|撤回|"
        r"海外|境外|日本|签证|机票|高铁|车票|订单|发票|票据|报销单",
        reply,
    ):
        return query
    if not structured_reply and not re.search(
        r"\d|城市|入住|住宿|金额|夜数|返程|提交日期|审批|补批|批准|"
        r"北京|上海|广州|深圳|杭州|南京|合肥|其他城市",
        query,
    ):
        return query
    previous: list[str] = []
    index = len(history) - 1
    while (
        index > 0
        and history[index].role == "assistant"
        and history[index].content.startswith(CLARIFICATION_PREFIX)
        and history[index - 1].role == "user"
    ):
        previous.append(history[index - 1].content)
        index -= 2
    return "\n".join([*reversed(previous), query])


def missing_travel_fields(query: str) -> list[str]:
    """Ask only for fields needed by supported personal eligibility questions."""
    topic = clarification_topic(query)
    if topic == "seat":
        facts = seat_facts(query)
        if facts.business is False:
            return []
        fields = []
        if facts.business is None:
            fields.append(SEAT_PURPOSE_FIELD)
        if facts.approval is None:
            fields.append(SEAT_APPROVAL_FIELD)
        if fields:
            return fields
        if facts.approval == "absent":
            if facts.emergency is None:
                return [SEAT_EMERGENCY_FIELD if facts.elapsed_days is None else "是否属于紧急公务"]
            if facts.emergency and facts.elapsed_days is None:
                return [EXPENSE_DATE_FIELD]
        return []
    if not re.search(r"我|这笔|这次|这张|这趟", query):
        return []
    if re.search(r"政策|规则|标准|上限|流程|手续|材料|如何|怎么|需要.*审批", query):
        return []
    missing = []
    if (
        topic != "invoice_deadline"
        and re.search(r"住宿|酒店|房费", query)
        and re.search(r"多少|能报|报销", query)
    ):
        if not re.search(
            r"北京|上海|广州|深圳|杭州|南京|合肥|其他城市|"
            r"城市\s*[：:是为]\s*[\u4e00-\u9fff]+|"
            r"(?:在|去)[\u4e00-\u9fff]{2,6}(?:住|出差)",
            query,
        ):
            missing.append("出差城市")
        if not re.search(r"\d+(?:\.\d+)?\s*元", query):
            missing.append("住宿总金额")
        if not re.search(r"[\d一二三四五六七八九十两]+\s*(?:晚|夜)", query):
            missing.append("入住夜数")
    elif re.search(r"超期|逾期|过期", query) or topic == "invoice_deadline":
        date = r"(?:\d{4}[-年/])?\d{1,2}[-月/]\d{1,2}日?"
        if not re.search(rf"返程(?:日期)?\s*[：:是为]?\s*{date}|{date}\s*返程", query):
            missing.append("实际返程日期")
        if not re.search(rf"提交(?:日期)?\s*[：:是为]?\s*{date}|{date}\s*提交", query):
            missing.append("计划或实际提交日期")
    return missing
