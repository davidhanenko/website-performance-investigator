import time
from pathlib import Path

from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from wpi.config import settings
from wpi.evidence.findings import Finding
from wpi.evidence.loads import SLOW_INP_MS, saved_shot, slowest_click
from wpi.evidence.models import CwvCheck, EvidenceItem
from wpi.evidence.psi_digest import Digest
from wpi.graph.state import InvestigationState
from wpi.llm import image_block

LABELS = """\
- observed = measured in this run, restated without inference. A cause is observed only when \
a test's (exp.*) loads clearly separate from the unchanged page's loads, which you explain, and \
the page stayed intact.
- suspected = inferred from the evidence, not proven by such a test.
- unknown = the evidence is missing or contradicts itself.
- For layout shifts, which elements moved and by how much is observed; a root cause DevTools \
names for a shift is suspected."""

# what PageSpeed and the trace say about the LCP element: where an LCP investigation starts
LCP_ELEMENT = ("psi.lab.lcp-element", "trace.insight.lcp_breakdown")

# a failed PageSpeed check: what its lab run measured, and the cause it only matched
PSI_CHECKS = """\
- A failed PageSpeed check (psi.lab.* with failed, elements and files) comes from PageSpeed's \
lab run: that it failed and what it lists are observed there. A cause it gives (its failed \
lines, the reasons next to an element) is suspected until a test changes the metric."""

COMPARE_SYSTEM = f"""You compare performance evidence for one page: \
real-user data (crux.*; psi.field.* is the same data via PageSpeed), a PageSpeed lab run \
(psi.lab.*), and a local Chrome trace (trace.*). Some sources may be missing.

For each metric that fails (real-user rating not good, or a lab value past the good limit: \
LCP 2.5 s, TBT 200 ms, CLS 0.1), say whether the trace explains it, by which browser work, \
and what evidence is missing.

Rules:
- Cite evidence ids exactly as given. Never cite an id that is not in the list.
- Field, lab and trace come from different runs and conditions: never treat their numbers as one \
measurement; say when they disagree.
{LABELS}
- The element that is slow is not necessarily the cause.
- If no metric fails, return no findings."""


INVESTIGATE_SYSTEM = f"""You investigate why one page is slow, the way a developer does in \
DevTools: pick a suspect, block it in a real browser, reload, compare with the unchanged page, \
and decide the next move. Code runs the loads and does the arithmetic; you choose the tests and \
say what the results mean.

How to test:
- Test what is tied to the failing metrics.
- A failed PageSpeed check can give a cause next to an element (reasons), such as a web font \
or an injected iframe before a layout shift. When that cause is a file, test it first, before \
the starting points below.
- For LCP, start from the LCP element: test what delays it (its own file, render-blocking \
files, scripts that run before it).
- For CLS, start from the layout shifts (shift.*): what moved, what changed on screen and what \
ran just before each. Block what ran before the worst shift (shift.1) first.
- For INP, start from the slowest click: block the scripts that ran during it first (click_ms). \
Each test repeats that click and judges the page after it: a block that makes the click fast \
by breaking what the click opens has failed.
- Test a suspect group before its single files. Split a group only after it showed an effect; \
to block single files, pass their URLs in urls.
- One change per test: one group, or files from one group.
- Each test lists every load next to the unchanged page's loads. Decide whether a change is \
real by comparing it with how much the unchanged page varies from load to load, and say why. \
One or two loads say little.
- Each test says whether the page stayed intact or broke, judged from its screenshot against \
the unchanged page. If the page broke, the test failed and its speed-up is not a win. Say what \
disappeared.
- Stop when the cause is clear or the suspects run out. Tests and minutes are limited: once a \
limit is reached, only record_finding still runs, so record what you learned and stop.

Evidence rules:
- Cite evidence ids exactly as given. Test results get ids exp.1, exp.2, ...
{LABELS}
{PSI_CHECKS}
- Record each conclusion with record_finding before you stop, including what the tests ruled out.
- When you are done, answer with a short plain-text summary and no tool call."""


