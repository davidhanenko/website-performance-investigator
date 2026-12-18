from wpi.evidence.models import CwvCheck, EvidenceItem
from wpi.graph.report import render, scoreboard
from wpi.graph.schemas import Report


def item(item_id, source, kind="metric", **data):
    return EvidenceItem(id=item_id, source=source, kind=kind, data=data)


FIELD = [
    item("crux.lcp", "crux", p75=3200.0, rating="needs-improvement", level="url",
         shares={"good": 0.62, "needs-improvement": 0.3, "poor": 0.08}),
    item("crux.cls", "crux", p75=0.12, rating="needs-improvement", level="url",
         shares={"good": 0.72, "needs-improvement": 0.26, "poor": 0.02}),
]
LAB = [item("psi.lab.lcp", "psi", value=3100.0, score=0.6),
       item("psi.lab.cls", "psi", value=0, score=1)]
BASELINE = [
    item("baseline.lcp", "baseline", median=4000.0, noise=90.0, values=[3950.0, 4000.0, 4100.0]),
    item("baseline.cls", "baseline", median=0.07, noise=0.01, values=[0.065, 0.07, 0.083]),
]
SHIFT = item("shift.1", "shift", kind="shift", load="baseline-mobile-1.json.gz", time_ms=5200,
             score=0.083, moves=[], changed="Images appeared beside the list", ran_before={},
             error=None, frames={"before": {"file": "shift-1-before-mobile.jpg", "time_ms": 5100},
                                 "after": {"file": "shift-1-after-mobile.jpg", "time_ms": 5400}})
TEST = item("exp.1", "experiment", kind="experiment", action="block",
            targets=["suspect.cdn.example"], patterns=["*://cdn.example:*/*"], changes=[
                {"metric": "lcp", "baseline": 4000.0, "test": 2500.0, "delta": -1500.0,
                 "noise": 90.0},
                {"metric": "cls", "baseline": 0.07, "test": 0.0, "delta": -0.07, "noise": 0.01}],
            loads=3, failed_loads=0, screenshot="exp-1-mobile.png", page="broke",
            page_changed="The layout is gone")
ANSWER = {"metric": "cls", "issue": "A 0.083 shift moved the product list.",
          "cause": "The images have no reserved space.", "label": "suspected",
          "fix": "Give the images width and height.", "evidence_ids": ["shift.1", "crux.cls"]}


def state(items, failing=("lcp", "cls"), level="url"):
    cwv = CwvCheck(level=level, outcome="fail" if failing else "unknown", failing=list(failing))
    return {"url": "https://example.com/", "device": "mobile", "notes": [], "cwv": cwv,
            "items": items}


def report(**changes):
    return Report.model_validate({"answers": [ANSWER], **changes})


def test_the_scoreboard_calls_out_what_real_users_fail_and_the_lab_load_passes():
    md = "\n".join(scoreboard(state([*FIELD, *LAB, *BASELINE])))
    assert ("| **CLS** | 0.12 · needs improvement | 🟩🟩🟩🟩🟩🟩🟩🟨🟨🟨 72% | 0 · passes "
            "| 0.07 (0.065–0.083) |") in md
    # the lab load fails LCP too: nothing to call out there
    assert ("| **LCP** | 3.2 s · needs improvement | 🟩🟩🟩🟩🟩🟩🟨🟨🟨🟥 62% | 3.1 s "
            "| 4 s (3.95 s–4.1 s) |") in md
    assert "> PageSpeed's lab load passes CLS, but real users fail it." in md


def test_a_finding_says_issue_cause_and_fix_under_the_frames_of_its_shift():
    md = render(report(), state([*FIELD, SHIFT, TEST]), set())
    assert ("### CLS\n\n| Before the shift (5.1 s) | After (5.4 s) |\n|---|---|\n"
            '| <img src="loads/shift-1-before-mobile.jpg" width="260"> '
            '| <img src="loads/shift-1-after-mobile.jpg" width="260"> |\n\n'
            "- **Issue:** A 0.083 shift moved the product list.\n"
            "- **Cause** (suspected): The images have no reserved space.\n"
            "- **Fix:** Give the images width and height.") in md
    # evidence ids are checked in code, not shown to the reader
    assert "shift.1" not in md


def test_a_shift_without_frames_shows_no_picture():
    bare = SHIFT.model_copy(update={"data": {**SHIFT.data, "frames": {}}})
    assert "<img" not in render(report(), state([*FIELD, bare]), set())


def test_what_we_ran_lists_each_source_in_a_line_and_a_broken_test_page():
    md = render(report(), state([*FIELD, *LAB, *BASELINE, SHIFT, TEST]), set())
    assert ("## What we ran\n\n"
            "- Real-user data from Chrome's CrUX report.\n"
            "- One PageSpeed lab load.\n"
            "- 3 loads of our own in Chrome (Slow 4G, 4x slower CPU), "
            "with screenshots of each layout shift.\n"
            "- 1 reload with files blocked: cdn.example (the page broke).") in md


def test_a_run_without_field_data_a_baseline_or_answers_still_renders():
    md = render(report(answers=[]), state(LAB, failing=(), level="none"), set())
    assert "| LCP | no data | — | 3.1 s | — |" in md
    assert "- One PageSpeed lab load." in md
    assert "Nothing found for the failing metrics." in md
