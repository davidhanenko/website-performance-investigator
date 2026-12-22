from datetime import datetime
from pathlib import Path

from wpi.evidence.crux import GOOD
from wpi.evidence.models import EvidenceItem
from wpi.evidence.psi_digest import Digest, DigestCategory
from wpi.evidence.trace import DEVICES
from wpi.graph.prompts import gate_line
from wpi.graph.schemas import Answer, Overview, OverviewItem, Report
from wpi.graph.state import InvestigationState

# the scoreboard's rows: the three Core Web Vitals, then TBT, the lab's stand-in for INP
ROWS = ("lcp", "inp", "cls", "tbt")
# frames and screenshots sit in the run folder's loads/, next to the report
LOADS = "loads"
FRAME_WIDTH = 260
SIDES = {"before": "Before the shift", "after": "After"}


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
    heads = [f"{SIDES[s]} ({seconds(saved[s]['time_ms'])})" for s in sides]
    shots = [f'<img src="{LOADS}/{saved[s]["file"]}" width="{FRAME_WIDTH}">' for s in sides]
    return [f"| {' | '.join(heads)} |", "|" + "---|" * len(sides), f"| {' | '.join(shots)} |", ""]


def what_we_ran(state: InvestigationState) -> list[str]:
    # facts from the run's items, one line per source, no results: those are in the findings
    items = state["items"]
    ids = {i.id for i in items}
    lines = []
    if any(i.startswith("crux.") for i in ids):
        lines.append("Real-user data from Chrome's CrUX report.")
    if any(i.startswith("psi.lab.") for i in ids):
        lines.append("One PageSpeed lab load.")
    loads = next((i.data.get("values") for i in items if i.source == "baseline"), None)
    if loads:
        emulate = DEVICES[state["device"]]["emulate"]
        cpu = emulate["cpuThrottlingRate"]
        slow = f"{emulate['networkConditions']}" + (f", {cpu}x slower CPU" if cpu > 1 else "")
        shots = ", with screenshots of each layout shift" if any(
            i.source == "shift" for i in items) else ""
        lines.append(f"{len(loads)} loads of our own in Chrome ({slow}){shots}.")
    clicks = sum(i.startswith("inp.lab.") for i in ids)
    if clicks:
        lines.append(f"{clicks} clicks on the loaded page.")
    tests = [i for i in items if i.source == "experiment"]
    if tests:
        blocked = [", ".join(t.removeprefix("suspect.") for t in e.data["targets"])
                   + (" (the page broke)" if e.data.get("page") == "broke" else "")
                   for e in tests]
        reloads = "1 reload" if len(tests) == 1 else f"{len(tests)} reloads"
        lines.append(f"{reloads} with files blocked: {'; '.join(blocked)}.")
    return [f"- {line}" for line in lines] or ["Nothing ran."]


def answer_block(answer: Answer, items: dict[str, EvidenceItem]) -> list[str]:
    lines = [f"### {answer.metric.upper()}", ""]
    # the frames are the clearest evidence a shift has: they go first
    for i in answer.evidence_ids:
        if i in items and items[i].source == "shift":
            lines += frames(items[i])
    lines += [f"- **Issue:** {answer.issue}", f"- **Cause** ({answer.label}): {answer.cause}"]
    if answer.fix.strip():
        lines.append(f"- **Fix:** {answer.fix}")
    return [*lines, ""]


def render(report: Report, state: InvestigationState, bad: set[str]) -> str:
    items = {i.id: i for i in state["items"]}
    lines = header(state)
    if bad:
        lines.append(f"- Cited ids not in this run: {', '.join(sorted(bad))}")
    lines += ["", "## What we measured", "", *scoreboard(state), "",
              "## What we ran", "", *what_we_ran(state), "", "## What we found", ""]
    for answer in report.answers:
        lines += answer_block(answer, items)
    if not report.answers:
        lines.append("Nothing found for the failing metrics.")
    return "\n".join(lines).rstrip() + "\n"


def pass_markdown(state: InvestigationState) -> str:
    p75 = [
        f"- `{i.id}`: p75 {i.data['p75']} ({i.data['rating']})" for i in state["cwv"].items]
    return "\n".join([*header(state), "",
                      "No problem for real users. Use --force to investigate anyway.",
                      "", *p75]) + "\n"


def save_report(state: InvestigationState, md: str, name: str = "report") -> Path:
    # a replay adds a report next to the earlier ones instead of overwriting them
    path = state["run_dir"] / \
        f"{name}-{state['device']}-{datetime.now():%H%M%S}.md"
    path.write_text(md)
    return path


PRIORITIES = ("high", "medium", "low")


def score_cell(category: DigestCategory) -> str:
    if category.passed:
        return category.passed
    return "—" if category.score is None else f"{round(category.score * 100)}"


def overview_item(item: OverviewItem, titles: dict[str, str]) -> list[str]:
    # audit titles, not ids: the reader finds them on the PSI page under the same name
    audits = ", ".join(titles.get(i, i) for i in item.audit_ids)
    return [f"### {item.title} · {item.priority}", "",
            f"- **PageSpeed found:** {item.observed}", f"- **Why it matters:** {item.impact}",
            f"- **Fix:** {item.fix}", f"- Audits: {audits}", ""]


def flagged(digest: Digest) -> list[str]:
    # every audit PSI listed, from code: nothing is lost when the model leaves one out
    audits = {a.id: a for a in digest.audits}
    lines = []
    for category in digest.categories:
        if not category.audit_ids:
            continue
        lines += [f"**{category.title}**", "", "| Audit | Rating | Result |", "|---|---|---|"]
        lines += [f"| {audits[i].title} | {audits[i].rating} | {audits[i].result or ''} |"
                  for i in category.audit_ids]
        lines.append("")
    return lines or ["Nothing flagged."]


def render_overview(overview: Overview, digest: Digest, state: InvestigationState,
                    shot: Path | None, bad: set[str]) -> str:
    titles = {a.id: a.title for a in digest.audits}
    lines = [f"# Overview: {state['url']} ({state['device']})", "",
             f"One PageSpeed lab load (Lighthouse {digest.lighthouse}, {digest.fetched}): "
             "lab numbers, not real visitors.", ""]
    notes = [f"- PageSpeed: {w}" for w in digest.warnings]
    if bad:
        notes.append(f"- Cited audits not in this run: {', '.join(sorted(bad))}")
    lines += [*notes, ""] if notes else []
    lines += ["| " + " | ".join(c.title for c in digest.categories) + " |",
              "|" + "---|" * len(digest.categories),
              "| " + " | ".join(score_cell(c) for c in digest.categories) + " |", ""]
    if digest.metrics:
        lines += ["| " + " | ".join(digest.metrics) + " |", "|" + "---|" * len(digest.metrics),
                  "| " + " | ".join(v or "—" for v in digest.metrics.values()) + " |", ""]
    if shot:
        lines += [f'<img src="{shot.relative_to(state["run_dir"])}" width="{FRAME_WIDTH}">', ""]
    lines += ["## First impression", "", overview.summary, "", "## What to fix", ""]
    # by priority first, the model's order inside each
    for priority in PRIORITIES:
        lines += [line for item in overview.items if item.priority == priority
                  for line in overview_item(item, titles)]
    if not overview.items:
        lines += ["Nothing to fix.", ""]
    lines += ["## Everything PageSpeed flagged", "", *flagged(digest)]
    return "\n".join(lines).rstrip() + "\n"
