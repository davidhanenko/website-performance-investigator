import json
from datetime import datetime
from pathlib import Path

from langgraph.graph import END

from wpi.config import settings
from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_extract import build_bundle
from wpi.evidence.source import build_source_items, page_html
from wpi.evidence.trace import record_trace
from wpi.evidence.trace_extract import build_trace_items
from wpi.graph.prompts import COMPARE_SYSTEM, NAMING_SYSTEM, format_evidence, format_sections
from wpi.graph.schemas import Comparison, SectionNames
from wpi.graph.state import InvestigationState
from wpi.llm import get_model
from wpi.runs import create_run_file


def log(node: str, event: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {node:<14} {event}")


async def collect_psi(state: InvestigationState) -> None:
    log("collect_psi", "start")
    report = await fetch_psi(state['url'], state['device'])
    create_run_file(state['run_dir'], f"psi-{state['device']}.json", report)
    bundle = build_bundle(report, state['device'])
    log("collect_psi", f"done, {len(bundle.items)} items")
    return {'field_level': bundle.field_level, 'items': bundle.items}


async def collect_trace(state: InvestigationState) -> None:
    log("collect_trace", 'start')
    raw = await record_trace(state['url'], state['device'], state['run_dir'])
    create_run_file(state['run_dir'], f"mcp-{state['device']}.json", raw)
    items = build_trace_items(raw)
    log("collect_trace", f"done, {len(items)} items")
    return {"items": items, "html": page_html(raw["dom"])}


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


def map_source(state: InvestigationState, items: list, scope: str) -> dict:
    source_items = build_source_items(state["html"], state["url"], items)
    log(f"map_{scope}", f"done, {len(source_items)} items")
    return {"source_items": source_items, "source_scope": scope}


def map_cited(state: InvestigationState) -> dict:
    cited = {i for f in state["comparison"].findings for i in f.evidence_ids}
    return map_source(state, [item for item in state["items"] if item.id in cited], "cited")


def map_all(state: InvestigationState) -> dict:
    return map_source(state, state["items"], "all")


async def name_sections(state: InvestigationState) -> dict:
    sections = [item for item in state["source_items"] if item.kind == "section"]
    if not sections:
        return {}
    model = get_model(settings.naming_model, settings.naming_effort)
    model = model.with_structured_output(SectionNames, method="json_schema")
    result = await model.ainvoke([("system", NAMING_SYSTEM), ("human", format_sections(sections))])
    # names only for ids we sent; anything else the model returns is dropped
    names = {s.id: s.name for s in result.sections}
    named = [
        item.model_copy(update={"data": {**item.data, "name": names.get(item.id)}})
        if item.kind == "section" else item
        for item in state["source_items"]
    ]
    named_count = sum(bool(names.get(s.id)) for s in sections)
    log("name_sections", f"done, {named_count}/{len(sections)} named")
    return {"source_items": named}


def route_source(state: InvestigationState) -> str:
    named = any(item.data.get("name") for item in state["source_items"] if item.kind == "section")
    # one wider pass at most: cited items first, then everything
    return END if named or state["source_scope"] == "all" else "map_all"


# temporary for dev mode

def read_file(run_dir: Path, filename: str) -> dict:
    return json.loads((run_dir / filename).read_text())


def load_psi(state: InvestigationState) -> dict:
    report = read_file(state['run_dir'], f"psi-{state['device']}.json")
    bundle = build_bundle(report, state['device'])
    return {'field_level': bundle.field_level, 'items': bundle.items}


def load_trace(state: InvestigationState) -> dict:
    raw = read_file(state['run_dir'], f"mcp-{state['device']}.json")
    items = build_trace_items(raw)
    return {"items": items, "html": page_html(raw["dom"])}
