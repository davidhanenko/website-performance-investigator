from typing import Literal

from pydantic import BaseModel

Device = Literal["mobile", "desktop"]


class EvidenceItem(BaseModel):
    id: str
    source: Literal["psi", "trace", "source"]
    kind: Literal["metric", "element", "breakdown", "resources",
                  "chain", "context", "insight", "section", "file", "unmapped"]
    data: dict


class Bundle(BaseModel):
    url: str
    device: Device
    field_level: Literal["url", "origin", "none"]
    items: list[EvidenceItem]
