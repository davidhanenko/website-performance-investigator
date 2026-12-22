import asyncio
import json
import mimetypes
import time
from datetime import datetime
from pathlib import Path

import httpx
from langchain_core.exceptions import ModelError
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from wpi.config import settings
from wpi.evidence.crux import cwv_items, fetch_cwv, judge
from wpi.evidence.elements import Section, element_refs, find_sections, section_item
from wpi.evidence.experiments import Experiment, experiment_item
from wpi.evidence.findings import Finding
from wpi.evidence.interactions import (
    Control,
    Interaction,
    interaction_item,
    measure_interactions,
)
from wpi.evidence.loads import (
    LOAD_METRICS,
    METRICS,
    NO_OP,
    Baseline,
    baseline_items,
    baseline_notes,
    load_pages,
    slowest_click,
    summarize,
    worst_load,
)
from wpi.evidence.models import CwvCheck, Device, EvidenceItem
from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_digest import build_digest, final_screenshot
from wpi.evidence.psi_extract import build_bundle
from wpi.evidence.shifts import Shift, find_shifts, saved_layout_shifts, shift_item
from wpi.evidence.source import page_html
from wpi.evidence.suspects import suspect_groups
from wpi.evidence.trace import record_trace, trace_path
from wpi.evidence.trace_extract import build_trace_items
from wpi.evidence.trace_metrics import read_trace, tbt_items
from wpi.evidence.trace_tasks import long_task_items
from wpi.graph.prompts import (
    COMPARE_SYSTEM,
    INVESTIGATE_SYSTEM,
    OVERVIEW_SYSTEM,
    REPORT_SYSTEM,
    format_evidence,
    investigate_context,
    overview_context,
    report_context,
    retry_text,
)
from wpi.graph.report import LOADS, pass_markdown, render, render_overview, save_report
from wpi.graph.schemas import Comparison, Overview, Report
from wpi.graph.state import InvestigationState
from wpi.graph.tools import TOOLS
from wpi.llm import get_model
from wpi.runs import append_jsonl, create_run_file, read_jsonl, save_json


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


def route_gate(state: InvestigationState) -> list[str]:
    # a list of names fans out: these start in the same step; PSI always runs for the overview
    if state["cwv"].outcome == "pass" and not state["force"]:
        return ["collect_psi", "pass_report"]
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

# Determine the next route in the investigation based on the current state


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
    save_json(state["run_dir"], f"comparison-{state['device']}.json", result)
    log("compare", f"done, {len(result.findings)} findings")
    return {"comparison": result}


def failing(state: InvestigationState) -> set[str]:
    cwv = state["cwv"]
    # real-user failures decide; with no real-user data, or --force past a pass, compare's do
    if cwv.outcome == "fail":
        return set(cwv.failing)
    return {f.metric for f in state["comparison"].findings}


def loop_metrics(state: InvestigationState) -> set[str]:
    # block-and-reload tests measure load LCP, TBT and CLS; TBT fails only in the lab, so it
    # gets here only when there is no real-user verdict
    metrics = failing(state) & set(METRICS)
    # INP is tested by repeating the slowest lab click: with no slow click there is nothing to lower
    if not slowest_click(state.get("items", [])):
        metrics.discard("inp")
    return metrics


def route_to_loop(state: InvestigationState) -> str:
    # no test can measure the failing metric: the report says so instead of testing another one
    return "baseline" if loop_metrics(state) else "sections"


def route_after_baseline(state: InvestigationState) -> str:
    # CLS: read how and why the baseline loads shifted before testing what ran before the shifts
    return "shifts" if "cls" in failing(state) else "build_suspects"


def route_after_compare(state: InvestigationState) -> str:
    # INP is measured with clicks, not loads: its own step first, then the load tests if needed
    return "interactions" if "inp" in failing(state) else route_to_loop(state)


