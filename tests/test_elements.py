import pytest

from wpi.evidence.elements import element_refs, selector_from_debug_name
from wpi.evidence.models import EvidenceItem


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("DIV class='location__media'", "div.location__media"),
        ("DIV id='cookies' class='otFlat bottom'", "div#cookies.otFlat.bottom"),
        ("IMG class='md:block'", "img.md\\:block"),
        ("SECTION", "section"),
        ("#text", None),
        ("::after", None),
        (None, None),
    ],
)
def test_selector_from_debug_name(name, expected):
    assert selector_from_debug_name(name) == expected


ITEMS = [
    EvidenceItem(id="psi.lab.lcp-element", source="psi", kind="element",
                 data={"selector": "main > img.hero"}),
    EvidenceItem(id="psi.lab.layout-shifts", source="psi", kind="element",
                 data={"shifts": [{"selector": "section.location > div.media"}]}),
    EvidenceItem(id="trace.insight.cls_culprits", source="trace", kind="insight",
                 data={"shifts": [{"elements": ["DIV class='media'", "#text"]}]}),
    EvidenceItem(id="inp.lab.1", source="interaction", kind="interaction",
                 data={"role": "button", "name": "Menu", "inp_ms": 420}),
    EvidenceItem(id="inp.lab.2", source="interaction", kind="interaction",
                 data={"role": "tab", "name": "Prices", "inp_ms": None}),
]


def labels(refs):
    return [(r.evidence_id, r.label()) for r in refs]


def test_only_the_failing_metrics_elements_get_a_section():
    assert labels(element_refs(ITEMS, {"cls"})) == [
        ("psi.lab.layout-shifts", "section.location > div.media"),
        ("trace.insight.cls_culprits", "div.media"),
    ]


def test_a_click_that_measured_nothing_has_no_section():
    assert labels(element_refs(ITEMS, {"inp", "lcp"})) == [
        ("psi.lab.lcp-element", "main > img.hero"),
        ("inp.lab.1", 'button "Menu"'),
    ]
