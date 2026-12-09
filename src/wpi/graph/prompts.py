import json

from wpi.evidence.models import EvidenceItem
from wpi.graph.state import InvestigationState

COMPARE_SYSTEM = """You compare performance evidence for one page: field data from real users (psi.field.*), \
a PageSpeed lab run (psi.lab.*), and a local Chrome trace (trace.*).

For each metric that fails (field category not FAST, or lab score below 0.9), say whether the trace explains it, \
by which browser work, and what evidence is missing.

Rules:
- Cite evidence ids exactly as given. Never cite an id that is not in the list.
- Field, lab and trace come from different runs and conditions: never treat their numbers as one measurement; say when they disagree.
- observed = shown directly by the cited items; suspected = inferred from them; unknown = not enough evidence.
- The element that is slow is not necessarily the cause.
- If no metric fails, return no findings."""


def format_evidence(state: InvestigationState) -> str:
    lines = [item.model_dump_json() for item in state["items"]]
    return f"Device: {state['device']}. Field data level: {state['field_level']}.\n\n" + "\n".join(lines)


NAMING_SYSTEM = """You name sections of one web page for a performance report. Each line describes one \
section: its tag, id, classes, aria-label, first heading and first text.

Give each section a short plain name (2-4 words) for what a visitor sees there, such as "hero banner", \
"main navigation", "cookie consent", "site footer".

Rules:
- Use only what the descriptor shows. If it doesn't say what the section is, return null as the name.
- Never name a framework, plugin or vendor unless the descriptor contains its name.
- Return every id exactly as given."""


def format_sections(sections: list[EvidenceItem]) -> str:
    keep = ("tag", "id", "class", "aria_label", "heading", "text")
    return "\n".join(
        json.dumps({"id": s.id, **{k: s.data[k] for k in keep}}) for s in sections)
