import base64
import time
from pathlib import Path

from langchain_core.messages import HumanMessage

from wpi.config import settings
from wpi.evidence.loads import Baseline
from wpi.evidence.models import CwvCheck, EvidenceItem
from wpi.graph.state import InvestigationState

COMPARE_SYSTEM = """You compare performance evidence for one page: \
real-user data (crux.*; psi.field.* is the same data via PageSpeed), a PageSpeed lab run \
(psi.lab.*), and a local Chrome trace (trace.*). Some sources may be missing.

For each metric that fails (real-user rating not good, or a lab value past the good limit: \
LCP 2.5 s, TBT 200 ms, CLS 0.1), say whether the trace explains it, by which browser work, \
and what evidence is missing.

Rules:
- Cite evidence ids exactly as given. Never cite an id that is not in the list.
- Field, lab and trace come from different runs and conditions: never treat their numbers as one \
measurement; say when they disagree.
- observed = shown directly by the cited items; suspected = inferred from them; \
unknown = not enough evidence.
- The element that is slow is not necessarily the cause.
- If no metric fails, return no findings."""


INVESTIGATE_SYSTEM = """You investigate why one page is slow, the way a developer does in \
DevTools: pick a suspect, block it in a real browser, reload, compare with the unchanged page, \
and decide the next move. Code runs the loads and does the arithmetic; you choose the tests and \
say what the results mean.

How to test:
- Test what is tied to the failing metrics.
- Test a suspect group before its single files. Split a group only after it showed an effect; \
to block single files, pass their URLs in urls.
- One change per test: one group, or files from one group.
- A change counts only when its verdict is "above noise". "within noise" means no effect was \
shown; "too few loads" means the test says nothing.
- Compare each test's screenshot with the baseline screenshot. If the page broke (blank, main \
content missing), the test failed and its speed-up is not a win. Say what disappeared.
- Stop when the cause is clear or the suspects run out. Tests and minutes are limited: once a \
limit is reached, only record_finding still runs, so record what you learned and stop.

Evidence rules:
- Cite evidence ids exactly as given. Test results get ids exp.1, exp.2, ...
- observed = shown by a test above noise with the page intact; suspected = inferred from the \
evidence without such a test; unknown = not enough evidence.
- Record each conclusion with record_finding before you stop, including what the tests ruled out.
- When you are done, answer with a short plain-text summary and no tool call."""


def gate_line(cwv: CwvCheck) -> str:
    if cwv.level == "none":
        return "Real users: no data, judge by lab numbers only."
    failing = ", ".join(cwv.failing) or "none"
    return f"Real users ({cwv.level} level): {cwv.outcome}, failing: {failing}."


def format_evidence(state: InvestigationState) -> str:
    lines = [item.model_dump_json() for item in state["items"]]
    notes = "".join(f"\nMissing: {n}" for n in state.get("notes", []))
    return f"Device: {state['device']}. {gate_line(state['cwv'])}{notes}\n\n" + "\n".join(lines)


def image_block(path: Path) -> dict:
    return {"type": "image", "base64": base64.b64encode(path.read_bytes()).decode(),
            "mime_type": "image/png"}


def short_suspect(item: EvidenceItem) -> str:
    # totals only: the file list comes from get_details when the model asks for it
    d = item.data
    return (f"{item.id}: {d['party']} party, metrics {d['metrics']}, "
            f"main thread {d['trace_ms']} ms ({d['trace_ms_before_lcp']} ms before LCP), "
            f"{len(d['files'])} files, "
            f"evidence {d['evidence_ids']}")


def investigate_context(state: InvestigationState) -> HumanMessage:
    items = state["items"]
    suspects = [short_suspect(i) for i in items if i.source == "suspects"]
    baseline = [i.model_dump_json() for i in items if i.source == "baseline"]
    others = [i.id for i in items if i.source not in ("suspects", "baseline")]
    findings = state["comparison"].findings
    minutes_left = settings.max_minutes - \
        (time.time() - state["started_at"]) / 60
    # one part per source of context: a new part can be added without touching the others
    parts = [
        f"Page: {state['url']} on {state['device']}.",
        gate_line(state["cwv"]),
        "\n".join(f"Missing: {n}" for n in state.get("notes", [])),
        "What the evidence explains so far:\n"
        + ("\n".join(f.model_dump_json()
           for f in findings) or "no failing metric found"),
        "Suspects, most main-thread time first:\n" +
        ("\n".join(suspects) or "none"),
        "Baseline, the unchanged page:\n" +
        ("\n".join(baseline) or "none: no test can be judged"),
        "Other evidence ids (get_details for any): " + ", ".join(others),
        f"Left: {settings.max_tests - state['tests_run']} tests, "
        f"{max(0, round(minutes_left))} minutes.",
    ]
    content = [{"type": "text", "text": "\n\n".join(p for p in parts if p)}]
    shot = baseline_shot(state)
    if shot:
        content += [{"type": "text",
                     "text": "Baseline screenshot:"}, image_block(shot)]
    return HumanMessage(content)


def baseline_shot(state: InvestigationState) -> Path | None:
    path = state["run_dir"] / f"baseline-{state['device']}.json"
    if not path.exists():
        return None
    name = Baseline.model_validate_json(path.read_text()).screenshot
    shot = state["run_dir"] / "loads" / name if name else None
    return shot if shot and shot.exists() else None
