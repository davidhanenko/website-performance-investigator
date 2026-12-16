import gzip
import json

import pytest

from wpi.evidence.shifts import cls_value, clusters, node_change, pick_frames, ran_before, tasks_in
from wpi.evidence.trace_metrics import read_trace


def write_trace(tmp_path, events):
    start = [
        {"name": "TracingStartedInBrowser", "ph": "I", "pid": 0, "tid": 0, "ts": 0,
         "args": {"data": {"frames": [{"frame": "F", "processId": 1}]}}},
        {"name": "thread_name", "ph": "M", "pid": 1, "tid": 10, "ts": 0,
         "args": {"name": "CrRendererMain"}},
        {"name": "navigationStart", "ph": "R", "pid": 1, "tid": 10, "ts": 100_000,
         "args": {"frame": "F", "data": {"documentLoaderURL": "https://example.com/"}}},
    ]
    path = tmp_path / "trace-mobile.json.gz"
    with gzip.open(path, "wt") as f:
        json.dump({"traceEvents": start + events}, f)
    return path


@pytest.mark.parametrize(("old", "new", "change"), [
    ([0, 0, 0, 0], [0, 90, 400, 300], {"kind": "came_into_view"}),
    ([0, 90, 400, 300], [0, 0, 0, 0], {"kind": "left_view"}),
    ([0, 220, 400, 300], [0, 90, 400, 300], {"kind": "moved", "dx": 0, "dy": -130}),
    ([0, 220, 400, 300], [0, 90, 400, 430],
     {"kind": "visible_size_changed", "dw": 0, "dh": 130, "dx": 0, "dy": -130}),
    ([0, 90, 400, 300], [0, 90, 400, 430], {"kind": "visible_size_changed", "dw": 0, "dh": 130}),
    ([0, 90, 400, 300], [0, 90, 400, 300], {"kind": "same_box"}),
])
def test_node_change_compares_the_old_and_new_box(old, new, change):
    # boxes are [x, y, width, height], clipped to the viewport; all zeros: no part in view
    node = {"debug_name": "DIV class='banner'", "old_rect": old, "new_rect": new}
    assert node_change(node) == {"element": "DIV class='banner'", **change}


# 0.9 s apart until 5 s from the first shift, then a gap of 1.5 s: three clusters
SHIFTS = [(1000, 0.01), (1900, 0.01), (2800, 0.01), (3700, 0.01), (4600, 0.01), (5500, 0.01),
          (6400, 0.01), (7900, 0.2)]


def layout_shift(ts_ms, score):
    return {"name": "LayoutShift", "ph": "I", "pid": 1, "tid": 10, "ts": ts_ms * 1000,
            "args": {"data": {"weighted_score_delta": score, "had_recent_input": False,
                              "impacted_nodes": []}}}


def test_a_cluster_ends_5_s_after_its_first_shift_or_at_a_gap_over_1_s():
    shifts = [{"ts": ms * 1000, "score": score} for ms, score in SHIFTS]
    assert [len(c) for c in clusters(shifts)] == [6, 1, 1]


def test_cls_is_the_highest_cluster_total_and_0_with_no_shifts(tmp_path):
    trace = read_trace(write_trace(tmp_path, [layout_shift(ms, s) for ms, s in SHIFTS]))
    # not the sum of all shifts (0.27): the single 0.2 shift outscores six of 0.01
    assert cls_value(trace) == 0.2
    assert cls_value(read_trace(write_trace(tmp_path, []))) == 0


FRAMES = [1000, 2000, 3000, 3500, 4000]


def test_the_after_frame_is_the_last_one_before_the_next_shift():
    # before: the last frame earlier than the shift
    assert pick_frames(2500, 3800, FRAMES) == (1, 3)
    # the next shift comes before any later frame: the next frame, as DevTools takes
    assert pick_frames(2500, 2700, FRAMES) == (1, 2)
    # the trace's last shift: the trace's last frame
    assert pick_frames(2500, None, FRAMES) == (1, 4)


def task(ts, dur):
    return {"name": "RunTask", "ph": "X", "pid": 1, "tid": 10, "ts": ts, "dur": dur}


def function_call(ts, dur, url):
    return {"name": "FunctionCall", "ph": "X", "pid": 1, "tid": 10, "ts": ts, "dur": dur,
            "args": {"data": {"url": url}}}


def request(rid, url, finished, failed=False):
    return [{"name": "ResourceSendRequest", "ph": "I", "pid": 1, "tid": 10, "ts": 1_000_000,
             "args": {"data": {"requestId": rid, "url": url}}},
            {"name": "ResourceFinish", "ph": "I", "pid": 1, "tid": 10, "ts": finished,
             "args": {"data": {"requestId": rid, "didFail": failed}}}]


# from the last frame before the shift to the shift, in µs
WINDOW = (2_000_000, 2_100_000)


def test_what_ran_before_a_shift_counts_short_tasks_that_overlap_the_window(tmp_path):
    path = write_trace(tmp_path, [
        # 44 ms, under read_trace's 50 ms cut, and it started 2.8 ms before the window
        task(1_997_200, 44_000), function_call(2_001_200, 36_000, "https://cdn.example/w.js"),
        # ended before the window
        task(1_900_000, 40_000), function_call(1_905_000, 30_000, "https://cdn.example/early.js"),
        *request("1", "https://cdn.example/font.woff2", finished=2_050_000),
        *request("2", "https://cdn.example/broken.js", finished=2_060_000, failed=True),
    ])
    trace = read_trace(path)
    ran = ran_before(trace, tasks_in(path, trace.threads, [WINDOW]), *WINDOW)
    assert ran == {"scripts_ms": {"https://cdn.example/w.js": 36, "no script": 8},
                   "finished": ["https://cdn.example/font.woff2"]}
