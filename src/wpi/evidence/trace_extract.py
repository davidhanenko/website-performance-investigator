import re
from urllib.parse import urlsplit

from wpi.evidence.models import EvidenceItem

INSIGHT_NAME = re.compile(r"insight name: (\w+)")

PAGE_URL = re.compile(r"^URL: (\S+)", re.MULTILINE)
CPU = re.compile(r"^CPU throttling: ([\d.]+)x", re.MULTILINE)
NETWORK = re.compile(r"^Network throttling: (.+)$", re.MULTILINE)

# lab lines carry ", event" / ", bounds"; field (CrUX) lines carry "(scope: ...)" instead
# \s, not a space: Chrome puts a non-breaking space before units ("623\xa0ms")
LCP_LINE = re.compile(r"^\s*- LCP: ([\d,.]+)\sms, event:.*$", re.MULTILINE)
NODE_ID = re.compile(r"nodeId: (\d+)")
CLS = re.compile(r"^\s*- CLS: ([\d.]+), event", re.MULTILINE)
PHASES = {
    "ttfb_ms": "TTFB",
    "load_delay_ms": "Load delay",
    "load_duration_ms": "Load duration",
    "render_delay_ms": "Render delay",
}

SAVINGS = re.compile(r"estimated metric savings: (.+)$", re.MULTILINE)
SAVING = re.compile(r"(\w+) ([\d,.]+)\sms")
WASTED = re.compile(r"estimated wasted bytes: ([\d,.]+)\s(B|kB|MB)")
KB_PER_UNIT = {"B": 0.001, "kB": 1, "MB": 1000}
LCP_ELEMENT = re.compile(
    r"The LCP element \((.+?), nodeId: \d+\)(?: is an image fetched from (\S+) )?"
)

# CLSCulprits detail text: the worst cluster, then one "### Layout shift N:" block per shift
CLS_CLUSTER = re.compile(
    r"cluster that started at ([\d,.]+)\sms and ended at ([\d,.]+)\sms.*?"
    r"score for this cluster is (\d+(?:\.\d+)?)", re.DOTALL)
SHIFT_START = re.compile(r"^### Layout shift \d+:$", re.MULTILINE)
SHIFT_ELEMENTS = re.compile(r"- Impacted elements:\n((?:  - .+\n?)+)")
SHIFT_TIME = re.compile(r"- Start time: ([\d,.]+)\sms")
SHIFT_SCORE = re.compile(r"- Score: (\d+(?:\.\d+)?)")
CAUSES = "- Potential root causes:"
MAX_SHIFTS = 5
MAX_CAUSE_LINES = 6

REQUEST = re.compile(r"^reqid=\d+ \w+ (\S+)", re.MULTILINE)
MAX_REQUESTS = 20


def insight_names(trace_text: str) -> list[str]:
    return INSIGHT_NAME.findall(trace_text)


def number(text: str) -> float:
    return float(text.replace(",", ""))


def snake(name: str) -> str:
    # LCPBreakdown -> lcp_breakdown, DOMSize -> dom_size
    name = name.replace("JavaScript", "Javascript")
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def site(url: str) -> str:
    # last two host labels, so cdn.example.com and example.com are the same party
    return ".".join(urlsplit(url).hostname.split(".")[-2:])


def context_items(trace: str) -> list[EvidenceItem]:
    cpu = CPU.search(trace)
    network = NETWORK.search(trace)
    data = {
        "cpu": number(cpu.group(1)) if cpu else None,
        "network": network.group(1).strip() if network else None,
    }
    return [EvidenceItem(id="trace.context", source="trace", kind="context", data=data)]


def metric_items(trace: str) -> list[EvidenceItem]:
    items = []
    lcp = LCP_LINE.search(trace)
    if lcp:
        node = NODE_ID.search(lcp.group(0))
        items.append(
            EvidenceItem(
                id="trace.metric.lcp",
                source="trace",
                kind="metric",
                data={
                    "value_ms": round(number(lcp.group(1))),
                    "node_id": node and int(node.group(1)),
                },
            )
        )
    cls = CLS.search(trace)
    if cls:
        items.append(
            EvidenceItem(
                id="trace.metric.cls",
                source="trace",
                kind="metric",
                data={"value": number(cls.group(1))},
            )
        )
    return items


