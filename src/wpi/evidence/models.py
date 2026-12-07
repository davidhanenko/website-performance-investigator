from typing import Literal

from pydantic import BaseModel

Device = Literal["mobile", "desktop"]


class EvidenceItem(BaseModel):
    id: str
    source: Literal["psi", "trace"]
    kind: Literal["metric", "element", "breakdown", "resources", "chain", "context", "insight"]
    data: dict


class Bundle(BaseModel):
    url: str
    device: Device
    field_level: Literal["url", "origin", "none"]
    items: list[EvidenceItem]
