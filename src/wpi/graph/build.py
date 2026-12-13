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
    investigate,
    load_baseline,
    load_cwv,
    load_psi,
    load_trace,
    route_gate,
    route_investigate,
)
from wpi.graph.state import InvestigationState
from wpi.graph.tools import TOOLS


def build_graph(replay: bool):
    graph = StateGraph(InvestigationState)


# NODES
    graph.add_node('check_cwv', load_cwv if replay else check_cwv)
    graph.add_node('collect_psi', load_psi if replay else collect_psi)
    graph.add_node('collect_trace', load_trace if replay else collect_trace)
    graph.add_node('compare', compare)
    graph.add_node('build_suspects', build_suspects)
    graph.add_node('baseline', load_baseline if replay else baseline)

    # EDGES

    graph.add_edge(START, 'check_cwv')
 # the gate: END when real users have no problem, otherwise both collectors in parallel
    graph.add_conditional_edges("check_cwv", route_gate, [
                                "collect_psi", "collect_trace", END])
    # a list of start nodes: wait for both
    graph.add_edge(["collect_psi", "collect_trace"], "compare")
    graph.add_edge("compare", "build_suspects")
    graph.add_edge("build_suspects", "baseline")
    if replay:
        # replay stays offline: live tests against a baseline recorded earlier would compare
        # two different days of the page
        graph.add_edge("baseline", END)
    else:
        add_investigator(graph, "baseline")

    return graph.compile()


def add_investigator(graph: StateGraph, after: str) -> None:
    graph.add_node("investigate", investigate)
    # a tool that raises becomes an error message the model can act on, not a crashed run
    graph.add_node("tools", ToolNode(TOOLS, handle_tool_errors=True))
    graph.add_node("cut_short", cut_short)
    graph.add_edge(after, "investigate")
    # the loop: a tool call goes to tools and back, an answer ends, a test past a limit cuts short
    graph.add_conditional_edges("investigate", route_investigate, [
                                "tools", "cut_short", END])
    graph.add_edge("tools", "investigate")
    graph.add_edge("cut_short", END)
