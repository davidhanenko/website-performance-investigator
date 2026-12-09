from langgraph.graph import END, START, StateGraph

from wpi.graph.nodes import (
    collect_psi,
    collect_trace,
    compare,
    load_psi,
    load_trace,
    map_all,
    map_cited,
    name_sections,
    route_source,
)
from wpi.graph.state import InvestigationState


def build_graph(replay: bool):
    graph = StateGraph(InvestigationState)

    graph.add_node('collect_psi', load_psi if replay else collect_psi)
    graph.add_node('collect_trace', load_trace if replay else collect_trace)
    graph.add_node('compare', compare)
    graph.add_node('map_cited', map_cited)
    graph.add_node('map_all', map_all)
    graph.add_node('name_sections', name_sections)

    # two edges from START: both collectors run in the same step
    graph.add_edge(START, 'collect_psi')
    graph.add_edge(START, 'collect_trace')

    # a list of start nodes: wait for both (later this points to "compare")
    graph.add_edge(['collect_psi', 'collect_trace'], 'compare')
    graph.add_edge('compare', 'map_cited')
    graph.add_edge('map_cited', 'name_sections')
    graph.add_edge('map_all', 'name_sections')
    # the route function returns the next node's name; the list tells LangGraph the options
    graph.add_conditional_edges('name_sections', route_source, ['map_all', END])

    return graph.compile()
