import copy
import json
from pathlib import Path

from wpi.evidence.crux import judge
from wpi.evidence.models import CwvCheck, EvidenceItem
from wpi.graph import nodes

FIXTURE = Path(__file__).parent / "fixtures" / "crux-url.json"
RECORD = json.loads(FIXTURE.read_text())


def test_good_page_passes() -> None:
    check = judge("url", RECORD)
    assert check.outcome == "pass"
    assert [i.id for i in check.items] == ["crux.lcp", "crux.inp", "crux.cls"]


def test_cls_string_becomes_number() -> None:
    cls = next(i for i in judge("url", RECORD).items if i.id == "crux.cls")
    assert cls.data["p75"] == 0.01


def test_slow_lcp_fails() -> None:
    record = copy.deepcopy(RECORD)
    record["record"]["metrics"]["largest_contentful_paint"]["percentiles"]["p75"] = 3000
    check = judge("url", record)
    assert (check.outcome, check.failing) == ("fail", ["lcp"])


def test_site_level_pass_is_unknown() -> None:
    assert judge("origin", RECORD).outcome == "unknown"


def test_no_data_is_unknown() -> None:
    assert judge("none", None).outcome == "unknown"


def test_each_metric_keeps_the_share_of_visits_in_each_bin() -> None:
    # CLS bins come as strings ("0.10"): only their densities are kept
    cls = next(i for i in judge("url", RECORD).items if i.id == "crux.cls")
    assert cls.data["shares"] == {"good": 0.8724, "needs-improvement": 0.0815, "poor": 0.0461}


def test_a_replay_rebuilds_the_items_from_the_saved_record(tmp_path) -> None:
    # a check saved before the items had shares
    saved = CwvCheck(level="url", outcome="pass", items=[EvidenceItem(
        id="crux.lcp", source="crux", kind="metric",
        data={"p75": 1500.0, "rating": "good", "level": "url"})])
    (tmp_path / "cwv-mobile.json").write_text(saved.model_dump_json())
    (tmp_path / "crux-mobile.json").write_text(json.dumps(RECORD))
    out = nodes.load_cwv({"run_dir": tmp_path, "device": "mobile"})
    assert out["cwv"].outcome == "pass"
    assert [i.id for i in out["items"]] == ["crux.lcp", "crux.inp", "crux.cls"]
    assert all("shares" in i.data for i in out["items"])
