# 11 · 部署与运维

> 一句话：默认 Compose 使用 SQLite 和内置检索，单个容器即可启动 API 与 Web；Redis、Qdrant、Postgres 仍可按需接入；`.env` 不进镜像。

## 本章目录

1. [本地](#本地)
2. [Docker Compose](#docker-compose)
3. [生产检查清单](#生产检查清单)
4. [扩容、知识库、回滚](#扩容知识库回滚)

## 本地

SQLite + 内存向量，见 [02](02-getting-started.md)。

## Docker Compose

```bash
docker compose up --build -d
```

镜像和三种 Compose 均默认差旅模式。政策固定在 `/app/policies/travel`，与数据库卷 `/app/data` 分开；镜像包含五篇政策、评测入口和演示数据脚本，不包含本地密钥配置。

生产模式的聊天接口必须携带 Bearer 凭证。启动前配置 `TRAVEL_API_USERS`，其值为用户 ID 到自选令牌的 JSON 映射。种子报销单归属 `u_demo`；可使用 `docker compose exec api python -m scripts.seed_demo --travel` 创建。请求 `/api/v1/chat` 时，通过 `Authorization: Bearer <令牌>` 访问，正文中的 `user_id` 不能替代凭证。

网页尚未提供登录界面，直接打开容器网页不等于已登录。浏览器体验请使用 README 的本机开发方式；Docker 当前用于带凭证的 API 验证。

启动后可访问健康检查 `http://127.0.0.1:8000/api/v1/health`，停止服务使用 `docker compose down`。数据保存在 Compose volume `clauseguard-data` 中。

### 三种运行模式

| 模式 | Compose 文件 | 组件 | 适用场景 |
|---|---|---|---|
| 默认演示 | `docker-compose.yml` | API、前端、SQLite | 最少依赖，自动降级 |
| 单机生产 | `docker-compose.single.yml` | API、前端、PostgreSQL、Redis | 单节点长期运行 |
| 多实例生产 | `docker-compose.multi.yml` | Nginx、双 API、PostgreSQL、Redis、Qdrant | 扩容和共享状态 |

```bash
# 单机和多实例模式先设置数据库密码
export POSTGRES_PASSWORD='change-this-password'
docker compose -f docker-compose.single.yml up --build -d
docker compose -f docker-compose.multi.yml up --build -d
```

单机和多实例镜像会安装 `.[rerank]`。启用本地 Embedding / Cross-Encoder 时，首次启动可能下载模型；没有 LLM 密钥时仍会使用离线证据回答。

| 容器 | 作用 | API 依赖 |
|---|---|---|
| `api` | FastAPI | 8000 |

### 代码摘要

```yaml
# docker-compose.yml
api:
  environment:
    DATABASE_URL: sqlite+aiosqlite:///./data/local/app.db
    REDIS_URL: ""
    QDRANT_URL: ""
    APP_ENV: production
```

健康检查打 `http://127.0.0.1:8000/api/v1/health`。镜像非 root，先 COPY 再 `pip install .`。

## 生产检查清单

- [ ] `APP_ENV=production`，`LOG_LEVEL=INFO`
- [ ] `ADMIN_API_TOKEN` 已设
- [ ] `DATABASE_URL` 指向 Postgres，连接池已看过
- [ ] 真实 embedding 网关（否则对外以 BM25 为准）
- [ ] `pip install -e ".[rerank]"` 后重跑 retrieval，报告含 `hybrid+cross-encoder`
- [ ] `pip install -e ".[docs]"` 后用真实 PDF/扫描件验证 ingest；换切分后重跑 `--task retrieval`
- [x] `u_demo` / `anonymous` 全局读单已关闭
- [x] 差旅接口通过服务端令牌映射绑定用户，忽略请求体身份；真实账号系统与网页登录仍待接入
- [ ] liveness / readiness 分开（见 [08](08-reliability.md#探活)）
- [ ] 密钥不在日志、镜像、README
- [ ] 长期 Postgres 用 Alembic（PostgreSQL 生产启动已改为先迁移）

## 扩容、知识库、回滚

API 无粘滞：session 在 DB。进程内限流多副本不共享 → 生产配 Redis。Graph 每进程编译一次。

改 `knowledge/` 文档后重启 API。`chunk_id` 在同一切分结果下稳定，Qdrant upsert 覆盖。无 CMS。启用对应依赖后 ingest 可使用 Unstructured；系统包需要 poppler、tesseract（`chi_sim`）、处理 Office 时的 libreoffice。换解析器后重跑 `--task retrieval`。

应用无状态（除 DB）。回滚镜像即可。Alembic `0002` 添加退货表，`0003` 添加差旅报销与提案表；schema 回滚需显式 `downgrade`。

---

上一章 [10](10-evaluation.md) · 下一章 [12 · 限制](12-limitations.md)

## PostgreSQL 初始化与确认验证

镜像已包含 Alembic 文件。单机和多实例 Compose 的 `migrate` 服务先执行 `alembic upgrade head`，API 等待迁移成功；生产 PostgreSQL 后端不再通过 `create_all` 抢建表。开发与测试仍可自动初始化，SQLite 演示行为保持兼容。

独立验证命令为 `python -m scripts.verify_postgres`。它只操作自动创建的专用容器和 `clauseguard_verify` 数据库，使用真实 PostgreSQL、两个独立 Uvicorn 进程与 HTTP 请求。迁移验证会在该临时数据库上升到 head、降到 base、再升到 head；不要将手工业务库传给这组集成测试。

原子性测试通过 PostgreSQL 触发器拒绝审计 INSERT，在业务状态更新之后注入错误，预期返回工具错误 502，并验证报销单仍为 draft、提案仍为 pending、提交审计为零；移除触发器后用相同提案重试，最终仅产生一次提交。该测试没有证明数据库宕机高可用或外部支付幂等。
