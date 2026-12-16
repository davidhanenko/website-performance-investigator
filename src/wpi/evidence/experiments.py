import asyncio
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field

from wpi.config import settings
from wpi.evidence.interactions import Control
from wpi.evidence.loads import (
    LOAD_METRICS,
    METRICS,
    Baseline,
    Load,
    Mock,
    load_pages,
    saved_shot,
    slowest_click,
    summarize,
)
from wpi.evidence.models import Device, EvidenceItem
from wpi.evidence.page_check import PageCheck, judge_page
from wpi.runs import append_jsonl

# one browser at a time: two tests loading together would slow each other down
ONE_AT_A_TIME = asyncio.Lock()


class Change(BaseModel):
    metric: str
    # runs saved before CLS have *_ms keys: both names validate, the new one is dumped
    baseline: float = Field(validation_alias=AliasChoices("baseline", "baseline_ms"))
    # None: no test load measured this metric
    test: float | None = Field(validation_alias=AliasChoices("test", "test_ms"))
    # test - baseline: negative means the change made the page faster or more stable
    delta: float | None = Field(validation_alias=AliasChoices("delta", "delta_ms"))
    # the baseline's spread (max - min of its loads)
    noise: float = Field(validation_alias=AliasChoices("noise", "noise_ms"))
    # every load, not a verdict: the model judges a change against how much the page varies
    baseline_values: list[float] = Field(
        default=[], validation_alias=AliasChoices("baseline_values", "baseline_values_ms"))
    test_values: list[float] = Field(
        default=[], validation_alias=AliasChoices("test_values", "test_values_ms"))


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
    # INP: the baseline's click repeated with the same blocks, judged after the click
    click_loads: list[Load] = []
    click_screenshot: str | None = None
    click_page: PageCheck | None = None
    click_page_note: str | None = None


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
        before = base[m]["median"]
        test = result.metrics.get(m)
        out.append(Change(
            metric=m, baseline=before, noise=base[m]["noise"],
            test=test.median if test else None,
            delta=round(test.median - before, 4) if test else None,
            # runs saved before values were kept have only the median
            baseline_values=base[m].get("values", []),
            test_values=test.values if test else [],
        ))
    return out


async def check_page(reference: Path | None, test: Path | None, clicked: str | None = None
                     ) -> tuple[PageCheck | None, str | None]:
    if not (reference and test and reference.exists() and test.exists()):
        return None, "no screenshot pair to compare"
    try:
        return await judge_page(reference, test, clicked), None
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
    # the same kinds of loads as the baseline: plain loads for LCP, TBT and CLS, click loads
    # for INP
    plain = any(m in base for m in LOAD_METRICS)
    clicked = slowest_click(items) if "inp" in base else None
    saved = f"baseline-{device}.json"
    async with ONE_AT_A_TIME:
        exp_id = next_id(run_dir, device)
        name = f"{exp_id.replace('.', '-')}-{device}"
        exp = Experiment(id=exp_id, targets=targets, patterns=patterns, why=why, loads=[],
                         changes=[], screenshot=None)
        shot = click_shot = None
        # as many loads as the baseline: medians of equal samples compare fairly
        if plain:
            exp.loads, shot = await load_pages(url, device, mocks, settings.baseline_loads,
                                               run_dir / "loads", name)
            exp.page, exp.page_note = await check_page(saved_shot(run_dir, saved), shot)
        if clicked:
            control = Control.model_validate(clicked.data)
            exp.click_loads, click_shot = await load_pages(
                url, device, mocks, settings.baseline_loads, run_dir / "loads",
                f"{name}-click", click=control)
            exp.click_page, exp.click_page_note = await check_page(
                saved_shot(run_dir, saved, click=True), click_shot,
                f'{control.role} "{control.name}"')
        result = summarize(exp.loads, shot, exp.click_loads, click_shot)
        exp.changes = changes(base, result)
        exp.screenshot, exp.click_screenshot = result.screenshot, result.click_screenshot
        append_jsonl(run_dir, f"experiments-{device}.jsonl", exp)
    return exp, [s for s in (shot, click_shot) if s]


def failed(loads: list[Load]) -> int:
    return sum(load.error is not None for load in loads)


def experiment_item(exp: Experiment) -> EvidenceItem:
    data = {
        "action": exp.action, "targets": exp.targets, "patterns": exp.patterns,
        "changes": [c.model_dump() for c in exp.changes],
        "loads": len(exp.loads), "failed_loads": failed(exp.loads), "screenshot": exp.screenshot,
        "page": exp.page.page if exp.page else None,
        "page_changed": exp.page.changed if exp.page else exp.page_note,
    }
    if exp.click_loads:
        data |= {
            "click_loads": len(exp.click_loads), "failed_click_loads": failed(exp.click_loads),
            "click_screenshot": exp.click_screenshot,
            "click_page": exp.click_page.page if exp.click_page else None,
            "click_page_changed": (exp.click_page.changed if exp.click_page
                                   else exp.click_page_note),
        }
    return EvidenceItem(id=exp.id, source="experiment", kind="experiment", data=data)


def number(metric: str, value: float, sign: str = "") -> str:
    # CLS has no unit and stays below 1: 3 decimals; LCP, TBT and INP: whole ms
    return format(value, sign + (".3f" if metric == "cls" else ".0f"))


def values(metric: str, loads: list[float]) -> str:
    return "/".join(number(metric, v) for v in loads) or "none"


def change_text(c: Change) -> str:
    m = c.metric
    loads = (f"baseline loads {values(m, c.baseline_values)}, "
             f"test loads {values(m, c.test_values)}")
    if c.test is None:
        return f"{m.upper()} {number(m, c.baseline)} → not measured ({loads})"
    unit = "" if m == "cls" else " ms"
    return (f"{m.upper()} {number(m, c.baseline)} → {number(m, c.test)}{unit} "
            f"({number(m, c.delta, '+')}; {loads})")


def page_text(page: PageCheck | None, note: str | None) -> str:
    if page is None:
        return f"page not checked ({note})"
    if page.page == "broke":
        return f"page broke: {page.changed}"
    return "page intact"


def summary_line(exp: Experiment) -> str:
    parts = [change_text(c) for c in exp.changes]
    measured = "; ".join(parts) or "no metric measured"
    line = f"{exp.id} {exp.action} {', '.join(exp.targets)}: {measured}"
    if exp.loads:
        line += (f"; {failed(exp.loads)} of {len(exp.loads)} loads failed; "
                 f"{page_text(exp.page, exp.page_note)}")
    if exp.click_loads:
        line += (f"; {failed(exp.click_loads)} of {len(exp.click_loads)} click loads failed; "
                 f"after the click: {page_text(exp.click_page, exp.click_page_note)}")
    return line
