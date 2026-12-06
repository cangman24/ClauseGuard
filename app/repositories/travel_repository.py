"""Persistent travel proposals and atomic business-key deduplication."""

import json
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ToolRisk
from app.core.exceptions import InvalidRequestError
from app.core.ids import new_id
from app.core.time import utcnow
from app.repositories.models import AuditLogRow, TravelExpenseRow, TravelProposalRow
from app.schemas.chat import ActionProposal
from app.tools.base import ToolContext


class TravelRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def snapshot(expense: TravelExpenseRow) -> dict:
        return {
            "expense_id": expense.expense_id,
            "user_id": expense.user_id,
            "city": expense.city,
            "nights": expense.nights,
            "amount_cents": expense.amount_cents,
            "return_date": expense.return_date,
            "invoice_ready": expense.invoice_ready,
            "version": expense.version,
        }

    async def visible_expense(self, expense_id: str, user_id: str) -> TravelExpenseRow:
        row = await self.session.scalar(
            select(TravelExpenseRow)
            .where(TravelExpenseRow.expense_id == expense_id, TravelExpenseRow.user_id == user_id)
            .with_for_update()
        )
        if row is None:
            raise InvalidRequestError("报销单不存在或无权访问。")
        return row

    async def propose(self, expense_id: str, context: ToolContext, ttl: int) -> ActionProposal:
        expense = await self.visible_expense(expense_id, context.user_id)
        if expense.status != "draft":
            raise InvalidRequestError("该报销单已经提交，不能再次发起提交提案。")
        if not expense.invoice_ready or expense.amount_cents <= 0 or expense.nights <= 0:
            raise InvalidRequestError("草稿缺少有效票据、金额或住宿夜数，请先补齐材料。")
        action_id = new_id("act_")
        self.session.add(
            TravelProposalRow(
                action_id=action_id,
                expense_id=expense_id,
                user_id=context.user_id,
                session_id=context.session_id,
                snapshot_json=json.dumps(
                    self.snapshot(expense), sort_keys=True, ensure_ascii=False
                ),
                expires_at=utcnow() + timedelta(seconds=ttl),
            )
        )
        await self.session.flush()
        return ActionProposal(
            action_id=action_id,
            tool_name="submit_expense",
            arguments={"expense_id": expense_id},
            risk=ToolRisk.WRITE,
            summary=(
                f"确认后提交报销单 {expense_id}：{expense.city}，{expense.nights} 晚，"
                f"合计 {expense.amount_cents / 100:.2f} 元，返程日期 {expense.return_date}，"
                "票据已备齐。提交后进入待审核状态，尚不代表审批通过或款项支付。"
            ),
        )

    async def proposal(self, action_id: str, context: ToolContext) -> TravelProposalRow:
        proposal = await self.session.scalar(
            select(TravelProposalRow)
            .where(TravelProposalRow.action_id == action_id)
            .with_for_update()
        )
        if (
            proposal is None
            or proposal.user_id != context.user_id
            or proposal.session_id != context.session_id
        ):
            raise InvalidRequestError("待确认提案不存在或无权确认。")
        if proposal.status != "executed":
            valid = await self.session.scalar(
                select(TravelProposalRow.action_id).where(
                    TravelProposalRow.action_id == action_id,
                    TravelProposalRow.status == "pending",
                    TravelProposalRow.expires_at > utcnow(),
                )
            )
            if valid is None:
                raise InvalidRequestError("待确认提案已失效或已过期，请重新发起。")
        return proposal

    async def confirm(self, expense_id: str, context: ToolContext) -> dict:
        if not context.confirmed_action_id:
            raise InvalidRequestError("提交报销申请需要有效的确认提案。")
        proposal = await self.proposal(context.confirmed_action_id, context)
        if proposal.expense_id != expense_id:
            raise InvalidRequestError("提案与报销单不匹配。")
        expense = await self.visible_expense(expense_id, context.user_id)
        if expense.status == "submitted":
            proposal.status = "executed"
            return {"expense_id": expense_id, "status": "submitted"}
        if proposal.status == "executed" or self.snapshot(expense) != json.loads(
            proposal.snapshot_json
        ):
            raise InvalidRequestError("草稿已变更，请重新发起并确认提案。")
        result = await self.session.execute(
            update(TravelExpenseRow)
            .where(
                TravelExpenseRow.expense_id == expense_id,
                TravelExpenseRow.user_id == context.user_id,
                TravelExpenseRow.status == "draft",
                TravelExpenseRow.version == expense.version,
            )
            .values(status="submitted", submitted_at=utcnow(), version=expense.version + 1)
            .returning(TravelExpenseRow.expense_id)
        )
        if result.scalar_one_or_none() != expense_id:
            raise InvalidRequestError("报销单状态已变更，请重新查询。")
        proposal.status = "executed"
        self.session.add(
            AuditLogRow(
                trace_id=context.trace_id,
                action="submit_expense",
                payload=json.dumps(
                    {
                        "expense_id": expense_id,
                        "action_id": proposal.action_id,
                        "user_id": context.user_id,
                    },
                    ensure_ascii=False,
                ),
            )
        )
        await self.session.flush()
        return {"expense_id": expense_id, "status": "submitted"}