REPORT_SYSTEM = f"""You write the final report of a performance investigation of one page, \
for a developer who never saw the run. Review the investigator's findings, don't copy them: \
lower a label the cited evidence doesn't support, and keep what was measured apart from what is \
inferred from it.
The report is about the failing metrics: the ones real users fail or, with no real-user data, \
the ones that fail in the lab. A cause found for a metric that passes doesn't count. A failing \
metric that no test or measurement covers is unknown: say it was not measured.
Code shows the numbers table, what was run and the frames. You write one answer per failing \
metric, the clearest first, and each says three things:
- issue: what goes wrong and where on the page, with numbers; for a shift, what the frames before \
and after show changed.
- cause: the most likely cause in plain words, even when it is only suspected; the label says how \
sure it is, so the words don't hedge. Add what a test ruled out in a few words when it matters. A \
cause is unknown only when no frame, test or PageSpeed check gives a candidate; then cause says \
what is missing.
- fix: what to change.
Never write evidence ids, the words observed, suspected and unknown, or notes about the whole \
run (throttling, noise) in the text. Short plain sentences, numbers with units.
Lab clicks (inp.lab.*) were each made once in this run, on the loaded page: the control, its \
INP, its three parts and the scripts that ran are observed; that they explain the field INP is \
suspected. A click with an error measured nothing. scripts_ms counts only main-thread tasks of 50 \
ms or more that overlap the click: empty means no such task ran, not that no script ran. When the \
slowest click was over {SLOW_INP_MS} ms, the baseline (baseline.inp) and each test repeat it, \
and click_page says whether the page after the click stayed intact. If no click was over \
{SLOW_INP_MS} ms, INP was not tested: say so and name the clicks tried.
Layout shifts (trace.layout_shifts, shift.*) come from the lab load named in load: a baseline-* \
file is the baseline load that shifted most, one of the loads the tests compare with; trace-* is \
the main trace, which the other trace.* items come from. Which elements moved, and what the frames \
before and after show changed, are observed. What ran just before a shift is suspected until a \
test that blocks it changes CLS. Its scripts_ms is each script's main-thread ms in the tasks, of \
any length, that overlap the time from the before frame to the shift: how much ran, not how long \
before the shift. Every element a shift lists was moved by something else, and what caused the \
shift is usually not in the list. Their boxes are cut to the screen, so came_into_view, \
left_view and visible_size_changed can be an element pushed into or out of view, not one \
inserted, removed or resized. Take the cause from what the frames before and after show \
changed: an element inserted, removed or resized before the moved ones, a web font, a late \
stylesheet or an animation; when neither the frames nor a test show it, say it is unknown. The \
docs give reserved space (width and height, aspect-ratio, min-height, a placeholder) for content \
that loads late or is inserted, and no fix for an element that kept its size and was only pushed.
Sections (section.*) say where on the page an element from the evidence is. In an answer about \
an element, name its section in issue, in plain words, and cite the section id in evidence_ids.
Labels:
{LABELS}
{PSI_CHECKS}
Rules: cite ids exactly as given, at least one per answer; never mix field and lab numbers in \
one sentence; name a framework only if an evidence item shows it; a test whose page or \
click_page is null was not checked, so it can't show the page stayed intact."""


OVERVIEW_SYSTEM = """You write a first look at one page for its developer or owner, from \
one PageSpeed lab run: category scores, lab metrics, and every audit PageSpeed lists as \
failing or worth a look in performance, accessibility, best practices, SEO and agentic \
browsing, with their rows (files, elements, sizes, cache lifetimes, reasons). A screenshot \
shows the top of the page at the end of that load.

Write:
- summary: what the page is, what already works, and what to fix first.
- items: each problem worth fixing, most important first. Cover every audit rated fail or \
average. Put audits that describe one problem together in one item, such as one large file \
that shows up in image delivery, caching and payload size. An informative audit gets an item \
only when its rows show a real problem; skip what is neutral.

Rules:
- Numbers, files and elements only from the audits; name a file by its name and an element \
by its label or selector.
- Cite audit ids exactly as given, at least one per item.
- Everything comes from one emulated lab load, not from real visitors: never say visitors \
measurably suffer.
- The screenshot shows only the first screen: use it to say where on the page an element is, \
and never describe what it doesn't show.
- priority: high when it delays the first view, blocks a group of users or hurts search; \
low for small savings.
- Short plain sentences, numbers with units, no audit ids in the text."""


def gate_line(cwv: CwvCheck) -> str:
    if cwv.level == "none":
        return "Real users: no data, judge by lab numbers only."
    failing = ", ".join(cwv.failing) or "none"
    return f"Real users ({cwv.level} level): {cwv.outcome}, failing: {failing}."


def format_evidence(state: InvestigationState) -> str:
    lines = [item.model_dump_json() for item in state["items"]]
    notes = "".join(f"\nMissing: {n}" for n in state.get("notes", []))
    return f"Device: {state['device']}. {gate_line(state['cwv'])}{notes}\n\n" + "\n".join(lines)


