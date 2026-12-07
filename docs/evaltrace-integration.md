# EvalTrace 日常 PR 回归

本接入使用 EvalTrace 提交 `49ce9c1` 的差旅 t006 契约和 PR 比较核心。独立脚本位于 `scripts/evaltrace_pr_gate.py`，由 `export_clauseguard_pr_gate.py --case travel-hotel` 导出并按本仓库 Ruff 规则整理。

同仓库提交到 main 的 PR 会使用基线提交中的脚本及依赖锁，在独立进程调用两端的真实 `/api/v1/chat`。案例为上海住两晚、每晚 600 元、没有超标审批，完整答复应说明可申请 1000 元、自付 200 元并引用同版本 HOT-001、HOT-002。该用例来自已观察的开发回归数据。

基线通过且候选失败时，门禁标红并归档两份接口响应。调查任务核对报告摘要、PR、两端提交和脚本身份，再独立运行两次 API。相同退化及原始答复复现后记录 `reproduced_under_tested_change`。证据暂不定位到检索或生成阶段，stage 为 null。

接口失败、基线不通过、政策或依赖锁变化均返回 incomplete，不启动退化调查。所有调用使用固定本地测试身份、空模型密钥和内存数据库。正常 PR 通过后跳过调查。记录保存在 Actions 的 `evaltrace-travel-gate` 与 `evaltrace-travel-investigation` 产物中，保留 14 天。

首次安装的 PR 基线缺少脚本时会明确输出 Bootstrap 提示并跳过比较。安装阶段的验证由本地实际接口及单测承担；主分支获得脚本后的普通 PR 用于验收正常、受控退化和修复三条路径。工作流当前覆盖同仓库 PR。
