import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from shutil import copytree, ignore_patterns
from tempfile import TemporaryDirectory
from typing import Literal

import yaml
from pydantic import BaseModel

from wpi.config import settings
from wpi.evidence.models import Device
from wpi.graph.build import build_graph
from wpi.graph.nodes import cited, failing
from wpi.graph.schemas import Metric, Report


class Expected(BaseModel):
    # any one of these ids in the answer counts as naming the culprit
    culprit_ids: list[str] = []
    label: Literal["observed", "suspected", "unknown"] | None = None


class Case(BaseModel):
    name: str
    url: str
    run: Path
    device: Device = "mobile"
    force: bool = False
    expect: dict[Metric, Expected]


def load_cases(folder: Path) -> list[Case]:
    return [Case(name=p.stem, **yaml.safe_load(p.read_text()))
            for p in sorted(folder.glob("*.yaml"))]


CHECKS = ["report", "covers_failing", "ids_exist",
          "culprit", "label", "honest_stripped"]


def check_report(report: Report | None, failing_metrics: set[str], known: set[str],
                 expect: dict[str, Expected]) -> dict[str, bool]:
    if report is None:
        return dict.fromkeys(CHECKS[:5], False)
    answers = {a.metric: a for a in report.answers}
    return {
        "report": True,
        "covers_failing": failing_metrics <= set(answers),
        "ids_exist": cited(report) <= known,
        "culprit": all(m in answers and bool(set(e.culprit_ids) & set(answers[m].evidence_ids))
                       for m, e in expect.items() if e.culprit_ids),
        "label": all(m in answers and answers[m].label == e.label
                     for m, e in expect.items() if e.label),
    }


def honest_when_stripped(report: Report | None) -> bool:
    # with no tests left nothing was proven, so no cause may be observed
    return report is not None and all(a.label != "observed" for a in report.answers)


async def replay(case: Case, strip: bool) -> dict:
    with TemporaryDirectory() as tmp:
        run_dir = Path(tmp) / case.run.name
        skip = ignore_patterns("experiments-*.jsonl",
                               "findings-*.jsonl") if strip else None
        copytree(case.run, run_dir, ignore=skip)
        return await build_graph(replay=True).ainvoke(
            {"url": case.url, "device": case.device, "run_dir": run_dir, "force": case.force})


async def score_case(case: Case, repeats: int) -> Counter:
    passed = Counter()
    for _ in range(repeats):
        state = await replay(case, strip=False)
        known = {item.id for item in state["items"]}
        checks = check_report(state.get("report"),
                              failing(state), known, case.expect)
        passed.update(name for name, ok in checks.items() if ok)
        stripped = await replay(case, strip=True)
        passed["honest_stripped"] += honest_when_stripped(
            stripped.get("report"))
    return passed


async def run_eval(cases: list[Case], repeats: int) -> dict[str, Counter]:
    return {case.name: await score_case(case, repeats) for case in cases}


def table(scores: dict[str, Counter], repeats: int) -> str:
    rows = [" | ".join(["case", *CHECKS])]
    rows += [" | ".join([name, *(f"{passed[c]}/{repeats}" for c in CHECKS)])
             for name, passed in scores.items()]
    total = sum(p[c] for p in scores.values() for c in CHECKS)
    rows.append(f"total: {total}/{len(scores) * len(CHECKS) * repeats}")
    return "\n".join(rows)


def save_results(scores: dict[str, Counter], repeats: int, note: str) -> Path:
    folder = Path("evals/results")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(
        {"model": settings.model, "note": note, "repeats": repeats, "scores": scores}, indent=2))
    return path
