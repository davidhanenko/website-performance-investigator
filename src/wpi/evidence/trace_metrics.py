# src/wpi/evidence/trace_metrics.py
import gzip
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import ijson

from wpi.evidence.models import EvidenceItem
from wpi.evidence.trace_tasks import GROUPS

LONG_TASK_US = 50_000
QUIET_US = 5_000_000
MAX_IN_FLIGHT = 2
NEEDED = {
    "TracingStartedInBrowser", "FrameCommittedInBrowser", "ProcessReadyInBrowser",
    "thread_name", "firstContentfulPaint", "domContentLoadedEventEnd", "RunTask",
    "ResourceSendRequest", "ResourceReceiveResponse", "ResourceFinish",
    "TimerInstall", "navigationStart",
    "largestContentfulPaint::Candidate", "largestContentfulPaint::Invalidate",
    "EventTiming", "LayoutShift",
}


def stream_events(trace_file: Path) -> Iterator[dict]:
    with gzip.open(trace_file, "rb") as f:
        # stream the events: a heavy page's trace is hundreds of MB unpacked
        for e in ijson.items(f, "traceEvents.item"):
            # use_float overflows on Chrome's 2^64-1 metadata ints; convert only the times we use
            for key in ("ts", "dur"):
                if key in e:
                    e[key] = float(e[key])
            # a generator: each pass over the file keeps only the events it needs
            yield e


# Reads the trace events from a gzipped trace file and returns them
# along with the trace end timestamp.
def read_events(trace_file: Path) -> tuple[dict[str, list[dict]], float]:
    events = defaultdict(list)
    trace_end = 0
    for e in stream_events(trace_file):
        trace_end = max(trace_end, e.get("ts", 0) + e.get("dur", 0))
        name = e.get("name")
        if name == "RunTask" and e.get("dur", 0) < LONG_TASK_US:
            continue
        # work events nest inside tasks only as complete (X) events
        if name in GROUPS and e.get("ph") == "X" or name in NEEDED:
            events[name].append(e)
    return events, trace_end


# Returns the top frame and the set of threads associated with it in the trace events.
def main_frame(events: dict) -> tuple[str, set[tuple[int, int]]]:
    frames = events["TracingStartedInBrowser"][0]["args"]["data"]["frames"]
    top = next(f for f in frames if "parent" not in f)
    # the renderer process can change on navigation: follow the frame's commits
    pids = {
        e["args"]["data"]["processId"]
        for name in ("FrameCommittedInBrowser", "ProcessReadyInBrowser")
        for e in events[name]
        if e["args"]["data"].get("frame") == top["frame"] and "processId" in e["args"]["data"]
    } or {top.get("processId")}
    threads = {
        (e["pid"], e["tid"]) for e in events["thread_name"]
        if e["pid"] in pids and e["args"]["name"] == "CrRendererMain"
    }
    return top["frame"], threads


def mark_times(events: dict, name: str, frame: str) -> list[float]:
    return [e["ts"] for e in events[name] if e["args"].get("frame") == frame]


# Returns the list of timestamps for the specified event name and frame in the trace events.
def requests(events: dict) -> list[tuple[float, float]]:
    status = {e["args"]["data"]["requestId"]: e["args"]["data"].get("statusCode", 0)
              for e in events["ResourceReceiveResponse"]}
    finished = {e["args"]["data"]["requestId"]: e["ts"]
                for e in events["ResourceFinish"] if not e["args"]["data"].get("didFail")}
    spans = []
    for e in events["ResourceSendRequest"]:
        d = e["args"]["data"]
        rid = d["requestId"]
        # Lighthouse counts only finished, successful GETs over the network
        if (d.get("requestMethod") == "GET" and rid in finished
                and status.get(rid, 0) < 400 and d["url"].startswith("http")):
            spans.append((e["ts"], finished[rid]))
    return spans


def cpu_quiet(tasks: list[tuple[float, float]], trace_end: float) -> list[tuple[float, float]]:
    # bounds 0, s1, e1, s2, e2 ... end, paired up: the gaps around the long tasks
    bounds = [0, *[t for task in tasks for t in task], trace_end]
    return list(zip(bounds[::2], bounds[1::2], strict=True))


def network_quiet(spans: list[tuple[float, float]], trace_end: float) -> list[tuple[float, float]]:
    edges = sorted([(s, 1) for s, _ in spans if s <= trace_end]
                   + [(e, -1) for _, e in spans if e <= trace_end])
    in_flight, start, periods = 0, 0, []
    for time, step in edges:
        if step == 1 and in_flight == MAX_IN_FLIGHT:
            periods.append((start, time))
        in_flight += step
        if step == -1 and in_flight == MAX_IN_FLIGHT:
            start = time
    if in_flight <= MAX_IN_FLIGHT:
        periods.append((start, trace_end))
    return [p for p in periods if p[0] != p[1]]


def find_tti(fcp, dcl, tasks, spans, trace_end) -> float | None:
    def long_enough(p):
        return p[1] > fcp + QUIET_US and p[1] - p[0] >= QUIET_US

    cpu = [p for p in cpu_quiet(tasks, trace_end) if long_enough(p)]
    net = [p for p in network_quiet(spans, trace_end) if long_enough(p)]
    i = j = 0
    while i < len(cpu) and j < len(net):
        c, n = cpu[i], net[j]
        # the period that starts later must still share 5 s with the other
        if c[0] >= n[0]:
            if n[1] >= c[0] + QUIET_US:
                return max(c[0], fcp, dcl)
            j += 1
        else:
            if c[1] >= n[0] + QUIET_US:
                return max(c[0], fcp, dcl)
            i += 1
    return None

# Calculate the total blocking time in milliseconds for tasks within a given time window.


def blocking_ms(tasks: list[tuple[float, float]], start: float, end: float) -> int:
    total = 0
    for task_start, task_end in tasks:
        # only the part of the task inside the window counts, minus 50 ms
        inside = min(task_end, end) - max(task_start, start)
        if inside > LONG_TASK_US:
            total += inside - LONG_TASK_US
    return round(total / 1000)


@dataclass
class Trace:
    events: dict[str, list[dict]]
    end: float
    frame: str
    threads: set[tuple[int, int]]


def read_trace(trace_file: Path) -> Trace | None:
    events, trace_end = read_events(trace_file)
    if not events["TracingStartedInBrowser"]:
        return None
    frame, threads = main_frame(events)
    return Trace(events, trace_end, frame, threads)


def read_tbt(trace: Trace) -> dict | None:
    events, frame, threads = trace.events, trace.frame, trace.threads
    fcps = mark_times(events, "firstContentfulPaint", frame)
    dcls = mark_times(events, "domContentLoadedEventEnd", frame)
    if not fcps or not dcls:
        return None
    fcp, dcl = min(fcps), max(dcls)
    tasks = sorted((e["ts"], e["ts"] + e["dur"]) for e in events["RunTask"]
                   if (e["pid"], e["tid"]) in threads)
    tti = find_tti(fcp, dcl, tasks, requests(events), trace.end)
    end = tti if tti is not None else trace.end
    return {"value_ms": blocking_ms(tasks, fcp, end),
            "end": "tti" if tti is not None else "trace_end"}


def tbt_items(trace: Trace) -> list[EvidenceItem]:
    tbt = read_tbt(trace)
    if tbt is None:
        return []
    return [EvidenceItem(id="trace.metric.tbt", source="trace", kind="metric", data=tbt)]
