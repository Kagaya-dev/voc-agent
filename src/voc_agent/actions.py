"""把归因结果翻译成**可执行的改版动作**，以及回看用的关键词表。

这一层是业务价值最集中的地方：同一个根因，运营要的是
「改哪张图、哪句五点、抽检几件、怎么算通过」——不是"重视一下"。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

# 根因 → 做法/验收/工时/风险（人工维护，是"业务知识"而不是模型输出）
PLAYBOOK: dict[str, dict] = {
    "尺码标准与变体标注": {
        "steps": [
            "取 5 个变体实测腰围/臀围/拉伸量，做一张实测表",
            "按实测表重写尺码表；各变体统一基准（不要一个按平铺、一个按拉伸）",
            "标题或五点第一行写结论：『偏小，建议选大一码』（若实测确认）",
            "主图第 2 张加尺码对照图（含测量位置示意）",
        ],
        "acceptance": "改后 30 天，差评中『size/fit/tight/baggy』提及率下降 ≥ 30%",
        "effort": "0.5 人日 + 打样测量 1 天",
        "risk": "低：只改文案/图片，可随时回滚",
    },
    "面料克重/供应商变更": {
        "steps": [
            "确认当前批次的克重与成分（要供应商书面数据 + 自己称重）",
            "对比历史批次/竞品：克重差多少、手感差在哪",
            "五点写真实克重（如 160g/m²）与成分，别写『柔软』这种不可验证的词",
            "若确认为降配：要么恢复原配方，要么在文案里把预期降下来",
        ],
        "acceptance": "改后 30 天，『thin/cheap/rough』提及率下降 ≥ 25%，退货率不升",
        "effort": "1 人日（含供应商沟通）",
        "risk": "中：涉及供应商与成本，需采购确认；文案侧可先做",
    },
    "弹力带规格/工艺": {
        "steps": [
            "定弹力带规格：宽度、回弹率、拉伸回复次数（写进采购规格书）",
            "要求每批出货做回弹测试（拉伸 50% 保持 10 分钟，回弹 ≥ 90%）",
            "抽 5 件做『穿上 8 小时』实测，记录下滑与勒痕",
            "换料前先打 5 件样，跑一轮测试再放量",
        ],
        "acceptance": "改后 30 天，『elastic/waistband/loose band』提及率下降 ≥ 30%",
        "effort": "1.5 人日 + 打样 3 天",
        "risk": "中高：换弹力带会改版型，必须先打样验证，不能直接放量",
    },
    "车缝与品控": {
        "steps": [
            "把差评点名的缺陷（开线/侧缝歪/线头/不对称）转成**出货抽检项**",
            "每批抽 20 件，按缺陷项逐条打勾，不合格批次退回",
            "要求工厂加车缝密度与回针（接缝处双线）",
            "连续 2 批抽检不达标，启动换厂评估",
        ],
        "acceptance": "改后 30 天，『seam/hole/unravel/thread』提及率下降 ≥ 30%，抽检合格率 ≥ 95%",
        "effort": "0.5 人日建立标准 + 每批 0.5 小时抽检",
        "risk": "低：纯品控动作，不改产品",
    },
    "面料强力/撕破": {
        "steps": [
            "抓接缝处用力拉：判断是线断（车缝问题）还是布破（面料问题）",
            "布破 → 换料或加克重；线断 → 回车缝与品控",
            "要求供应商提供撕破强力测试数据（ASTM D1424 或等同）",
        ],
        "acceptance": "改后 30 天，『rip/torn/hole』提及率下降 ≥ 30%",
        "effort": "1 人日（含测试）",
        "risk": "中：换料影响成本与手感，需小批验证",
    },
    "后整理与缩水": {
        "steps": [
            "要求供应商做预缩 + 定型，并提供缩率数据（≤3%）",
            "洗标明确写『不可烘干』，并在五点提示",
            "出货前抽 3 件做一次水洗测试（30℃ 机洗 + 晾干），量缩率",
        ],
        "acceptance": "改后 30 天，『shrink/after wash』提及率下降 ≥ 30%",
        "effort": "0.5 人日",
        "risk": "低：主要是工艺要求与文案",
    },
    "listing 与实物一致性": {
        "steps": [
            "逐条核对成分/件数/款式与实物，矛盾立刻改正（成分标错有合规风险）",
            "把差评里出现的『以为是 X 收到 Y』写成明确排除句（如『不含文胸』）",
            "图片用实拍替掉渲染图，尤其是颜色与版型",
        ],
        "acceptance": "改后 30 天，『not as described/different』提及率下降 ≥ 40%",
        "effort": "0.5 人日",
        "risk": "低，但优先级高：涉及合规与退货",
    },
    "颜色与染色": {
        "steps": [
            "补实物平铺图；关闭过度调色的精修图",
            "新旧批放一起拍照，色差大的批次分开卖",
            "不同批次的同一颜色不要混发",
        ],
        "acceptance": "改后 30 天，『color/colour/shade』提及率下降 ≥ 25%",
        "effort": "0.5 人日",
        "risk": "低",
    },
    "非产品问题": {
        "steps": ["转交仓配（包装/破损）或定价（性价比），不进改版清单"],
        "acceptance": "不需要产品侧验收",
        "effort": "0",
        "risk": "无",
    },
    "其他": {
        "steps": ["先人工读原文再定性：模型归因不确定，不要直接开工单"],
        "acceptance": "人工判断后再补 playbook",
        "effort": "—",
        "risk": "—",
    },
}

# 回看用的**英文原词**（评论是英文；用规则匹配做交叉验证，成本 0）
ROOT_KEYWORDS: dict[str, list[str]] = {
    "弹力带规格/工艺": ["elastic", "waistband", "waist band", "no stretch", "stretch out"],
    "面料克重/供应商变更": ["thin", "cheap", "fabric", "material", "rough", "sandpaper", "quality"],
    "尺码标准与变体标注": ["size", "sizing", "fit", "tight", "baggy", "small", "large"],
    "车缝与品控": ["seam", "stitch", "thread", "unravel", "came apart"],
    "面料强力/撕破": ["rip", "torn", "tear", "hole"],
    "后整理与缩水": ["shrink", "after wash", "washed", "fade"],
    "listing 与实物一致性": ["not as described", "different", "picture", "photo"],
    "颜色与染色": ["color", "colour", "shade"],
}


def build_actions(analysis: dict, max_n: int = 3) -> list[dict]:
    """从 rank 的 JSON 摘要里，取前 N 个根因，生成带验收标准的动作。"""
    out: list[dict] = []
    for i, r in enumerate((analysis.get("roots") or [])[:max_n], 1):
        root = r["root"]
        pb = PLAYBOOK.get(root, PLAYBOOK["其他"])
        out.append({
            "id": f"A{i}",
            "root": root,
            "evidence": {"n": r["n"], "pct": r["pct"]},
            "why": f"{r['n']} 次抱怨（占全部痛点 {r['pct']}%）指向同一根因：{root}",
            "steps": pb["steps"],
            "acceptance": pb["acceptance"],
            "effort": pb["effort"],
            "risk": pb["risk"],
            "needs_human": root in {"面料克重/供应商变更", "弹力带规格/工艺", "面料强力/撕破"},
        })
    return out


def render_plan(asin: str, actions: list[dict], approved: list[str],
                note: str = "", source_report: str = "") -> str:
    """改版单 = 可以交给运营/工厂执行的 diff 包（本项目的"执行端"）。"""
    today = datetime.now().strftime("%Y-%m-%d")
    picked = [a for a in actions if a["id"] in approved] or []
    L = [
        f"# 改版单 · {asin} · {today}",
        "",
        f"- 来源报告：{source_report or 'reports/' + asin + '.md'}",
        f"- 批准动作：{len(picked)}/{len(actions)}（{', '.join(a['id'] for a in picked) or '无'}）",
        f"- 审批备注：{note or '—'}",
        "",
        "> 执行方式：本单不改 Amazon 后台（无权限、也不该由 AI 直接改）。运营按单执行，",
        "> 30 天后用 `scripts/observe.py` 回看差评提及率变化，结果写回 memory。",
        "",
    ]
    for a in actions:
        mark = "✅ 已批准" if a["id"] in approved else "⏸ 未批准（留档）"
        L += [
            f"## {a['id']}. {a['root']}  {mark}",
            "",
            f"**为什么**：{a['why']}",
            f"**工作量**：{a['effort']}　**风险**：{a['risk']}"
            + ("　**需人工确认**：供应商/成本侧" if a["needs_human"] else ""),
            "",
            "**怎么做**：",
            "",
            *[f"{i}. {s}" for i, s in enumerate(a["steps"], 1)],
            "",
            f"**验收标准**：{a['acceptance']}",
            "",
        ]
    return "\n".join(L)


ROOT = Path(__file__).resolve().parents[2]


def save_plan(asin: str, text: str) -> str:
    p = ROOT / "reports" / f"{asin}-action-plan.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p).replace("\\", "/")


def save_actions_json(asin: str, payload: dict) -> str:
    p = ROOT / "data" / "actions" / f"{asin}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p).replace("\\", "/")
