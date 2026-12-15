import json
from pathlib import Path

import pytest

from wpi.evidence.trace_extract import (
    MAX_REQUESTS,
    build_trace_items,
    cls_culprits,
    metric_items,
    request_items,
    snake,
)

FIXTURE = Path(__file__).parent / "fixtures" / "trace-mobile.json"


@pytest.fixture
def items():
    raw = json.loads(FIXTURE.read_text())
    return {item.id: item for item in build_trace_items(raw)}


def test_context_shows_throttling(items):
    assert items["trace.context"].data == {"cpu": 4.0, "network": "Slow 4G"}


def test_lab_metrics(items):
    assert items["trace.metric.lcp"].data == {"value_ms": 2195, "node_id": 41}
    assert items["trace.metric.cls"].data == {"value": 0.0}


def test_lcp_breakdown_phases(items):
    # phases are written with a non-breaking space before "ms"
    assert items["trace.breakdown.lcp"].data == {
        "ttfb_ms": 623,
        "load_delay_ms": 177,
        "load_duration_ms": 1374,
        "render_delay_ms": 20,
    }


def test_insight_savings_and_wasted_bytes(items):
    assert items["trace.insight.document_latency"].data == {
        "fcp_savings_ms": 522,
        "lcp_savings_ms": 522,
    }
    assert items["trace.insight.image_delivery"].data["wasted_kb"] == 34.5


def test_lcp_element_and_full_url(items):
    data = items["trace.insight.lcp_breakdown"].data
    assert data["element"] == "IMG class='no-lazy'"
    assert data["url"] == "https://cdn.example.com/wp-content/uploads/2024/03/home-mobile.webp"


def test_requests_marked_by_party(items):
    files = items["trace.requests"].data["files"]
    party = {f["url"]: f["party"] for f in files}
    assert (
        party["https://example.com/wp-content/plugins/perfmatters/js/lazyload.min.js?ver=2.7.1"]
        == "first"
    )
    assert party["https://us-assets.i.posthog.com/static/array.js"] == "third"


def test_requests_capped():
    lines = "\n".join(f"reqid={i} GET https://a.com/{i}.js [200]" for i in range(50))
    [item] = request_items(lines, "https://a.com/")
    assert len(item.data["files"]) == MAX_REQUESTS


def test_field_lcp_ignored():
    field_only = "Metrics (field / real users):\n  - LCP: 1018 ms (scope: url)\n"
    assert metric_items(field_only) == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("LCPBreakdown", "lcp_breakdown"),
        ("DOMSize", "dom_size"),
        ("LegacyJavaScript", "legacy_javascript"),
        ("DocumentLatency", "document_latency"),
    ],
)
def test_snake(name, expected):
    assert snake(name) == expected


# the CLSCulprits detail as DevTools MCP 1.15.0 writes it (non-breaking spaces before ms)
CLS_TEXT = """## Detailed analysis:
The worst layout shift cluster was the cluster that started at 5,895\xa0ms and ended at \
7,517\xa0ms, with a duration of 1,622\xa0ms.
The score for this cluster is 0.1974.

Layout shifts in this cluster:
### Layout shift 1:
- Impacted elements:
  - DIV class='location__media'
  - SECTION class='media-tiles'

- Start time: 5,895\xa0ms
- Score: 0.1399
- Potential root causes:
  - A non-composited animation:
- non-composited animation: `spin`
### Layout shift 2:
- Impacted elements:
  - DIV class='media-tile'

- Start time: 6,517\xa0ms
- Score: 0.0575
- No potential root causes identified

## Estimated savings: none
"""


def test_cls_culprits_read_the_moved_elements_and_causes():
    data = cls_culprits(CLS_TEXT)
    assert data["worst_cluster"] == {"start_ms": 5895, "end_ms": 7517, "score": 0.1974}
    first, second = data["shifts"]
    assert first["elements"] == ["DIV class='location__media'", "SECTION class='media-tiles'"]
    assert (first["start_ms"], first["score"]) == (5895, 0.1399)
    assert first["causes"][1] == "- non-composited animation: `spin`"
    assert second["causes"] == []


def test_cls_culprits_without_a_cluster_is_empty():
    assert cls_culprits("No layout shifts were found.") == {}


def test_items_are_small(items):
    assert len(json.dumps([i.model_dump() for i in items.values()])) < 4 * 1024
