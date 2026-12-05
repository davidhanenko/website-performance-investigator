import re

INSIGHT_NAME = re.compile(r"insight name: (\w+)")


def insight_names(trace_text: str) -> list[str]:
    return INSIGHT_NAME.findall(trace_text)