async def interactions(state: InvestigationState) -> dict:
    log("interactions", "start")
    try:
        found = await measure_interactions(state["url"], state["device"], state["run_dir"])
    # no single source can stop the run: without clicks the report says INP wasn't measured
    except Exception as e:
        log("interactions", f"failed: {type(e).__name__}")
        return {"notes": [f"Interactions: not measured ({type(e).__name__})"]}
    for i in found:
        log("interactions", f"{i.id} {i.role} {i.name!r}: "
            f"{i.error or f'INP {i.inp_ms} ms'}")
    return {"items": [interaction_item(i) for i in found]}


def load_interactions(state: InvestigationState) -> dict:
    found = read_jsonl(
        state["run_dir"], f"interactions-{state['device']}.jsonl", Interaction)
    return {"items": [interaction_item(i) for i in found]}


async def shifts(state: InvestigationState) -> dict:
    log("shifts", "start")
    run_dir, device = state["run_dir"], state["device"]
    try:
        # the baseline load that shifted most, or the main trace when no baseline load has a CLS
        worst = await asyncio.to_thread(worst_load, run_dir, device)
        item, found = await find_shifts(worst or trace_path(run_dir, device), run_dir, device)
    # no single source can stop the run: the report says the shifts weren't read
    except Exception as e:
        log("shifts", f"failed: {type(e).__name__}")
        return {"notes": [f"Layout shifts: not read ({type(e).__name__})"]}
    for s in found:
        append_jsonl(run_dir, f"shifts-{device}.jsonl", s)
        log("shifts",
            f"{s.id} at {s.time_ms} ms, score {s.score}: {s.changed or s.error}")
    # written last, even when nothing shifted: it tells a replay the step finished
    create_run_file(run_dir, f"layout-shifts-{device}.json", item.model_dump())
    log("shifts", f"done, {len(found)} shifts from {item.data['load']}")
    return {"items": [item, *(shift_item(s) for s in found)]}


async def load_shifts(state: InvestigationState) -> dict:
    run_dir, device = state["run_dir"], state["device"]
    path = run_dir / f"layout-shifts-{device}.json"
    # runs saved before this step existed: read their trace now, which saves both files
    if not path.exists():
        return await shifts(state)
    found = read_jsonl(run_dir, f"shifts-{device}.jsonl", Shift)
    return {"items": [saved_layout_shifts(path.read_text()), *(shift_item(s) for s in found)]}


async def sections(state: InvestigationState) -> dict:
    refs = element_refs(state["items"], failing(state))
    if not refs:
        return {}
    log("sections", f"start, {len(refs)} elements")
    try:
        found = await find_sections(state["url"], state["device"], state["run_dir"], refs)
    # no single source can stop the run: without sections the report names elements only
    except Exception as e:
        log("sections", f"failed: {type(e).__name__}")
        return {"notes": [f"Sections: not found ({type(e).__name__})"]}
    for s in found:
        log("sections", f"{s.id} {s.element}: {s.section or s.error}")
    return {"items": [section_item(s) for s in found]}


def load_sections(state: InvestigationState) -> dict:
    found = read_jsonl(
        state["run_dir"], f"sections-{state['device']}.jsonl", Section)
    return {"items": [section_item(s) for s in found]}


def build_suspects(state: InvestigationState) -> dict:
    log("build_suspects", "start")
    metrics = loop_metrics(state)
    suspects = suspect_groups(state["items"], metrics, state["url"])
    create_run_file(state["run_dir"], f"suspects-{state['device']}.json", {
        "metrics": sorted(metrics),
        "groups": [s.model_dump() for s in suspects],
    })
    log("build_suspects",
        f"done, {len(suspects)} groups for {sorted(metrics)}")
    return {"items": suspects}

# Build the baseline for the investigation based on load metrics and screenshots


