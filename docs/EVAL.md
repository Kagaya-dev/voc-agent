# 评测报告 · golden-30-v1

> 生成 2026-12-23 01:26　模型 `cloudbase/deepseek-v4.1-flash`　提示词 `extract-v3`　用时 91s　tokens 17280

## 一、数据集怎么来的

- 从真实数据集 `McAuley-Lab/Amazon-Reviews-2023` 的同一父体下，按 1/2/3 星各三分之一分层抽 30 条差评；
- **盲标**：工作单只给原文，不给模型结论（避免被模型锚定，标出来的是「模型对不对」而不是「人同不同意模型」）；
- 标注口径：只标 1 个主痛点 + 是否是产品问题；单标注人（运营经验），无仲裁；
- 同一批盲标语料 = 回归集，改提示词/换模型后重跑本脚本即可对比涨跌。

## 二、结果

| 指标 | 值 | 说明 |
|---|---|---|
| top-1 准确率 | **66.7%** | 第一条痛点是否等于人工标的主痛点 |
| 任一命中率 | 73.3% | 人工标的主痛点在模型给出的多条里出现即可 |
| micro-F1 | 0.667 | 单标签多分类下恒等于准确率（如实列出） |
| macro-F1 | **0.472** | 长尾类别才看得出来，比准确率严格 |
| 证据命中率 | **98.0%** | 48/49 条 evidence 逐字出现在原文中 |
| 产品问题 F1 | 0.983 | P=0.967 R=1.000（正类=产品问题） |

## 三、分类别表现

| 主题 | 样本 | P | R | F1 |
|---|---|---|---|---|
| 尺寸/版型 | 8 | 0.80 | 1.00 | 0.89 |
| 耐久/开线/变形 | 7 | 1.00 | 0.71 | 0.83 |
| 描述/标注不符 | 4 | 1.00 | 0.50 | 0.67 |
| 材质/手感 | 4 | 1.00 | 0.75 | 0.86 |
| 支撑/效果 | 2 | 0.00 | 0.00 | 0.00 |
| 颜色/色差 | 2 | 0.25 | 0.50 | 0.33 |
| 做工/细节 | 1 | 0.00 | 0.00 | 0.00 |
| 其他 | 1 | 0.00 | 0.00 | 0.00 |
| 缩水/洗后变形 | 1 | 0.50 | 1.00 | 0.67 |

## 四、主要混淆（真实错误，不藏）

| 人工标 | 模型判 | 次数 |
|---|---|---|
| 描述/标注不符 | 颜色/色差 | 2 |
| 支撑/效果 | 做工/细节 | 2 |
| 耐久/开线/变形 | 做工/细节 | 2 |
| 做工/细节 | 尺寸/版型 | 1 |
| 其他 | 颜色/色差 | 1 |
| 颜色/色差 | 缩水/洗后变形 | 1 |

## 五、失败样例

- `B07PYB8F1G:02` 人工=描述/标注不符 / 模型=颜色/色差
  > Picture misleading. I wanted the dark colors that are shown. I was actually looking for package of all black. Disappointed.…
- `B07PYB8F1G:05` 人工=支撑/效果 / 模型=做工/细节
  > There is absolutely no elastic in the leg openings. Nada, Zip. So unless you want your undies flapping in the breeze while you are wearing them, buy another bra…
- `B07PYB8F1G:08` 人工=耐久/开线/变形 / 模型=做工/细节
  > The waist band is not stretchy. So they ripped the first time I wore them. Very uncomfortable. Definitely run small. A waste of $. I do not recommend these!!!…
- `B07PYB8F1G:09` 人工=做工/细节 / 模型=尺寸/版型
  > We are going on a cruise and I wanted to purchase a bunch of new underthings for my wife. They are awful. She's a true size 6 in every other maker, and used to …
- `B07PYB8F1G:10` 人工=耐久/开线/变形 / 模型=做工/细节
  > I have some of this underwear that is many years old and still in great shape. And then I have this new version of it, where the elastic tears away from the fab…

## 六、局限（写清楚，比藏起来可信）

1. 30 条、单 ASIN、单人标注：够做回归门禁，不够支撑「泛化到全类目」的说法；
2. top-1 只看第一条痛点，多痛点评论的其余条目不参与打分；
3. 证据命中率只证明「逐字引用」，不证明「语义正确」——引用对了但推理错，仍算命中；
4. 评测用的是线上同一套提示词，提示词一改必须重跑，否则数字失效。

## 七、回归门禁（脚本判定，不看人心情）

`scripts/eval_gate.py` 读最近两次 `eval_runs`，逐条比：

| 条件 | 默认 | 破了会怎样 |
|---|---|---|
| top-1 跌幅 | > 5pt → 红 | 30 条样本上 5pt≈1.5 条，设 0 会天天红 |
| macro-F1 跌幅 | > 0.05 → 红 | 长尾类先掉，只看准确率会漏 |
| 证据命中率 | < 95% → 红 | 低于这条线，`evidence` 多半是改写（幻觉前兆） |
| top-1 绝对下限 | < 55% → 红 | 防止"每次差一点"慢性腐烂 |

第一次跑（没有基线）只记录不比较。负向验证：`--min-top1 70` → `❌ 门禁未通过`、`exit=1`。
调度在 `.github/workflows/eval-nightly.yml`（每日 01:17 UTC + 手动触发），产物 `docs/EVAL.md` 作为 artifact 上传。

## 八、回看：准实验（DiD）与它的坑

`scripts/experiment_variants.py`（B07PYB8F1G，101 周，1407 条差评）：

| 组 | 前段 | 后段 | 变化 | 前/后样本 |
|---|---|---|---|---|
| 实验 `B00FZR1CIW` | 100.0% | 88.9% | −11.1pt | 11 / 9 |
| 对照 其余变体 | 59.5% | 60.5% | +1.0pt | 749 / 638 |
| **DiD** | | | **−12.07pt** | |

**这个数不能当效果**：实验组是「前段提及率最高」挑出来的，极端值必然回落（均值回归）。
DiD 要成立需要随机分组；这里只证明"方法跑通 + 我知道它为什么不可信"。
前段两组周度差距的标准差 0.1241，也说明两组本来就不平行。

## 九、跨商品：词表能迁到哪一步

`scripts/taxonomy_pilot.py --parent-asin B07TVHSDMQ --limit 30`：

- `其他` 占比 **24.0%**（主商品基线 8.1%）：同品类换商品，词表覆盖立刻不够；
- 归并率 88.0%：能跑，但结论质量下降；
- 结论：**同品类可以复用但要补词，跨品类必须重标**。别把"能跑"说成"能迁移"。
