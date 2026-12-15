from datetime import datetime
from pathlib import Path

from wpi.graph.prompts import gate_line
from wpi.graph.schemas import Report
from wpi.graph.state import InvestigationState


def header(state: InvestigationState) -> list[str]:
    # run facts come from code, so the model can't drop or soften them
    notes = [f"- {n}" for n in state.get("notes", [])]
    return [f"# {state['url']} ({state['device']})", "", gate_line(state["cwv"]), "", *notes]


def ids(evidence_ids: list[str]) -> str:
    return ", ".join(f"`{i}`" for i in evidence_ids)


def render(report: Report, state: InvestigationState, bad: set[str]) -> str:
    lines = header(state)
    if bad:
        lines.append(f"- Cited ids not in this run: {', '.join(sorted(bad))}")
    lines += ["", f"**{report.outcome.capitalize()}.** {report.summary}",
              "", "## Findings", ""]
    for f in report.findings:
        lines.append(
            f"- **{f.label}** · {f.metric.upper()}: {f.claim} ({ids(f.evidence_ids)})")
        if f.note:
            lines.append(f"  - {f.note}")
    lines += ["", "## Check first", ""]
    lines += [f"{n}. {c.what} ({ids(c.evidence_ids)})"
              for n, c in enumerate(report.check_first, 1)]
    return "\n".join(lines) + "\n"


def pass_markdown(state: InvestigationState) -> str:
    p75 = [
        f"- `{i.id}`: p75 {i.data['p75']} ({i.data['rating']})" for i in state["cwv"].items]
    return "\n".join([*header(state), "",
                      "No problem for real users. Use --force to investigate anyway.",
                      "", *p75]) + "\n"


def save_report(state: InvestigationState, md: str) -> Path:
    # a replay adds a report next to the earlier ones instead of overwriting them
    path = state["run_dir"] / \
        f"report-{state['device']}-{datetime.now():%H%M%S}.md"
    path.write_text(md)
    return path
