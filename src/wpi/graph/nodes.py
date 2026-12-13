import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

import httpx
from langchain_core.messages import SystemMessage, ToolMessage
from langgraph.graph import END

from wpi.config import settings
from wpi.evidence.crux import fetch_cwv, judge
from wpi.evidence.loads import (
    NO_OP,
    Baseline,
    baseline_items,
    baseline_notes,
    load_pages,
    summarize,
)
from wpi.evidence.models import CwvCheck, Device, EvidenceItem
from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_extract import build_bundle
from wpi.evidence.source import page_html
from wpi.evidence.suspects import suspect_groups
from wpi.evidence.trace import record_trace, trace_path
from wpi.evidence.trace_extract import build_trace_items
from wpi.evidence.trace_metrics import read_trace, tbt_items
from wpi.evidence.trace_tasks import long_task_items
from wpi.graph.prompts import (
    COMPARE_SYSTEM,
    INVESTIGATE_SYSTEM,
    format_evidence,
    investigate_context,
)
from wpi.graph.schemas import Comparison
from wpi.graph.state import InvestigationState
from wpi.graph.tools import TOOLS
from wpi.llm import get_model
from wpi.runs import create_run_file, save_json


def log(node: str, event: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {node:<14} {event}")


async def check_cwv(state: InvestigationState) -> dict:
    log("check_cwv", "start")
    record = None
    try:
        level, record = await fetch_cwv(state["url"], state["device"])
        check = judge(level, record)
    except httpx.HTTPError as e:
        # an API error counts as no data: the run goes on with lab numbers
        check = CwvCheck(level="none", outcome="unknown", error=repr(e))
    if record:
        create_run_file(state["run_dir"],
                        f"crux-{state['device']}.json", record)
    create_run_file(state["run_dir"],
                    f"cwv-{state['device']}.json", check.model_dump())
    log("check_cwv",
        f"{check.outcome} ({check.level}), failing: {check.failing}")
    return {"cwv": check, "items": check.items}


def route_gate(state: InvestigationState) -> str | list[str]:
    if state["cwv"].outcome == "pass" and not state["force"]:
        return END
    # a list of names fans out: both collectors start in the same step
    return ["collect_psi", "collect_trace"]


async def collect_psi(state: InvestigationState) -> dict:
    log("collect_psi", "start")

    try:
        report = await fetch_psi(state['url'], state['device'])
    except httpx.HTTPError as e:
        log("collect_psi", f"failed: {type(e).__name__}")
        return {"notes": [f"PageSpeed: failed ({type(e).__name__})"]}

    create_run_file(state['run_dir'], f"psi-{state['device']}.json", report)
    bundle = build_bundle(report, state['device'])
    log("collect_psi", f"done, {len(bundle.items)} items")
    return {'items': bundle.items}


def trace_evidence(run_dir: Path, device: Device) -> tuple[list[EvidenceItem], list[str]]:
    path = trace_path(run_dir, device)
    if not path.exists():
        return [], []
    # a trace we can't parse loses its trace items only, not the rest of the run
    try:
        trace = read_trace(path)
    except Exception as e:
        return [], [f"Chrome trace: not read ({type(e).__name__})"]
    if trace is None:
        return [], ["Chrome trace: no main frame"]
    items, notes = [], []
    readers = {"TBT": lambda: tbt_items(trace),
               "long tasks": lambda: long_task_items(trace.events, trace.frame, trace.threads)}
    # one reader failing keeps the other's items
    for name, reader in readers.items():
        try:
            items += reader()
        except Exception as e:
            notes.append(f"Chrome trace: {name} not read ({type(e).__name__})")
    return items, notes


async def collect_trace(state: InvestigationState) -> dict:
    log("collect_trace", 'start')
    for attempt in (1, 2):
        try:
            # a load that hangs counts as failed instead of blocking the run
            async with asyncio.timeout(settings.load_limit_s):
                raw = await record_trace(state['url'], state['device'], state['run_dir'])
            break
        # MCP and Chrome fail in many shapes; at this boundary any of them is a failed load
        except Exception as e:
            error = type(e).__name__
            log("collect_trace", f"load {attempt} failed: {error}")

    else:
        # all attempts failed, mark as failed load
        return {"notes": [f"Chrome trace: failed twice ({error})"]}

    create_run_file(state['run_dir'], f"mcp-{state['device']}.json", raw)

    # reading a big trace blocks: a thread keeps collect_psi running meanwhile
    trace_items, notes = await asyncio.to_thread(trace_evidence, state['run_dir'], state['device'])
    items = build_trace_items(raw) + trace_items

    log("collect_trace", f"done, {len(items)} items")
    return {"items": items, "notes": notes, "html": page_html(raw["dom"])}


async def compare(state: InvestigationState) -> dict:
    log("compare", "start")
    model = get_model().with_structured_output(Comparison, method="json_schema")
    result = await model.ainvoke([("system", COMPARE_SYSTEM), ("human", format_evidence(state))])
    # the model's citations are checked in code, not trusted
    cited = {i for f in result.findings for i in f.evidence_ids}
    unknown = cited - {item.id for item in state["items"]}
    if unknown:
        raise ValueError(
            f"compare cited unknown evidence ids: {sorted(unknown)}")
    log("compare", f"done, {len(result.findings)} findings")
    return {"comparison": result}

# Build suspect groups based on failing metrics and evidence items


def build_suspects(state: InvestigationState) -> dict:
    log("build_suspects", "start")
    cwv = state["cwv"]
    # real-user failures decide; with no real-user data, or --force past a pass, compare's do
    if cwv.outcome == "fail":
        metrics = set(cwv.failing)
    else:
        metrics = {f.metric for f in state["comparison"].findings}
    suspects, notes = suspect_groups(state["items"], metrics, state["url"])
    create_run_file(state["run_dir"], f"suspects-{state['device']}.json", {
        "metrics": sorted(metrics),
        "groups": [s.model_dump() for s in suspects],
        "notes": notes,
    })
    log("build_suspects",
        f"done, {len(suspects)} groups for {sorted(metrics)}")
    return {"items": suspects, "notes": notes}

# Build the baseline for the investigation based on load metrics and screenshots


async def baseline(state: InvestigationState) -> dict:
    log("baseline", "start")
    device = state["device"]
    loads, shot = await load_pages(state["url"], device, [NO_OP], settings.baseline_loads,
                                   state["run_dir"] / "loads", f"baseline-{device}")
    result = summarize(loads, shot)
    save_json(state["run_dir"], f"baseline-{device}.json", result)
    notes = baseline_notes(result)
    log("baseline",
        f"done, {sorted(result.metrics)}, {notes or 'no failed loads'}")
    return {"items": baseline_items(result), "notes": notes}


async def investigate(state: InvestigationState) -> dict:
    # one tool call per turn: the limits are checked before every test
    model = get_model().bind_tools(TOOLS, parallel_tool_calls=False)
    # the system prompt and the context are rebuilt each turn; only the turns are kept in state
    reply = await model.ainvoke([SystemMessage(INVESTIGATE_SYSTEM), investigate_context(state),
                                 *state["messages"]])
    calls = [c["name"] for c in reply.tool_calls]
    log("investigate", f"calls {calls}" if calls else "done")
    return {"messages": [reply]}


def limit_hit(state: InvestigationState) -> str | None:
    if state["tests_run"] >= settings.max_tests:
        return f"limit of {settings.max_tests} tests reached"
    if (time.time() - state["started_at"]) / 60 >= settings.max_minutes:
        return f"limit of {settings.max_minutes} minutes reached"
    return None


def route_investigate(state: InvestigationState) -> str:
    calls = state["messages"][-1].tool_calls
    hit = limit_hit(state)
    if not calls:
        # stopping after a limit still counts as cut short: more tests might have changed the answer
        return "cut_short" if hit else END
    # past a limit only findings still go through: what was learned so far is kept
    if hit and any(c["name"] != "record_finding" for c in calls):
        return "cut_short"
    return "tools"


def cut_short(state: InvestigationState) -> dict:
    reason = limit_hit(state)
    log("cut_short", reason)
    # every tool call needs an answer, or the saved conversation can't be sent to the model again
    refused = [ToolMessage(f"not run: {reason}", tool_call_id=c["id"], status="error")
               for c in state["messages"][-1].tool_calls]
    return {"messages": refused, "notes": [f"Investigation: cut short, {reason}"]}

# ====================================
# temporary for dev mode
# ====================================


def read_file(run_dir: Path, filename: str) -> dict:
    return json.loads((run_dir / filename).read_text())


def load_cwv(state: InvestigationState) -> dict:
    path = state["run_dir"] / f"cwv-{state['device']}.json"
    # runs recorded before the real-user check have no cwv file: no data
    if not path.exists():
        return {"cwv": CwvCheck(level="none", outcome="unknown")}
    check = CwvCheck.model_validate_json(path.read_text())
    return {"cwv": check, "items": check.items}


def load_psi(state: InvestigationState) -> dict:
    path = state["run_dir"] / f"psi-{state['device']}.json"
    # a run where PageSpeed failed has no report: replay the same gap
    if not path.exists():
        return {"notes": ["PageSpeed: no report in this run"]}
    report = read_file(state['run_dir'], f"psi-{state['device']}.json")
    bundle = build_bundle(report, state['device'])
    return {'items': bundle.items}


def load_trace(state: InvestigationState) -> dict:
    path = state["run_dir"] / f"mcp-{state['device']}.json"
    # a run where Chrome trace failed has no report: replay the same gap
    if not path.exists():
        return {"notes": ["Chrome trace: no report in this run"]}
    raw = read_file(state['run_dir'], f"mcp-{state['device']}.json")
    trace_items, notes = trace_evidence(state["run_dir"], state["device"])
    items = build_trace_items(raw) + trace_items
    return {"items": items, "notes": notes, "html": page_html(raw["dom"])}


def load_baseline(state: InvestigationState) -> dict:
    path = state["run_dir"] / f"baseline-{state['device']}.json"
    # a run recorded before the baseline existed: replay the gap instead of loading live
    if not path.exists():
        return {"notes": ["Baseline: none in this run"]}
    result = Baseline.model_validate_json(path.read_text())
    return {"items": baseline_items(result), "notes": baseline_notes(result)}
