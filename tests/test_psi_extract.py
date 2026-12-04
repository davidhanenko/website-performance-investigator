import json
from pathlib import Path

import pytest

from wpi.evidence.psi_extract import build_bundle, field_items, field_level, is_failed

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
    assert data["chain"][0]["url"] == "https://coinme.com/"
    assert data["chain"][-1]["end_ms"] == data["longest_ms"]


def test_bundle_is_small(bundle):
    assert len(bundle.model_dump_json()) < 6 * 1024
