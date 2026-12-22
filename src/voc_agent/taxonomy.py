"""受控痛点词表 + 抽取结果的数据模型。

aspect = 粗桶（受控，用于聚合与排序）
sub_issue = 细标签（半受控，用于区分"偏小/偏大/缩水"这种方向完全相反的问题）
"""

from enum import StrEnum

from pydantic import BaseModel, Field


class Aspect(StrEnum):
    FIT = "尺寸/版型"
    SHRINK = "缩水/洗后变形"
    MATERIAL = "材质/手感"
    COMFORT = "舒适度/勒痕"
    SUPPORT = "支撑/效果"
    DURABILITY = "耐久/开线/变形"
    COLOR = "颜色/色差"
    QUALITY = "做工/细节"
    DESCRIPTION = "描述/标注不符"
    BREATHABILITY = "透气/闷热"
    VALUE = "价格/性价比"
    LOGISTICS = "物流/包装"
    OTHER = "其他"


class PainPoint(BaseModel):
    aspect: Aspect
    sub_issue: str = Field(description="2~6 字细标签，如 偏小/偏大/缩水/成分不符/发错款式")
    detail: str = Field(description="一句话概括（中文），不要复述原文")
    evidence: str = Field(description="从原文逐字复制的片段，20~120 字符")
    severity: int = Field(ge=1, le=3, description="1=轻微 2=影响体验 3=导致退货")


class ReviewAnalysis(BaseModel):
    review_id: int
    is_product_issue: bool = Field(description="问题是否出在产品/listing，而非物流客服")
    pain_points: list[PainPoint]

    # 下面两个字段由"入库元数据"回填，模型不输出（默认 None，回填时覆盖）
    asin: str | None = None
    ts: int | None = None


class BatchAnalysis(BaseModel):
    items: list[ReviewAnalysis]
