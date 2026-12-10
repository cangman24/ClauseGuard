# ClauseGuard

ClauseGuard 是一个基于 Python、FastAPI 和 LangGraph 的政策条款问答与写操作确认 Agent。项目复用自适应检索和工具执行框架，首个开发场景为企业差旅报销。

支持电商和差旅两种场景。差旅模式已接入条款问答、规则分流和版本引用，已支持报销单查询和持久化提案确认提交。

## 差旅场景开发

第一批虚构演示政策位于 [data/policies/travel](data/policies/travel)，包含交通、住宿、票据、时限及例外五篇文档，共 20 条条款，版本为 2026-12-v1。

[验收集](eval/dataset/travel_eval.jsonl) 共 20 条问题，覆盖单条款、跨条款、缺少条件和未收录政策四类。每条记录预期文档、条款编号和回答要点；追问类还记录缺失信息。金额、期限和审批规则均为自拟演示数据。

差旅语料已接入条款级切分，引用包含条款编号和版本。差旅模式的五路分流采用 travel_rules_v2 规则；问候与域外请求跳过检索，单条款执行一次检索，跨条款最多补检三轮。业务路径支持报销单查询及确认后提交，提案在数据库保存15分钟；保存草稿和撤回工具继续开发。跨条款案例可以同时要求先追问必要条件；未收录政策案例用于后续边界评测，不计入检索正例指标。

聊天检索会沿命中条款中的显式条款编号补齐同版本引用，最多追踪两层、保留六段证据；循环和不存在的引用会跳过。该步骤位于精排之后，不改变上述独立检索评测的口径。未配置生成模型或生成失败时，跨条款回答会摘录多条证据并逐条引用，保留缺票报备、宽限条件及人工复核限制。受支持的普通住宿费用由确定性计算模块给出额度测算；测算不代表审批通过或支付。

差旅检索将“退票/改签”归一到政策中的“退改签”，保留原始问题用于回答。住宿核算读取同版本条款中的限额，按分计算并校验总额等于可申请金额与自付金额之和。金额输入冲突、超标审批未知、多城市、多人、私人支出或外币等情况先追问，不自动合计。范围与复现方式见[差旅检索与费用计算](docs/travel-reliability.md)。

个人费用判断使用范围有限的规则追问：住宿缺城市、总金额或入住夜数，是否超期缺返程或提交日期，一等座/商务座缺超标审批情况时，先请求补充。一般政策、材料和流程查询直接说明规则。同一会话可分多次补充条件，明确的新请求和业务操作单独处理。自然语言识别仍有覆盖范围；已在虚构演示政策和官方模型环境做专项复验，真实企业政策仍待验证。

追问按条件分阶段进行：住宿超标后再问审批；超标席别先确认公务目的和审批结果，确有补批需要时再确认紧急情况与费用日期。票据抬头错误同时核对实际返程和拟提交日期，并给出更正要求。已给出的条件不重复询问。四条开发问题的新旧验收标准与依据见[追问校准说明](docs/clarification-calibration.md)。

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

重新启动后端并刷新网页，首页会显示差旅示例。可以依次询问「你好」「高铁二等座可以报销吗」「超过提交期限又缺电子票据还能补报吗」「帮我提交报销申请」「海外差旅酒店能报多少」。后三类分别验证跨条款、提交提案和无对应政策依据的路径。提交时需提供报销单号。

恢复电商场景时，将 ASSISTANT_DOMAIN 设为 ecommerce、KNOWLEDGE_DIR 设为 knowledge，并使用原电商集合。测试启动时固定默认场景，差旅测试使用独立数据库与显式场景配置。

## 体验报销确认

在仓库根目录运行 `.\.venv\Scripts\python.exe` -m scripts.seed_demo --travel，创建 u_demo 的模拟草稿 EXP10001（上海住宿两晚，合计1000元，票据已备齐）。重复运行种子命令会保留已有状态。

在新对话依次输入「查询报销单 EXP10001 状态」「提交报销申请 EXP10001」，核对确认卡片后点击确认，再查询状态。提交后进入待审核，不代表审批通过或支付。取消按钮会使当前提案失效；刷新或重启不会丢失未过期提案。

本机开发环境使用服务端固定的 u_demo 身份，请求体 user_id 不决定权限。远程或生产访问须配置 TRAVEL_API_USERS（用户ID到令牌的JSON映射），通过 Authorization Bearer 提供令牌。当前网页用于本机演示，尚未提供账号登录界面。

用户、会话、有效期和草稿快照在服务端校验。SQLite 提交采用写事务，PostgreSQL 使用行锁与条件更新。相同报销单的重复确认和不同提案只提交一次，提交、提案、审计与对话写入同一事务。本地自动建表，部署时使用 alembic upgrade head 添加差旅表。

## 本地运行

需要 Python 3.11 或 3.12 和 uv。以下命令从仓库根目录执行。

```powershell
uv sync --locked --extra dev
Copy-Item .env.example .env
uv run --no-sync uvicorn app.asgi:app --reload --port 8002
```

DeepSeek 密钥留空时使用离线回答。默认数据库为 SQLite。可通过 `uv sync --locked --extra dev --extra rerank` 安装本地 Embedding 和 Cross-Encoder 依赖。

本机保留了官方 API 与原学校服务两套配置；查看和切换方法见[本地模型配置](docs/model-profiles.md)。切换后需重启后端。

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

## 统一差旅评测

```powershell
uv run --no-sync python -m eval.runner --profile travel --task all
uv run --no-sync python -m eval.runner --profile travel --task all --llm
```

