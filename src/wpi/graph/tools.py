from typing import Literal

from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command
from pydantic import BaseModel, Field

from wpi.evidence import crux, experiments, findings
from wpi.evidence.models import Device
from wpi.evidence.suspects import exact_pattern
from wpi.graph.prompts import image_block, left_line
from wpi.runs import append_jsonl


class ExperimentArgs(BaseModel):
    targets: list[str] = Field(
        default=[], description="Suspect ids (suspect.*) or absolute URL patterns to block")
    urls: list[str] = Field(
        default=[], description="File URLs to block exactly as written, query included")
    why: str = Field(description="What this test should show, one sentence")


class DetailsArgs(BaseModel):
    id: str = Field(description="An evidence or suspect id")


class FieldArgs(BaseModel):
    level: Literal["url", "origin"] = Field(
        description="This page, or its whole site")
    device: Device

# Tool functions for running experiments and retrieving evidence details.


async def run_experiment(targets: list[str], urls: list[str], why: str,
                         runtime: ToolRuntime) -> Command:
    """Block the targets and urls, load the page as often as the baseline (and repeat its
    click, if it has one), and compare. Returns per metric the medians and every load of the
    baseline and the test, whether the page stayed intact, and the screenshots."""
    s = runtime.state
    # a file URL becomes a pattern that matches that file only
    targets = targets + [exact_pattern(u) for u in urls]
    exp, shots = await experiments.run_experiment(s["url"], s["device"], s["run_dir"],
                                                  s["items"], targets, why)
    content = [{"type": "text", "text": experiments.summary_line(exp) + "\n" +
                left_line(s["tests_run"] + 1, s["started_at"])}]
    content += [image_block(shot) for shot in shots] or [
        {"type": "text", "text": "No screenshot."}]
    # Command: the result also goes into state, so later findings can cite exp.N
    return Command(update={
        "items": [experiments.experiment_item(exp)],
        "tests_run": 1,
        "messages": [ToolMessage(content, tool_call_id=runtime.tool_call_id)],
    })


# Tool function for retrieving evidence details by id.
async def get_details(id: str, runtime: ToolRuntime) -> str:
    """Everything the evidence has on one id: files, sizes, main-thread time, insights."""
    item = findings.get_details(runtime.state["items"], id)
    if item is None:
        raise ValueError(f"unknown id: {id}")
    return item.model_dump_json()


# Tool function for retrieving field CWV metrics from the Chrome UX Report.
async def field_cwv(level: Literal["url", "origin"], device: Device,
                    runtime: ToolRuntime) -> Command:
    """Real-user p75 LCP, INP and CLS from the Chrome UX Report for this page or its whole
    site, on one device."""
    s = runtime.state
    # always the page under investigation: the ids name level and device, not the URL
    items = await crux.field_cwv(s["url"], level, device)
    known = {i.id for i in s["items"]}
    new = [i for i in items if i.id not in known]
    for item in new:
        append_jsonl(s["run_dir"], "field_cwv.jsonl", item)
    lines = [f"{i.id}: {i.data}" for i in items]
    return Command(update={
        "items": new,
        "messages": [ToolMessage("\n".join(lines), tool_call_id=runtime.tool_call_id)],
    })


# Tool function for recording a finding based on evidence ids.
async def record_finding(claim: str, label: str, evidence_ids: list[str], on_screen: str | None,
                         runtime: ToolRuntime) -> str:
    """Save one conclusion with the evidence ids it rests on. Refused if an id does not exist."""
    s = runtime.state
    finding = findings.Finding(claim=claim, label=label, evidence_ids=evidence_ids,
                               on_screen=on_screen)
    result = findings.record_finding(
        s["run_dir"], s["device"], s["items"], finding)
    return "recorded" if result.ok else f"refused: {result.reason}"

# Helper function to convert a coroutine into a StructuredTool.
def as_tool(fn, args: type[BaseModel]) -> StructuredTool:
    # the model sees only args; runtime (state, tool call id) is filled in by the tool node
    return StructuredTool.from_function(coroutine=fn, name=fn.__name__, args_schema=args)


TOOLS = [
    as_tool(run_experiment, ExperimentArgs),
    as_tool(get_details, DetailsArgs),
    as_tool(field_cwv, FieldArgs),
    as_tool(record_finding, findings.Finding),
]