def breakdown_items(trace: str) -> list[EvidenceItem]:
    phases = {}
    for key, label in PHASES.items():
        match = re.search(rf"^\s*- {label}: ([\d,.]+)\sms, bounds", trace, re.MULTILINE)
        if match:
            phases[key] = round(number(match.group(1)))
    if not phases:
        return []
    return [EvidenceItem(id="trace.breakdown.lcp", source="trace", kind="breakdown", data=phases)]


def insight_data(block: str) -> dict:
    data = {}
    savings = SAVINGS.search(block)
    if savings:
        for metric, ms in SAVING.findall(savings.group(1)):
            data[f"{metric.lower()}_savings_ms"] = round(number(ms))
    wasted = WASTED.search(block)
    if wasted:
        data["wasted_kb"] = round(number(wasted.group(1)) * KB_PER_UNIT[wasted.group(2)], 1)
    return data


def layout_shift(block: str) -> dict:
    elements = SHIFT_ELEMENTS.search(block)
    start = SHIFT_TIME.search(block)
    score = SHIFT_SCORE.search(block)
    causes = []
    # the causes are free text (animation names, failure reasons): keep the first lines as is
    if CAUSES in block:
        lines = block.split(CAUSES, 1)[1].splitlines()
        causes = [line.strip() for line in lines if line.strip()][:MAX_CAUSE_LINES]
    return {
        "start_ms": round(number(start.group(1))) if start else None,
        "score": float(score.group(1)) if score else None,
        # debug names as Chrome writes them: tag, id and class, e.g. DIV class='hero'
        "elements": [e.strip().removeprefix("- ") for e in elements.group(1).splitlines()]
        if elements else [],
        "causes": causes,
    }


def cls_culprits(text: str) -> dict:
    cluster = CLS_CLUSTER.search(text)
    if not cluster:
        return {}
    # the shift blocks end where the next "## " section starts
    shifts = text.split("Layout shifts in this cluster:", 1)[-1].split("\n## ", 1)[0]
    blocks = SHIFT_START.split(shifts)[1:MAX_SHIFTS + 1]
    return {
        "worst_cluster": {"start_ms": round(number(cluster.group(1))),
                          "end_ms": round(number(cluster.group(2))),
                          "score": float(cluster.group(3))},
        "shifts": [layout_shift(b) for b in blocks],
    }


def insight_items(raw: dict[str, str]) -> list[EvidenceItem]:
    # the summary lists each insight as a block starting at "insight name:"
    blocks = raw["trace"].split("insight name: ")[1:]
    items = []
    for block in blocks:
        name = INSIGHT_NAME.match(f"insight name: {block}").group(1)
        data = insight_data(block)
        if name == "LCPBreakdown":
            element = LCP_ELEMENT.search(raw.get(f"insight:{name}", ""))
            if element:
                data["element"] = element.group(1)
                data["url"] = element.group(2)
        elif name == "CLSCulprits":
            data.update(cls_culprits(raw.get(f"insight:{name}", "")))
        items.append(
            EvidenceItem(
                id=f"trace.insight.{snake(name)}", source="trace", kind="insight", data=data
            )
        )
    return items

# Build request items from raw request data
def request_items(requests: str, page_url: str) -> list[EvidenceItem]:
    urls = REQUEST.findall(requests)[:MAX_REQUESTS]
    if not urls:
        return []
    page_site = site(page_url)
    files = [{"url": url, "party": "first" if site(url) == page_site else "third"} for url in urls]
    return [
        EvidenceItem(id="trace.requests", source="trace", kind="resources", data={"files": files})
    ]

# Build all trace items from raw trace data
def build_trace_items(raw: dict[str, str]) -> list[EvidenceItem]:
    trace = raw["trace"]
    page_url = PAGE_URL.search(trace).group(1)
    return (
        context_items(trace)
        + metric_items(trace)
        + breakdown_items(trace)
        + insight_items(raw)
        + request_items(raw.get("requests", ""), page_url)
    )
