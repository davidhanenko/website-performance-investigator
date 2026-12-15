from bisect import bisect_left
from collections import defaultdict

from wpi.evidence.models import EvidenceItem

MAX_TASKS = 10
MAX_SCRIPTS = 10
SCRIPTS_PER_TASK = 3
NO_SCRIPT = "no script"
LCP_CANDIDATE = "largestContentfulPaint::Candidate"
LCP_INVALIDATE = "largestContentfulPaint::Invalidate"

# Lighthouse's task groups: what kind of browser work an event is
GROUPS = {
    **dict.fromkeys(["ParseHTML", "ParseAuthorStyleSheet"], "parse_html_css"),
    **dict.fromkeys(["ScheduleStyleRecalculation", "UpdateLayoutTree", "InvalidateLayout",
                     "Layout"], "style_layout"),
    **dict.fromkeys(["Animation", "HitTest", "PaintSetup", "Paint", "PaintImage", "RasterTask",
                     "ScrollLayer", "UpdateLayer", "UpdateLayerTree", "CompositeLayers",
                     "PrePaint"], "paint_composite"),
    **dict.fromkeys(["v8.compile", "v8.compileModule", "v8.parseOnBackground"],
                    "script_compile"),
    **dict.fromkeys(["EventDispatch", "EvaluateScript", "v8.evaluateModule", "FunctionCall",
                     "TimerFire", "FireIdleCallback", "FireAnimationFrame", "RunMicrotasks",
                     "V8.Execute"], "script_run"),
    **dict.fromkeys(["MinorGC", "MajorGC", "BlinkGC.AtomicPhase",
                     "ThreadState::performIdleLazySweep", "ThreadState::completeSweep",
                     "BlinkGCMarking"], "garbage_collection"),
}
SCRIPT_URL_EVENTS = {"EvaluateScript",
                     "FunctionCall", "v8.compile", "v8.evaluateModule"}

# Extract the URL of the script or resource responsible for an event,
# using the event data and timer installers.


def timer_installers(events: dict) -> dict[tuple, str]:
    installers = {}
    for e in events["TimerInstall"]:
        data = e["args"]["data"]
        stack = data.get("stackTrace") or []
        if stack and stack[0].get("url"):
            # timer ids repeat across frames: the frame makes the key unique
            installers[(e["pid"], data.get("frame"),
                        data.get("timerId"))] = stack[0]["url"]
    return installers


# Determine the URL of the resource responsible for a given event, considering
# script events, style sheet parsing, and timer installations.
def own_url(e: dict, installers: dict) -> str | None:
    args = e.get("args", {})
    data = {**args.get("beginData", {}), **args.get("data", {})}
    name = e["name"]
    url = None
    if name in SCRIPT_URL_EVENTS:
        url = data.get("url")
    elif name == "v8.compileModule":
        url = args.get("fileName")
    elif name == "ParseAuthorStyleSheet":
        url = data.get("styleSheetUrl")
    elif name == "TimerFire":
        url = installers.get(
            (e["pid"], data.get("frame"), data.get("timerId")))
    stack = data.get("stackTrace") or []
    # the script that caused layout, an event or a parse is the first frame of its stack
    return url or (stack[0].get("url") if stack else None) or None


# Compute the work done by each script and work group within a task, considering nested events.
def task_work(task: dict, children: list[dict], installers: dict) -> tuple[dict, dict]:
    root = {"end": task["ts"] + task["dur"], "url": None, "group": "other",
            "self": task["dur"]}
    stack, nodes = [root], [root]
    for e in children:
        # events nest by time: close the open events that ended before this one starts
        while len(stack) > 1 and stack[-1]["end"] <= e["ts"]:
            stack.pop()
        parent = stack[-1]
        # a child running past its parent is cut at the parent's end
        end = min(e["ts"] + e["dur"], parent["end"])
        # innermost wins: the event's own script, else the nearest parent's
        node = {"end": end, "url": own_url(e, installers) or parent["url"],
                "group": GROUPS[e["name"]], "self": end - e["ts"]}
        parent["self"] -= node["self"]
        stack.append(node)
        nodes.append(node)
    by_script, by_work = defaultdict(float), defaultdict(float)
    for node in nodes:
        by_script[node["url"] or NO_SCRIPT] += node["self"] / 1000
        by_work[node["group"]] += node["self"] / 1000
    return by_script, by_work


# Return the top N entries from a dictionary of times, rounded to integers.
def top(ms: dict[str, float], n: int) -> dict[str, int]:
    ranked = sorted(ms.items(), key=lambda kv: kv[1], reverse=True)
    return {name: round(value) for name, value in ranked[:n] if round(value) > 0}


