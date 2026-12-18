from datetime import datetime
from pathlib import Path

from wpi.evidence.crux import GOOD
from wpi.evidence.models import EvidenceItem
from wpi.graph.prompts import gate_line
from wpi.graph.schemas import Answer, Report, TestNote
from wpi.graph.state import InvestigationState

# the scoreboard's rows: the three Core Web Vitals, then TBT, the lab's stand-in for INP
ROWS = ("lcp", "inp", "cls", "tbt")
# frames and screenshots sit in the run folder's loads/, next to the report
LOADS = "loads"
FRAME_WIDTH = 260
SIDES = {"before": "Before the shift", "after": "After"}
PAGE = {"intact": "intact", "broke": "**broke**"}


def header(state: InvestigationState) -> list[str]:
    # run facts come from code, so the model can't drop or soften them
    notes = [f"- {n}" for n in state.get("notes", [])]
    return [f"# {state['url']} ({state['device']})", "", gate_line(state["cwv"]), "", *notes]


def value(metric: str, v: float | None) -> str:
    if v is None:
        return "—"
    if metric == "cls":
        return f"{round(v, 3):g}"
    return f"{v / 1000:.3g} s" if v >= 1000 else f"{v:.0f} ms"


def seconds(ms: float) -> str:
    return f"{ms / 1000:.1f} s"


def cell(text: str) -> str:
    # a table row is one line, and a bare pipe would end the cell
    return " ".join(text.split()).replace("|", "\\|")


def field_cell(metric: str, item: EvidenceItem | None) -> str:
    # real-user data has only the three Core Web Vitals: TBT is lab-only
    if metric not in GOOD:
        return "—"
    if item is None or item.data.get("p75") is None:
        return "no data"
    rating = (item.data.get("rating") or "").replace("-", " ")
    return f"{value(metric, item.data['p75'])} · {rating}"


def shares_bar(item: EvidenceItem | None) -> str:
    shares = item.data.get("shares") if item else None
    if not shares:
        return "—"
    # one square per tenth of visits, green, yellow, red
    good = round(shares["good"] * 10)
    poor = min(round(shares["poor"] * 10), 10 - good)
    return "🟩" * good + "🟨" * (10 - good - poor) + "🟥" * poor + f" {shares['good']:.0%}"


def loads_cell(metric: str, item: EvidenceItem | None) -> str:
    if item is None:
        return "—"
    median = value(metric, item.data.get("median"))
    values = item.data.get("values") or []
    low, high = (value(metric, min(values)), value(metric, max(values))) if values else ("", "")
    return f"{median} ({low}–{high})" if low != high else median


def scoreboard(state: InvestigationState) -> list[str]:
    items = {i.id: i for i in state["items"]}
    failing = state["cwv"].failing
    rows = [m for m in ROWS
            if any(f"{source}.{m}" in items for source in ("crux", "psi.lab", "baseline"))]
    if not rows:
        return ["No metric was measured in this run."]
    rows.sort(key=lambda m: m not in failing)
    lines = ["| Metric | Real users, p75 | Good visits | PageSpeed lab | Our lab loads, median |",
             "|---|---|---|---|---|"]
    missed = []
    for m in rows:
        lab = items.get(f"psi.lab.{m}")
        lab_value = lab.data.get("value") if lab else None
        lab_cell = value(m, lab_value)
        # the case a lab-only check misses: real users fail what the lab load passes
        if m in failing and m in GOOD and lab_value is not None and lab_value <= GOOD[m]:
            lab_cell += " · passes"
            missed.append(m.upper())
        name = f"**{m.upper()}**" if m in failing else m.upper()
        field = items.get(f"crux.{m}")
        lines.append(f"| {name} | {field_cell(m, field)} | {shares_bar(field)} | {lab_cell} | "
                     f"{loads_cell(m, items.get(f'baseline.{m}'))} |")
    if missed:
        them = "it" if len(missed) == 1 else "them"
        lines += ["", f"> PageSpeed's lab load passes {' and '.join(missed)}, "
                      f"but real users fail {them}."]
    return lines