第一条固定使用离线哈希向量与词法精排，不调用模型。第二条使用当前模型与检索配置，产生实际回答供审核。两者均使用临时数据库和评测身份，不修改个人报销单。可通过 `--output` 指定报告路径。

报告包含 12 条开发分流样例、20 条开发问题中的 15 条正向检索样例、20 条 API 回答及提交去重验证，附代码、数据集和政策哈希。规则追问、金额计算、模型生成及降级分开计数。回答要点仍需逐例人工审核；执行检查通过不等于回答语义正确。开发集参与过调优，不能当独立留出集。Token 为当前应用计数，未覆盖完整链路计费。

新增 30 条政策合成留出问题（24 条有检索依据、6 条范围边界），使用以下命令。该集合在本轮检索修改前冻结并保存数据及政策哈希，不能通过此入口替换政策或自定义数据；不包含独立的五路分流标注。

```powershell
uv run --no-sync python -m eval.runner --profile travel --split observed --task all
```

留出样本由同一开发助手依据虚构政策编写，未用于本轮调参，不能代替外部人工采集的数据；查看结果后便属于已观察数据，后续优化仍需新验证集。执行检查失败会保留报告并返回退出码 1，不自动修改标注或降低要求。

差旅检索只将真实语义向量参与融合，哈希后端降级为 BM25；候选预算至少采用复杂检索预算，最终证据仍最多六段。有限词汇扩展仅用于检索，保留原问题用于回答。检索报告新增同预算对照（8 个候选、5 条精排、最多6段证据、单轮），与原 Recall@5 分开记录；该对照不等于完整多跳聊天效果。

已保存的逐例基线与口径见 [eval/MEASURED.md](eval/MEASURED.md)。默认 profile 为 ecommerce，原电商评测命令继续可用。

## 验证

```powershell
uv lock --check
uv run --no-sync ruff format --check .
uv run --no-sync ruff check .
uv run --no-sync mypy
uv run --no-sync pytest -q --cov=app --cov=eval --cov-report=term:skip-covered --cov-fail-under=70
uv run --no-sync python -m eval.runner --profile travel --task all
```

[自动化检查](.github/workflows/ci.yml) · [架构](docs/03-architecture.md) · [API](docs/06-api-reference.md) · [部署](docs/11-deployment.md)

差旅范围规则为有限的 `travel_rules_v2`，识别部分明确境外地点和客户宴请表达，同时处理紧邻地点的否定更正；不保证识别所有地名或复杂否定。生成前拒绝空证据、无条款元信息、混合版本及只有范围说明的证据。模型回答必须绑定本次检索的条款和版本，校验只查看实际引用证据。这是结构约束与模型核验，不能证明回答语义一定正确。

上一轮 30 条冻结样本已经查看并用于修复，当前请用 `--split observed` 作为回归验证；原 `holdout` 参数仅保留首次报告复现能力，不能再次当作未见样本。

## PostgreSQL 双实例确认验证

本机 Docker 正常运行，并已安装项目开发依赖后，在仓库根目录运行：

```powershell
.venv/Scripts/python.exe -m scripts.verify_postgres
```

命令创建独立的 PostgreSQL 16 容器、随机数据库密码和本机端口，执行迁移升降级，然后启动两个独立的生产模式 HTTP 后端。验证跨实例与重启确认、五轮每轮八请求并发去重、用户/会话隔离、过期、取消、草稿变化，以及审计写入失败时的全事务回滚与重试。结束后自动清理专用容器和临时数据库，不修改本机 `.env` 或 SQLite 演示数据。

结果位于 `scratch/postgres-verification.xml` 与 `.json`，CI 的 PostgreSQL 作业也保存这两份附件。默认 pytest 不启动 Docker，这组集成测试通过该命令单独执行。结果仅覆盖本机双后端与共享 PostgreSQL，不包含数据库高可用、断电恢复或生产压力测试。

生产 PostgreSQL 启动不再自动建表，先用显式 `DATABASE_URL` 执行 `alembic upgrade head`。单机与多实例 Compose 已配置迁移服务，后端等待迁移成功后启动；SQLite 本机演示继续自动初始化。

## 提交状态与票据邻近问题回归

差旅搜索文本可补充政策词汇；单轮保留显式精排主证据，多跳精排及证据充分性判断使用未补词的原始问题。保持既有候选和六段上下文上限，减少搜索补词对证据排序的干扰。复现已观察回归：

```powershell
.venv/Scripts/python.exe -m pytest tests/e2e/test_context_question.py -q -rxX
```

16 条问题来自 EvalTrace 已观察挑战集，不是新的独立数据。n03、p01/p02 及八条邻近问题须通过；p07 为尚未修复的精排覆盖缺口，p05/p06 已通过后续已观察回归，以严格 xfail 明示，仅允许既有证据缺口，执行错误仍失败。另有一条多跳发票更正措辞回归。常规 CI 绿色不能解释为这些已知问题已全部修复。


p05 后续修正将「递交」纳入既有提交/付款搜索条件，并排除付款凭证、证明、截图、记录、日期等材料修饰用法。首次八条合成验证曾发现发票金额错误问题退化，原始失败报告已保留；复核后的八条只作已观察回归，未修改题目或政策。这是有限词汇规则，不代表通用意图理解，仍需新的独立数据检验。


p06 后续修正仅在现有提交/付款条件中识别「上交」「打款」，继续排除打款凭证、证明、截图、记录、日期、金额等材料用法。通用标题补齐和分词精排试验未通过开发回归，均已撤回；当前精排算法和真实 Cross-Encoder 输入保持原样。新的六条合成针对性验证仅为 4/6，s02/s03 仍失败，没有整体精排准确率结论。
