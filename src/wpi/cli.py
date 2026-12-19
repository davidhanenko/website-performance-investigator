import asyncio
import time
from pathlib import Path
from urllib.parse import urlparse

import typer
from langgraph.errors import GraphRecursionError

from wpi.evals import load_cases, run_eval, save_results, table
from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_extract import build_bundle
from wpi.evidence.trace import record_trace
from wpi.evidence.trace_extract import build_trace_items
from wpi.graph.build import build_graph
from wpi.runs import create_run_dir, create_run_file

app = typer.Typer()

DEVICES = ["mobile", "desktop"]


async def fetch_all(url: str) -> list[dict]:
    return await asyncio.gather(*(fetch_psi(url, device) for device in DEVICES))


async def record_all(url: str, run_dir: Path) -> list[dict[str, str]]:
    # one Chrome at a time: two throttled Chromes would share the CPU and skew timings
    return [await record_trace(url, device, run_dir) for device in DEVICES]


async def collect_evidence(url: str, run_dir: Path):
    return await asyncio.gather(fetch_all(url), record_all(url, run_dir))


@app.callback()
def main() -> None:
    """WPI-AI: website performance investigator."""


@app.command()
def evidence(url: str) -> None:
    """Collect performance evidence for a URL."""

    run_dir = create_run_dir(urlparse(url).hostname)
    reports, raws = asyncio.run(collect_evidence(url, run_dir))

    for device, report, raw in zip(DEVICES, reports, raws, strict=True):
        # create run file for the PSI report
        create_run_file(run_dir, f"psi-{device}.json", report)
        # create run file for the raw trace data from Chrome MCP
        create_run_file(run_dir, f"mcp-{device}.json", raw)
        # build bundle for the PSI report
        bundle = build_bundle(report, device)
        # add combined trace items to the bundle
        bundle.items += build_trace_items(raw)
        # create run file for the combined bundle
        create_run_file(run_dir, f"bundle-{device}.json", bundle.model_dump())
        typer.echo(bundle.model_dump_json(indent=2))


@app.command()
def investigate(
    url: str, device: str = 'mobile', from_run: Path | None = None, force: bool = False
) -> None:
    """Investigate why a URL is slow, if real users see a problem."""

    run_dir = from_run or create_run_dir(urlparse(url).hostname)

    graph = build_graph(replay=from_run is not None)

    # everything the run learns is saved as it goes, so a replay can always rebuild the report
    rebuild = (f"Rebuild the report from what was saved: "
               f"wpi investigate {url} --device {device} --from-run {run_dir}")

    try:
        state = asyncio.run(graph.ainvoke(
            {'url': url, 'device': device, 'run_dir': run_dir, "force": force,
             "started_at": time.time()},
            # a backstop if the model never stops: steps count every node from the start,
            # each loop turn is 2, so about 45 turns
            config={"recursion_limit": 100}))
    except GraphRecursionError:
        # the state is lost, but tests and findings were written to the run as they happened
        typer.echo(
            f"Stopped at the step limit. Tests and findings so far: {run_dir}")
        raise typer.Exit(1) from None
    except Exception:
        typer.echo(f"Run failed. {rebuild}")
        raise

    # every path through the graph ends in a report, so this key is always set
    typer.echo(state["report_md"])
    typer.echo(f"Run files: {run_dir}")


@app.command("eval")
def eval_cases(cases: Path = Path("evals/cases"), repeats: int = 3, note: str = "") -> None:
    """Score reports rebuilt from saved runs against expected answers."""
    scores = asyncio.run(run_eval(load_cases(cases), repeats))
    typer.echo(table(scores, repeats))
    typer.echo(f"Saved: {save_results(scores, repeats, note)}")
