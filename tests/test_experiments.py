import asyncio

import pytest

from wpi.evidence import crux, experiments
from wpi.evidence.experiments import (
    change_text,
    changes,
    experiment_item,
    resolve_targets,
    run_experiment,
    summary_line,
)
from wpi.evidence.findings import Finding, get_details, record_finding
from wpi.evidence.loads import Baseline, Load, summarize
from wpi.evidence.models import EvidenceItem
from wpi.evidence.page_check import PageCheck

SUSPECT = EvidenceItem(id="suspect.ads.example", source="suspects", kind="suspect",
                       data={"patterns": ["*://a.ads.example:*/*", "*://b.ads.example:*/*"]})
BASE = [
    EvidenceItem(id="baseline.lcp", source="baseline", kind="metric",
                 data={"median": 4000, "noise": 300, "values": [3900, 4000, 4200],
                       "loads": 3}),
    EvidenceItem(id="baseline.tbt", source="baseline", kind="metric",
                 data={"median": 600, "noise": 100, "values": [550, 600, 650],
                       "loads": 3}),
]


def test_resolve_targets_expands_suspects_and_keeps_patterns():
    targets = ["suspect.ads.example", "https://cdn.example/app.js", "*://a.ads.example:*/*"]
    assert resolve_targets(targets, [SUSPECT]) == [
        "*://a.ads.example:*/*", "*://b.ads.example:*/*", "https://cdn.example/app.js"]


@pytest.mark.parametrize("target", ["suspect.nope", "app.js"])
def test_resolve_targets_refuses_what_it_cannot_block(target):
    with pytest.raises(ValueError):
        resolve_targets([target], [SUSPECT])


def test_changes_carry_every_load_and_no_verdict():
    result = summarize([Load(index=1, lcp_ms=3500, tbt_ms=560),
                        Load(index=2, lcp_ms=3600, tbt_ms=540)], None)
    base = {i.id.removeprefix("baseline."): i.data for i in BASE}
    lcp, tbt = changes(base, result)
    # the model decides whether a change is real, from all the loads
    assert (lcp.delta, lcp.baseline_values, lcp.test_values) == (
        -450, [3900, 4000, 4200], [3500, 3600])
    assert tbt.delta == -50 and "verdict" not in tbt.model_dump()


def test_a_metric_no_test_load_measured_has_no_test_value():
    result = summarize([Load(index=1, lcp_ms=2000), Load(index=2, error="TimeoutError")], None)
    base = {i.id.removeprefix("baseline."): i.data for i in BASE}
    lcp, tbt = changes(base, result)
    assert (lcp.delta, lcp.test_values) == (-2000, [2000])
    assert (tbt.test, tbt.test_values) == (None, [])


def test_cls_prints_3_decimals_and_no_unit():
    base = {"cls": {"median": 0.1974, "noise": 0, "values": [0.1974, 0.1974, 0.1974]}}
    # 0, not missing: the test removed every shift in that load
    [cls] = changes(base, summarize([Load(index=1, cls=0.02), Load(index=2, cls=0.0)], None))
    assert change_text(cls) == (
        "CLS 0.197 → 0.010 (-0.187; baseline loads 0.197/0.197/0.197, test loads 0.020/0.000)")


def test_run_experiment_blocks_numbers_and_saves(tmp_path, monkeypatch):
    seen = []

    async def fake_load_pages(url, device, mocks, n, out_dir, name):
        seen.append((mocks, name))
        return [Load(index=1, lcp_ms=3000, tbt_ms=500), Load(index=2, lcp_ms=3000, tbt_ms=500),
                Load(index=3, error="TimeoutError")], None

    monkeypatch.setattr(experiments, "load_pages", fake_load_pages)
    items = [SUSPECT, *BASE]
    first, _ = asyncio.run(run_experiment("https://example.com/", "mobile", tmp_path, items,
                                          ["suspect.ads.example"], "ads before LCP"))
    second, _ = asyncio.run(run_experiment("https://example.com/", "mobile", tmp_path, items,
                                           ["https://cdn.example/app.js"], "main bundle"))
    assert (first.id, second.id) == ("exp.1", "exp.2")
    assert [m.route for m in seen[0][0]] == SUSPECT.data["patterns"]
    assert all(m.abort for m in seen[0][0])
    assert seen[1][1] == "exp-2-mobile"
    assert len((tmp_path / "experiments-mobile.jsonl").read_text().splitlines()) == 2
    assert experiment_item(first).data["failed_loads"] == 1
    assert summary_line(first) == (
        "exp.1 block suspect.ads.example: "
        "LCP 4000 → 3000 ms (-1000; baseline loads 3900/4000/4200, test loads 3000/3000); "
        "TBT 600 → 500 ms (-100; baseline loads 550/600/650, test loads 500/500); "
        "1 of 3 loads failed; page not checked (no screenshot pair to compare)")


