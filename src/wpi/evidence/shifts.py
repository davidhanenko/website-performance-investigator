import asyncio
import base64
import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, field_validator

from wpi.config import settings
from wpi.evidence.models import Device, EvidenceItem
from wpi.evidence.trace_extract import MAX_SHIFTS
from wpi.evidence.trace_metrics import Trace, read_trace, stream_events
from wpi.evidence.trace_tasks import script_totals, time_origin
from wpi.llm import get_model, image_block

# DevTools' session window: a new cluster after a gap over 1 s, or over 5 s from its first shift
GAP_US = 1_000_000
WINDOW_US = 5_000_000
TOP_SHIFTS = 3
MAX_FINISHED = 10


def read_shifts(trace: Trace, origin_ts: float) -> list[dict]:
    shifts = []
    for e in trace.events["LayoutShift"]:
        data = e["args"].get("data")
        # DevTools drops only shifts right after input; iframe shifts stay, down-weighted
        if not data or data.get("had_recent_input") or e["ts"] < origin_ts:
            continue
        # ijson gives fractions as Decimal, which would reach the evidence as strings
        shifts.append({"ts": e["ts"], "score": float(data.get("weighted_score_delta", 0)),
                       "nodes": data.get("impacted_nodes", [])})
    return sorted(shifts, key=lambda s: s["ts"])


def clusters(shifts: list[dict]) -> list[list[dict]]:
    groups = []
    for s in shifts:
        if (not groups or s["ts"] - groups[-1][-1]["ts"] > GAP_US
                or s["ts"] - groups[-1][0]["ts"] > WINDOW_US):
            groups.append([])
        groups[-1].append(s)
    return groups


def cluster_score(cluster: list[dict]) -> float:
    return sum(s["score"] for s in cluster)


def worst_cluster(shifts: list[dict]) -> list[dict]:
    # max keeps the first of two equal clusters, as DevTools does
    return max(clusters(shifts), key=cluster_score, default=[])


def cls_value(trace: Trace) -> float | None:
    origin = time_origin(trace.events, trace.frame)
    # without a navigation start the load's CLS is unknown, as its LCP is
    if origin is None:
        return None
    return round(cluster_score(worst_cluster(read_shifts(trace, origin[0]))), 4)


def node_change(node: dict) -> dict:
    old, new = node["old_rect"], node["new_rect"]
    change = {"element": node.get("debug_name")}
    # rects are [x, y, width, height], clipped to the viewport: all zeros means no part was in
    # view, and a size change can be only the visible part of an element that moved
    if not any(old):
        return {**change, "kind": "came_into_view"}
    if not any(new):
        return {**change, "kind": "left_view"}
    if old == new:
        return {**change, "kind": "same_box"}
    dx, dy, dw, dh = (n - o for n, o in zip(new, old, strict=True))
    if dw or dh:
        moved = {"dx": dx, "dy": dy} if dx or dy else {}
        return {**change, "kind": "visible_size_changed", "dw": dw, "dh": dh, **moved}
    return {**change, "kind": "moved", "dx": dx, "dy": dy}


# the words runs saved before the rects were known to be clipped used for the same kinds
OLD_KINDS = {"appeared": "came_into_view", "disappeared": "left_view",
             "resized": "visible_size_changed"}


def renamed(moves: list[dict]) -> list[dict]:
    return [{**m, "kind": OLD_KINDS.get(m.get("kind"), m.get("kind"))} for m in moves]


def saved_layout_shifts(text: str) -> EvidenceItem:
    item = EvidenceItem.model_validate_json(text)
    for s in item.data.get("shifts", []):
        s["moves"] = renamed(s["moves"])
    return item


def ms_from(ts: float, origin_ts: float) -> int:
    return round((ts - origin_ts) / 1000)


def shift_facts(shift: dict, origin_ts: float) -> dict:
    return {"time_ms": ms_from(shift["ts"], origin_ts), "score": round(shift["score"], 4),
            "moves": [node_change(n) for n in shift["nodes"]]}


