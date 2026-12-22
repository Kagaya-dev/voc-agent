# 工程纵深：这个项目是怎么长出来的

这份文档不是"功能清单"，是**判断记录**：每一版为什么改、压测/评测暴露了什么、哪里妥协了。
面试里能讲清这四个阶段，比罗列二十个技术名词有用。

## 0. 一句话

一个 ASIN 的差评，进来是 456 条原文，出去是**一张带证据、带依据、带成本的改版单**——
中间是"分桶 → 并行归因 → 根因归并 → 基于检索生成动作 → 人审批 → 执行 → 30 天回看"，
每一步都能在库里查到、在中途被杀后接着跑。

## 1. 四个阶段（每一版都因为上一版不够用）

| 版本 | 形态 | 为什么要改 | 留下的东西 |
|---|---|---|---|
| v1 | 一次性脚本：读 parquet → 调模型 → 写 JSON | 能跑，但**不可恢复**：跑一半断网就全废 | `extract.py`、12 条铁律、证据校验 |
| v2 | LangGraph 真图：节点 + 条件边 + 并行分支 + `interrupt` | 脚本没法"中途问人"、没法"只重跑错的那批" | `graph.py` 9 步、`Send` 并行、断点续跑 |
| v3 | 服务化：FastAPI + Postgres 队列 + worker | 脚本只能一个人在本机跑；任务要**排队、可查、可重试** | `jobs` 行锁、租约、409 互斥、前端 4 页 |
| v4 | 工程纵深：压测 + 评测 + RAG 依据 + Docker | v3 能演示，但**说不清"多少并发扛得住、做得对不对"** | 本文档 + `EVAL.md` + 压测脚本 + 24 张知识卡 |

> 关键判断：每一版都不是"加功能"，是**上一版有一个"说不过去"的问题**。
> 如果你只有 v1，面试官问"断了怎么办"；只有 v3，问"你怎么知道它做得对"。

## 2. 一个 run 的 10 步（graph.py）

```
fetch(物化 COPY + 元数据) → segment(分位数分桶) → analyze(ThreadPool 批) → aggregate(加权)
   → diagnose(根因归并) → compare(竞品: 有则比, 无则跳过)
   → propose(kb.search + kb.attach + kb.validate) → [interrupt 等人] → execute(改版单) → observe(30 天回看)
```

三个不显然的点：

1. **`analyze` 用 `Send` 并行，但限流是进程级双桶**（RPM/TPM），并发不是越大越好——
   429 重试的成本比限流等待高，且会让 `batch_failed` 变多（有计数，见 `graph.analyze`）。
2. **`propose` 之前必须 `aggregate`**：不让模型在 456 条里自由发挥，而是先归并成热点，
   再让模型"针对这个词生成动作"——这是准确率来源，也是成本来源（省掉七成长上下文）。
3. **`interrupt` 之前把报告落盘**：人可能一天后才批，进程早没了；恢复靠 checkpoint，不靠内存。

## 3. 队列语义：先租约、再执行、最后清

```python
claim_job  → UPDATE jobs SET status='running', started_at=now(), lease_expires_at=now()+lease
             WHERE id = (SELECT id ... FOR UPDATE SKIP LOCKED) RETURNING *
reaper     → UPDATE jobs SET status='queued' WHERE status='running'
             AND (lease_expires_at IS NULL OR lease_expires_at < now())
```

为什么顺序重要：如果先执行再写租约，进程在两步之间被杀 → 任务永远 `running`（没人敢回收，
因为没有租约也不知道谁持有）。**状态写入必须是"抢占"的一部分，和取任务同一个事务。**

## 4. 压测检出的 4 个 bug（都是"能用但不对"）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 耗时显示 8 小时 15 分 | `datetime.now()` 是 naive 本地时间，列是 `timestamptz`，DB 会话 TZ=UTC → 按 UTC 存 | 全改 `datetime.now(timezone.utc)` |
| 2 | 有任务永远 `running` | reaper 只回收 `lease_expires_at < now()`，**NULL 永不匹配**（容器被杀时租约还没写） | 条件加 `OR lease_expires_at IS NULL` |
| 3 | 同一 ASIN 并发投递被放行 | 应用层 `SELECT ... WHERE status IN (...)` 有竞态 | 部分唯一索引 `ux_runs_active_asin`，数据库层挡，API 返回 409 |
| 4 | 压测里"同一 ASIN 阻塞"没有计数 | 409 被前端吞了 | `loadtest.py` 统计 `blocked_by_mutex`，写进结果 JSON |
| 5 | **失败全被记成"成功"** | 规划抛 `AuthenticationError` 后走 `report` 收尾，`_persist` 一律写 `done` | 检查 `findings` 里 planner 的 `ok=false` → 落 `failed` 并写 error |
| 6 | 容器里模型全 401/超时 | `.env` 的 `DEEPSEEK_BASE_URL=http://127.0.0.1:3425`，**容器里的 127.0.0.1 是容器自己** | compose 增加 `host.docker.internal:host-gateway` + 容器专用 base URL |

