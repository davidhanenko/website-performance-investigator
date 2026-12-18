from typing import Literal

from pydantic import BaseModel

Device = Literal["mobile", "desktop"]


class EvidenceItem(BaseModel):
    id: str
    source: Literal["crux", "psi", "trace", "source", "suspects", "baseline",
                    "experiment", "interaction", "section", "shift"]
    kind: Literal["metric", "element", "breakdown", "resources",
                  "chain", "context", "insight", "section", "file", "unmapped", "script", "suspect",
                  "experiment", "interaction", "shift", "check"]
    data: dict


class Bundle(BaseModel):
    url: str
    device: Device
    field_level: Literal["url", "origin", "none"]
    items: list[EvidenceItem]


class CwvCheck(BaseModel):
    level: Literal["url", "origin", "none"]
    outcome: Literal["pass", "fail", "unknown"]
    failing: list[str] = []
    items: list[EvidenceItem] = []
    error: str | None = None
