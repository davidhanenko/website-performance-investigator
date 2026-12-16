import asyncio
import itertools
import time

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from wpi.config import settings
from wpi.evidence import crux, experiments
from wpi.evidence.loads import Baseline, Load
from wpi.evidence.models import CwvCheck, EvidenceItem
from wpi.graph import nodes
from wpi.graph.build import add_investigator, build_graph
from wpi.graph.schemas import Comparison
from wpi.graph.state import InvestigationState

SUSPECT = EvidenceItem(id="suspect.ads.example", source="suspects", kind="suspect", data={
    "domain": "ads.example", "party": "third", "metrics": ["lcp"],
    "patterns": ["*://a.ads.example:*/*"], "trace_ms": 900, "trace_ms_before_lcp": 400,
    "files": [{"url": "https://a.ads.example/ad.js"}], "evidence_ids": ["trace.scripts"]})
BASE = [
    EvidenceItem(id="baseline.lcp", source="baseline", kind="metric",
                 data={"median": 4000, "noise": 300, "loads": 3}),
    EvidenceItem(id="baseline.tbt", source="baseline", kind="metric",
                 data={"median": 600, "noise": 100, "loads": 3}),
]


class Script:
    """A model that answers with the given messages, one per turn, and keeps what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def bind_tools(self, tools, **kwargs):
        self.tools, self.kwargs = [t.name for t in tools], kwargs
        return self

    async def ainvoke(self, messages):
        self.sent.append(messages)
        return self.replies.pop(0)


IDS = itertools.count(1)


def call(name, **args):
    # a new message each turn, as a real model sends: add_messages replaces one it has seen
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"call-{next(IDS)}"}])


def run(tmp_path, monkeypatch, script, started_at=None, max_tests=8):
    monkeypatch.setattr(nodes, "get_model", lambda: script)
    # the tests set the limits, so a value in .env can't change what they check
    monkeypatch.setattr(settings, "max_tests", max_tests)
    monkeypatch.setattr(settings, "max_minutes", 90)
    graph = StateGraph(InvestigationState)
    add_investigator(graph, START)
    # the loop ends in the sections node, which is outside what these tests check: a stand-in
    graph.add_node("sections", lambda s: {})
    graph.add_edge("sections", END)
    state = {"url": "https://example.com/", "device": "mobile", "run_dir": tmp_path,
             "force": False, "cwv": CwvCheck(level="url", outcome="fail", failing=["lcp"]),
             "items": [SUSPECT, *BASE], "notes": [], "comparison": Comparison(findings=[]),
             "started_at": started_at or time.time()}
    return asyncio.run(graph.compile().ainvoke(state))


def fake_loads(monkeypatch):
    calls = []

    async def fake_load_pages(url, device, mocks, n, out_dir, name):
        calls.append([m.route for m in mocks])
        out_dir.mkdir(parents=True, exist_ok=True)
        shot = out_dir / f"{name}.png"
        shot.write_bytes(b"\x89PNG fake")
        return [Load(index=i, lcp_ms=3000, tbt_ms=600) for i in (1, 2, 3)], shot

    monkeypatch.setattr(experiments, "load_pages", fake_load_pages)
    return calls


def tool_results(state):
    return [m for m in state["messages"] if isinstance(m, ToolMessage)]


def test_a_test_result_can_be_cited_by_the_next_finding(tmp_path, monkeypatch):
    loads = fake_loads(monkeypatch)
    script = Script(
        call("run_experiment", targets=["suspect.ads.example"], why="ads before LCP"),
        call("record_finding", claim="ads delay LCP", label="observed", evidence_ids=["exp.1"]),
        AIMessage("Blocking ads.example cut LCP by 1 s."),
    )
    state = run(tmp_path, monkeypatch, script)
    test, finding = tool_results(state)
    assert loads == [["*://a.ads.example:*/*"]]
    assert state["tests_run"] == 1
    assert [b["type"] for b in test.content] == ["text", "image"]
    assert test.content[0]["text"].startswith("exp.1 block suspect.ads.example: LCP 4000 → 3000")
    assert finding.content == "recorded"
    assert len((tmp_path / "findings-mobile.jsonl").read_text().splitlines()) == 1
    assert state["messages"][-1].text == "Blocking ads.example cut LCP by 1 s."
    assert script.kwargs == {"parallel_tool_calls": False}


def test_each_turn_sees_the_rules_the_context_and_the_turns_so_far(tmp_path, monkeypatch):
    (tmp_path / "loads").mkdir()
    (tmp_path / "loads" / "baseline-mobile.png").write_bytes(b"\x89PNG fake")
    (tmp_path / "baseline-mobile.json").write_text(
        Baseline(loads=[], metrics={}, screenshot="baseline-mobile.png").model_dump_json())
    script = Script(call("get_details", id="suspect.ads.example"), AIMessage("done"))
    run(tmp_path, monkeypatch, script)
    first, second = script.sent
    assert [b["type"] for b in first[1].content] == ["text", "text", "image"]
    context = first[1].content[0]["text"]
    assert first[0].type == "system" and len(first) == 2
    assert "suspect.ads.example: third party, metrics ['lcp'], main thread 900 ms" in context
    assert "baseline.lcp" in context and "Left: 8 tests" in context
    assert "a.ads.example/ad.js" not in context
    assert len(second) == 4 and "a.ads.example/ad.js" in second[3].content


def test_a_tool_error_goes_back_to_the_model(tmp_path, monkeypatch):
    script = Script(call("run_experiment", targets=["suspect.nope"], why="x"), AIMessage("done"))
    state = run(tmp_path, monkeypatch, script)
    [error] = tool_results(state)
    assert error.status == "error" and "unknown suspect id" in error.content
    assert state["tests_run"] == 0 and state["messages"][-1].text == "done"


def test_past_the_test_limit_findings_go_through_and_anything_else_ends_the_run(
        tmp_path, monkeypatch):
    loads = fake_loads(monkeypatch)
    script = Script(
        call("run_experiment", targets=["suspect.ads.example"], why="x"),
        call("record_finding", claim="ads delay LCP", label="observed", evidence_ids=["exp.1"]),
        call("get_details", id="suspect.ads.example"),
    )
    state = run(tmp_path, monkeypatch, script, max_tests=1)
    _, finding, refused = tool_results(state)
    assert len(loads) == 1 and finding.content == "recorded"
    # the last call is answered too, so the conversation stays valid for the model
    assert (refused.status, refused.content) == ("error", "not run: limit of 1 tests reached")
    assert state["messages"][-1] is refused
    assert state["notes"] == ["Investigation: cut short, limit of 1 tests reached"]


def test_stopping_after_the_last_test_still_marks_the_run_cut_short(tmp_path, monkeypatch):
    fake_loads(monkeypatch)
    script = Script(call("run_experiment", targets=["suspect.ads.example"], why="x"),
                    AIMessage("Ads delay LCP."))
    state = run(tmp_path, monkeypatch, script, max_tests=1)
    assert state["messages"][-1].text == "Ads delay LCP."
    assert state["notes"] == ["Investigation: cut short, limit of 1 tests reached"]


def test_the_time_limit_stops_a_new_test(tmp_path, monkeypatch):
    loads = fake_loads(monkeypatch)
    script = Script(call("run_experiment", targets=["suspect.ads.example"], why="x"))
    state = run(tmp_path, monkeypatch, script, started_at=time.time() - 91 * 60)
    assert loads == [] and tool_results(state)[0].status == "error"
    assert state["notes"] == ["Investigation: cut short, limit of 90 minutes reached"]


def test_urls_are_blocked_exactly_query_included(tmp_path, monkeypatch):
    loads = fake_loads(monkeypatch)
    script = Script(call("run_experiment", urls=["https://cdn.example/load.php?m=a+b"], why="x"),
                    AIMessage("done"))
    run(tmp_path, monkeypatch, script)
    assert loads == [["https://cdn.example/load.php?m=a\\+b"]]


def route(failing, outcome="fail", compared=(), router=nodes.route_to_loop):
    findings = [{"metric": m, "failing_in": ["lab"], "explained": "no", "work": "",
                 "label": "unknown", "evidence_ids": [], "missing": []} for m in compared]
    return router({"cwv": CwvCheck(level="url", outcome=outcome, failing=failing),
                   "comparison": Comparison(findings=findings)})


def test_tests_run_only_for_a_failing_metric_a_load_can_measure():
    assert route(["lcp", "inp"]) == "baseline"
    assert route(["cls"]) == "baseline"
    # INP alone with no slow lab click: no test can lower it, so the report says so
    assert route(["inp"]) == "sections"
    # no real-user verdict: lab failures from compare decide, TBT included
    assert route([], outcome="unknown", compared=["tbt"]) == "baseline"


def test_cls_reads_the_shifts_after_the_baseline():
    assert route(["cls"], router=nodes.route_after_compare) == "baseline"
    assert route(["cls"], router=nodes.route_after_baseline) == "shifts"
    # INP + CLS: clicks first, then the baseline (route_to_loop above)
    assert route(["inp", "cls"], router=nodes.route_after_compare) == "interactions"
    assert route(["lcp"], router=nodes.route_after_baseline) == "build_suspects"


def targets(edges, node):
    return {e.target for e in edges if e.source == node}


def test_the_shifts_step_sits_between_the_baseline_and_the_suspects():
    for replay in (True, False):
        edges = build_graph(replay=replay).get_graph().edges
        # every value a router returns must be in its list
        assert targets(edges, "baseline") == {"shifts", "build_suspects"}
        assert targets(edges, "shifts") == {"build_suspects"}


def test_failing_inp_goes_to_clicks_first():
    state = {"cwv": CwvCheck(level="url", outcome="fail", failing=["inp"]),
             "comparison": Comparison(findings=[])}
    assert nodes.route_after_compare(state) == "interactions"


def test_replay_stays_offline_and_never_starts_the_investigator():
    assert "investigate" not in build_graph(replay=True).nodes
    assert "investigate" in build_graph(replay=False).nodes


def test_field_data_becomes_evidence_the_model_can_cite(tmp_path, monkeypatch):
    async def no_record(target, device):
        return None

    monkeypatch.setattr(crux, "query_crux", no_record)
    script = Script(
        call("field_cwv", level="origin", device="desktop"),
        call("record_finding", claim="no real-user data for the site on desktop",
             label="observed", evidence_ids=["crux.origin.desktop.lcp"]),
        AIMessage("done"),
    )
    state = run(tmp_path, monkeypatch, script)
    field, finding = tool_results(state)
    assert "crux.origin.desktop.inp" in field.content and "no record" in field.content
    assert finding.content == "recorded"
    assert len((tmp_path / "field_cwv.jsonl").read_text().splitlines()) == 3
