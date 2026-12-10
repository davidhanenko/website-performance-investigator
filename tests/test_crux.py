import copy
import json
from pathlib import Path

from wpi.evidence.crux import judge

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