def test_run_experiment_refuses_nothing_to_block(tmp_path):
    with pytest.raises(ValueError, match="nothing to block"):
        asyncio.run(run_experiment("https://example.com/", "mobile", tmp_path, BASE, [], "why"))


def test_run_experiment_needs_a_baseline(tmp_path):
    with pytest.raises(ValueError, match="baseline"):
        asyncio.run(run_experiment("https://example.com/", "mobile", tmp_path, [SUSPECT],
                                   ["suspect.ads.example"], "why"))


def test_record_finding_refuses_unknown_ids(tmp_path):
    items = [SUSPECT, *BASE]
    bad = record_finding(tmp_path, "mobile", items, Finding(
        claim="ads delay LCP", label="observed", evidence_ids=["exp.9"]))
    good = record_finding(tmp_path, "mobile", items, Finding(
        claim="ads may delay LCP", label="suspected", evidence_ids=["suspect.ads.example"]))
    assert (bad.ok, bad.reason) == (False, "unknown evidence ids: ['exp.9']")
    assert good.ok
    assert len((tmp_path / "findings-mobile.jsonl").read_text().splitlines()) == 1


def test_get_details_finds_an_item_by_id():
    assert get_details([SUSPECT], "suspect.ads.example") is SUSPECT
    assert get_details([SUSPECT], "suspect.nope") is None


def test_field_cwv_asks_for_the_origin_and_says_when_there_is_no_record(monkeypatch):
    asked = []

    async def fake_query(target, device):
        asked.append(target)
        return None

    monkeypatch.setattr(crux, "query_crux", fake_query)
    items = asyncio.run(crux.field_cwv("https://Example.com/a?b=1", "origin", "desktop"))
    assert asked == [{"origin": "https://example.com"}]
    assert [i.id for i in items] == [
        "crux.origin.desktop.lcp", "crux.origin.desktop.inp", "crux.origin.desktop.cls"]
    assert {i.data["no_data"] for i in items} == {"no record"}


def test_field_cwv_marks_a_metric_the_record_lacks(monkeypatch):
    async def fake_query(target, device):
        lcp = {"percentiles": {"p75": 3100}, "histogram": [
            {"start": 0, "end": 2500, "density": 0.6}, {"start": 2500, "end": 4000, "density": 0.3},
            {"start": 4000, "density": 0.1}]}
        return {"record": {"metrics": {"largest_contentful_paint": lcp}}}

    monkeypatch.setattr(crux, "query_crux", fake_query)
    lcp, inp, _ = asyncio.run(crux.field_cwv("https://example.com/", "url", "mobile"))
    assert (lcp.data["p75"], lcp.data["rating"]) == (3100, "needs-improvement")
    assert inp.data == {"p75": None, "rating": None, "level": "url", "no_data": "metric missing"}


def with_screenshots(tmp_path, monkeypatch, judge):
    # a baseline with a screenshot, and test loads that take one
    (tmp_path / "loads").mkdir()
    (tmp_path / "loads" / "baseline-mobile.png").write_bytes(b"\x89PNG base")
    (tmp_path / "baseline-mobile.json").write_text(
        Baseline(loads=[], metrics={}, screenshot="baseline-mobile.png").model_dump_json())

    async def fake_load_pages(url, device, mocks, n, out_dir, name):
        shot = out_dir / f"{name}.png"
        shot.write_bytes(b"\x89PNG test")
        return [Load(index=i, lcp_ms=1000, tbt_ms=100) for i in (1, 2)], shot

    monkeypatch.setattr(experiments, "load_pages", fake_load_pages)
    monkeypatch.setattr(experiments, "judge_page", judge)
    return asyncio.run(run_experiment("https://example.com/", "mobile", tmp_path,
                                      [SUSPECT, *BASE], ["suspect.ads.example"], "ads"))[0]


def test_a_broken_page_is_marked_in_the_record(tmp_path, monkeypatch):
    async def broke(reference, test, clicked=None):
        assert (reference.name, test.name) == ("baseline-mobile.png", "exp-1-mobile.png")
        return PageCheck(page="broke", changed="the main content is gone")

    exp = with_screenshots(tmp_path, monkeypatch, broke)
    assert '"page":"broke"' in (tmp_path / "experiments-mobile.jsonl").read_text()
    assert summary_line(exp).endswith("page broke: the main content is gone")
    assert experiment_item(exp).data["page"] == "broke"


def test_a_failed_page_check_keeps_the_numbers_and_the_reason(tmp_path, monkeypatch):
    async def fails(reference, test, clicked=None):
        raise RuntimeError("model not found")

    exp = with_screenshots(tmp_path, monkeypatch, fails)
    assert exp.changes[0].test_values
    assert summary_line(exp).endswith(
        "page not checked (check failed: RuntimeError: model not found)")
