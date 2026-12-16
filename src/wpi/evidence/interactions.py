import asyncio
import re
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from mcp import ClientSession
from pydantic import BaseModel, Field

from wpi.config import settings
from wpi.evidence.models import Device, EvidenceItem
from wpi.evidence.trace import INSIGHT_SET, call_text, first_match, navigate, open_page
from wpi.evidence.trace_extract import number
from wpi.evidence.trace_metrics import read_trace
from wpi.evidence.trace_tasks import script_totals
from wpi.llm import get_model
from wpi.runs import append_jsonl

# ARIA roles a user clicks; the rest of the snapshot is text, images and landmarks
CLICKABLE = {"button", "link", "tab", "menuitem", "checkbox", "radio", "switch", "combobox",
             "option", "treeitem", "slider"}
# a snapshot line: uid=1_9 button "Toggle navigation menu" expandable
SNAPSHOT_LINE = re.compile(
    r'^\s*uid=(\S+) (\w+) "(.*?)"(?: (.*))?$', re.MULTILINE)
MAX_SHOWN = 200

NAVIGATED = "Page navigated to"
# the lab line only: field lines carry "(scope: ...)" instead of ", event"
INP_LINE = re.compile(r"^\s*- INP: ([\d,.]+)\sms, event", re.MULTILINE)
LONGEST = re.compile(r"longest interaction on the page was a `(\w+)`")
PHASES = {"input_delay_ms": "Input delay", "processing_ms": "Processing duration",
          "presentation_ms": "Presentation delay"}

PICK_SYSTEM = """You choose which controls to click on a page to measure how fast it responds \
(INP). From the list, pick up to {n} controls a real user is likely to use whose click runs \
code on this page: menus, tabs, accordions, carousels, filters, "show more", search or chat \
buttons. Skip links to other pages, form submits, sign-in, sign-up, purchases and anything that \
sends data. Copy role and name exactly as listed."""


class Control(BaseModel):
    role: str
    name: str = Field(description="The control's name exactly as listed")
    why: str = Field(description="Why a user would click it and what code it may run, "
                                 "one sentence")


class Picks(BaseModel):
    controls: list[Control]


class Interaction(BaseModel):
    id: str
    role: str
    name: str
    why: str
    inp_ms: int | None = None
    # the slowest event of the interaction, e.g. pointerdown or click
    event: str | None = None
    input_delay_ms: int | None = None
    processing_ms: int | None = None
    presentation_ms: int | None = None
    # main-thread time per script in the long tasks that overlap the click
    scripts_ms: dict[str, int] = {}
    trace: str | None = None
    error: str | None = None


def clickable_lines(snapshot: str) -> list[str]:
    lines = []
    for _, role, name, rest in SNAPSHOT_LINE.findall(snapshot):
        # a control without a name can't be found again on the next load
        if role in CLICKABLE and name:
            lines.append(f'{role} "{name}" {rest}'.strip())
    return lines[:MAX_SHOWN]


def find_uid(snapshot: str, role: str, name: str) -> str | None:
    # a uid belongs to one snapshot: on a new load a control is found again by role and name
    for uid, line_role, line_name, _ in SNAPSHOT_LINE.findall(snapshot):
        if (line_role, line_name) == (role, name):
            return uid
    return None


async def pick_controls(url: str, device: Device, out_dir: Path) -> list[Control]:
    async with asyncio.timeout(settings.load_limit_s):
        async with open_page(device, out_dir) as (session, page):
            await navigate(session, page, url)
            snapshot = await call_text(session, "take_snapshot", {"pageId": page})
    # a quick, cheap model: choosing controls from a list needs no deep reasoning
    model = get_model(settings.naming_model, settings.naming_effort).with_structured_output(
        Picks, method="json_schema")
    picks = await model.ainvoke([
        SystemMessage(PICK_SYSTEM.format(n=settings.max_interactions)),
        HumanMessage(f"Page: {url}\n\n" +
                     "\n".join(clickable_lines(snapshot))),
    ])
    return picks.controls[:settings.max_interactions]


