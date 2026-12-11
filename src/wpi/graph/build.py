from langgraph.graph import END, START, StateGraph

from wpi.graph.nodes import (
    baseline,
    build_suspects,
    check_cwv,
    collect_psi,
    collect_trace,
    compare,
    load_baseline,
    load_cwv,
    load_psi,
    load_trace,
    route_gate,
)
from wpi.graph.state import InvestigationState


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
    graph.add_edge("baseline", END)

    return graph.compile()