> 这六条的价值：**它们不会在 demo 里出现**，只在"多任务、长跑、换环境"时出现。
> 面试官问"你怎么知道能扛住"，答"我压过，抓到四个 bug，这是修复"——比"我用了 Redis"有力。

（其中 1~4 是压测抓的，5 是看报告抓的，6 是容器化抓的——三种手段缺一不可。）

第 5 条最值得说：我的压测脚本报 `failed=0`、`done=12`，看起来完美——
打开报告才发现每个 run 都写着"规划失败：AuthenticationError"。
**指标本身在撒谎**：只要"失败"被写成"成功"，吞吐、成功率、p95 全都失去意义。
这也是我后来先修状态机、再看数字的原因（顺序反了，数字就是装饰）。

### 数字怎么读（修复后才敢报）

- 单 run（limit=30，容器内、含模型调用）：**≈193s**，p95 204s；
- 2 个并发槽（单 worker 进程 × `WORKER_CONCURRENCY=2`）：**0.61 run/分钟**，
  队列等待 p50 291s / p95 591s——等待时间的增长就是"该加 worker 了"的信号；
- 失败 0（修复后）、同一 ASIN 重复投递全部 409（`blocked_by_mutex` 有计数）；
- 这组数字**只在本机、单一模型网关、limit=30** 的条件下成立，换机器/换模型要重测。

> 我不把"并发数"写成 1000：那需要多机 + 真压测，本机两槽跑出来的东西只配叫"端到端压测"。

### 迁移也踩过两个坑

1. **改视图的列名会失败**：`CREATE OR REPLACE VIEW` 只能"加列"，不能改/减列——
   所以 `schema.sql` 里视图前要先 `DROP VIEW IF EXISTS ... CASCADE`，
   否则老库迁移直接 `cannot drop columns from view`。
2. **迁移文件带 BOM**：Windows 下写 `.sql` 容易带 `\ufeff`，psycopg 执行时
   报 `syntax error at or near ""`——报错信息里的"空白字符"就是它。
   项目里所有 SQL 一律 UTF-8 **无 BOM** 写入。

还有一条：知识卡引用最初只写进了 `why` 文本，前端拿不到结构化字段。
后来加 `actions.citations jsonb` + `0002_actions_citations.sql` 才真正"落库"——
**"界面上能看到"不等于"数据里存着"**，这是我这次最容易糊弄过去的地方。

## 5. 已知局限（自己先说，比被问出来好）

- **执行端是"改版单"**：无写权限，也不该替卖家决定；真实系统要接 SP-API/ERP 才能落地。
- **回看是窗口对比**，不是 A/B：没有随机分组，因果强度有限。
- **单品类**：词表/规则是内衣类目调的，换品类要重标（这是产品边界，不是技术缺陷）。
- **鉴权到"能演示"**：单密码 + Cookie + RLS；缺 SSO/密码策略/会话吊销/审计导出。
- **成本**：456 条约 ¥2；全量几十万条要批处理 + 缓存 + 增量（`--resume` 已有）。

## 5.5 多租户：RLS 会骗你，视图更会

身份（scrypt + HS256 JWT + HttpOnly Cookie）、数据边界（`FORCE ROW LEVEL SECURITY`，`voc_app` 是 `NOBYPASSRLS`）、
越权测试（真开两个会话互查）三件套。两个非显然的点：

1. **策略要 fail-closed**：`current_setting('app.tenant_id', true)` 没设就返回 NULL，`tenant_id = NULL` 永远是 false
   → 任何漏设租户的请求看到 0 行，而不是全表。比"应用层记得加 where"可靠。
