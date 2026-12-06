# 差旅开发基线（2026-12-06）

统一入口为 `python -m eval.runner --profile travel --task all`；显式添加 `--llm` 才调用当前配置的模型。逐例基线保存在 [baselines](baselines/)，包含源码、依赖锁、政策、问题集和路由集指纹。机器检查失败时命令退出码为 1，CI 保存报告为工作流附件。

当前样本是参与过调优的开发回归集，12 条分流样例和 20 条问答问题；其中 15 条有正向检索依据，5 条为未收录政策边界。不是独立留出集，不与历史电商数据集横向比较。

离线基线的稠密路是哈希向量，精排为词法降级。分流、执行检查、检索指标分开记录；规则追问、确定性计算、模型生成与降级来源也分开计数。模型校验失败触发的修正流程可能含摘录降级，单独标记为 self_correction_pipeline。

回答要点须逐例人工审核，`semantic_accuracy` 为 null 不代表准确率为零或满分。当前 Token 计数不覆盖完整检索改写、判据与修正调用，不能用于完整成本结论。SQLite 容器验证不等于 PostgreSQL 多实例验证。

## 本轮记录

- [最终源码模型报告](baselines/travel_model_20261206.json)：源码提交 `45018db`，官方 `deepseek-flash`；20 条问答与提交执行检查通过，来源分布为 {"model_generation": 7, "self_correction_pipeline": 2, "deterministic_calculation": 1, "deterministic_policy_guidance": 1, "policy_clarification": 4, "scope_rule": 5}。语义审核仍为 pending，首轮问题保留，不以一次重跑结果覆盖。
- [离线基线](baselines/travel_offline_20261206.json)：源码提交 `45018db`，12/12 分流符合开发标注；20/20 问答完成执行检查，提交审计 1 条。均不代表模型语义准确率。
- [首轮模型原始报告](baselines/travel_model_initial_20261206.json)：源码提交 `edf4f58`，官方 `deepseek-flash`；8 条模型生成、1 条修正流程、1 条确定性计算、1 条规则说明、4 条追问、5 条范围拒答。t007 含两个替换字符，并缺 TRN-002 引用；t009 缺 INV-001 引用，保留原始输出供后续诊断。该轮报告已落盘，但旧打印逻辑因 Windows GBK 字符集报错，现已修正并新增回归测试。

离线独立检索含 15 条正例，指标按既有检索评测口径计算，不包含聊天链路精排后的显式条款引用扩展。

| 后端 | 文档 P@1 | 文档 R@3 | 条款 Recall@5 |
| --- | --- | --- | --- |
| BM25 | 100.0% | 87.78% | 75.86% |
| 哈希向量 | 26.67% | 51.11% | 27.59% |
| BM25 + 哈希向量 + RRF | 86.67% | 87.78% | 68.97% |
| 混合召回 + 词法精排 | 100.0% | 87.78% | 75.86% |

文档命中不等于条款齐全，离线的哈希融合也未优于 BM25。此轮没有加载 BGE 或 Cross-Encoder，不能据此评价两者效果。追问和直接范围拒答可能主动跳过检索，回答中的 `missing_expected_clause_ids` 用于审核，不自动当作这些路径的失败。

本机验证为 297 项后端测试通过、覆盖率 80.15%，前端 3 项测试与生产构建通过。Docker 完成禁网离线评测，带凭证 HTTP 验证了条款引用、提案跨重启保留及重复确认只提交一次。PostgreSQL 双实例和真实企业政策仍待验证。

---

## 历史电商记录

以下记录使用旧电商语料与任务，仅作为历史材料保留。原始报告未随仓库存档，不能支撑差旅场景的效果。

### 电商实测数字（2026-08-22）

完整测评报告（数据集、消融、口径）：[`docs/14-evaluation-report.md`](../docs/14-evaluation-report.md)。

命令：`HF_HUB_OFFLINE=1 python -m eval.runner --task all --llm`  
模型：DeepSeek `deepseek-chat`（API 上的 DeepSeek-V3）  
精排：本地 Cross-Encoder `BAAI/bge-reranker-base`（已加载）  
召回稠密路：本地 `BAAI/bge-small-zh-v1.5`（512 维，本轮 JSON 的 `dense_backend`）

> 本轮报告的标识是 `all_20260822T121308Z.json`。`eval/reports/*.json` 已在 `.gitignore` 中忽略、不随仓库分发，所以仓库里看不到报告本体；本文数字即该轮口径，复现命令与依赖版本见上。

上一轮 hash 对照（同日更早，报告标识 `all_20260822T042748Z.json`，同样不入库）：仅向量 Hit@1 **3.1%**。本轮已换成 small，不再把 Hybrid 当成 hash。

## 可以直接写进简历的

- 100 条意图：关键词规则 51% → 无覆盖 `intent_v1` 85% / `intent_v2` 86% → `intent_v3`+歧义覆盖 **100%**（≥97%）
- 65 条政策检索 / 39 篇文档：BM25 **Precision@1 76.9%**、**Recall@3 90.0%**、MRR **0.84**
- 仅 `bge-small-zh-v1.5`：**P@1 83.1%**、**R@3 94.6%**、MRR **0.89**
- BM25 + small + RRF：与仅 small 相同（**83.1 / 94.6 / 0.89**）
- Hybrid + Cross-Encoder：**P@1 89.2%**、**R@3 97.7%**、MRR **0.94**（相对纯 BM25 +12.3 / +7.7 个百分点）
- 生成 65 条（同模型裁判）：无检索 Faithfulness **80%** / 幻觉 **20%** → RAG **96.9%** / **3.1%** → RAG+自纠错 **100%** / **0%**（&lt;4%）；相对下降 **100%**（≥62%）；RAG 关键词 **95.4%**
- E2E 16 条：拒答 100%、工具路径 100%；关键词命中 **9/11（81.8%）**；P50 **4.9s** / P95 **5.8s**（n=16 离散分位；最慢 e02 11.1s）
- pytest：**154 passed**（2026-10-10 下午复测；演进为 49 → 75 → 154，新增的是 `eval` 指标与检索核心路径（cache / self_rag / query_rewrite / vector / tokenizer）的单测，不改动任何业务数字）

## 不要写

- 不要把本轮 E2E 关键词写成 100%（9/11）
- 意图 100% 含覆盖层，不是纯 LLM
- 不要把 RRF 说成「一定优于单路」：本 65 条上 RRF 与仅 small 数字相同，增益来自 Cross-Encoder
- 不要把本轮数字写成 bge-m3（没用过，权重已删）

## 生成 / 幻觉

65 条 `--task generation --llm`（2026-08-22 12:13Z）：无检索 Faithfulness 80%、幻觉 20%、关键词 36.9%；RAG 96.9% / 3.1% / 95.4%；RAG+自纠错 100% / 0% / 95.4%。相对下降 100%。同模型裁判偏乐观。

## 面试时主动说的限制

- 意图 100% 含覆盖层：DeepSeek 先分类，再对转人工/政策 vs 退换货等高混淆短语纠偏。覆盖层在 100 条金标上单独也是 100%。
- 稠密路是 **bge-small-zh-v1.5**（~90MB），不是 bge-m3。
- 同日 hash 对照 Hit@1 仅 3.1%；接上 small 后仅向量 P@1 已到 83.1%。
- 国内需 `HF_ENDPOINT=https://hf-mirror.com` 才能拉 CE / small 权重；本轮离线加载缓存。
