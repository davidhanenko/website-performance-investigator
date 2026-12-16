from collections import defaultdict

from wpi.evidence.interactions import (
    Interaction,
    click_window,
    clickable_lines,
    find_uid,
    read_click,
)
from wpi.evidence.trace_tasks import script_totals

# as DevTools MCP 1.15.0 writes them (live check on a real page, shortened)
SNAPSHOT = """## Latest page snapshot
uid=2_0 RootWebArea "Shop" url="https://shop.example/"
  uid=2_3 banner
    uid=2_5 link "Home" url="https://shop.example/"
    uid=2_9 button "Toggle navigation menu" expandable
    uid=2_10 button ""
    uid=2_15 "Buy Crypto"
    uid=2_16 tab "Prices"
"""
SUMMARY = """Metrics (lab / observed):
  - INP: 1,256\xa0ms, event: (eventKey: s-7187, ts: 534991628350)
  - CLS: 0.00
Metrics (field / real users):
  - INP: 310 ms (scope: url)
"""
BREAKDOWN = """## Detailed analysis:
The longest interaction on the page was a `click` which had a total duration of `1,256\xa0ms`. \
The timings of each of the three subparts were:

1. Input delay: 9\xa0ms
2. Processing duration: 1,205\xa0ms
3. Presentation delay: 42\xa0ms.
"""


def test_only_named_controls_are_offered():
    assert clickable_lines(SNAPSHOT) == [
        'link "Home" url="https://shop.example/"',
        'button "Toggle navigation menu" expandable',
        'tab "Prices"',
    ]


def test_a_control_is_found_again_by_role_and_name():
    assert find_uid(SNAPSHOT, "button", "Toggle navigation menu") == "2_9"
    assert find_uid(SNAPSHOT, "link", "Prices") is None


def test_a_click_reads_inp_from_the_lab_line_and_its_three_parts():
    click = Interaction(id="inp.lab.1", role="button", name="Menu", why="x")
    read_click(click, SUMMARY, BREAKDOWN)
    assert (click.inp_ms, click.event) == (1256, "click")
    assert (click.input_delay_ms, click.processing_ms, click.presentation_ms) == (9, 1205, 42)


def test_a_click_without_an_interaction_measures_nothing():
    click = Interaction(id="inp.lab.1", role="button", name="Menu", why="x")
    read_click(click, "Metrics (lab / observed):\n  - CLS: 0.00\n", "")
    assert click.inp_ms is None and click.processing_ms is None


def timing(ph, id, ts, **data):
    return {"name": "EventTiming", "ph": ph, "id": id, "pid": 1, "tid": 1, "ts": ts,
            "args": {"data": data}}


def click_trace():
    events = defaultdict(list)
    events["EventTiming"] = [
        timing("b", "0x1", 900_000, type="pointerover", interactionId=0, duration=40),
        timing("e", "0x1", 940_000),
        timing("b", "0x2", 1_000_000, type="pointerdown", interactionId=7, duration=300),
        timing("e", "0x2", 1_300_000),
        timing("b", "0x3", 1_010_000, type="click", interactionId=7, duration=290),
        timing("e", "0x3", 1_300_000),
    ]
    # the tracer starting up before the click, then the click's own handler
    events["RunTask"] = [
        {"name": "RunTask", "ph": "X", "pid": 1, "tid": 1, "ts": 100_000, "dur": 60_000},
        {"name": "RunTask", "ph": "X", "pid": 1, "tid": 1, "ts": 1_050_000, "dur": 200_000},
    ]
    events["FunctionCall"] = [{
        "name": "FunctionCall", "ph": "X", "pid": 1, "tid": 1, "ts": 1_060_000, "dur": 180_000,
        "args": {"data": {"url": "https://shop.example/app.js"}},
    }]
    return events


def test_the_click_window_runs_from_its_longest_event_begin_to_end():
    assert click_window(click_trace()) == (1_000_000, 1_300_000)
    assert click_window(defaultdict(list)) is None


def test_a_reused_id_closes_the_latest_open_begin():
    events = defaultdict(list)
    events["EventTiming"] = [
        timing("b", "0x57", 1_617_000, type="pointerdown", interactionId=5, duration=58),
        timing("e", "0x57", 1_675_000),
        timing("b", "0x57", 1_903_000, type="pointerenter", interactionId=0, duration=22),
        timing("e", "0x57", 1_925_000),
    ]
    assert click_window(events) == (1_617_000, 1_675_000)


def test_only_tasks_during_the_click_count_toward_its_scripts():
    events = click_trace()
    assert script_totals(events, {(1, 1)}, *click_window(events)) == {
        "https://shop.example/app.js": 180, "no script": 20}
