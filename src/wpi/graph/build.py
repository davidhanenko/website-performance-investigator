from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from wpi.graph.nodes import (
    baseline,
    build_suspects,
    check_cwv,
    collect_psi,
    collect_trace,
    compare,
    cut_short,
    interactions,
    investigate,
    load_baseline,
    load_compare,
    load_cwv,
    load_interactions,
    load_investigation,
    load_psi,
    load_sections,
    load_shifts,
    load_trace,
    overview,
    pass_report,
    route_after_baseline,
    route_after_compare,
    route_gate,
    route_investigate,
    route_to_loop,
    sections,
    shifts,
    write_report,
)
from wpi.graph.state import InvestigationState
from wpi.graph.tools import TOOLS


def build_graph(replay: bool, checkpointer: BaseCheckpointSaver | None = None):
    graph = StateGraph(InvestigationState)


# NODES
    graph.add_node('check_cwv', load_cwv if replay else check_cwv)
    graph.add_node('collect_psi', load_psi if replay else collect_psi)
    graph.add_node('collect_trace', load_trace if replay else collect_trace)
    graph.add_node('compare', load_compare if replay else compare)
    graph.add_node(
        'interactions', load_interactions if replay else interactions)
    graph.add_node('shifts', load_shifts if replay else shifts)
    graph.add_node('build_suspects', build_suspects)
    graph.add_node('baseline', load_baseline if replay else baseline)
    graph.add_node('sections', load_sections if replay else sections)
    graph.add_node('pass_report', pass_report)
    graph.add_node('write_report', write_report)
    graph.add_node('overview', overview)

    # EDGES
    graph.add_edge(START, 'check_cwv')
 # the gate: PageSpeed always; with it the pass report when real users have no problem,
 # otherwise the Chrome trace
    graph.add_conditional_edges("check_cwv", route_gate, [
                                "collect_psi", "collect_trace", 'pass_report'])
    # a list of start nodes: wait for both; on the pass path the trace never runs, so neither
    # does compare
    graph.add_edge(["collect_psi", "collect_trace"], "compare")
    # a side branch next to compare: its step waits for it, then the overview is done
    graph.add_edge("collect_psi", "overview")
    graph.add_edge("overview", END)
    # each failing metric goes the way that can measure it: INP to clicks, LCP/TBT/CLS to load
    # tests, and a metric no step measures on to the report, which says so
    graph.add_conditional_edges("compare", route_after_compare, [
                                "interactions", "baseline", "sections"])
    graph.add_conditional_edges("interactions", route_to_loop, [
                                "baseline", "sections"])
    # CLS reads its shifts from the baseline load that shifted most, before the suspects
    graph.add_conditional_edges("baseline", route_after_baseline, [
                                "shifts", "build_suspects"])
    graph.add_edge("shifts", "build_suspects")

    if replay:
        # replay stays offline: live tests against a baseline recorded earlier would compare
        # two different days of the page
        # the report is rebuilt from the saved tests and findings
        graph.add_node("load_investigation", load_investigation)
        graph.add_edge("build_suspects", "load_investigation")
        graph.add_edge("load_investigation", "sections")
    else:
        add_investigator(graph, "build_suspects")

    # every path ends here: the elements behind the failing metrics get their page sections
    graph.add_edge("sections", "write_report")
    graph.add_edge("pass_report", END)
    graph.add_edge("write_report", END)

    # with a checkpointer the state is saved after every superstep, under the config's thread id
    return graph.compile(checkpointer=checkpointer)


def add_investigator(graph: StateGraph, after: str) -> None:
    graph.add_node("investigate", investigate)
    # a tool that raises becomes an error message the model can act on, not a crashed run
    graph.add_node("tools", ToolNode(TOOLS, handle_tool_errors=True))
    graph.add_node("cut_short", cut_short)
    graph.add_edge(after, "investigate")
    # the loop: a tool call goes to tools and back, an answer ends, a test past a limit cuts short
    graph.add_conditional_edges("investigate", route_investigate, [
                                "tools", "cut_short", "sections"])
    graph.add_edge("tools", "investigate")
    graph.add_edge("cut_short", "sections")