async def baseline(state: InvestigationState) -> dict:
    log("baseline", "start")
    device = state["device"]
    metrics = loop_metrics(state)
    out_dir, name = state["run_dir"] / "loads", f"baseline-{device}"
    loads, shot, click_loads, click_shot = [], None, [], None
    # plain loads for LCP, TBT and CLS, click loads for INP: a click never changes a load's numbers
    if metrics & set(LOAD_METRICS):
        loads, shot = await load_pages(state["url"], device, [NO_OP], settings.baseline_loads,
                                       out_dir, name)
    if "inp" in metrics:
        control = Control.model_validate(slowest_click(state["items"]).data)
        click_loads, click_shot = await load_pages(state["url"], device, [NO_OP],
                                                   settings.baseline_loads, out_dir,
                                                   f"{name}-click", click=control)
    result = summarize(loads, shot, click_loads, click_shot)
    save_json(state["run_dir"], f"baseline-{device}.json", result)
    notes = baseline_notes(result)
    log("baseline",
        f"done, {sorted(result.metrics)}, {notes or 'no failed loads'}")
    return {"items": baseline_items(result), "notes": notes}


async def investigate(state: InvestigationState) -> dict:
    # one tool call per turn: the limits are checked before every test
    model = get_model().bind_tools(TOOLS, parallel_tool_calls=False)
    # the context is built once: the API refuses a thinking block whose earlier turns changed
    new = [] if state["messages"] else [investigate_context(state)]
    try:
        reply = await model.ainvoke([SystemMessage(INVESTIGATE_SYSTEM), *state["messages"], *new])
    except ModelError as e:
        # the client already retried it: a call that still fails ends the investigation, not the run
        if not e.is_retryable:
            raise
        log("investigate", f"failed: {type(e).__name__}")
        return {"stopped": [f"the model call failed after its retries ({type(e).__name__})"]}
    calls = [c["name"] for c in reply.tool_calls]
    log("investigate", f"calls {calls}" if calls else "done")
    return {"messages": [*new, reply]}


def limit_hit(state: InvestigationState) -> str | None:
    if state["tests_run"] >= settings.max_tests:
        return f"limit of {settings.max_tests} tests reached"
    if (time.time() - state["started_at"]) / 60 >= settings.max_minutes:
        return f"limit of {settings.max_minutes} minutes reached"
    return None


def route_investigate(state: InvestigationState) -> str:
    # a failed model call left no reply to route on
    if state["stopped"]:
        return "cut_short"
    calls = state["messages"][-1].tool_calls
    hit = limit_hit(state)
    if not calls:
        # stopping after a limit still counts as cut short: more tests might have changed the answer
        return "cut_short" if hit else "sections"
    # past a limit only findings still go through: what was learned so far is kept
    if hit and any(c["name"] != "record_finding" for c in calls):
        return "cut_short"
    return "tools"


def cut_short(state: InvestigationState) -> dict:
    reason = state["stopped"][-1] if state["stopped"] else limit_hit(state)
    log("cut_short", reason)
    note = f"Investigation: cut short, {reason}"
    # saved so a replay of this run reports it too
    (state["run_dir"] / f"cut-short-{state['device']}.txt").write_text(note)
    # a failed model call leaves no tool call open; a limit can
    calls = [] if state["stopped"] else state["messages"][-1].tool_calls
    # every tool call needs an answer, or the saved conversation can't be sent to the model again
    refused = [ToolMessage(f"not run: {reason}", tool_call_id=c["id"], status="error")
               for c in calls]
    return {"messages": refused, "notes": [note]}


def cited(report: Report) -> set[str]:
    return {i for a in report.answers for i in a.evidence_ids}


async def draft_report(material: str) -> Report:
    model = get_model().with_structured_output(
        Report, method="json_schema", include_raw=True)
    out = await model.ainvoke([("system", REPORT_SYSTEM), ("human", material)])
    # langchain repairs cut-off JSON: a report cut at max_tokens would pass with its end missing
    if out["raw"].response_metadata.get("stop_reason") == "max_tokens":
        raise ValueError("report cut off at max_tokens")
    if out["parsing_error"]:
        raise out["parsing_error"]
    return out["parsed"]


