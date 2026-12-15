import asyncio
import gzip
import json

from pydantic import BaseModel

from wpi.evidence import loads
from wpi.evidence.loads import Load, baseline_items, load_metrics, load_pages, summarize
from wpi.runs import append_jsonl, save_json


def write_trace(path):
    events = [
        {"name": "TracingStartedInBrowser", "ph": "I", "pid": 0, "tid": 0, "ts": 0,
         "args": {"data": {"frames": [{"frame": "F", "processId": 1}]}}},
        {"name": "thread_name", "ph": "M", "pid": 1, "tid": 10, "ts": 0,
         "args": {"name": "CrRendererMain"}},
        {"name": "navigationStart", "ph": "R", "pid": 1, "tid": 10, "ts": 100_000,
         "args": {"frame": "F", "data": {"documentLoaderURL": "https://example.com/"}}},
        {"name": "domContentLoadedEventEnd", "ph": "R", "pid": 1, "tid": 10,
         "ts": 900_000, "args": {"frame": "F"}},
        {"name": "firstContentfulPaint", "ph": "R", "pid": 1, "tid": 10,
         "ts": 1_000_000, "args": {"frame": "F"}},
        {"name": "largestContentfulPaint::Candidate", "ph": "R", "pid": 1, "tid": 10,
         "ts": 2_600_000, "args": {"frame": "F", "data": {"size": 5000}}},
        {"name": "RunTask", "ph": "X", "pid": 1, "tid": 10, "ts": 1_100_000, "dur": 120_000},
        {"name": "MarkLoad", "ph": "I", "pid": 1, "tid": 10, "ts": 7_700_000, "args": {}},
    ]
    with gzip.open(path, "wt") as f:
        json.dump({"traceEvents": events}, f)
    return path


def test_load_metrics_reads_lcp_and_tbt(tmp_path):
    trace = write_trace(tmp_path / "t.json.gz")
    assert load_metrics(trace) == {"lcp_ms": 2500, "tbt_ms": 70, "tbt_end": "tti"}


def test_summarize_skips_failed_loads():
    runs = [Load(index=1, lcp_ms=3000, tbt_ms=800), Load(index=2, lcp_ms=3400, tbt_ms=500),
            Load(index=3, error="TimeoutError"), Load(index=4, lcp_ms=3100, tbt_ms=None)]
    result = summarize(runs, None)
    assert result.metrics["lcp"].median_ms == 3100
    assert result.metrics["lcp"].noise_ms == 400
    assert result.metrics["tbt"].values_ms == [800, 500]
    items = {i.id: i.data for i in baseline_items(result)}
    assert items["baseline.tbt"] == {"median_ms": 650, "noise_ms": 300, "values_ms": [800, 500],
                                     "loads": 2, "failed_loads": 1, "to_trace_end": 0}


def test_metric_with_no_values_is_left_out():
    result = summarize([Load(index=1, tbt_ms=200)], None)
    assert list(result.metrics) == ["tbt"]


def test_load_pages_keeps_going_after_a_failed_load(tmp_path, monkeypatch):
    calls = []

    async def fake_load_once(url, device, mocks, trace_file, screenshot):
        calls.append(screenshot)
        if len(calls) == 1:
            raise RuntimeError("navigate_page failed")
        write_trace(trace_file)
        return screenshot is not None

    monkeypatch.setattr(loads, "load_once", fake_load_once)
    result, shot = asyncio.run(load_pages("https://example.com/", "mobile", [], 3,
                                          tmp_path, "baseline-mobile"))
    assert [r.error for r in result] == ["RuntimeError: navigate_page failed", None, None]
    assert result[1].lcp_ms == 2500
    assert result[1].trace == "baseline-mobile-2.json.gz"
    # the screenshot is asked for until a load succeeds, then not again
    assert [c is not None for c in calls] == [True, True, False]
    assert shot == tmp_path.resolve() / "baseline-mobile.png"


class Row(BaseModel):
    n: int


def test_run_store_saves_models(tmp_path):
    save_json(tmp_path, "one.json", Row(n=1))
    append_jsonl(tmp_path, "many.jsonl", Row(n=1))
    append_jsonl(tmp_path, "many.jsonl", Row(n=2))
    assert json.loads((tmp_path / "one.json").read_text()) == {"n": 1}
    lines = (tmp_path / "many.jsonl").read_text().splitlines()
    assert [Row.model_validate_json(line).n for line in lines] == [1, 2]
