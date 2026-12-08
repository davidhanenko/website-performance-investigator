from pathlib import Path
import json
from datetime import datetime

from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_extract import build_bundle
from wpi.evidence.trace import record_trace
from wpi.evidence.trace_extract import build_trace_items
from wpi.graph.state import InvestigationState
from wpi.runs import create_run_file
from wpi.graph.prompts import COMPARE_SYSTEM, format_evidence
from wpi.graph.schemas import Comparison
from wpi.llm import get_model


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
    raw = await record_trace(state['url'], state['run_dir'], state['device'])
    create_run_file(state['run_dir'], f"mcp-{state['device']}.json", raw)
    items = build_trace_items(raw)
    log("collect_trace", f"done, {len(items)} items")
    return {"items": items}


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
    return {"items": items}
