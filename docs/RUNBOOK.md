# RUNBOOK：出问题了先看这里

## 1. 起停

```bash
# 抽一批（可断点续跑）
uv run python scripts/extract.py --parent-asin B07PYB8F1G --limit 300 --recent-months 24 --concurrency 4 --resume

# 出报告
uv run python scripts/rank.py --parent-asin B07PYB8F1G

# 起服务
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# 测试
uv run pytest -q
```

## 2. 常见故障 → 处置

| 现象 | 大概率原因 | 处置 |
|---|---|---|
| `AuthenticationError 401` | `.env` 里 key 没加载 / 复制时带了空格 | `uv run python -c "import os;from dotenv import load_dotenv;load_dotenv();print(bool(os.getenv('DEEPSEEK_API_KEY')))"` |
| 大量 `JSON 校验失败` | 模型偶发输出截断或多了前后缀 | 已内置 `strip_fence` + 重试 1 次 + 降级单条；连续出现说明该批评论太长，调小 `BATCH` |
| `RateLimitError / 429` | 并发过高 | `--concurrency 2`，或等 1 分钟重跑 `--resume` |
| 证据命中率掉到 < 90% | 换模型 / 改了提示词 / 评论含大量特殊字符 | 看 `data/failed/` 与脚本末尾的“可疑证据”清单，优先修“拼接”与“改写”两类 |
| 报告为空 | 抽取文件为空，或全是 `is_product_issue=false` | `wc -l data/extracted/*.jsonl`；再查 `rank.py` 顶部 `skipped` 计数 |
| `duckdb` 内存爆 | 全表读 6GB parquet 且未加过滤 | 查询必须带 `parent_asin` 与 `rating<=3`（已在 SQL 里），或先 `CREATE TABLE` 物化 |
| 服务 502 / 报告 404 | 报告还没生成 | `GET /api/jobs/{id}` 看 `step`；报告路径 `reports/<asin>.md` |
| 任务卡在 `running` | 子进程超时（服务里 3600s） | 看 `logs/`；直接命令行重跑，`--resume` 不会重复烧钱 |

## 3. 成本与配额

- 一条差评 ≈ 4~5k tokens 总消耗（含 system prompt）
- 300 条 ≈ 600k tokens ≈ ¥1~2；1000 条 ≈ ¥5
- 全品类全量（数十万条）不可直接用这个脚本跑：要换**批处理 + 结果缓存 + 只跑增量**

## 4. 回滚

```bash
git revert <commit>            # 代码回滚
git checkout <commit> -- src/  # 只回滚代码不动数据
```
数据是可重生成的（`data/extracted/*.jsonl` 删掉重跑即可，成本可接受）。

## 5. 交给别人之前必须确认

- [ ] `.env` 不在版本库里（`.gitignore` 已覆盖）
- [ ] `data/` 与 `reports/` 里的样本数据可以公开（评测用公开数据集，不涉客户数据）
- [ ] README 的“快速开始”在一个干净环境里能跑通
- [ ] `uv run pytest -q` 全绿