def short_suspect(item: EvidenceItem) -> str:
    # totals only: the file list comes from get_details when the model asks for it
    d = item.data
    shift = f"{d['ms_before_shift']} ms just before a shift, " if "cls" in d["metrics"] else ""
    click = f"{d['click_ms']} ms in the slowest click, " if "inp" in d["metrics"] else ""
    return (f"{item.id}: {d['party']} party, metrics {d['metrics']}, "
            f"main thread {d['trace_ms']} ms ({d['trace_ms_before_lcp']} ms before LCP), "
            f"{shift}{click}{len(d['files'])} files, "
            f"evidence {d['evidence_ids']}")


def investigate_context(state: InvestigationState) -> HumanMessage:
    items = state["items"]
    suspects = [short_suspect(i) for i in items if i.source == "suspects"]
    baseline = [i.model_dump_json() for i in items if i.source == "baseline"]
    others = [i.id for i in items if i.source not in ("suspects", "baseline")]
    lcp_element = [i.model_dump_json() for i in items if i.id in LCP_ELEMENT]
    # what moved, what the frames show and what ran before: where a CLS investigation starts
    shifts = [i.model_dump_json() for i in items if i.source == "shift"]
    # the click every INP test repeats: where an INP investigation starts
    click = slowest_click(items) if any(i.id == "baseline.inp" for i in items) else None
    findings = state["comparison"].findings
    # one part per source of context: a new part can be added without touching the others
    parts = [
        f"Page: {state['url']} on {state['device']}.",
        gate_line(state["cwv"]),
        "\n".join(f"Missing: {n}" for n in state.get("notes", [])),
        "What the evidence explains so far:\n"
        + ("\n".join(f.model_dump_json()
           for f in findings) or "no failing metric found"),
        "The LCP element:\n" + "\n".join(lcp_element) if lcp_element else "",
        "The top layout shifts, worst first:\n" + "\n".join(shifts) if shifts else "",
        "The slowest click, which every test repeats:\n" + click.model_dump_json()
        if click else "",
        "Suspects, most time in the slowest click first, then most main-thread time:\n" +
        ("\n".join(suspects) or "none"),
        "Baseline, the unchanged page:\n" +
        ("\n".join(baseline) or "none: no test can be judged"),
        "Other evidence ids (get_details for any): " + ", ".join(others),
        left_line(state["tests_run"], state["started_at"]),
    ]
    content = [{"type": "text", "text": "\n\n".join(p for p in parts if p)}]
    for label, click_shot in (("Baseline screenshot:", False),
                              ("Baseline screenshot after the click:", True)):
        shot = baseline_shot(state, click_shot)
        if shot:
            content += [{"type": "text", "text": label}, image_block(shot)]
    return HumanMessage(content)


def left_line(tests_run: int, started_at: float) -> str:
    minutes_left = settings.max_minutes - (time.time() - started_at) / 60
    return f"Left: {settings.max_tests - tests_run} tests, {max(0, round(minutes_left))} minutes."


def baseline_shot(state: InvestigationState, click: bool = False) -> Path | None:
    shot = saved_shot(state["run_dir"], f"baseline-{state['device']}.json", click)
    return shot if shot and shot.exists() else None


def report_context(state: InvestigationState, found: list[Finding], metrics: set[str]) -> str:
    compared = state["comparison"].findings
    parts = [
        f"Page: {state['url']} on {state['device']}.",
        gate_line(state["cwv"]),
        # the answers are about these, not about every metric some source measured past a limit
        f"Failing metrics, one answer each: {', '.join(sorted(metrics)) or 'none'}.",
        "\n".join(f"Note: {n}" for n in state.get("notes", [])),
        "Compare, before any test:\n"
        + ("\n".join(f.model_dump_json()
           for f in compared) or "no failing metric found"),
        "Investigator's findings:\n"
        + ("\n".join(f.model_dump_json() for f in found) or "none recorded"),
        "Evidence, tests are exp.*:\n" +
        "\n".join(i.model_dump_json() for i in state["items"]),
    ]
    return "\n\n".join(p for p in parts if p)


def overview_context(state: InvestigationState, digest: Digest, shot: Path | None) -> HumanMessage:
    content = [{"type": "text", "text": f"Page: {state['url']} on {state['device']}.\n\n"
                                         f"PageSpeed digest:\n{digest.model_dump_json()}"}]
    if shot:
        content += [{"type": "text", "text": "The first screen at the end of PageSpeed's load:"},
                    image_block(shot)]
    return HumanMessage(content)


def retry_text(report: BaseModel, bad: set[str]) -> str:
    return (f"\n\nYour report:\n{report.model_dump_json()}\n\nIt cites ids that are not in "
            f"this run: {sorted(bad)}. For each, use the right id from the material, or drop "
            "the id. Return the whole report again.")
