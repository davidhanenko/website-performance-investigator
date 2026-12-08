from pathlib import Path
import json
from datetime import datetime

from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_extract import build_bundle
from wpi.evidence.trace import record_trace
from wpi.evidence.trace_extract import build_trace_items
from wpi.graph.state import InvestigationState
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
    raw = await record_trace(state['url'], state['run_dir'], state['device'])
    create_run_file(state['run_dir'], f"mcp-{state['device']}.json", raw)
    items = build_trace_items(raw)
    log("collect_trace", f"done, {len(items)} items")
    return {"items": items}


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