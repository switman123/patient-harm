"""The lab reference table (build step 4): normal ranges, units and possible values, by age and sex.

Read only by code (checks/lab_check.py), never shown to a model as evidence: unit and range math
is done by code, like dose math. Every row says whether a curator has confirmed it.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LabRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    age_min_months: float
    age_max_months: float          # exclusive
    sex: Literal["any", "male", "female"] = "any"
    low: float | None = None       # canonical unit; None: no lower limit stated
    high: float | None = None


class Bounds(BaseModel):
    model_config = ConfigDict(extra="forbid")

    low: float
    high: float


class LabAnalyte(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    aliases: list[str]
    canonical_unit: str
    units: dict[str, float]        # unit -> factor converting a value in it to the canonical unit
    ranges: list[LabRange]
    possible: Bounds               # canonical; outside it a value cannot occur in a living child
    source: str = ""
    curated: bool = False


class LabTable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str
    notes: str = ""
    analytes: list[LabAnalyte] = Field(default_factory=list)
