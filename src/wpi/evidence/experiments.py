import asyncio
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from wpi.config import settings
from wpi.evidence.loads import METRICS, Baseline, Load, Mock, load_pages, saved_shot, summarize
from wpi.evidence.models import Device, EvidenceItem
from wpi.evidence.page_check import PageCheck, judge_page
from wpi.runs import append_jsonl

# one browser at a time: two tests loading together would slow each other down
ONE_AT_A_TIME = asyncio.Lock()


class Change(BaseModel):
    metric: str
    baseline_ms: float
    # None: no test load measured this metric
    test_ms: float | None
    # test - baseline: negative means the change made the page faster
    delta_ms: float | None
    # the baseline's spread (max - min of its loads)
    noise_ms: int
    # every load, not a verdict: the model judges a change against how much the page varies
    baseline_values_ms: list[int] = []
    test_values_ms: list[int] = []


class Experiment(BaseModel):
    id: str
    action: Literal["block"] = "block"
    # what the investigator asked for: suspect ids or URL patterns
    targets: list[str]
    patterns: list[str]
    why: str
    loads: list[Load]
    changes: list[Change]
    screenshot: str | None
    # the screenshot judged against the baseline's; None with the reason in page_note
    page: PageCheck | None = None
    page_note: str | None = None


def resolve_targets(targets: list[str], items: list[EvidenceItem]) -> list[str]:
    by_id = {item.id: item for item in items}
    patterns = []
    for target in targets:
        if target.startswith("suspect."):
            if target not in by_id:
                raise ValueError(f"unknown suspect id: {target}")
            patterns += by_id[target].data["patterns"]
        # mock_network takes absolute URLPatterns only
        elif "://" in target:
            patterns.append(target)
        else:
            raise ValueError(f"not a suspect id or an absolute URL pattern: {target}")
    return list(dict.fromkeys(patterns))


def changes(base: dict[str, dict], result: Baseline) -> list[Change]:
    out = []
    for m in METRICS:
        if m not in base:
            continue
        before = base[m]["median_ms"]
        test = result.metrics.get(m)
        out.append(Change(
            metric=m, baseline_ms=before, noise_ms=base[m]["noise_ms"],
            test_ms=test.median_ms if test else None,
            delta_ms=test.median_ms - before if test else None,
            # runs saved before values were kept have only the median
            baseline_values_ms=base[m].get("values_ms", []),
            test_values_ms=test.values_ms if test else [],
        ))
    return out


async def check_page(reference: Path | None, test: Path | None
                     ) -> tuple[PageCheck | None, str | None]:
    if not (reference and test and reference.exists() and test.exists()):
        return None, "no screenshot pair to compare"
    try:
        return await judge_page(reference, test), None
    # a failed check loses the verdict, not the test's numbers; the reason is kept
    except Exception as e:
        return None, f"check failed: {type(e).__name__}: {e}"[:200]


def next_id(run_dir: Path, device: Device) -> str:
    path = run_dir / f"experiments-{device}.jsonl"
    done = len(path.read_text().splitlines()) if path.exists() else 0
    return f"exp.{done + 1}"


async def run_experiment(url: str, device: Device, run_dir: Path, items: list[EvidenceItem],
                         targets: list[str], why: str) -> tuple[Experiment, Path | None]:
    patterns = resolve_targets(targets, items)
    # no mocks would also mean the cache stays on: a plain reload, not a test
    if not patterns:
        raise ValueError("nothing to block")
    base = {i.id.removeprefix("baseline."): i.data for i in items if i.source == "baseline"}
    if not base:
        raise ValueError("no baseline to compare with")
    mocks = [Mock(route=p) for p in patterns]
    async with ONE_AT_A_TIME:
        exp_id = next_id(run_dir, device)
        # as many loads as the baseline: medians of equal samples compare fairly
        loads, shot = await load_pages(url, device, mocks, settings.baseline_loads,
                                       run_dir / "loads", f"{exp_id.replace('.', '-')}-{device}")
        result = summarize(loads, shot)
        page, note = await check_page(saved_shot(run_dir, f"baseline-{device}.json"), shot)
        exp = Experiment(id=exp_id, targets=targets, patterns=patterns, why=why, loads=loads,
                         changes=changes(base, result), screenshot=result.screenshot,
                         page=page, page_note=note)
        append_jsonl(run_dir, f"experiments-{device}.jsonl", exp)
    return exp, shot


def failed(exp: Experiment) -> int:
    return sum(load.error is not None for load in exp.loads)


def experiment_item(exp: Experiment) -> EvidenceItem:
    return EvidenceItem(id=exp.id, source="experiment", kind="experiment", data={
        "action": exp.action, "targets": exp.targets, "patterns": exp.patterns,
        "changes": [c.model_dump() for c in exp.changes],
        "loads": len(exp.loads), "failed_loads": failed(exp), "screenshot": exp.screenshot,
        "page": exp.page.page if exp.page else None,
        "page_changed": exp.page.changed if exp.page else exp.page_note,
    })


def values(ms: list[int]) -> str:
    return "/".join(str(v) for v in ms) or "none"


def change_text(c: Change) -> str:
    loads = f"baseline loads {values(c.baseline_values_ms)}, test loads {values(c.test_values_ms)}"
    if c.test_ms is None:
        return f"{c.metric.upper()} {c.baseline_ms:.0f} → not measured ({loads})"
    return (f"{c.metric.upper()} {c.baseline_ms:.0f} → {c.test_ms:.0f} ms "
            f"({c.delta_ms:+.0f}; {loads})")


def page_text(exp: Experiment) -> str:
    if exp.page is None:
        return f"page not checked ({exp.page_note})"
    if exp.page.page == "broke":
        return f"page broke: {exp.page.changed}"
    return "page intact"


def summary_line(exp: Experiment) -> str:
    parts = [change_text(c) for c in exp.changes]
    measured = "; ".join(parts) or "no metric measured"
    return (f"{exp.id} {exp.action} {', '.join(exp.targets)}: {measured}; "
            f"{failed(exp)} of {len(exp.loads)} loads failed; {page_text(exp)}")
