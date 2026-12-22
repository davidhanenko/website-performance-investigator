import asyncio
import operator
from pathlib import Path
from typing import Annotated, TypedDict

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph

from wpi.evidence.models import EvidenceItem


class ToyState(TypedDict):
    run_dir: Path
    items: Annotated[list[EvidenceItem], operator.add]
    done: str


def toy_graph(calls: dict, fail_b: list[bool]) -> StateGraph:
    async def a(state: ToyState) -> dict:
        calls["a"] += 1
        return {"items": [EvidenceItem(id="psi.lab.lcp", source="psi", kind="metric",
                                       data={"value": 3100.0})]}

    async def b(state: ToyState) -> dict:
        calls["b"] += 1
        if fail_b:
            fail_b.pop()
            raise RuntimeError("flaky")
        return {"done": "yes"}

    graph = StateGraph(ToyState)
    graph.add_node("a", a)
    graph.add_node("b", b)
    graph.add_edge(START, "a")
    graph.add_edge("a", "b")
    graph.add_edge("b", END)
    return graph


def config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


async def crash_then_resume(db: Path, calls: dict) -> dict:
    async with AsyncSqliteSaver.from_conn_string(str(db)) as saver:
        graph = toy_graph(calls, fail_b=[True]).compile(checkpointer=saver)
        with pytest.raises(RuntimeError):
            await graph.ainvoke({"run_dir": db.parent}, config("run-1"))
        return await graph.ainvoke(None, config("run-1"))


async def saved_values(db: Path, thread_id: str) -> dict:
    # a new connection: the values come from the file, not from memory
    async with AsyncSqliteSaver.from_conn_string(str(db)) as saver:
        graph = toy_graph({"a": 0, "b": 0}, []).compile(checkpointer=saver)
        return (await graph.aget_state(config(thread_id))).values


async def run_then_replay_b(db: Path, calls: dict) -> dict:
    async with AsyncSqliteSaver.from_conn_string(str(db)) as saver:
        graph = toy_graph(calls, []).compile(checkpointer=saver)
        await graph.ainvoke({"run_dir": db.parent}, config("run-2"))
        before_b = [s async for s in graph.aget_state_history(config("run-2"))
                    if s.next == ("b",)][0]
        return await graph.ainvoke(None, before_b.config)


def test_resume_skips_finished_nodes(tmp_path):
    calls = {"a": 0, "b": 0}
    state = asyncio.run(crash_then_resume(tmp_path / "cp.sqlite", calls))
    assert calls == {"a": 1, "b": 2}
    assert state["done"] == "yes"
    assert len(state["items"]) == 1


def test_saved_state_keeps_types(tmp_path):
    db = tmp_path / "cp.sqlite"
    asyncio.run(crash_then_resume(db, {"a": 0, "b": 0}))
    values = asyncio.run(saved_values(db, "run-1"))
    assert isinstance(values["run_dir"], Path)
    assert isinstance(values["items"][0], EvidenceItem)


def test_replay_reruns_only_later_nodes(tmp_path):
    calls = {"a": 0, "b": 0}
    state = asyncio.run(run_then_replay_b(tmp_path / "cp.sqlite", calls))
    assert calls == {"a": 1, "b": 2}
    assert state["done"] == "yes"
