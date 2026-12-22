from wpi.evidence.models import Bundle, EvidenceItem

# CrUX metric names in the report -> our short names
FIELD_METRICS = {
    "LARGEST_CONTENTFUL_PAINT_MS": "lcp",
    "INTERACTION_TO_NEXT_PAINT": "inp",
    "CUMULATIVE_LAYOUT_SHIFT_SCORE": "cls",
    "FIRST_CONTENTFUL_PAINT_MS": "fcp",
    "EXPERIMENTAL_TIME_TO_FIRST_BYTE": "ttfb",
}

# our short names -> Lighthouse audit ids
LAB_METRICS = {
    "lcp": "largest-contentful-paint",
    "cls": "cumulative-layout-shift",
    "tbt": "total-blocking-time",
    "fcp": "first-contentful-paint",
    "si": "speed-index",
}

# audits whose details list the files behind a problem
RESOURCE_AUDITS = [
    "render-blocking-insight",
    "cache-insight",
    "unused-javascript",
    "image-delivery-insight",
    "legacy-javascript-insight",
    "duplicated-javascript-insight",
    "third-parties-insight",
]

# fields kept from each file row; the rest is dropped
RESOURCE_FIELDS = ("url", "source", "totalBytes", "wastedBytes", "wastedMs", "cacheLifetimeMs")
MAX_ROWS = 5

# audits with items of their own below; every other red check becomes a generic one
READ_AUDITS = {"lcp-breakdown-insight", *RESOURCE_AUDITS, "forced-reflow-insight",
               "network-dependency-tree-insight", "layout-shifts"}
# modes PSI never colours red: listed apart, shown without a colour, or failed to run
NOT_CHECKS = {"manual", "notApplicable", "informative", "error"}
FILE_TYPES = ("url", "source-location")


def is_failed(audit: dict | None) -> bool:
    # score None = not applicable, >= 0.9 = passed
    if audit is None:
        return False
    score = audit.get("score")
    return score is not None and score < 0.9


def field_level(report: dict) -> str:
    url_data = report.get("loadingExperience", {})
    if url_data.get("metrics") and not url_data.get("origin_fallback"):
        return "url"
    if report.get("originLoadingExperience", {}).get("metrics"):
        return "origin"
    return "none"


def field_items(report: dict, level: str) -> list[EvidenceItem]:
    if level == "none":
        return []
    section = "loadingExperience" if level == "url" else "originLoadingExperience"
    metrics = report[section]["metrics"]

    items = []
    for google_name, name in FIELD_METRICS.items():
        metric = metrics.get(google_name)
        if metric is None:
            continue
        p75 = metric["percentile"]
        if name == "cls":
            p75 = p75 / 100  # CrUX sends CLS x100
        items.append(
            EvidenceItem(
                id=f"psi.field.{name}",
                source="psi",
                kind="metric",
                data={"p75": p75, "category": metric["category"]},
            )
        )
    return items


def lab_metric_items(audits: dict) -> list[EvidenceItem]:
    items = []
    for name, audit_id in LAB_METRICS.items():
        audit = audits.get(audit_id)
        if audit is None:
            continue
        items.append(
            EvidenceItem(
                id=f"psi.lab.{name}",
                source="psi",
                kind="metric",
                data={"value": round(audit["numericValue"], 3), "score": audit["score"]},
            )
        )
    return items


def lcp_items(audits: dict) -> list[EvidenceItem]:
    audit = audits.get("lcp-breakdown-insight")
    if audit is None or "details" not in audit:
        return []

    items = []
    # details holds two parts; find each by its type, not its position
    for part in audit["details"]["items"]:
        if part["type"] == "node":
            items.append(
                EvidenceItem(
                    id="psi.lab.lcp-element",
                    source="psi",
                    kind="element",
                    data={
                        "selector": part.get("selector"),
                        "label": part.get("nodeLabel"),
                        "snippet": part.get("snippet", "")[:200],
                    },
                )
            )
        elif part["type"] == "table":
            phases = {row["subpart"]: round(row["duration"]) for row in part["items"]}
            items.append(
                EvidenceItem(
                    id="psi.lab.lcp-breakdown",
                    source="psi",
                    kind="breakdown",
                    data=phases,
                )
            )
    return items


