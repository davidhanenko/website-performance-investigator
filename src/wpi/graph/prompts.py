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
