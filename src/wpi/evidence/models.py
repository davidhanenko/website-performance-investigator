from typing import Literal

from pydantic import BaseModel


class EvidenceItem(BaseModel):
    id: str
    source: Literal["psi"]
    kind: Literal["metric", "element", "breakdown", "resources", "chain"]
    data: dict


class Bundle(BaseModel):
    url: str
    device: Literal["mobile", "desktop"]
    field_level: Literal["url", "origin", "none"]
    items: list[EvidenceItem]
