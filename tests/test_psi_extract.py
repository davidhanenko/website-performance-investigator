import json
from pathlib import Path

import pytest

from wpi.evidence.psi_extract import (
    build_bundle,
    check_items,
    field_items,
    field_level,
    is_failed,
    layout_shift_items,
)

FIXTURE = Path(__file__).parent / "fixtures" / "psi-mobile.json"
METRICS = {"metrics": {"X": {}}}


@pytest.fixture
def bundle():
    report = json.loads(FIXTURE.read_text())
    return build_bundle(report, "mobile")


def item(bundle, item_id):
    return next((i for i in bundle.items if i.id == item_id), None)


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        ({"loadingExperience": METRICS}, "url"),
        ({"loadingExperience": {**METRICS, "origin_fallback": True},
          "originLoadingExperience": METRICS}, "origin"),
        ({"originLoadingExperience": METRICS}, "origin"),
        ({}, "none"),
    ],
)
def test_field_level(report, expected):
    assert field_level(report) == expected


@pytest.mark.parametrize(
    ("audit", "expected"),
    [(None, False), ({"score": None}, False), ({"score": 0.9}, False), ({"score": 0.5}, True)],
)
def test_is_failed(audit, expected):
    assert is_failed(audit) is expected


def test_cls_divided_by_100():
    metric = {"percentile": 5, "category": "FAST"}
    report = {"loadingExperience": {"metrics": {"CUMULATIVE_LAYOUT_SHIFT_SCORE": metric}}}
    [cls] = field_items(report, "url")
    assert cls.data["p75"] == 0.05


def test_lcp_facts_present(bundle):
    for item_id in ("psi.lab.lcp", "psi.lab.lcp-element", "psi.lab.lcp-breakdown"):
        assert item(bundle, item_id) is not None


def test_passed_audit_left_out(bundle):
    assert item(bundle, "psi.lab.third-parties") is None


def test_duplicated_js_keeps_file_name(bundle):
    files = item(bundle, "psi.lab.duplicated-javascript").data["files"]
    assert all("source" in f for f in files)


def test_network_chain_follows_longest_path(bundle):
    data = item(bundle, "psi.lab.network-chain").data
    assert data["chain"][0]["url"] == "https://example.com/"
    assert data["chain"][-1]["end_ms"] == data["longest_ms"]


def shift_row(score, label, selector):
    rect = {"top": 89, "left": 0, "width": 412, "height": 368, "bottom": 457, "right": 412}
    return {"score": score, "node": {"type": "node", "nodeLabel": label, "selector": selector,
                                     "snippet": "<div>", "boundingRect": rect}}


def test_layout_shifts_name_the_moved_element_biggest_first():
    rows = [shift_row(0.0015, "Cookie banner", "div#onetrust-banner-sdk"),
            shift_row(0.193, "Header Banner", "section.location > div.location__media")]
    audits = {"layout-shifts": {"title": "Avoid large layout shifts", "score": 0,
                                "details": {"type": "table", "items": rows}}}
    [shifts] = layout_shift_items(audits)
    first = shifts.data["shifts"][0]
    assert (first["label"], first["score"]) == ("Header Banner", 0.193)
    assert first["rect"] == {"top": 89, "left": 0, "width": 412, "height": 368}


def test_no_layout_shift_no_item(bundle):
    assert item(bundle, "psi.lab.layout-shifts") is None


def test_bundle_is_small(bundle):
    assert len(bundle.model_dump_json()) < 6 * 1024


PAGE = "https://example.com/"


def lighthouse(audits, group="diagnostics"):
    # a performance category that lists every audit in one group
    refs = [{"id": audit_id, "weight": 0, "group": group} for audit_id in audits]
    return {"finalUrl": PAGE, "categories": {"performance": {"auditRefs": refs}},
            "audits": audits}


def check(score, mode="metricSavings", details=None, savings=None):
    return {"title": "A check", "score": score, "scoreDisplayMode": mode,
            "details": details, "metricSavings": savings}


def node(label, selector):
    return {"type": "node", "nodeLabel": label, "selector": selector, "snippet": "<div>"}


def culprit_row(element, score, *causes):
    sub_rows = {"subItems": {"type": "subitems", "items": list(causes)}} if causes else {}
    return {"node": element, "score": score, **sub_rows}


