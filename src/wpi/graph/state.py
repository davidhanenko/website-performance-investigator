import operator
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from wpi.evidence.models import Device, EvidenceItem


class InvestigationState(TypedDict):
    url: str
    run_dir: Path
    device: Device
    field_level: Literal['url', 'origin', 'none']
    # parallel collectors both write items; the reducer concatenates instead of conflicting
    items: Annotated[list[EvidenceItem], operator.add]
