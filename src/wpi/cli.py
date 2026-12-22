import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

import typer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import GraphRecursionError

from wpi.config import settings
from wpi.evals import load_cases, run_eval, save_results, table
from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_extract import build_bundle
from wpi.evidence.trace import record_trace
from wpi.evidence.trace_extract import build_trace_items
from wpi.graph.build import build_graph
from wpi.runs import create_run_dir, create_run_file

app = typer.Typer()

DEVICES = ["mobile", "desktop"]
# a backstop if the model never stops: steps count every node from the start (or from the
# resumed step), each loop turn is 2, so about 45 turns
RECURSION_LIMIT = 100


def thread(run_dir: Path) -> dict:
    # the run folder names the thread: one saved history per run
    return {"configurable": {"thread_id": run_dir.name}, "recursion_limit": RECURSION_LIMIT}


@asynccontextmanager
async def live_graph():
    # the connection must stay open while the graph runs: every superstep is written through it
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoint_db)) as saver:
        yield build_graph(replay=False, checkpointer=saver)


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


# Investigate a URL live using the graph and the async context manager for the checkpoint saver
async def investigate_live(start: dict, config: dict) -> dict:
    async with live_graph() as graph:
        return await graph.ainvoke(start, config)


@app.command()
def investigate(
    url: str, device: str = 'mobile', from_run: Path | None = None, force: bool = False
) -> None:
    """Investigate why a URL is slow, if real users see a problem."""

    run_dir = from_run or create_run_dir(urlparse(url).hostname)
    start = {'url': url, 'device': device, 'run_dir': run_dir, "force": force,
             "started_at": time.time()}

    # everything the run learns is saved as it goes, so a replay can always rebuild the report
    rebuild = (f"Rebuild the report from what was saved: "
               f"wpi investigate {url} --device {device} --from-run {run_dir}")
    hint = rebuild if from_run else (
        f"Continue from the last saved step: wpi resume {run_dir}\n{rebuild}")

    try:
        if from_run:
            # no checkpointer: the replay would land on the original run's thread and add to it
            graph = build_graph(replay=True)
            state = asyncio.run(graph.ainvoke(
                start, config={"recursion_limit": RECURSION_LIMIT}))
        else:
            state = asyncio.run(investigate_live(start, thread(run_dir)))
    except GraphRecursionError:
        typer.echo(f"Stopped at the step limit.\n{hint}")
        raise typer.Exit(1) from None
    except Exception:
        typer.echo(f"Run failed.\n{hint}")
        raise

    # every path through the graph ends in a report, so this key is always set
    typer.echo(state["report_md"])
    typer.echo(f"Run files: {run_dir}")


async def resume_run(run_dir: Path) -> None:
    config = thread(run_dir)
    async with live_graph() as graph:
        saved = await graph.aget_state(config)
        if not saved.values:
            typer.echo(
                f"No saved steps for {run_dir} (an older run, or a --from-run replay).")
            raise typer.Exit(1)
        if saved.next:
            # None as input: no new state, continue the thread from its last checkpoint
            state = await graph.ainvoke(None, config)
        else:
            typer.echo("Nothing to resume: this run finished. Its report:")
            state = saved.values
    typer.echo(state["report_md"])


@app.command()
def resume(run_dir: Path) -> None:
    """Continue a failed or stopped run from its last saved step."""
    asyncio.run(resume_run(run_dir))


async def redo_report(run_dir: Path) -> None:
    async with live_graph() as graph:
        before = None
        # newest first: the last time this run was about to write its report
        async for snapshot in graph.aget_state_history(thread(run_dir)):
            if snapshot.next == ("write_report",):
                before = snapshot
                break
        if before is None:
            typer.echo(f"No saved step before write_report in {run_dir}.")
            raise typer.Exit(1)
        # a checkpoint id in the config: run again from there as a fork; the old branch stays
        state = await graph.ainvoke(None, {**before.config, "recursion_limit": RECURSION_LIMIT})
    typer.echo(state["report_md"])


@app.command()
def report(run_dir: Path) -> None:
    """Write the report again from the state saved just before it, e.g. after a prompt change."""
    asyncio.run(redo_report(run_dir))


# paused: every replay now also writes the overview, one more model call per eval run
# @app.command("eval")
def eval_cases(cases: Path = Path("evals/cases"), repeats: int = 3, note: str = "") -> None:
    """Score reports rebuilt from saved runs against expected answers."""
    scores = asyncio.run(run_eval(load_cases(cases), repeats))
    typer.echo(table(scores, repeats))
    typer.echo(f"Saved: {save_results(scores, repeats, note)}")