def layout_shifts_item(trace: Trace, load: str) -> EvidenceItem | None:
    origin = time_origin(trace.events, trace.frame)
    if origin is None:
        return None
    origin_ts = origin[0]
    worst = worst_cluster(read_shifts(trace, origin_ts))
    # the highest scores when the cluster has more shifts than are shown, then in time order
    shown = sorted(sorted(worst, key=lambda s: s["score"], reverse=True)[:MAX_SHIFTS],
                   key=lambda s: s["ts"])
    cluster = {"start_ms": ms_from(worst[0]["ts"], origin_ts),
               "end_ms": ms_from(worst[-1]["ts"], origin_ts),
               "score": round(cluster_score(worst), 4)} if worst else None
    # with no shift the item still comes: the lab load didn't reproduce the field CLS
    return EvidenceItem(id="trace.layout_shifts", source="trace", kind="shift", data={
        "load": load, "cluster": cluster, "shifts": [shift_facts(s, origin_ts) for s in shown]})


def top_shifts(shifts: list[dict]) -> list[tuple[dict, float | None]]:
    times = [s["ts"] for s in shifts]
    top = sorted(worst_cluster(shifts), key=lambda s: s["score"], reverse=True)[:TOP_SHIFTS]
    pairs = []
    for s in top:
        # the next later shift in the trace: the after frame must not show its change yet
        j = bisect_right(times, s["ts"])
        pairs.append((s, times[j] if j < len(times) else None))
    return pairs


def read_frames(trace_file: Path) -> list[dict]:
    # a pass of its own: in read_trace, every load would keep its images in memory
    frames = [{"ts": e["ts"], "jpeg": e["args"]["snapshot"]} for e in stream_events(trace_file)
              if e.get("name") == "Screenshot" and "snapshot" in e.get("args", {})]
    # trace events aren't in time order
    return sorted(frames, key=lambda f: f["ts"])


def pick_frames(shift_ts: float, next_ts: float | None,
                times: list[float]) -> tuple[int | None, int | None]:
    i = bisect_left(times, shift_ts)
    # the frame right after a shift can come <1 ms later and still show the old layout
    last = (bisect_left(times, next_ts) if next_ts is not None else len(times)) - 1
    after = last if last >= i else (i if i < len(times) else None)
    return (i - 1 if i else None), after


def save_frames(frames: list[dict], picked: tuple[int | None, int | None], out_dir: Path,
                n: int, device: Device) -> dict[str, dict]:
    saved = {}
    for side, i in zip(("before", "after"), picked, strict=True):
        if i is not None:
            path = out_dir / f"shift-{n}-{side}-{device}.jpg"
            path.write_bytes(base64.b64decode(frames[i]["jpeg"]))
            saved[side] = {"path": path, "ts": frames[i]["ts"]}
    return saved


SHIFT_SYSTEM = """You compare two screenshots of the same page as it loads: the first is the \
last frame before a layout shift, the second the page after it. Say in one sentence what \
appeared, disappeared, moved or changed size between them, naming the content (a banner, an \
image, a row of buttons) and where it is on the screen. Content that comes into view from a \
frame's edge has moved, not appeared. Describe only what you can see: the moves Chrome \
measured, in page pixels, only hint where to look. If nothing visible changed, say "no visible \
change"."""


class ShiftView(BaseModel):
    changed: str = Field(
        description="What appeared, disappeared, moved or changed size between the two frames, "
                    "one sentence; 'no visible change' if nothing")


async def judge_shift(before: Path, after: Path, moves: list[dict]) -> ShiftView:
    # a quick, cheap model, as for the page check: one look per shift
    model = get_model(settings.naming_model, settings.naming_effort).with_structured_output(
        ShiftView, method="json_schema")
    return await model.ainvoke([SystemMessage(SHIFT_SYSTEM), HumanMessage([
        {"type": "text", "text": "Before the shift:"}, image_block(before),
        {"type": "text", "text": "After the shift:"}, image_block(after),
        {"type": "text", "text": f"Moves Chrome measured: {json.dumps(moves)}"},
    ])])


async def check_shift(saved: dict[str, dict],
                      moves: list[dict]) -> tuple[str | None, str | None]:
    missing = [side for side in ("before", "after") if side not in saved]
    if missing:
        return None, f"no frame {' or '.join(missing)} the shift in the trace"
    try:
        view = await judge_shift(saved["before"]["path"], saved["after"]["path"], moves)
    # a failed call loses what the frames show, not the shift; the reason is kept
    except Exception as e:
        return None, f"check failed: {type(e).__name__}: {e}"[:200]
    return view.changed, None


