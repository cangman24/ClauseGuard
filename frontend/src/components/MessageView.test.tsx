import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { MessageView } from "./MessageView";
import type { Conversation } from "../types";

describe("answer presentation", () => {
  it("shows the answer and source without internal timing or route metadata", () => {
    const conversation: Conversation = {
      id: "chat-1",
      title: "退货政策",
      updatedAt: 0,
      messages: [{
        id: "answer-1",
        role: "assistant",
        state: "complete",
        content: "根据退货规则，质量问题可以申请售后。",
        strategy: "multi",
        latencyMs: 4200,
        citations: [{ chunk_id: "chunk-1", document_id: "policy-1", title: "退货规则", section: null, clause_id: "TRN-001", policy_version: "2026-12-v1" }],
      }],
    };
    const html = renderToStaticMarkup(
      <MessageView conversation={conversation} busy={false} onConfirm={() => {}} onCancel={() => {}} />,
    );
    expect(html).toContain("质量问题可以申请售后");
    expect(html).toContain("退货规则");
    expect(html).toContain("2026-12-v1");
    expect(html).toContain("TRN-001");
    expect(html).not.toContain("多跳检索");
    expect(html).not.toContain("4.2 秒");
  });
});

describe("expense submission confirmation copy", () => {
  function markup(toolName: string, summary: string, busy = false) {
    const conversation: Conversation = {
      id: "synthetic-action-chat", title: "确认测试", updatedAt: 0,
      messages: [{
        id: "synthetic-action-msg", role: "assistant", state: "complete",
        content: "保留原回答。",
        citations: [{ chunk_id: "chunk-1", document_id: "policy-1", title: "演示条款", section: null, clause_id: "HOT-001", policy_version: "2026-12-v1" }],
        pendingAction: { action_id: "synthetic-action", tool_name: toolName, arguments: {}, risk: "write", summary },
      }],
    };
    return renderToStaticMarkup(<MessageView conversation={conversation} busy={busy} onConfirm={() => {}} onCancel={() => {}} />);
  }

  it("uses submission-specific copy and displays the existing consequence on a separate line", () => {
    const detail = "确认后提交报销单 EXP10001：上海，2 晚，合计 1000.00 元，票据已备齐。";
    const after = "提交后进入待审核状态，尚不代表审批通过或款项支付。";
    const html = markup("submit_expense", detail + after);
    expect(html).toContain(">确认提交</button>");
    expect(html).toContain("<p>" + detail + "</p>");
    expect(html).toContain("<p>" + after + "</p>");
    expect(html.split(after)).toHaveLength(2);
    expect(html).toContain("保留原回答。");
    expect(html).toContain("演示条款");
    expect(html).toContain(">取消</button>");
  });

  it("adds a standalone consequence when missing and never duplicates the explicit line", () => {
    const note = "提交后进入待审核，不会自动付款。";
    const initial = "将提交虚构报销单。";
    expect(markup("submit_expense", initial)).toContain("<p>" + note + "</p>");
    const html = markup("submit_expense", initial + note, true);
    expect(html.split(note)).toHaveLength(2);
    expect(html).toContain('disabled="">确认提交</button>');
  });

  it("leaves other tool confirmations and their original summary unchanged", () => {
    const html = markup("cancel_order", "演示取消订单。");
    expect(html).toContain(">确认执行</button>");
    expect(html).toContain("<p>演示取消订单。</p>");
    expect(html).toContain(">取消</button>");
    expect(html).not.toContain("确认提交");
    expect(html).not.toContain("不会自动付款");
  });
});