def resource_items(audits: dict) -> list[EvidenceItem]:
    items = []
    for audit_id in RESOURCE_AUDITS:
        audit = audits.get(audit_id)
        if not is_failed(audit):
            continue

        rows = audit.get("details", {}).get("items", [])[:MAX_ROWS]
        files = [
            {
                k: (round(v) if isinstance(v, float) else v)
                for k, v in row.items()
                if k in RESOURCE_FIELDS
            }
            for row in rows
        ]
        items.append(
            EvidenceItem(
                id=f"psi.lab.{audit_id.removesuffix('-insight')}",
                source="psi",
                kind="resources",
                data={
                    "title": audit["title"],
                    "savings": audit.get("metricSavings"),
                    "files": files,
                },
            )
        )
    return items


def source_name(source: str | dict) -> str | None:
    # a source is plain text or a {url, line, column} location
    if isinstance(source, str):
        return source
    if "url" in source:
        return f"{source['url']}:{source.get('line', 0)}"
    return source.get("value")


def reflow_items(audits: dict) -> list[EvidenceItem]:
    audit = audits.get("forced-reflow-insight")
    if not is_failed(audit):
        return []

    rows = []
    for part in audit.get("details", {}).get("items", []):
        for row in part.get("items", []):
            if "reflowTime" in row:
                rows.append({"source": source_name(row["source"]), "ms": round(row["reflowTime"])})
    rows.sort(key=lambda r: r["ms"], reverse=True)
    return [
        EvidenceItem(
            id="psi.lab.forced-reflow",
            source="psi",
            kind="resources",
            data={"title": audit["title"], "files": rows[:MAX_ROWS]},
        )
    ]


def longest_chain(chains: dict) -> list[dict]:
    # each level has one child marked isLongest; follow it down
    path = []
    node = next((c for c in chains.values() if c.get("isLongest")), None)
    while node:
        path.append(
            {
                "url": node["url"],
                "end_ms": round(node["navStartToEndTime"]),
                "bytes": node["transferSize"],
            }
        )
        node = next((c for c in node["children"].values() if c.get("isLongest")), None)
    return path


def chain_items(audits: dict) -> list[EvidenceItem]:
    audit = audits.get("network-dependency-tree-insight")
    if not is_failed(audit):
        return []

    data = {"title": audit["title"]}
    # sections differ by value type, not by position
    for section in audit.get("details", {}).get("items", []):
        value = section.get("value", {})
        if value.get("type") == "network-tree":
            data["longest_ms"] = round(value["longestChain"]["duration"])
            data["chain"] = longest_chain(value["chains"])
        elif value.get("type") == "table" and section.get("title") == "Preconnect candidates":
            data["preconnect_candidates"] = value["items"][:MAX_ROWS]
    return [EvidenceItem(id="psi.lab.network-chain", source="psi", kind="chain", data=data)]


def layout_shift_items(audits: dict) -> list[EvidenceItem]:
    audit = audits.get("layout-shifts")
    rows = (audit or {}).get("details", {}).get("items", [])
    # kept even when the lab run passes: real users can shift more than one lab load does
    if not rows:
        return []
    shifts = []
    for row in sorted(rows, key=lambda r: r["score"], reverse=True)[:MAX_ROWS]:
        node = row["node"]
        rect = node.get("boundingRect", {})
        shifts.append({
            "score": round(row["score"], 4),
            "label": node.get("nodeLabel"),
            "selector": node.get("selector"),
            "snippet": node.get("snippet", "")[:200],
            "rect": {k: rect.get(k) for k in ("top", "left", "width", "height")},
        })
    return [EvidenceItem(id="psi.lab.layout-shifts", source="psi", kind="element",
                         data={"title": audit["title"], "shifts": shifts})]


def is_severe(audit: dict) -> bool:
    # PSI's red: a score below 0.5, or none
    score = audit.get("score")
    return audit.get("scoreDisplayMode") not in NOT_CHECKS and (score is None or score < 0.5)


def node_element(cell) -> dict | None:
    if not isinstance(cell, dict):
        return None
    return {"selector": cell.get("selector"), "label": cell.get("nodeLabel"),
            "snippet": (cell.get("snippet") or "")[:200]}


def file_url(cell) -> str | None:
    # a url cell is a string or {value}; a source-location is {url, line, column}
    url = (cell.get("url") or cell.get("value")) if isinstance(cell, dict) else cell
    # url columns also hold "Unattributable", inline CSS and data: URLs: none is a file
    return url if isinstance(url, str) and url.startswith(("http://", "https://")) else None


def text_of(cell) -> str | None:
    text = cell.get("value") if isinstance(cell, dict) else cell
    return str(text)[:200] if text is not None else None


def typed_cells(row: dict, types: dict) -> list[tuple[str | None, str, object]]:
    # a cell's own type wins over its column's
    return [((cell.get("type") if isinstance(cell, dict) else None) or types.get(key), key, cell)
            for key, cell in row.items() if key not in ("subItems", "debugData")]