def tasks_in(trace_file: Path, threads: set[tuple[int, int]],
             windows: list[tuple[float, float]]) -> list[dict]:
    # read_trace drops tasks under 50 ms, and the DOM change behind a shift is often a short one
    return [e for e in stream_events(trace_file)
            if e.get("name") == "RunTask" and e.get("ph") == "X"
            and (e["pid"], e["tid"]) in threads
            and any(e["ts"] <= end and start < e["ts"] + e["dur"] for start, end in windows)]


def finished_in(events: dict, start: float, end: float) -> list[str]:
    urls = {e["args"]["data"]["requestId"]: e["args"]["data"]["url"]
            for e in events["ResourceSendRequest"]}
    done = []
    for e in events["ResourceFinish"]:
        data = e["args"]["data"]
        url = urls.get(data["requestId"], "")
        if start <= e["ts"] <= end and not data.get("didFail") and url.startswith("http"):
            done.append((e["ts"], url))
    # with more than shown, the last to finish are the closest to the shift
    return [url for _, url in sorted(done)[-MAX_FINISHED:]]


def ran_before(trace: Trace, tasks: list[dict], start: float, end: float) -> dict:
    # a copy that still gives [] for event names this trace doesn't have
    events = defaultdict(list, trace.events)
    # tasks of any length in place of read_trace's long ones; the split per script is unchanged
    events["RunTask"] = tasks
    return {"scripts_ms": script_totals(events, trace.threads, start, end),
            "finished": finished_in(trace.events, start, end)}


class Shift(BaseModel):
    id: str
    # the trace file the shift was read from: a baseline load's or the main one
    load: str
    time_ms: int
    score: float
    moves: list[dict]
    changed: str | None
    # before and after: the frame's file in loads/ and its time from navigation start
    frames: dict[str, dict]
    # main-thread ms per script and the files that finished, from the before frame to the shift
    ran_before: dict
    error: str | None

    # a saved run reads back with the current words for each kind of move
    @field_validator("moves")
    @classmethod
    def current_kinds(cls, moves: list[dict]) -> list[dict]:
        return renamed(moves)


async def find_shifts(trace_file: Path, run_dir: Path,
                      device: Device) -> tuple[EvidenceItem, list[Shift]]:
    # each pass over a trace of up to hundreds of MB blocks: a thread keeps the event loop free
    trace = await asyncio.to_thread(read_trace, trace_file)
    item = layout_shifts_item(trace, trace_file.name) if trace else None
    if item is None:
        raise LookupError("no main frame or navigation start in the trace")
    origin_ts = time_origin(trace.events, trace.frame)[0]
    top = top_shifts(read_shifts(trace, origin_ts))
    if not top:
        return item, []
    frames = await asyncio.to_thread(read_frames, trace_file)
    times = [f["ts"] for f in frames]
    picks = [pick_frames(s["ts"], next_ts, times) for s, next_ts in top]
    # from the last frame that still shows the old layout, or navigation start, to the shift
    windows = [(frames[before]["ts"] if before is not None else origin_ts, s["ts"])
               for (s, _), (before, _) in zip(top, picks, strict=True)]
    tasks = await asyncio.to_thread(tasks_in, trace_file, trace.threads, windows)
    out_dir = run_dir / "loads"
    out_dir.mkdir(parents=True, exist_ok=True)
    found = []
    for n, ((s, _), pick, window) in enumerate(zip(top, picks, windows, strict=True), 1):
        facts = shift_facts(s, origin_ts)
        saved = save_frames(frames, pick, out_dir, n, device)
        changed, error = await check_shift(saved, facts["moves"])
        found.append(Shift(
            id=f"shift.{n}", load=trace_file.name, **facts, changed=changed, error=error,
            frames={side: {"file": f["path"].name, "time_ms": ms_from(f["ts"], origin_ts)}
                    for side, f in saved.items()},
            ran_before=ran_before(trace, tasks, *window)))
    return item, found


def shift_item(shift: Shift) -> EvidenceItem:
    return EvidenceItem(id=shift.id, source="shift", kind="shift",
                        data=shift.model_dump(exclude={"id"}))
