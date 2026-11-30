# ClauseGuard

ClauseGuard 是一个基于 Python、FastAPI 和 LangGraph 的政策条款问答与写操作确认 Agent。项目复用自适应检索和工具执行框架，首个开发场景为企业差旅报销。

当前演示使用电商政策和示例订单验证既有的问答、引用和工具入口。差旅语料、条款级引用和持久化确认将在后续阶段接入。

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
