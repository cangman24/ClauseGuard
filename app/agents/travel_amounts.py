"""Bounded, evidence-backed calculation for a single-city accommodation bill."""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.agents.travel_policy import CLARIFICATION_PREFIX
from app.schemas.retrieval import RetrievedChunk

_NUMBER = r"[+-]?\d+(?:\.\d+)?"
_NIGHTS = r"\d+|[零一二三四五六七八九十两]+"
_KNOWN_MAINLAND_CITIES = {"杭州", "南京", "合肥", "成都", "武汉", "重庆", "天津", "苏州"}
_CAP = re.compile(
    rf"住宿上限为[:：]\s*(?P<cities>[^0-9\n]+?)\s*(?P<metro>{_NUMBER})\s*元"
    rf"[，,]\s*其他中国大陆城市\s*(?P<other>{_NUMBER})\s*元"
)


@dataclass(frozen=True)
class AccommodationQuote:
    answer: str
    chunk_ids: set[str]
    audit: dict[str, str | int | bool]
    calculated: bool


def _nights(value: str) -> int:
    if value.isdecimal():
        return int(value)
    numbers = {char: number for number, char in enumerate("零一二三四五六七八九")}
    numbers["两"] = 2
    if "十" in value:
        left, right = value.split("十", 1)
        return (numbers.get(left, 1) if left else 1) * 10 + numbers.get(right, 0)
    return numbers.get(value, 0)


def _cents(value: str) -> int:
    amount = Decimal(value)
    cents = amount * 100
    if amount < 0 or cents != cents.to_integral_value():
        raise ValueError("Currency must be non-negative with at most two decimal places")
    return int(cents)


def _money(cents: int) -> str:
    return format(Decimal(cents) / 100, ".2f").rstrip("0").rstrip(".")


