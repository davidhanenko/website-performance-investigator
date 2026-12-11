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


def format_evidence(state: InvestigationState) -> str:

    cwv = state["cwv"]
    if cwv.level == "none":
        gate = "Real users: no data, judge by lab numbers only."
    else:
        failing = ", ".join(cwv.failing) or "none"
        gate = f"Real users ({cwv.level} level): {cwv.outcome}, failing: {failing}."
    lines = [item.model_dump_json() for item in state["items"]]
    notes = "".join(f"\nMissing: {n}" for n in state.get("notes", []))
    return f"Device: {state['device']}. {gate}{notes}\n\n" + "\n".join(lines)