async def click_once(session: ClientSession, page: int, url: str, control: Control,
                     trace_file: Path) -> tuple[str, str, str]:
    await navigate(session, page, url)
    snapshot = await call_text(session, "take_snapshot", {"pageId": page})
    uid = find_uid(snapshot, control.role, control.name)
    if uid is None:
        raise LookupError("not found on this load")
    # the trace starts on the loaded page, so it holds the click and what follows, not the load
    await call_text(session, "performance_start_trace",
                    {"pageId": page, "reload": False, "autoStop": False})
    click = await call_text(session, "click", {"pageId": page, "uid": uid})
    summary = await call_text(session, "performance_stop_trace",
                              {"pageId": page, "filePath": str(trace_file)})
    breakdown = ""
    if "insight name: INPBreakdown" in summary:
        breakdown = await call_text(session, "performance_analyze_insight", {
            "pageId": page, "insightName": "INPBreakdown",
            "insightSetId": first_match(INSIGHT_SET, summary, "insight set id"),
        })
    return click, summary, breakdown


def lab_inp(summary: str) -> int | None:
    inp = INP_LINE.search(summary)
    return round(number(inp.group(1))) if inp else None


def read_click(interaction: Interaction, summary: str, breakdown: str) -> None:
    interaction.inp_ms = lab_inp(summary)
    event = LONGEST.search(breakdown)
    interaction.event = event.group(1) if event else None
    for field, label in PHASES.items():
        phase = re.search(rf"\d\. {label}: ([\d,.]+)\sms", breakdown)
        setattr(interaction, field, round(
            number(phase.group(1))) if phase else None)


def click_window(events: dict) -> tuple[float, float] | None:
    # ids get reused in a trace: like DevTools, each end closes the latest open begin of its id
    open_begins: dict[str, list[dict]] = {}
    pairs = []
    for e in sorted(events["EventTiming"], key=lambda e: e["ts"]):
        if e.get("ph") == "b":
            open_begins.setdefault(e.get("id"), []).append(e)
        elif e.get("ph") == "e" and open_begins.get(e.get("id")):
            begin = open_begins[e.get("id")].pop()
            data = begin["args"]["data"]
            if data.get("interactionId") and data.get("duration", 0) >= 1:
                pairs.append((begin["ts"], e["ts"]))
    # the longest pair of a real interaction is the INP one
    return max(pairs, key=lambda p: p[1] - p[0], default=None)


def scripts_in(trace_file: Path) -> dict[str, int]:
    trace = read_trace(trace_file)
    window = click_window(trace.events) if trace else None
    # the trace also holds work from before the click, such as the tracer starting up
    if window is None:
        return {}
    return script_totals(trace.events, trace.threads, *window)


async def measure_click(url: str, device: Device, out_dir: Path, n: int,
                        control: Control) -> Interaction:
    interaction = Interaction(id=f"inp.lab.{n}", **control.model_dump())
    trace_file = out_dir / f"interaction-{n}-{device}.json.gz"
    try:
        # a fresh browser per click: each one is a user's first interaction with the page
        async with asyncio.timeout(settings.load_limit_s):
            async with open_page(device, out_dir) as (session, page):
                click, summary, breakdown = await click_once(session, page, url, control,
                                                             trace_file)
    # a hidden or missing control, or a load that hangs, loses this click, not the others
    except Exception as e:
        # MCP errors start with the emulation lines: the last line says what went wrong
        interaction.error = f"{type(e).__name__}: {str(e).splitlines()[-1]}"[
            :200]
        return interaction
    if NAVIGATED in click:
        interaction.error = "the click opened another page"
        return interaction
    interaction.trace = trace_file.name
    read_click(interaction, summary, breakdown)
    interaction.scripts_ms = await asyncio.to_thread(scripts_in, trace_file)
    return interaction


async def measure_interactions(url: str, device: Device, run_dir: Path) -> list[Interaction]:
    out_dir = (run_dir / "loads").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    controls = await pick_controls(url, device, out_dir)
    results = []
    # one browser at a time, like the loads: two throttled Chromes would skew each other
    for n, control in enumerate(controls, 1):
        result = await measure_click(url, device, out_dir, n, control)
        append_jsonl(run_dir, f"interactions-{device}.jsonl", result)
        results.append(result)
    return results


def interaction_item(interaction: Interaction) -> EvidenceItem:
    return EvidenceItem(id=interaction.id, source="interaction", kind="interaction",
                        data=interaction.model_dump(exclude={"id"}))
