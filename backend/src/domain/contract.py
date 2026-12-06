"""Input contract for 天象厅边缘亮度标定."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-dome-spline'
TITLE = '天象厅边缘亮度标定'
METHOD = '三次 B 样条基展开'
TEAM = '营盘科学馆天象厅光学组'
WORKFLOW = '换投影灯后沿穹顶偏角逐点测亮度，拼缝附近曲率变化较大。全局多项式会牵动其他角度，边缘外推不稳定，暗区与读数误差也容易混淆。'
DOWNSTREAM = '向拼缝调参程序交付可复用样条系数、测点误差以及边缘复测位置。'
RESOURCE = 'dome-luminance-reads'
SAMPLE_FILE = 'dome-ring-b-cal-08.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'fitted_luminance_cd_m2'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    angle_deg: float = Field(ge=0, le=88)
    luminance_cd_m2: float = Field(ge=0, le=120)
    sector: int = Field(ge=0, le=3)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    knots: int = Field(7, ge=4, le=12)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
