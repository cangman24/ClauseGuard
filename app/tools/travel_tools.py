"""Travel expense lookup and confirmed submission tools."""

from pydantic import BaseModel, Field

from app.core.enums import ToolRisk
from app.core.request_scope import get_db_session
from app.repositories.travel_repository import TravelRepository
from app.schemas.agent import ToolResult
from app.tools.base import Tool, ToolContext


class ExpenseInput(BaseModel):
    expense_id: str = Field(pattern=r"^EXP[0-9]{5,}$", max_length=32)


class GetExpenseTool(Tool):
    name = "get_expense"
    description = "查询当前用户的报销单状态和草稿信息。"
    input_model = ExpenseInput

    async def execute(self, parsed: ExpenseInput, context: ToolContext) -> ToolResult:
        repository = TravelRepository(get_db_session())
        expense = await repository.visible_expense(parsed.expense_id, context.user_id)
        return ToolResult(
            name=self.name,
            success=True,
            output={
                **repository.snapshot(expense),
                "status": expense.status,
            },
        )


class SubmitExpenseTool(Tool):
    name = "submit_expense"
    description = "仅根据本人本会话中有效的确认提案提交报销申请。"
    input_model = ExpenseInput
    risk = ToolRisk.WRITE

    async def execute(self, parsed: ExpenseInput, context: ToolContext) -> ToolResult:
        output = await TravelRepository(get_db_session()).confirm(parsed.expense_id, context)
        return ToolResult(name=self.name, success=True, output=output)
