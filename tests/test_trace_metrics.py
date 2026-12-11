import gzip
import json

from wpi.evidence.trace_metrics import read_tbt, read_trace

MAIN = (1, 10)


def task(ts_ms, dur_ms, thread=MAIN):
    pid, tid = thread
    return {"name": "RunTask", "ph": "X", "pid": pid, "tid": tid,
            "ts": ts_ms * 1000, "dur": dur_ms * 1000}


def write_trace(tmp_path, tasks, end_ms):
    events = [
        {"name": "TracingStartedInBrowser", "ph": "I", "pid": 0, "tid": 0, "ts": 0,
         "args": {"data": {"frames": [{"frame": "F", "processId": 1}]}}},
        {"name": "thread_name", "ph": "M", "pid": 1, "tid": 10, "ts": 0,
         "args": {"name": "CrRendererMain"}},
        {"name": "domContentLoadedEventEnd", "ph": "R", "pid": 1, "tid": 10,
         "ts": 900_000, "args": {"frame": "F"}},
        {"name": "firstContentfulPaint", "ph": "R", "pid": 1, "tid": 10,
         "ts": 1_000_000, "args": {"frame": "F"}},
        {"name": "MarkLoad", "ph": "I", "pid": 1,
            "tid": 10, "ts": end_ms * 1000, "args": {}},
        *tasks,
    ]
    path = tmp_path / "trace-mobile.json.gz"
    with gzip.open(path, "wt") as f:
        json.dump({"traceEvents": events}, f)
    return path


BEFORE_FCP = task(500, 100)
COUNTED = task(1100, 120)
SHORT = task(1300, 40)
OTHER_THREAD = task(1200, 300, thread=(2, 20))


def test_tbt_until_tti(tmp_path):
    tasks = [BEFORE_FCP, COUNTED, SHORT, OTHER_THREAD, task(7500, 200)]
    assert read_tbt(read_trace(write_trace(tmp_path, tasks, end_ms=7700))) == {
        "value_ms": 70, "end": "tti"}


def test_tbt_to_trace_end_without_quiet_window(tmp_path):
    tasks = [BEFORE_FCP, COUNTED, SHORT, OTHER_THREAD, task(1400, 200)]
    assert read_tbt(read_trace(write_trace(tmp_path, tasks, end_ms=1700))) == {
        "value_ms": 220, "end": "trace_end"}