async def write_report(state: InvestigationState) -> dict:
    log("write_report", "start")
    found = read_jsonl(
        state["run_dir"], f"findings-{state['device']}.jsonl", Finding)
    material = report_context(state, found, failing(state))
    known = {item.id for item in state["items"]}
    report = await draft_report(material)
    bad = cited(report) - known
    if bad:
        log("write_report", f"retry, unknown ids {sorted(bad)}")
        # one retry: the model fixes each id or drops the claim; what's still wrong is shown
        report = await draft_report(material + retry_text(report, bad))
        bad = cited(report) - known
    md = render(report, state, bad)
    save_report(state, md)
    log("write_report", f"done, {len(report.answers)} answers")
    return {"report_md": md, "report": report}


async def draft_overview(context: HumanMessage) -> Overview:
    model = get_model().with_structured_output(
        Overview, method="json_schema", include_raw=True)
    out = await model.ainvoke([SystemMessage(OVERVIEW_SYSTEM), context])
    # same check as draft_report: repaired JSON would hide a cut-off end
    if out["raw"].response_metadata.get("stop_reason") == "max_tokens":
        raise ValueError("overview cut off at max_tokens")
    if out["parsing_error"]:
        raise out["parsing_error"]
    return out["parsed"]


def save_screenshot(report: dict, run_dir: Path, device: Device) -> Path | None:
    found = final_screenshot(report)
    if not found:
        return None
    mime, data = found
    path = run_dir / LOADS / f"psi-final-{device}{mimetypes.guess_extension(mime) or ''}"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


async def write_overview(state: InvestigationState) -> Path:
    report = read_file(state["run_dir"], f"psi-{state['device']}.json")
    digest = build_digest(report)
    save_json(state["run_dir"], f"psi-digest-{state['device']}.json", digest)
    shot = save_screenshot(report, state["run_dir"], state["device"])
    context = overview_context(state, digest, shot)
    known = {a.id for a in digest.audits}
    result = await draft_overview(context)
    bad = {i for item in result.items for i in item.audit_ids} - known
    if bad:
        log("overview", f"retry, unknown ids {sorted(bad)}")
        # one retry, as in write_report: the model fixes or drops each id
        context = HumanMessage([*context.content,
                                {"type": "text", "text": retry_text(result, bad)}])
        result = await draft_overview(context)
        bad = {i for item in result.items for i in item.audit_ids} - known
    md = render_overview(result, digest, state, shot, bad)
    return save_report(state, md, "overview")


async def overview(state: InvestigationState) -> dict:
    log("overview", "start")
    if not (state["run_dir"] / f"psi-{state['device']}.json").exists():
        log("overview", "skipped, no PageSpeed report")
        return {}
    # a side report: whatever goes wrong here becomes a note, never a failed investigation
    try:
        path = await write_overview(state)
    except Exception as e:
        log("overview", f"failed: {type(e).__name__}: {e}")
        return {"notes": [f"Overview: failed ({type(e).__name__})"]}
    log("overview", f"done, {path}")
    return {}


def pass_report(state: InvestigationState) -> dict:
    md = pass_markdown(state)
    save_report(state, md)
    return {"report_md": md}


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
    record = state["run_dir"] / f"crux-{state['device']}.json"
    # like load_psi: items rebuilt from the saved raw record, so older runs get new fields too
    if record.exists():
        check = check.model_copy(
            update={"items": cwv_items(json.loads(record.read_text()), check.level)})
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


async def load_compare(state: InvestigationState) -> dict:
    path = state["run_dir"] / f"comparison-{state['device']}.json"
    # runs saved before the comparison file existed: compare again, live, which saves it
    if not path.exists():
        return await compare(state)
    return {"comparison": Comparison.model_validate_json(path.read_text())}


def load_investigation(state: InvestigationState) -> dict:
    run_dir, device = state["run_dir"], state["device"]
    # the live run put these into state as the tools ran; replay reads them back
    tests = read_jsonl(run_dir, f"experiments-{device}.jsonl", Experiment)
    items = [experiment_item(e) for e in tests] + \
        read_jsonl(run_dir, "field_cwv.jsonl", EvidenceItem)
    cut = run_dir / f"cut-short-{device}.txt"
    return {"items": items, "notes": [cut.read_text()] if cut.exists() else []}
