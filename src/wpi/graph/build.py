from langgraph.graph import END, START, StateGraph

from wpi.graph.nodes import collect_psi, collect_trace, compare, load_psi, load_trace
from wpi.graph.state import InvestigationState


def build_graph(replay: bool):
    graph = StateGraph(InvestigationState)

    graph.add_node('collect_psi', load_psi if replay else collect_psi)
    graph.add_node('collect_trace', load_trace if replay else collect_trace)
    graph.add_node('compare', compare)

    # two edges from START: both collectors run in the same step
    graph.add_edge(START, 'collect_psi')
    graph.add_edge(START, 'collect_trace')

    # a list of start nodes: wait for both (later this points to "compare")
    graph.add_edge(['collect_psi', 'collect_trace'], 'compare')
    graph.add_edge('compare', END)

    return graph.compile()