def add_element(elements: list[dict], element: dict) -> dict:
    # one element can fill several rows, e.g. one per layout shift
    for known in elements:
        if all(known[k] == element[k] for k in ("selector", "label", "snippet")):
            return known
    elements.append(element)
    return element


def read_row(row: dict, types: dict, sub_types: dict, found: dict) -> None:
    owner = None
    for value_type, _, cell in typed_cells(row, types):
        if value_type == "node" and (element := node_element(cell)):
            owner = owner or add_element(found["elements"], element)
        elif value_type in FILE_TYPES and (url := file_url(cell)):
            found["files"].append(url)
    for sub in (row.get("subItems") or {}).get("items", []):
        cells = typed_cells(sub, sub_types)
        texts = {key: text for value_type, key, cell in cells
                 if value_type == "text" and (text := text_of(cell))}
        named = {}
        for value_type, _, cell in cells:
            if value_type == "node" and (element := node_element(cell)):
                named["element"] = element
            elif value_type in FILE_TYPES and (url := file_url(cell)):
                named["file"] = url
                found["files"].append(url)
        if texts and owner:
            # a sub-row with text says why its row's element is listed, e.g. a shift's cause
            reasons = owner.setdefault("reasons", [])
            if {**texts, **named} not in reasons and len(reasons) < MAX_ROWS:
                reasons.append({**texts, **named})
        elif not texts and "element" in named:
            add_element(found["elements"], named["element"])


def read_details(details, found: dict) -> None:
    # any details shape: lists, tables with their sub-rows, checklists, a bare element
    kind = details.get("type") if isinstance(details, dict) else None
    if kind == "list":
        for part in details.get("items") or []:
            section = isinstance(part, dict) and part.get("type") == "list-section"
            read_details(part.get("value") if section else part, found)
    elif kind == "node":
        add_element(found["elements"], node_element(details))
    elif kind == "checklist" and isinstance(details.get("items"), dict):
        # a line with a false value is one PSI shows as failed
        found["failed"] += [line.get("label") for line in details["items"].values()
                            if not line.get("value") and line.get("label")]
    elif kind in ("table", "opportunity"):
        headings = details.get("headings") or []
        types = {h.get("key"): h.get("valueType") for h in headings}
        # a sub-row column takes its parent column's type unless it has its own
        sub_types = {h["subItemsHeading"].get("key"):
                     h["subItemsHeading"].get("valueType", h.get("valueType"))
                     for h in headings if h.get("subItemsHeading")}
        for row in details.get("items") or []:
            read_row(row, types, sub_types, found)


def check_item(audit_id: str, audit: dict, page_urls: set) -> EvidenceItem:
    found = {"elements": [], "files": [], "failed": []}
    read_details(audit.get("details"), found)
    # the page itself is never a file a test can block
    files = [url for url in dict.fromkeys(found["files"]) if url not in page_urls]
    return EvidenceItem(
        id=f"psi.lab.{audit_id.removesuffix('-insight')}",
        source="psi",
        kind="check",
        data={
            "title": audit["title"],
            "savings": audit.get("metricSavings"),
            "failed": found["failed"],
            "elements": found["elements"][:MAX_ROWS],
            "files": [{"url": url} for url in files[:MAX_ROWS]],
        },
    )


def check_items(lighthouse: dict) -> list[EvidenceItem]:
    # performance only: accessibility, SEO and the rest go to the overview, not the investigation
    refs = lighthouse["categories"].get("performance", {}).get("auditRefs", [])
    # metric audits are measurements and hidden ones PSI doesn't show: neither is a check
    skip = READ_AUDITS | {ref["id"] for ref in refs if ref.get("group") in ("metrics", "hidden")}
    page_urls = {lighthouse.get("finalUrl"), lighthouse.get("mainDocumentUrl")}
    items = []
    for audit_id in dict.fromkeys(ref["id"] for ref in refs):
        audit = lighthouse["audits"].get(audit_id)
        if audit_id not in skip and audit and is_severe(audit):
            items.append(check_item(audit_id, audit, page_urls))
    return items


def build_bundle(report: dict, device: str) -> Bundle:
    audits = report["lighthouseResult"]["audits"]
    level = field_level(report)
    items = (
        field_items(report, level)
        + lab_metric_items(audits)
        + lcp_items(audits)
        + layout_shift_items(audits)
        + resource_items(audits)
        + reflow_items(audits)
        + chain_items(audits)
        + check_items(report["lighthouseResult"])
    )
    return Bundle(
        url=report["lighthouseResult"]["finalUrl"],
        device=device,
        field_level=level,
        items=items,
    )
