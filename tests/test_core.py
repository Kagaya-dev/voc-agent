"""核心不变量测试：词表、根因映射、归并规则、排序公式。

跑：uv run pytest -q
这些测试便宜且高频 —— 它们保证"改了提示词或白名单，不会悄悄漏掉一个 aspect"。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import extract  # noqa: E402
from voc_agent.rootcause import ROOT_ACTION, root_for  # noqa: E402
from voc_agent.taxonomy import Aspect  # noqa: E402


def test_every_aspect_has_whitelist() -> None:
    for a in Aspect:
        assert a.value in extract.SUB_CHOICES, f"{a.value} 没有白名单，归并会退化成自由发挥"


def test_every_sub_has_root_and_action() -> None:
    for aspect, subs in extract.SUB_CHOICES.items():
        for sub in subs:
            root = root_for(aspect, sub)
            assert root in ROOT_ACTION, f"{aspect}·{sub} → 根因 {root} 没有动作文案"


def test_unknown_falls_back_not_crash() -> None:
    assert root_for("不存在的块", "不存在") == "其他"


def test_normalize_maps_conflicting_free_text() -> None:
    # 同一个"舒适度"里，松和紧是相反动作，归并必须分开
    assert extract.normalize_sub("舒适度/勒痕", "腰部无弹力/松垮") == "松垮/无弹力"
    assert extract.normalize_sub("舒适度/勒痕", "勒痕明显") == "勒痕/过紧"
    assert extract.normalize_sub("尺寸/版型", "尺码偏小一号") == "偏小"
    # 已在白名单里的原样保留
    assert extract.normalize_sub("做工/细节", "弹力带失效") == "弹力带失效"


def test_normalize_always_lands_in_whitelist() -> None:
    for aspect, subs in extract.SUB_CHOICES.items():
        got = extract.normalize_sub(aspect, "模型瞎写的标签")
        assert got in subs, f"{aspect} 的兜底值 {got} 不在白名单里"
