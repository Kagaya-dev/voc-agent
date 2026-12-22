# 把差评变成改版动作：亚马逊 VOC 归因 Agent（服务化版）

[![ci](https://github.com/Kagaya-dev/voc-agent/actions/workflows/ci.yml/badge.svg?branch=feat/ingest-and-stats)](https://github.com/Kagaya-dev/voc-agent/actions/workflows/ci.yml)
[![tests](https://img.shields.io/badge/tests-15%20passed-brightgreen)](tests/)
[![python](https://img.shields.io/badge/python-3.12-blue)](pyproject.toml)
[![stack](https://img.shields.io/badge/FastAPI%20%2B%20LangGraph%20%2B%20Postgres%20%2B%20React-4b5563)](#技术栈)

给它一个 ASIN，它**自己决定**先查什么、抽多少、要不要回头看，然后输出**「改哪张图、哪句五点、哪道工序」**，每条都带可核对的原文证据；有副作用的动作**停下来等人审批**，执行后写回改版单，30/90 天后自动回看。带 Web 工作台——不是一次性报告生成器。

---

## 架构

```mermaid
graph LR
  subgraph 浏览器
    UI[React 工作台<br/>概览 / 运行详情 / 审批 / 审计]
  end
  subgraph 服务端
    API[FastAPI<br/>REST + 静态托管]
    WK[worker<br/>轮询 jobs 队列]
    LB[LangGraph<br/>planner → act → analyze → propose → approve → execute → observe → report]
  end
  subgraph 数据面
    PG[(Postgres 16<br/>runs/steps/actions/observations/audit/artifacts + checkpoint)]
    PQ[(DuckDB 读 parquet<br/>Amazon Reviews 2023)]
    FS[reports/ data/extracted/ data/memory/]
  end
  UI -->|/api/*| API
  API -->|写 run 行 + 投 job| PG
  WK -->|SKIP LOCKED 取 job| PG
  WK --> LB
  LB -->|工具查询| PQ
  LB -->|节点落库 + interrupt| PG
  LB --> FS
  API -->|回看/审批| PG
```

**为什么拆成三个进程，而不是一个大脚本：**

| 拆分 | 理由 | 面试里会被追问 |
|---|---|---|
| API 只写库 + 投 job，**不跑 agent** | 一次分析 2 分钟、烧 token，HTTP 长连接扛不住；进程重启=任务丢失 | "你的长任务怎么跑？" |
| worker 独立进程 + `jobs` 表 + `FOR UPDATE SKIP LOCKED` | 可水平加 worker；崩溃后 job 回到队列；不需要 Redis | "为什么不用 Celery/Redis？" |
| LangGraph checkpoint 落 Postgres | 审批要跨请求、跨进程恢复；内存 saver 一重启就没了 | "中断怎么恢复？" |

## 技术栈

| 层 | 选型 | 为什么 |
|---|---|---|
| Agent 编排 | **LangGraph 1.x** | 有环、有中断（`interrupt`/`Command(resume)`）、checkpoint 可持久化——这三件事 chains 做不了 |
| 模型 | DeepSeek（OpenAI 兼容） | 结构化输出稳定、便宜；抽取 456 条约 ¥2 |
| 数据 | **DuckDB 直读 parquet**（5.8GB 原始 → 按 ASIN 物化成 MB 级缓存） | 不建仓、不导入，列存扫描快；`COPY` 一次把 4 分钟压到 0.7 秒 |
| 数据集 | Amazon Reviews 2023（UCSD） | 真实、可引用、含 `parent_asin`（变体归并）+ `features`（五点）+ 评论图片 |
| 服务 | FastAPI + Pydantic v2 | 类型即文档；`/api/docs` 可直接给面试官点 |
| 存储 | **Postgres 16**（`langgraph-checkpoint-postgres`） | 业务表 + 运行状态一张库；审计可用 SQL 查 |
| 前端 | React 19 + Tailwind 4（Vite 构建，FastAPI 托管） | 零额外服务；`npm run build` 后由 API 直接发 |
| 部署 | docker compose（pgvector 镜像内置 `vector` 扩展） | 一条命令起库；容器内跑 API 的 Dockerfile 也在 |

## 一个 run 里发生了什么

```mermaid
graph TD
  S([ASIN]) --> P[planner<br/>决定下一步做什么]
  P -->|act| A[工具调用<br/>query_reviews / theme_trend / find_theme / variant_breakdown]
  A -->|结果喂回| P
  P -->|analyze| X[LLM 结构化抽取<br/>受控词表 + 证据逐字校验]
  X --> P
  P -->|propose| PR[动作清单<br/>根因 → 改版动作]
  PR --> H{{interrupt<br/>等人审批}}
  H -->|resume: approved| E[execute<br/>写改版单 + 回填状态]
  E --> O[observe<br/>90 天窗口对比 + 写入记忆]
  O --> R[report<br/>agent 报告 + 改版单]
  R --> F([END])
```

四个决定它"是 agent 而不是脚本"的东西：

| 机制 | 落在哪 | 为什么必须 |
|---|---|---|
| **规划循环** | `planner` 按 `hops` 决策，`MAX_HOPS=8` | 样本不足时要能换查法，不是跑完就完 |
| **工具必须失败得干净** | `tools.dispatch` 任何异常 → `{"ok": false}` | 一个 DuckDB 报错不该让整个 run 崩掉 |
| **人工中断** | `approve` 节点 `interrupt({...})`，`Command(resume=...)` 续跑 | 改 listing 是要花钱的动作，不能自动执行 |
| **持久状态 + 记忆** | Postgres checkpointer + `data/memory/<asin>.json` | 断点续跑；第二轮知道上一轮试过什么 |

## 实测结果（不是示意图）

样本：`B07PYB8F1G`（Hanes 男士内裤，美国站）。近 24 个月窗口内 **1,388 条 1~3 星差评**，本次抽取 **456 条**（覆盖 **33%**，结论按抽样看待），**65 个变体**，2021-09 ~ 2023-08，抽出 **808 个痛点**。

| 现象分类 | 次数 |
|---|---|
| 材质/手感 | 182 |
| 尺寸/版型 | 168 |
| 耐久/开线/变形 | 119 |

真正给老板看的是**根因视图**——按"卖家能改的那件事"重新聚合：

| 根因 | 次数 | 占比 | 由哪些现象拼成 |
|---|---|---|---|
| 面料克重/供应商变更 | **193** | 23.9% | 整体品质下滑×71、面料过薄×62、手感粗糙×35 |
| 尺码标准与变体标注 | **168** | 20.8% | 偏小×78、尺码不一致×48、偏大×42 |
| 弹力带规格/工艺 | **154** | 19.1% | 弹力带失效×101、松垮/无弹力×26、勒痕/过紧×24 |

**弹力带**这个根因被"做工"和"舒适度"两个分类切碎时，每一块都进不了前三；合并后比最大的单项（偏小 78 次）还大——**这是分类法的问题，不是数据的问题**。

一轮 agent 的真实开销：**3 次规划跳转、2,827 tokens、3 条候选动作、1 次人工审批、2 条回看**，端到端约 2 分钟（含 456 条抽取复用与窗口对比）。

## 四个不变量（都有代码/数据库守着）

1. **证据必须是原文子串。** `evidence` 强制从评论原文逐字复制，<20 字符或不在原文里直接判失败。实测 **97.6%** 命中（改写/拼接/过短全部被自动揪出）——命中率是**校验出来的**，不是"看起来挺像"。
2. **工具永远不抛异常。** 异常一律转 `{"ok": false, "error": ...}` 交给 planner，由它决定换查法还是放弃。
3. **没有分析不许提案；没有审批不许执行。** `propose` 检查 `analysis`，`execute` 只执行 `approved` 里点过名的动作；**审批人不能为空**是数据库触发器（`assert_decided_by`）在管，不靠应用自觉。
4. **执行 = 写改版单，不是直连后台。** 没有 Amazon 写权限，也不该有——`execute` 生成可 diff 的改版单 + 回填执行状态，这是企业里最诚实的边界。

## 五个不那么显然的判断

**① 受控词表，而不是让模型自由发挥。** 只加"从 13 个固定标签里选"，`尺寸/版型` 从 23 次涨到 45 次；自由 `sub_issue` 再用代码归并，19 个模型自创标签被合并回受控词。**结构化治 70%，剩下 30% 靠代码兜底。**

**② 同一个词可能是两个相反的动作。** `舒适度/勒痕` 下 `松垮/无弹力`（要**加强**弹力）与 `勒痕/过紧`（要**放松**弹力）被模型混进同一个桶，而前者 26 次 > 后者 24 次。若只按"舒适度"给建议，会让一个"往下掉"的顾客去放松弹力——**加重问题**。所以在白名单层就把方向拆开。

**③ 可执行性加权挂在"动作"上，不挂在"分类"上。** `整体品质下滑`（换供应商，周期长）系数 0.5，`开线脱线`（下批加固）0.9。改这一条，top-1 从"材质"翻到"尺寸"——所以报告带一张**排序稳健性表**，标明哪条是数据驱动、哪条是判断驱动。

**④ 采样偏倚要先证明自己不存在。** 按 `helpful_vote` 排序会拿到 2010–2012 年的评论（老评论票数高）；按"近 24 个月"才是 2021–2023——这才是差评最密集的窗口。报告写明时间窗，不用"累计差评"含糊过去。

**⑤ 回看是"窗口对比"，不是因果。** `theme_trend` 输出 `small_sample` 标记；没有真实放量就没有 A/B，所以报告与页面都明写"这不能证明改版有效"。

## 性能：一次 COPY 把 4 分钟变 0.7 秒

`reviews.parquet` 5.8GB，`observe` 要对多个根因各做一次窗口对比，每次都全表扫 = **240s 没跑完**。

改法：**按 ASIN 物化**。首次访问把该 ASIN 的行 `COPY` 成 `data/cache/<asin>.parquet`（几 MB），之后所有工具都读小表。

| | 之前 | 之后 |
|---|---|---|
| `observe` | 4 分钟以上 | **0.7s**（第二次起） |
| 扫描量 | 每次 5.8GB | 首次一次，之后 ~MB |

![概览](docs/screenshots/dashboard.png)

| 待审批（勾选 + 备注 + 原文证据） | 已执行（回看 / 产物 / 审计） |
|---|---|
| ![待审批](docs/screenshots/run-awaiting.png) | ![已执行](docs/screenshots/run-executed.png) |

## 并发与分布式（单进程跑通 ≠ 服务扛得住）

这一层做了五件事，每件都能在本地复现：

- **多协程 worker**：`scripts/worker.py` 一个进程起 `WORKER_CONCURRENCY` 个消费者，共享连接池；
- **抢单靠数据库，不靠内存**：`pg.claim_job` 用 `FOR UPDATE SKIP LOCKED`
  （`WITH ... UPDATE ... RETURNING` 一条语句完成"挑最早 + 抢占"），两个 worker 同时抢不会双领；
- **租约 + 僵尸回收**：领任务时写 `lease_expires_at`，worker 心跳续租；超过租约没续的，
  `pg.reap_expired` 收回队列（重试 3 次仍失败才置 `failed`）；
- **同 ASIN 互斥**：`ux_runs_active_asin` 是部分唯一索引（`status IN ('queued','running')`），
  重复投递在**数据库层**挡住并返回 409，不靠前端拦截；
- **全局限流**：`ratelimit.py` 双桶（RPM/TPM）+ 真实用量回灌，429 指数退避。

顺序上也容易踩坑：**先租约、再执行、最后清租约**。反过来一旦进程被杀，任务会永远卡在
`running`——这正是压测抓到的形态之一（见 `docs/ENGINEERING.md`）。

## RAG：让"依据"可校验，而不是把向量库接上

知识库 24 张卡（13 张主题卡 / 5 张政策卡 / 6 张先例卡）。`kb.py` 用**字符 bigram BM25** 检索，
命中结果挂到每个改版动作的 `citations` 上，报告与前端都能看到"这条建议依据的是哪张卡"。

不用向量库的理由写在代码注释里：几十张卡时向量召回优势体现不出来，却引入 embedding 服务、
维度、批次漂移三处故障源；bigram BM25 能给出每个词的贡献分，"为什么检索到这张卡"可逐词回溯。
规模上万级卡再换 `pgvector`，`search(query, aspect, k)` 接口不变——先做对，再做快。

**引用校验**是这层的重点：`kb.validate()` 检查每条引用的 id 是否真实存在，
统计"有依据的动作数 / 引用有效率"。编造的引用过不了这条规则——
把"可解释"变成可测的数字，而不是 PPT 上的形容词。

引用不是只写在 `why` 文本里：`actions.citations`（jsonb）随动作一起落库，
API 原样返回，前端在每张动作卡上显示"依据 `kb-fit-01`（主题卡，相关度 1.00）"。
迁移在 `db/migrations/0002_actions_citations.sql`——"界面上看得到"必须等于"数据里存着"。

## 压测：六个 bug 与一组诚实的数字

端到端压测（本机、单模型网关、`limit=30`、2 个并发槽）：

| 项 | 实测 |
|---|---|
| 单 run（含模型调用） | p50 **193s** / p95 204s |
| 吞吐 | **0.61 run/分钟** |
| 队列等待 | p50 291s / p95 591s——等待涨起来就是"该加 worker"的信号 |
| 失败 / 同 ASIN 重复投递 | 0 / 全部 409（`blocked_by_mutex` 有计数） |

这组数字只在本机 + 单网关 + `limit=30` 下成立，换机器要重测；我不把并发写成 1000。
压测最大的产出不是数字，是**六个 bug**：时间戳用本地时间写进 `timestamptz`（虚高 8 小时）、
reaper 漏掉 `lease_expires_at IS NULL` 的僵尸任务、同 ASIN 竞态只在应用层挡、409 没计数、
**失败被记成成功**（`failed=0` 却每个 run 都写着"规划失败"）、
容器里 `127.0.0.1` 指向容器自己导致模型全 401。

> 第 5 条最值得讲：**指标会撒谎**。失败被写成成功时，吞吐、成功率、p95 一起失去意义——
> 所以顺序是"先修状态机，再看数字"。完整过程见 `docs/ENGINEERING.md`，评测口径见 `docs/EVAL.md`。

## 快速开始

### A. 一条命令（Docker，推荐交作业/演示）

```bash
cp .env.example .env            # 填 DEEPSEEK_API_KEY
docker compose up -d --build    # db + api + worker（首启约 2 分钟）
open http://127.0.0.1:8000
```

db 容器首启自动跑 `db/schema.sql`；`data/`、`reports/` 以卷挂载（镜像不带数据）。

**登录**：`demo@voc.local` / `demo1234`（租户 `demo`，有历史 run）；`acme@voc.local` / `demo1234`
（租户 `acme`，空的）——用来现场演示"另一个租户看不见"，不是把密码写死在代码里，
生产要换 SSO，见「已知局限」。

> **模型网关在宿主机的本机地址时**（常见：本地开代理/网关），容器里的 `127.0.0.1` 指向容器自身。
> compose 已默认走 `host.docker.internal:3425` + `host-gateway`；用云 API 时覆盖：
> `DOCKER_LLM_BASE_URL=https://api.deepseek.com/v1 docker compose up -d`。
> 这条踩过：容器里全是 401，宿主进程却正常——`docs/ENGINEERING.md` 第 6 条。

### B. 本地开发（三个进程，便于改代码）

```bash
git clone <repo> && cd voc-agent
cp .env.example .env              # 填 DEEPSEEK_API_KEY

# 1) 数据 + 模型
uv sync
uv run python scripts/ingest.py --src data/raw/Clothing_Shoes_and_Jewelry.jsonl.gz \
    --out data/reviews.parquet --limit 6000000

# 2) 库（Postgres 16 + 建表 + checkpoint 表）
docker compose up -d db
uv run python scripts/migrate.py

# 3) 前端构建（产物由 API 托管，不需要单独起前端服务）
cd web && npm install && npm run build && cd ..

# 4) 起服务
uv run uvicorn app.main:app --port 8000       # 终端 1
uv run python scripts/worker.py               # 终端 2
# 打开 http://127.0.0.1:8000
```

不想用页面也行，CLI 同一条链路：

```bash
uv run python scripts/agent_run.py --asin B07PYB8F1G --limit 456 --approve A1,A2 --note "先改尺码表"
uv run python scripts/observe.py --asin B07PYB8F1G
```

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 版本、库是否连上、checkpointer、模型名 |
| GET | `/api/metrics` | 概览指标（运行数/待审批/证据命中率/根因 Top） |
| GET | `/api/runs?limit=` | 运行列表 |
| POST | `/api/runs` | 建 run 并投 job（`{asin, limit, months}`） |
| GET | `/api/runs/{id}` | 详情：时间线、动作+**原文证据**、回看、产物、审计 |
| POST | `/api/runs/{id}/approve` | 审批（`{approved:[], rejected:[], note}`）— 投 resume job |
| GET | `/api/actions?status=` | 跨 run 的待办动作（按状态筛） |
| GET | `/api/jobs/{id}` | job 状态与错误 |
| GET | `/api/audit` | 审计日志 |
| POST | `/api/auth/login` | `{email, password}` → HttpOnly Cookie（`voc_token`，12h） |
| POST | `/api/auth/logout` · GET `/api/auth/me` | 退出 / 当前身份（`user, tenant_id, role`） |
| POST | `/api/auth/logout-all` | 踢掉这个账号的**所有**会话（令牌版本号 +1，旧 Cookie 立刻失效） |
| POST | `/api/auth/password` | 改密码（`{old, new}`，≥8 位）；成功后同样吊销旧会话 |
| GET | `/api/auth/users` · POST `/api/auth/users/{id}/active` | 本租户用户列表 / 停用启用（不能停自己） |
| POST | `/api/runs/{id}/writeback` | 把**已批准**动作写回（`{dry_run:true}` 默认只出改版单；幂等） |
| GET | `/api/runs/{id}/writeback` | 本次运行的写回记录（改前快照、diff 要点、状态） |
| POST | `/api/runs/{id}/rollback` | 回滚已写入的记录（**仅 owner**，逆序、幂等） |

交互式文档：`http://127.0.0.1:8000/api/docs`

**所有 `/api/*` 都需要登录**（`/api/health`、`/api/auth/login` 除外）。启动时有个路由自检：
任何 `/api` 路由没挂鉴权依赖就直接启动失败——"忘了加鉴权"是这种项目最典型的洞。

## 前端（4 个页面）

| 页面 | 内容 |
|---|---|
| 概览 | 4 个 KPI（运行/待审批/已执行/证据命中率）、根因分布、最近回看、最近运行（4s 轮询） |
| 新建运行 | ASIN + 抽取上限 + 月份窗口 → 投 job |
| 运行详情 | 时间线、动作卡（含**原文证据引用**、审批备注）、回看（90 天窗口对比）产物、工具调用、审计；`awaiting_approval` 时出现勾选+备注+「批准并执行」 |
| 审计日志 | 谁在什么时候批了什么 |

## 数据库

9 张表：`asins` `runs` `run_steps` `findings` `actions` `observations` `jobs` `audit_log` `artifacts`，外加 `langgraph-checkpoint-postgres` 自建的 checkpoint 表。

三个值得说的设计：

- **`runs.thread_id` = checkpoint 的 thread**：审批跨进程恢复靠它，不靠内存。
- **`actions` 上有触发器 `assert_decided_by`**：`approved/rejected` 必须带 `decided_by`，否则写不进去——审批留痕不是 UI 的礼貌，是库的约束。
- **`artifacts` 存 sha256 不存文件**：报告在磁盘、指纹在库里，产物可校验、可 diff。

## 多租户：RLS 会骗你，视图更会

三件事：**身份**（scrypt 散列密码 + HS256 JWT）、**数据边界**（Postgres 行级安全）、**越权测试**（真去冒充另一个租户）。

- 应用连库只用 `voc_app`：`NOSUPERUSER NOBYPASSRLS`，策略读 `current_setting('app.tenant_id', true)`，
  **没设就查不到任何行**（fail-closed，不靠应用层记得加 `where`）。
- 每租户连接池，连接时 `options=-c app.tenant_id=<tid>`（`pg.tenant()` 是上下文管理器，`execute_job` 也包在里面）。
- **坑**：`v_run_summary` 这类视图默认按**属主**权限执行，属主绕过 RLS → 对照租户从 `/api/runs` 看见了演示租户的 5 条 run。
  修法是 `ALTER VIEW ... SET (security_invoker = true)`，并且补一个"真登录两个租户互查"的测试，不能只信代码。
- 跨租户一律 **404** 不是 403：403 等于告诉对方"这个 id 存在"。

### 会话与账号安全（不是"有登录就行"）

| 风险 | 做法 | 在哪 |
|---|---|---|
| 令牌泄露/离职后仍在用 | `users.token_version` 进 JWT 的 `tv` 声明，校验时不匹配即 401；改密/踢下线都把 `tv + 1` | `app/auth.py`、`0005_writeback_and_sessions.sql` |
| 撞库/爆破 | 连错 5 次锁 15 分钟，成功登录清零；锁定期连密码正确也拒 | `app/auth.py::register_failed_login` |
| 密码太弱 | 长度 ≥ 8（可加复杂度规则），改密要验原密码 | `validate_password` |

**顺序坑**：锁是"第 5 次失败当场置位、下一次才 429"。所以测试要断言前 5 次都 401、第 6 次 429——
写成"第 5 次就该 429"是错的，这种错法在真实系统里会变成"锁不住"或"锁太早"。

## 写回：执行层，默认不写、可回滚、幂等

「执行」在真实业务里是**最危险**的一步，所以这里没有把"改 listing"直接写死，而是抽象成适配器：

```
WritebackAdapter (Protocol)
  ├─ FakeAmazonAdapter      沙箱：只在进程内记账，不联网（演示/测试）
  └─ （未来）SP-API / 领星 ERP 适配器 —— 换适配器，上层不动
```

四条硬约束，都有代码或库在守：

1. **默认 dry-run**：`WRITEBACK_MODE` 不是 `apply` 就只生成改版单；写接口的 `dry_run` 默认 `true`。
2. **幂等**：`writebacks.idempotency_key = "<run_id>:<action_code>"` 唯一索引；重复点、网络重试都只落一条。
3. **可回滚**：写之前存 `before_snapshot`，回滚靠快照还原；**没有快照或 external_id 不是自己的格式 → 拒绝**（别去动不是自己写的东西）。
4. **留痕**：谁写的、什么模式、外部 id、diff 要点全进 `writebacks` + `audit_log`；回滚只有 owner 能发。

实测（demo run，两个已批准动作）：

| 操作 | 结果 |
|---|---|
| dry-run | `overall=dry_run`，2 条记录，状态 `dry_run`；重复调用 → `skipped=2` |
| 写入沙箱 | `overall=applied`，2 条 `sbx-…`；`runs.writeback_status=applied` |
| 回滚 | 2 条 `rolled_back`，`writeback_status=rolled_back` |

**已知边界**：沙箱适配器不碰真后台；接 SP-API 需要卖家授权（LWA + 角色），这批凭证在演示环境里没有——
所以面试时该说"写回链路是适配器 + 幂等 + 回滚 + 审计"，而不是"我能改别人 listing"。

## 评测（每个数字都能追到脚本，不是"感觉还行"）

| 指标 | 值 | 怎么来的 |
|---|---|---|
| top-1 归属准确率 | **66.7%**（20/30） | 30 条**盲标** golden set（只给原文、不给模型结论），与人工标的主痛点对比 |
| macro-F1 | **0.472** | 13 类，长尾类才看得出来（只报准确率会虚高） |
| 任一命中 | 73.3%（22/30） | 人工标的主痛点在模型给出的多条里出现即可（严格版才是 top-1） |
| 证据命中率 | **98.0%** | 每个 `evidence` 必须逐字出现在原文里（`scripts/verify_evidence.py`） |
| 产品问题 F1 | 见 `docs/EVAL.md` | 正类=产品问题；物流类是否被判 false，比准确率更能说明"会不会越界" |

- `evaluate.py` **直接 import `extract.py` 的提示词**——评测和线上共用一套，否则测的是另一套东西；
- 每次评测写 `eval_runs` 表与 `docs/EVAL.md`，改提示词后重跑看涨跌：这是回归门禁，不是一次性作业；
- **agent 层**另有 `tests/test_graph.py`：假 planner 断言三条不变量（早退 / 无分析不许提案 / 全链路 `executed=True`），不花 token 也能防回归；
- 诚实说明：单标签多分类下 micro-F1 恒等于准确率（如实列出）；30 条够做回归，不够宣称泛化。

### 门禁：红了就拦，不是"看看再说"

`scripts/eval_gate.py` 把"这次评测"和"上一次"比，任一条件破线就 **exit 1**：

| 条件 | 默认阈值 | 为什么是这个 |
|---|---|---|
| top-1 跌幅 | ≤ 5pt | 小于 5pt 在 30 条样本上就是抖动，设 0 会让门禁天天红 |
| macro-F1 跌幅 | ≤ 0.05 | 长尾类掉得更早，只盯准确率会漏 |
| 证据命中率 | ≥ 95% | 低于这个，`evidence` 基本是模型改写而不是原文（幻觉前兆） |
| top-1 绝对下限 | ≥ 55% | 防止"一次比一次差一点点"慢慢烂掉 |

负向验证做过：把 `--min-top1` 抬到 70 → `❌ 门禁未通过` + `exit=1`。
`nightly` 定时（`.github/workflows/eval-nightly.yml`，每天 01:17 UTC）用 GitHub 的免费额度跑，私有仓库每月 2000 分钟够用；
**CI 不替代门禁**：`ci.yml` 一个 token 都不花，`eval-nightly` 才跑模型、才拦回归。

### 回看：用准实验（DiD）替代"我感觉有效"

`scripts/experiment_variants.py`：同 ASIN 下，把"改版前提及率最高的变体"当实验组、其余当对照，
算 **DiD = Δ实验组 − Δ对照组**。实测（B07PYB8F1G，101 周窗口，1407 条差评）：

- 实验组 `B00FZR1CIW`：100.0% → 88.9%（−11.1pt，前/后样本 11/9）
- 对照组：59.5% → 60.5%（+1.0pt，749/638）
- **DiD = −12.07pt**

这个数字**不能信**，脚本自己就这么写：实验组是"挑最差的"选出来的，**均值回归**保证它会下降；
DiD 要成立得**随机分组**。把它放进仓库是为了说明"我知道相关性 ≠ 因果，并且我知道怎么从 A 走到 B"，
不是为了拿 −12pt 去邀功。

### 跨商品：词表能迁移到哪一步（有实测）

`scripts/taxonomy_pilot.py` 换第二个商品（B07TVHSDMQ，30 条）：

- `其他` 占比 **24.0%**（主商品基线 8.1%）→ 词表覆盖不够
- 归并率 88.0%，能跑，但**结论质量下降**

结论：**同品类换商品可以复用词表但要补词；跨品类必须重标**——这条边界比"支持任意商品"值钱。

## 已知局限

1. **只有主商品是精调过的**：同品类换商品实测 `其他` 从 8.1% 涨到 24.0%；换品类要重标词表。
2. **执行端仍是沙箱适配器**：链路（幂等/回滚/审计）是真的，**目标系统是模拟的**——真接 SP-API 要有卖家授权。
3. **回看是准实验（DiD）不是 A/B**：分组不随机，均值回归会把"最差的变体"自然拉低，数字只能当方向。
4. **`其他` 仍占一批**（已单列交人工，不塞进结论）。
5. **鉴权到"中小企业够用"为止**：密码策略 + 锁定 + 会话吊销（`tv`）+ RLS 边界都有；仍缺 **SSO/SCIM**、
   双因素、审计导出。演示账号是种子脚本造的，不是硬编码绕过。
6. **成本**：456 条约 ¥2；全量几十万条要批处理 + 缓存 + 增量（目前可 `--resume`）。
7. **worker 单机轮询**：队列语义够用，量大了换任务队列 + 并发上限。
8. **CI 只覆盖"搬迁与门禁"**：迁移/种子/单测/产物自检/前端构建，**不跑真实模型评测**（那要钱）；
   评测是手动跑的回归门禁。

## 下一步

- [ ] 人工复核 `其他` 类 → 反哺白名单，目标压到 5% 以下（同品类换商品的实测缺口就是这 16pt）
- [ ] 第二品类（女装/家居）验证词表可迁移性——脚本已就绪，缺的是重标成本
- [ ] 工具 MCP 化：把 `query_reviews` 等包成 MCP server，让别的 agent 也能调
- [ ] 多 ASIN 批量：`Send` 并行子图 + 按 ROI 排序的运营待办
- [ ] 真写回：接 SP-API 或领星 ERP 的写接口（适配器协议已定，缺授权与沙箱店铺）
- [ ] 随机分组的真 A/B（现在只能做准实验，见上）
- [ ] SSO/SCIM（当前是本地账号 + 密码策略 + 会话吊销）

## 数据与许可

评论来自 [Amazon Reviews 2023](https://amazon-reviews-2023.github.io/)（UCSD McAuley Lab，571M 条，33 品类，学术用途）。仓库不含原始数据，只含脚本与报告；`.env`、`data/`、`logs/` 已在 `.gitignore` 中。
