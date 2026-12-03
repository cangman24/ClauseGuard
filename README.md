# ClauseGuard

ClauseGuard 是一个基于 Python、FastAPI 和 LangGraph 的政策条款问答与写操作确认 Agent。项目复用自适应检索和工具执行框架，首个开发场景为企业差旅报销。

支持电商和差旅两种场景。差旅模式已接入条款问答、规则分流和版本引用，报销业务工具及持久化确认继续开发。

## 差旅场景开发

第一批虚构演示政策位于 [data/policies/travel](data/policies/travel)，包含交通、住宿、票据、时限及例外五篇文档，共 20 条条款，版本为 2026-12-v1。

[验收集](eval/dataset/travel_eval.jsonl) 共 20 条问题，覆盖单条款、跨条款、缺少条件和未收录政策四类。每条记录预期文档、条款编号和回答要点；追问类还记录缺失信息。金额、期限和审批规则均为自拟演示数据。

差旅语料已接入条款级切分，引用包含条款编号和版本。差旅模式的五路分流采用 travel_rules_v1 规则；问候与域外请求跳过检索，单条款执行一次检索，跨条款最多补检三轮。工具请求会明确返回尚未开通，不执行报销业务写入。跨条款案例可以同时要求先追问必要条件；未收录政策案例用于后续边界评测，不计入检索正例指标。

复现离线检索评测，在仓库根目录执行以下 PowerShell 命令。本地模型关闭时，报告会标注哈希向量和词法精排后端。

```powershell
$env:LOCAL_EMBEDDING_ENABLED = 'false'
$env:CROSS_ENCODER_ENABLED = 'false'
$env:UNSTRUCTURED_ENABLED = 'false'
.\.venv\Scripts\python.exe -m eval.runner --task retrieval --knowledge-dir data/policies/travel --dataset eval/dataset/travel_eval.jsonl
```

报告写入已有的 eval/reports 目录，包含文档指标、条款 Recall@5 和逐例漏召回条款。20 条问题中，15 条包含正向检索依据，5 条未收录政策问题单独留作边界验收。

独立检查差旅检索时，在另一个 PowerShell 窗口设置 KNOWLEDGE_DIR=data/policies/travel、QDRANT_COLLECTION=clauseguard_travel_v1，并用 8003 端口启动服务。POST /api/v1/admin/retrieve 接收 query 和 top_k，返回带 clause_id、policy_version 的证据。接口复用现有管理员鉴权；配置 ADMIN_API_TOKEN 后使用 x-admin-token 请求头。

## 启用差旅聊天

本地 .env 设置以下三个配置。Qdrant 集合与原场景分开，避免混用证据。

```dotenv
ASSISTANT_DOMAIN=travel
KNOWLEDGE_DIR=data/policies/travel
QDRANT_COLLECTION=clauseguard_travel_v1
```

重新启动后端并刷新网页，首页会显示差旅示例。可以依次询问「你好」「高铁二等座可以报销吗」「超过提交期限又缺电子票据还能补报吗」「帮我提交报销申请」「海外差旅酒店能报多少」。后三类分别验证跨条款、工具能力提示和无对应政策依据的路径。

恢复电商场景时，将 ASSISTANT_DOMAIN 设为 ecommerce、KNOWLEDGE_DIR 设为 knowledge，并使用原电商集合。测试启动时固定默认场景，差旅测试使用独立数据库与显式场景配置。

## 本地运行

需要 Python 3.11 或 3.12 和 uv。以下命令从仓库根目录执行。

```powershell
uv sync --locked --extra dev
Copy-Item .env.example .env
uv run --no-sync uvicorn app.asgi:app --reload --port 8002
```

DeepSeek 密钥留空时使用离线回答。默认数据库为 SQLite。可通过 `uv sync --locked --extra dev --extra rerank` 安装本地 Embedding 和 Cross-Encoder 依赖。

- API 文档位于 `http://127.0.0.1:8002/docs`。
- 健康检查位于 `http://127.0.0.1:8002/api/v1/health`。
- 终端对话入口为 `uv run --no-sync clauseguard`。

保持 API 运行，在另一个终端启动前端。Node.js 版本见[前端说明](frontend/README.md)。

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

浏览器打开 `http://127.0.0.1:5173`。运行 `npm.cmd run build` 后，FastAPI 也能从根路径提供构建后的前端。

## 验证

```powershell
uv lock --check
uv run --no-sync ruff format --check .
uv run --no-sync ruff check .
uv run --no-sync mypy
uv run --no-sync pytest -q --cov=app --cov=eval --cov-report=term:skip-covered --cov-fail-under=70
uv run --no-sync python -m eval.runner --task all
```

[自动化检查](.github/workflows/ci.yml) · [架构](docs/03-architecture.md) · [API](docs/06-api-reference.md) · [部署](docs/11-deployment.md)