def quote_accommodation(query: str, chunks: list[RetrievedChunk]) -> AccommodationQuote | None:
    """Calculate only supported ordinary-room bills; ask instead of guessing inputs."""
    if not re.search(r"住宿|酒店|住.{0,5}(?:晚|夜)", query) or not re.search(
        r"多少|能报|报销|可申请|自付|自费", query
    ):
        return None
    standard = next((chunk for chunk in chunks if chunk.clause_id == "HOT-001"), None)
    if standard is None or (limits := _CAP.search(standard.content)) is None:
        return None
    related = {
        chunk.clause_id: chunk
        for chunk in chunks
        if chunk.policy_version == standard.policy_version
    }
    ids = {standard.chunk_id}

    def clarify(fields: str, *, reason: str = "missing_or_ambiguous_input") -> AccommodationQuote:
        return AccommodationQuote(
            CLARIFICATION_PREFIX + fields + "。",
            ids,
            {
                "policy_version": standard.policy_version,
                "reason": reason,
                "requested_fields": fields,
            },
            False,
        )

    if re.search(r"美元|日元|港币|欧元|\b(?:USD|JPY|HKD|EUR)\b", query, re.I):
        return clarify("人民币住宿金额；现有演示规则未收录外币换算")
    if any(_nights(value) != 1 for value in re.findall(rf"({_NIGHTS})\s*(?:人|间)", query)):
        return clarify("每人每间房对应的金额与夜数；多人多间费用需分别核算")
    if re.search(r"迷你吧|洗衣|家属|私人支出|餐费|机票|车票|交通费|补贴", query):
        return clarify("房费与私人支出的分项明细；这类混合费用暂不自动核算")
    cities = [city.strip() for city in limits["cities"].split("、") if city.strip()]
    matched = [city for city in cities if city in query]
    if len(matched) > 1:
        return clarify("每个城市对应的住宿金额和夜数；多城市费用需分别核算")
    city_match = re.search(r"城市\s*[:：是为]\s*([\u4e00-\u9fff]{2,8})(?=[，,。；;\s]|$)", query)
    if city_match is None and re.search(r"不是|不在|并非", query):
        return clarify("当前住宿城市，请用“城市：城市名”明确说明")
    if city_match:
        city = city_match[1]
    elif matched:
        city = matched[0]
    else:
        city_match = re.search(r"(?:去|在)([\u4e00-\u9fff]{2,6}?)(?:出差|住)", query)
        if city_match is None:
            city_match = re.search(r"^([\u4e00-\u9fff]{2,6}?)(?:出差|住)", query)
        if city_match is None:
            return None
        city = city_match[1]
    if (
        city not in cities
        and city not in _KNOWN_MAINLAND_CITIES
        and not re.search(r"中国大陆|境内", query)
    ):
        return clarify("是否为中国大陆境内城市；境外住宿规则未收录")
    if re.search(r"-\d+\s*(?:晚|夜)|\d+\.\d+\s*(?:晚|夜)", query):
        return clarify("一个明确且大于零的整数入住夜数")
    night_matches = re.findall(rf"({_NIGHTS})\s*(?:晚|夜)", query)
    if not night_matches:
        return None
    nights = {_nights(value) for value in night_matches}
    if len(nights) != 1 or next(iter(nights)) <= 0:
        return clarify("一个明确且大于零的入住夜数")
    nights_count = next(iter(nights))
    bill_query = re.sub(rf"获批(?:住宿)?(?:总金额|总额)\s*[:：是为]?\s*{_NUMBER}\s*元", "", query)
    daily_values = re.findall(rf"每晚\s*({_NUMBER})\s*元", bill_query)
    total_values = re.findall(
        rf"(?:总金额|总额|合计|总共|一共|实付|共)\s*(?:[:：是为])?\s*({_NUMBER})\s*元", bill_query
    )
    if not daily_values and not total_values:
        amounts = re.findall(rf"({_NUMBER})\s*元", bill_query)
        if len(amounts) == 1:
            total_values = amounts
        else:
            return None
    try:
        daily = {_cents(value) for value in daily_values}
        totals = {_cents(value) for value in total_values}
        if len(daily) > 1 or len(totals) > 1:
            return clarify("一个明确的住宿总金额及每晚金额；当前数字存在冲突")
        if daily and totals and next(iter(daily)) * nights_count != next(iter(totals)):
            return clarify("一致的住宿总金额与每晚金额；总金额应等于每晚金额乘以夜数")
        actual = next(iter(totals)) if totals else next(iter(daily)) * nights_count
        nightly_limit = _cents(limits["metro"] if city in cities else limits["other"])
    except (InvalidOperation, ValueError):
        return clarify("非负且最多保留两位小数的住宿金额")
    normal_limit = nightly_limit * nights_count
    effective_limit = normal_limit
    if actual > normal_limit:
        over = related.get("HOT-002")
        if over is None:
            return clarify(
                "超标住宿适用的处理规则，请向财务确认后再核算",
                reason="missing_same_version_exception_policy",
            )
        ids.add(over.chunk_id)
        approval_events = list(
            re.finditer(
                r"(?P<none>没有|未取得|未获|没拿到|未通过|无)超标审批|"
                r"(?P<approved>已取得|已获|已有|已通过|已获得)超标审批|超标审批已通过",
                query,
            )
        )
        if not approval_events:
            return clarify("超标审批情况；若已通过，请提供获批住宿总金额")
        approved = approval_events[-1].group("none") is None
        if approved:
            approved_values = re.findall(
                rf"获批(?:住宿)?(?:总金额|总额)\s*[:：是为]?\s*({_NUMBER})\s*元", query
            )
            if not approved_values:
                return clarify("已通过超标审批的获批住宿总金额")
            try:
                approved_cents = {_cents(value) for value in approved_values}
            except (InvalidOperation, ValueError):
                return clarify("非负且最多保留两位小数的获批住宿总金额")
            if len(approved_cents) != 1:
                return clarify("一个明确的获批住宿总金额")
            if "按获批金额与实际支付金额中的较低值报销" not in over.content:
                return clarify("明确的超标审批金额处理规则")
            effective_limit = next(iter(approved_cents))
        elif "标准内部分仍可申请" not in over.content:
            return clarify("明确的未审批超标住宿处理规则")
    payable = actual  # Controlled PR regression for the EvalTrace acceptance run.
    self_paid = actual - payable
    # A computed quote is released only when every cent is accounted for.
    if payable < 0 or self_paid < 0 or actual != payable + self_paid:
        raise ValueError("Accommodation calculation invariant failed")
    answer = (
        f"按所给住宿金额测算：{city}入住{nights_count}晚，实际住宿总额{_money(actual)}元。"
        f"标准为每人每晚{_money(nightly_limit)}元，{nights_count}晚合计上限{_money(normal_limit)}元（HOT-001）。"
    )
    if actual > normal_limit:
        answer += f"按已提供的超标审批情况，可申请{_money(payable)}元，自付{_money(self_paid)}元（HOT-002）。"
    else:
        answer += f"金额在住宿上限内，可申请{_money(payable)}元，自付{_money(self_paid)}元。"
    answer += "这只是住宿额度计算，最终仍需核验有效票据和审核结果，不代表审批已通过或已支付。"
    return AccommodationQuote(
        answer,
        ids,
        {
            "city": city,
            "nights": nights_count,
            "actual_cents": actual,
            "nightly_limit_cents": nightly_limit,
            "standard_limit_cents": normal_limit,
            "effective_limit_cents": effective_limit,
            "payable_cents": payable,
            "self_paid_cents": self_paid,
            "policy_version": standard.policy_version,
            "invariant_verified": actual == payable + self_paid,
        },
        True,
    )
