from wpi.evidence.interactions import (
    Interaction,
    clickable_lines,
    find_uid,
    read_click,
)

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
