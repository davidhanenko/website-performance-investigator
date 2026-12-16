import asyncio
from pathlib import Path
from statistics import median

from pydantic import AliasChoices, BaseModel, Field

from wpi.config import settings
from wpi.evidence.interactions import NAVIGATED, Control, click_once, lab_inp
from wpi.evidence.models import Device, EvidenceItem
from wpi.evidence.shifts import cls_value
from wpi.evidence.trace import call_text, open_page, trace_load
from wpi.evidence.trace_metrics import read_tbt, read_trace
from wpi.evidence.trace_tasks import lcp_time, time_origin

# measured by plain loads; INP by click loads, which repeat the slowest lab click
LOAD_METRICS = ("lcp", "tbt", "cls")
METRICS = (*LOAD_METRICS, "inp")
# each metric's field in Load: CLS has no unit
LOAD_FIELDS = {"lcp": "lcp_ms", "tbt": "tbt_ms", "cls": "cls", "inp": "inp_ms"}
# a lab click over this is slow (web.dev's "good" line): only then can a test lower INP
SLOW_INP_MS = 200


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
    cls: float | None = None
    inp_ms: int | None = None
    error: str | None = None


class Spread(BaseModel):
    # runs saved before CLS have *_ms keys: both names validate, the new one is dumped
    median: float = Field(validation_alias=AliasChoices("median", "median_ms"))
    # max - min of the loads: a change smaller than this may be chance
    noise: float = Field(validation_alias=AliasChoices("noise", "noise_ms"))
    values: list[float] = Field(validation_alias=AliasChoices("values", "values_ms"))


class Baseline(BaseModel):
    loads: list[Load]
    metrics: dict[str, Spread]
    screenshot: str | None
    # kept apart from loads: a click trace has no load in it
    click_loads: list[Load] = []
    # taken after the click, so it shows what the click opened
    click_screenshot: str | None = None


def slowest_click(items: list[EvidenceItem]) -> EvidenceItem | None:
    clicks = [i for i in items if i.source == "interaction" and not i.data.get("error")
              and (i.data.get("inp_ms") or 0) > SLOW_INP_MS]
    return max(clicks, key=lambda i: i.data["inp_ms"], default=None)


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
        # the load's worst shift cluster: 0 when a test removed every shift, not missing
        "cls": cls_value(trace),
    }


async def set_mocks(session, page: int, mocks: list[Mock]) -> None:
    # mocks can't change while a trace records: set them before it starts
    for mock in mocks:
        await call_text(session, "mock_network", {"pageId": page, **mock.model_dump()})


async def take_shot(session, page: int, screenshot: Path | None) -> bool:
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


async def load_once(url: str, device: Device, mocks: list[Mock], trace_file: Path,
                    screenshot: Path | None) -> bool:
    async with open_page(device, trace_file.parent) as (session, page):
        await set_mocks(session, page, mocks)
        await trace_load(session, page, url, trace_file)
        return await take_shot(session, page, screenshot)


async def click_load_once(url: str, device: Device, mocks: list[Mock], control: Control,
                          trace_file: Path, screenshot: Path | None) -> tuple[int, bool]:
    async with open_page(device, trace_file.parent) as (session, page):
        await set_mocks(session, page, mocks)
        # the same click as in the interactions step: on the loaded page, traced
        click, summary, _ = await click_once(session, page, url, control, trace_file)
        if NAVIGATED in click:
            raise RuntimeError("the click opened another page")
        inp = lab_inp(summary)
        if inp is None:
            raise RuntimeError("no interaction in the click's trace")
        return inp, await take_shot(session, page, screenshot)


async def load_pages(url: str, device: Device, mocks: list[Mock], n: int, out_dir: Path,
                     name: str, click: Control | None = None) -> tuple[list[Load], Path | None]:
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
                if click:
                    inp, took = await click_load_once(url, device, mocks, click, trace_file,
                                                      want)
                else:
                    took = await load_once(url, device, mocks, trace_file, want)
            metrics = ({"inp_ms": inp} if click
                       else await asyncio.to_thread(load_metrics, trace_file))
        # one failed load is a gap in the numbers, not the end of the test
        except Exception as e:
            loads.append(Load(index=i, error=f"{type(e).__name__}: {e}"[:200]))
            continue
        # file names only: the run folder stays readable after it's moved
        loads.append(Load(index=i, trace=trace_file.name, **metrics))
        if took:
            shot = want
    return loads, shot


def spread(values: list[float]) -> Spread:
    # 4 decimals, as CLS is read: a difference of two floats would carry float noise
    return Spread(median=round(median(values), 4), noise=round(max(values) - min(values), 4),
                  values=values)


def summarize(loads: list[Load], screenshot: Path | None, click_loads: list[Load] = (),
              click_screenshot: Path | None = None) -> Baseline:
    metrics = {}
    for m in METRICS:
        # a plain load has no INP and a click load no LCP, TBT or CLS: each skips the other
        values = [v for load in [*loads, *click_loads] if (
            v := getattr(load, LOAD_FIELDS[m])) is not None]
        if values:
            metrics[m] = spread(values)
    return Baseline(loads=loads, metrics=metrics,
                    screenshot=screenshot.name if screenshot else None,
                    click_loads=list(click_loads),
                    click_screenshot=click_screenshot.name if click_screenshot else None)


def saved_shot(run_dir: Path, name: str, click: bool = False) -> Path | None:
    # the screenshot of a saved set of loads, e.g. baseline-mobile.json
    path = run_dir / name
    if not path.exists():
        return None
    saved = Baseline.model_validate_json(path.read_text())
    shot = saved.click_screenshot if click else saved.screenshot
    return run_dir / "loads" / shot if shot else None


def load_cls(load_dir: Path, load: Load) -> float | None:
    # a load saved before CLS was kept per load has no cls key: read it from the load's trace
    if "cls" in load.model_fields_set:
        return load.cls
    trace = read_trace(load_dir / load.trace)
    return cls_value(trace) if trace else None


def worst_load(run_dir: Path, device: Device) -> Path | None:
    path = run_dir / f"baseline-{device}.json"
    if not path.exists():
        return None
    load_dir = run_dir / "loads"
    loads = Baseline.model_validate_json(path.read_text()).loads
    scored = [(cls, load.trace) for load in loads if load.trace and not load.error
              and (cls := load_cls(load_dir, load)) is not None]
    if not scored:
        return None
    # the load that shifted most shows the shifts best; max keeps the first of equal loads
    return load_dir / max(scored, key=lambda s: s[0])[1]


def failed_loads(loads: list[Load]) -> int:
    return sum(load.error is not None for load in loads)


def baseline_items(baseline: Baseline) -> list[EvidenceItem]:
    items = []
    for m, s in baseline.metrics.items():
        loads = baseline.click_loads if m == "inp" else baseline.loads
        data = {"median": s.median, "noise": s.noise, "values": s.values,
                "loads": len(s.values), "failed_loads": failed_loads(loads)}
        if m == "tbt":
            # without a quiet window TBT runs to the trace's end: say how often that happened
            data["to_trace_end"] = sum(
                load.tbt_end == "trace_end" for load in baseline.loads)
        items.append(EvidenceItem(id=f"baseline.{m}", source="baseline", kind="metric",
                                  data=data))
    return items


def baseline_notes(baseline: Baseline) -> list[str]:
    notes = []
    for kind, loads in (("loads", baseline.loads), ("click loads", baseline.click_loads)):
        if failed := failed_loads(loads):
            notes.append(f"Baseline: {failed} of {len(loads)} {kind} failed")
    return notes
