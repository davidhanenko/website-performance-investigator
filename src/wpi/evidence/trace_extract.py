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