def test_red_checks_the_bundle_does_not_read_yet_become_items():
    audits = {
        "red": check(0),
        "no-score": check(None, "numeric"),
        "orange": check(0.5),
        "manual": check(None, "manual"),
        "not-applicable": check(None, "notApplicable"),
        "informative": check(1, "informative"),
        "error": check(None, "error"),
        # read into psi.lab.unused-javascript already
        "unused-javascript": check(0),
    }
    assert [i.id for i in check_items(lighthouse(audits))] == ["psi.lab.red", "psi.lab.no-score"]


@pytest.mark.parametrize("group", ["metrics", "hidden"])
def test_metric_and_hidden_audits_are_not_checks(group):
    assert check_items(lighthouse({"speed-index": check(0.2, "numeric")}, group)) == []


def test_no_check_repeats_an_audit_the_bundle_already_reads(bundle):
    # every red check in the saved report has an item of its own
    assert [i.id for i in bundle.items if i.kind == "check"] == []


def test_a_check_keeps_each_real_file_once_and_never_the_page():
    location = {"type": "source-location", "url": f"{PAGE}lib.js", "line": 3, "column": 0}
    cells = ["Unattributable", f"{PAGE}app.js", "#nav{color:red}", PAGE, f"{PAGE}app.js",
             "data:image/png;base64,AA", location,
             *(f"https://cdn.example.com/{n}.js" for n in range(6))]
    details = {"type": "table", "headings": [{"key": "url", "valueType": "url"}],
               "items": [{"url": cell} for cell in cells]}
    audits = {"bootup-time": check(0, details=details, savings={"TBT": 3100})}
    [item] = check_items(lighthouse(audits))
    assert (item.id, item.data["savings"]) == ("psi.lab.bootup-time", {"TBT": 3100})
    assert [f["url"] for f in item.data["files"]] == [
        f"{PAGE}app.js", f"{PAGE}lib.js", *(f"https://cdn.example.com/{n}.js" for n in range(3))]


def test_a_checklist_keeps_its_failed_lines():
    checklist = {"type": "checklist", "items": {
        "priorityHinted": {"label": "fetchpriority=high should be applied", "value": False},
        "requestDiscoverable": {"label": "Request is discoverable in initial document",
                                "value": True}}}
    details = {"type": "list", "items": [checklist, node("Header Banner", "img.hero")]}
    audits = {"lcp-discovery-insight": check(0, "numeric", details, {"LCP": 0})}
    [item] = check_items(lighthouse(audits))
    assert item.id == "psi.lab.lcp-discovery"
    assert item.data["failed"] == ["fetchpriority=high should be applied"]
    assert [e["label"] for e in item.data["elements"]] == ["Header Banner"]


def test_a_cause_stays_next_to_the_element_it_moved():
    font = {"type": "url", "value": "https://example.com/fonts/brand.woff2"}
    logo = node("Partner logo", "div.partners > img")
    banner = node("Header Banner", "section.hero")
    rows = [culprit_row({"type": "text", "value": "Total"}, 0.2),
            culprit_row(banner, 0.19, {"extra": font, "cause": "Web font"},
                        {"extra": logo, "cause": "Unsized image element"}),
            culprit_row(node("Cookie banner", "div#cookie-banner"), 0.002),
            culprit_row(banner, 0.001, {"extra": font, "cause": "Web font"})]
    headings = [{"key": "node", "valueType": "node", "subItemsHeading": {"key": "extra"}},
                {"key": "score", "valueType": "numeric",
                 "subItemsHeading": {"key": "cause", "valueType": "text"}}]
    details = {"type": "list", "items": [{"type": "table", "headings": headings, "items": rows}]}
    audits = {"cls-culprits-insight": check(0, "numeric", details, {"CLS": 0})}
    [item] = check_items(lighthouse(audits))
    moved, cookie = item.data["elements"]
    # each moved element once; a culprit is why it moved, not an element that moved
    assert (moved["label"], cookie["label"], "reasons" in cookie) == (
        "Header Banner", "Cookie banner", False)
    assert moved["reasons"] == [
        {"cause": "Web font", "file": "https://example.com/fonts/brand.woff2"},
        {"cause": "Unsized image element", "element": {
            "selector": "div.partners > img", "label": "Partner logo", "snippet": "<div>"}}]
    # the font is a file the check names, so a test can block it
    assert item.data["files"] == [{"url": "https://example.com/fonts/brand.woff2"}]