# Determine the time origin for a given frame based on navigationStart events.
def time_origin(events: dict, frame: str) -> tuple[float, str] | None:
    starts = [
        (e["ts"], e["args"]["data"]["documentLoaderURL"]) for e in events["navigationStart"]
        if e["args"].get("frame") == frame
        and e["args"].get("data", {}).get("documentLoaderURL", "").startswith("http")
    ]
    return max(starts) if starts else None


# Lighthouse's pick: the main frame's last LCP event after the time origin decides.
def lcp_time(events: dict, frame: str, origin_ts: float) -> float | None:
    marks = [e for name in (LCP_CANDIDATE, LCP_INVALIDATE) for e in events[name]
             if e["args"].get("frame") == frame and e["ts"] > origin_ts]
    if not marks:
        return None
    last = max(marks, key=lambda e: e["ts"])
    # an Invalidate, or a candidate without a size, means the page has no LCP
    if last["name"] != LCP_CANDIDATE or not last["args"].get("data", {}).get("size"):
        return None
    return last["ts"]


# Each long task on the main thread, with its self time per script and per kind of work.
def task_breakdowns(events: dict, threads: set):
    installers = timer_installers(events)
    work = sorted(
        (e for name in GROUPS for e in events[name] if (
            e["pid"], e["tid"]) in threads),
        key=lambda e: (e["ts"], -e["dur"]),
    )
    starts = [e["ts"] for e in work]
    for task in events["RunTask"]:
        if (task["pid"], task["tid"]) not in threads:
            continue
        # the events inside the task window, on the task's own thread
        lo = bisect_left(starts, task["ts"])
        hi = bisect_left(starts, task["ts"] + task["dur"])
        children = [e for e in work[lo:hi] if (
            e["pid"], e["tid"]) == (task["pid"], task["tid"])]
        yield task, *task_work(task, children, installers)


# Main-thread time per script over the long tasks that overlap [start, end], most first.
def script_totals(events: dict, threads: set, start: float, end: float) -> dict[str, int]:
    totals = defaultdict(float)
    for task, by_script, _ in task_breakdowns(events, threads):
        # any overlap counts, as in DevTools' eventIsInBounds
        if task["ts"] <= end and start < task["ts"] + task["dur"]:
            for url, ms in by_script.items():
                totals[url] += ms
    return top(totals, MAX_SCRIPTS)


# Extract long task items for a given frame and set of threads.
def long_task_items(events: dict, frame: str, threads: set) -> list[EvidenceItem]:
    origin = time_origin(events, frame)
    if origin is None:
        return []
    origin_ts, page_url = origin
    lcp_ts = lcp_time(events, frame, origin_ts)
    tasks, totals, before_lcp = [], defaultdict(float), defaultdict(float)
    for task, by_script, by_work in task_breakdowns(events, threads):
        for url, ms in by_script.items():
            totals[url] += ms
            # every long task counts here, not only the ones shown in long_tasks
            if lcp_ts is not None and task["ts"] < lcp_ts:
                before_lcp[url] += ms
        tasks.append({
            "start_ms": round((task["ts"] - origin_ts) / 1000),
            "duration_ms": round(task["dur"] / 1000),
            "scripts": top(by_script, SCRIPTS_PER_TASK),
            "work": top(by_work, len(by_work)),
        })
    tasks.sort(key=lambda t: t["duration_ms"], reverse=True)
    cut = tasks[MAX_TASKS:]
    long_tasks = {
        "page": page_url,
        "method": "self time per event; an event's own script, else its nearest parent's",
        "count": len(tasks),
        "total_ms": sum(t["duration_ms"] for t in tasks),
        "tasks": tasks[:MAX_TASKS],
        "not_shown": {"count": len(cut), "total_ms": sum(t["duration_ms"] for t in cut)},
    }
    shown = top(totals, MAX_SCRIPTS)
    scripts = {
        "page": page_url,
        "scripts_ms": shown,
        "other_scripts_ms": round(sum(totals.values()) - sum(shown.values())),
        "lcp_ms": None if lcp_ts is None else round((lcp_ts - origin_ts) / 1000),
        "before_lcp_ms": top(before_lcp, MAX_SCRIPTS),
    }
    return [
        EvidenceItem(id="trace.long_tasks", source="trace",
                     kind="breakdown", data=long_tasks),
        EvidenceItem(id="trace.scripts", source="trace",
                     kind="script", data=scripts),
    ]
