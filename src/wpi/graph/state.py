import operator
from pathlib import Path
from typing import Annotated, TypedDict

from langchain.messages import AnyMessage
from langgraph.graph import add_messages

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
    # the investigator's turns and tool results; add_messages appends each new one
    messages: Annotated[list[AnyMessage], add_messages]
    # each finished test adds 1; starts at 0
    tests_run: Annotated[int, operator.add]
    # tests the investigator was asked to split: asked once each; reads [] until the first
    split_asked: Annotated[list[str], operator.add]
    # why the investigator stopped before a limit: a model call that failed after its retries
    stopped: Annotated[list[str], operator.add]
    # time.time() when the run started: the minutes limit counts from here
    started_at: float
    report_md: str
