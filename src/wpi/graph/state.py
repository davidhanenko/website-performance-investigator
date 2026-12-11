import operator
from pathlib import Path
from typing import Annotated, TypedDict

from wpi.evidence.models import CwvCheck, Device, EvidenceItem
from wpi.graph.schemas import Comparison


class InvestigationState(TypedDict):
    url: str
    run_dir: Path
    device: Device
    # investigate even when real users have no problem
    force: bool
    cwv: CwvCheck
    # parallel collectors both write items; the reducer concatenates instead of conflicting
    items: Annotated[list[EvidenceItem], operator.add]
    # each failed source adds a line; both collectors may write in the same step
    notes: Annotated[list[str], operator.add]
    html: str
    comparison: Comparison
