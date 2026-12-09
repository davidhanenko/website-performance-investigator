import operator
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from wpi.evidence.models import Device, EvidenceItem
from wpi.graph.schemas import Comparison


class InvestigationState(TypedDict):
    url: str
    run_dir: Path
    device: Device
    field_level: Literal['url', 'origin', 'none']
    # parallel collectors both write items; the reducer concatenates instead of conflicting
    items: Annotated[list[EvidenceItem], operator.add]
    html: str
    comparison: Comparison
    # overwritten by each mapping pass, so a wider second pass replaces the first
    source_items: list[EvidenceItem]
    source_scope: Literal["cited", "all"]