def frames(shift: EvidenceItem) -> list[str]:
    saved = shift.data.get("frames") or {}
    sides = [s for s in SIDES if s in saved]
    if not sides:
        return []
    d = shift.data
    heads = [f"{SIDES[s]} ({seconds(saved[s]['time_ms'])})" for s in sides]
    shots = [f'<img src="{LOADS}/{saved[s]["file"]}" width="{FRAME_WIDTH}">' for s in sides]
    return [f"*{shift.id}: a shift of {round(d['score'], 3):g} at {seconds(d['time_ms'])}*", "",
            f"| {' | '.join(heads)} |", "|" + "---|" * len(sides), f"| {' | '.join(shots)} |", ""]


def answer_block(answer: Answer, items: dict[str, EvidenceItem]) -> list[str]:
    label = f"`{answer.label}`" + (f" · {answer.label_why}" if answer.label_why else "")
    lines = [f"## {answer.metric.upper()} · {answer.headline}", "", label, ""]
    # what the frames show is the clearest evidence a shift has: they go first
    for i in answer.evidence_ids:
        if i in items and items[i].source == "shift":
            lines += frames(items[i])
    rows = [("What we saw", answer.seen), ("Cause", answer.cause), ("Where", answer.where),
            ("Fix to check", answer.fix), ("To confirm", answer.confirm),
            ("Ruled out", "; ".join(answer.ruled_out))]
    lines += ["| | |", "|---|---|",
              *(f"| **{name}** | {cell(text)} |" for name, text in rows if text.strip())]
    return [*lines, "", f"<sub>Evidence: {' · '.join(answer.evidence_ids)}</sub>", ""]


def change(metric: str, c: dict | None) -> str:
    if c is None:
        return "—"
    return f"{value(metric, c['baseline'])} → {value(metric, c['test'])}"


def page_cell(data: dict) -> str:
    text = PAGE.get(data.get("page"), "not checked")
    if data.get("screenshot"):
        text += f" · [screenshot]({LOADS}/{data['screenshot']})"
    if "click_page" in data:
        text += f" · after the click: {PAGE.get(data['click_page'], 'not checked')}"
    return text


def tests_table(items: list[EvidenceItem], notes: list[TestNote]) -> list[str]:
    tests = [i for i in items if i.source == "experiment"]
    if not tests:
        return ["## Tests", "", "No tests ran.", ""]
    by_id = {i.id: i for i in items}
    showed = {n.id: n.showed for n in notes}
    metrics = list(dict.fromkeys(c["metric"] for t in tests for c in t.data["changes"]))
    head = ["Test", "Blocked", *(m.upper() for m in metrics), "Page", "What it showed"]
    lines = ["## Tests", "", f"| {' | '.join(head)} |", "|" + "---|" * len(head)]
    for t in tests:
        changes = {c["metric"]: c for c in t.data["changes"]}
        blocked = ", ".join(target.removeprefix("suspect.") for target in t.data["targets"])
        row = [t.id, cell(blocked), *(change(m, changes.get(m)) for m in metrics),
               page_cell(t.data), cell(showed.get(t.id, ""))]
        lines.append(f"| {' | '.join(row)} |")
    # a change smaller than this is load-to-load noise, not the test
    noise = [f"{m.upper()} ±{value(m, by_id[f'baseline.{m}'].data['noise'])}"
             for m in metrics if f"baseline.{m}" in by_id]
    if noise:
        lines += ["", f"The unchanged page varies by {' · '.join(noise)} from load to load."]
    return [*lines, ""]


def render(report: Report, state: InvestigationState, bad: set[str]) -> str:
    items = {i.id: i for i in state["items"]}
    lines = header(state)
    if bad:
        lines.append(f"- Cited ids not in this run: {', '.join(sorted(bad))}")
    lines += ["", f"**{report.outcome.capitalize()}.** {report.summary}", "",
              *scoreboard(state), ""]
    for answer in report.answers:
        lines += answer_block(answer, items)
    lines += tests_table(state["items"], report.tests)
    if report.caveats:
        lines += ["## Keep in mind", "", *(f"- {c}" for c in report.caveats), ""]
    return "\n".join(lines).rstrip() + "\n"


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