2. **视图不是透明的**：Postgres 视图默认按**属主**权限执行，属主 `voc` 绕过 RLS
   → `v_run_summary` 把演示租户的 5 条 run 漏给了对照租户（`/api/runs` 看得见，`/api/metrics` 却是 0 —— 数字自己对不上才露的馅）。
   修法：`ALTER VIEW ... SET (security_invoker = true)`。**测试必须两边都走 API**，只测一个接口会漏。

顺带两个小的：跨租户返回 **404 而不是 403**（403 泄露存在性）；停用用户接口不许停用自己。

## 5.6 CI 在空库上才照妖

本地库是"跑出来的"，不是"建出来的"：`db/schema.sql` 一直是 **0 字节**，老库能跑只因为表是更早手工建的。
在 `voc_ci` 空库上照 CI 的步骤跑，连爆三个：

1. 基线文件空的 → 用 `pg_dump --schema-only` 重建（排除 `schema_migrations` 和 `checkpoint*`，那两张表归运行时）；
   并且在 `migrate` 里写明 **schema.sql 只对空库执行**。
2. `syntax error at or near "\"` → 新版 pg_dump 输出 `\restrict` / `\unrestrict` 元命令，要过滤。
3. `relation "schema_migrations" does not exist` → dump 里的 `set_config('search_path','',false)` 把会话 search_path 清空了。
4. 迁移里插演示账号撞 `users_tenant_id_fkey`：空库没有历史 run，回填插不出 `demo`/`acme` 两个租户行。
   迁移整体回滚的后果是**所有表都没授权** → voc_app 满屏 `InsufficientPrivilege`。教训：迁移失败不能只看最后一行报错。

## 6. 面试 3 分钟版

> 我用 456 条真实差评，做了一个"差评 → 改版单"的 Agent。它不是聊天机器人：
> 分桶并行归因、根因归并、基于 24 张知识卡生成带引用的动作、人审批后出改版单、30 天后回看。
> 服务化后我用压测抓了四个 bug——时间戳时区、僵尸任务、同 ASIN 竞态、阻塞计数；
> 评测上做了 30 条盲标 golden set，top-1 66.7%、macro-F1 0.472，证据命中率 98%。
> 我知道它哪里不行：执行端还是改版单、回看不是 A/B、只有一个品类。

## 7. 写回层：最危险的一步怎么做得不危险

「执行」在企业里是**唯一不可撤销的失误来源**（改错了 listing = 真实损失）。所以：

- **适配器把"写什么"和"怎么写"分开**：`WritebackAdapter` 协议（read_before / write / rollback），
  现在只有 `FakeAmazonAdapter`；接 SP-API / 领星 ERP 只加一个类，上层调用不动。
- **默认不写**：`WRITEBACK_MODE` 不是 `apply` 就只出改版单；接口 `dry_run` 默认 `true`。
  默认安全比"记得传参数"可靠。
- **幂等靠库不靠人**：`idempotency_key = "<run>:<action>"` + UNIQUE；重复点/重试只落一条。
  写过的状态（applied / rolled_back / dry_run）再点就 `skipped`。
- **回滚靠快照**：写之前 `read_before` 存进 `before_snapshot`；回滚只认"自己的 external_id + 有快照"，
  别家的 id 一律 `failed`——你没法撤别人的改动。
- **权限分级**：写回是 `operator`，回滚是 `owner`。撤销线上改动比发起更危险。
- **审计**：`writeback.apply` / `writeback.rollback` 都进 `audit_log`，带 actor 和统计。

实测链路：dry-run（2 条，`overall=dry_run`）→ 重复调用（`skipped=2`）→ 写沙箱（`overall=applied`，external `sbx-*`）
→ 回滚（2 条 `rolled_back`）→ `runs.writeback_status` 一路可见（视图 `v_run_summary` 里加了这一列与 `writebacks_n`）。

## 8. 会话安全：吊销、锁定、密码策略

- JWT 里带 `tv`（token version）：`users.token_version` 一加，所有旧令牌立刻 401——这就是"踢下线"。
  改密码 / logout-all 都走这条路。
- 连续失败 5 次锁 15 分钟；**第 5 次失败当场置锁**，所以响应仍是 401，第 6 次才 429。
  写测试时容易想当然写成"第 5 次 429"，那是错的。
- 密码 ≥ 8 位，由 `app/auth.py::validate_password` 守；改密要验旧密码。
- 没做：SSO/SCIM、双因素、登录异常风控——这是"中小企业够用"，不是"大厂够用"。
