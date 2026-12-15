import asyncio
from pathlib import Path
from statistics import median

from pydantic import BaseModel

from wpi.config import settings
from wpi.evidence.models import Device, EvidenceItem
from wpi.evidence.trace import call_text, open_page, trace_load
from wpi.evidence.trace_metrics import read_tbt, read_trace
from wpi.evidence.trace_tasks import lcp_time, time_origin

METRICS = ("lcp", "tbt")


class Mock(BaseModel):
    # an absolute URLPattern, e.g. *://cdn.example.com:*/*
    route: str
    abort: bool = True


# any mock turns the cache off: the baseline blocks a host no page asks for, so it
# loads the page the same way the tests will
NO_OP = Mock(route="https://wpi.invalid/*")


class Load(BaseModel):
    index: int
    trace: str | None = None
    lcp_ms: int | None = None
    tbt_ms: int | None = None
    # "tti" or "trace_end": how far TBT was counted in this load
    tbt_end: str | None = None
    error: str | None = None


class Spread(BaseModel):
    median_ms: float
    # max - min of the loads: a change smaller than this may be chance
    noise_ms: int
    values_ms: list[int]


class Baseline(BaseModel):
    loads: list[Load]
    metrics: dict[str, Spread]
    screenshot: str | None


def load_metrics(trace_file: Path) -> dict:
    trace = read_trace(trace_file)
    if trace is None:
        return {"error": "no main frame in trace"}
    tbt = read_tbt(trace)
    origin = time_origin(trace.events, trace.frame)
    lcp = lcp_time(trace.events, trace.frame, origin[0]) if origin else None
    return {
        "tbt_ms": tbt["value_ms"] if tbt else None,
        "tbt_end": tbt["end"] if tbt else None,
        "lcp_ms": None if lcp is None else round((lcp - origin[0]) / 1000),
    }


async def load_once(url: str, device: Device, mocks: list[Mock], trace_file: Path,
                    screenshot: Path | None) -> bool:
    async with open_page(device, trace_file.parent) as (session, page):
        # mocks can't change while a trace records: set them before it starts
        for mock in mocks:
            await call_text(session, "mock_network", {"pageId": page, **mock.model_dump()})
        await trace_load(session, page, url, trace_file)
        if not screenshot:
            return False
        # a failed screenshot loses the picture, not the load's numbers
        try:
            await call_text(session, "take_screenshot", {
                "pageId": page, "filePath": str(screenshot),
            })
        except RuntimeError:
            return False
        return True


async def load_pages(url: str, device: Device, mocks: list[Mock], n: int,
                     out_dir: Path, name: str) -> tuple[list[Load], Path | None]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    loads, shot = [], None
    for i in range(1, n + 1):
        trace_file = out_dir / f"{name}-{i}.json.gz"
        # one screenshot is enough: take it until a load succeeds
        want = None if shot else out_dir / f"{name}.png"
        try:
            # a fresh browser per load: nothing cached or registered carries over
            async with asyncio.timeout(settings.load_limit_s):
                took = await load_once(url, device, mocks, trace_file, want)
            metrics = await asyncio.to_thread(load_metrics, trace_file)
        # one failed load is a gap in the numbers, not the end of the test
        except Exception as e:
            loads.append(Load(index=i, error=f"{type(e).__name__}: {e}"[:200]))
            continue
        # file names only: the run folder stays readable after it's moved
        loads.append(Load(index=i, trace=trace_file.name, **metrics))
        if took:
            shot = want
    return loads, shot


def spread(values: list[int]) -> Spread:
    return Spread(median_ms=median(values), noise_ms=max(values) - min(values),
                  values_ms=values)


def summarize(loads: list[Load], screenshot: Path | None) -> Baseline:
    metrics = {}
    for m in METRICS:
        values = [v for load in loads if (
            v := getattr(load, f"{m}_ms")) is not None]
        if values:
            metrics[m] = spread(values)
    return Baseline(loads=loads, metrics=metrics,
                    screenshot=screenshot.name if screenshot else None)


def saved_shot(run_dir: Path, name: str) -> Path | None:
    # the screenshot of a saved set of loads, e.g. baseline-mobile.json
    path = run_dir / name
    if not path.exists():
        return None
    shot = Baseline.model_validate_json(path.read_text()).screenshot
    return run_dir / "loads" / shot if shot else None


def failed_loads(baseline: Baseline) -> int:
    return sum(load.error is not None for load in baseline.loads)


def baseline_items(baseline: Baseline) -> list[EvidenceItem]:
    items = []
    for m, s in baseline.metrics.items():
        data = {"median_ms": s.median_ms, "noise_ms": s.noise_ms, "values_ms": s.values_ms,
                "loads": len(s.values_ms), "failed_loads": failed_loads(baseline)}
        if m == "tbt":
            # without a quiet window TBT runs to the trace's end: say how often that happened
            data["to_trace_end"] = sum(
                load.tbt_end == "trace_end" for load in baseline.loads)
        items.append(EvidenceItem(id=f"baseline.{m}", source="baseline", kind="metric",
                                  data=data))
    return items


def baseline_notes(baseline: Baseline) -> list[str]:
    failed = failed_loads(baseline)
    return [f"Baseline: {failed} of {len(baseline.loads)} loads failed"] if failed else []
