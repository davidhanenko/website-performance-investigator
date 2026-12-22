import base64
import re
from typing import Literal

from pydantic import BaseModel

# rows kept per table: enough to show the pattern, small enough for one model call
MAX_ROWS = 8
MAX_SUB_ROWS = 4
MAX_TEXT = 300
# the modes PSI scores by the 0.9 line; manual and notApplicable are never listed as failing
SCORED = {"numeric", "binary", "metricSavings"}
NOT_SHOWN = {"manual", "notApplicable"}
# auditRef groups that aren't checks: hidden ones PSI doesn't show, metrics are measurements
NOT_CHECKS = {"hidden", "metrics"}

Rating = Literal["fail", "average", "informative", "error", "warning"]


class DigestTable(BaseModel):
    title: str | None = None
    rows: list[dict]
    # rows left out past MAX_ROWS
    more: int = 0


class DigestAudit(BaseModel):
    id: str
    title: str
    categories: list[str]
    rating: Rating
    result: str | None
    savings: dict | None
    description: str
    tables: list[DigestTable]
    warnings: list[str] = []
    error: str | None = None


class DigestCategory(BaseModel):
    id: str
    title: str
    score: float | None
    # passed / passable, for categories PSI shows as a fraction (Agentic Browsing)
    passed: str | None
    audit_ids: list[str]


class Digest(BaseModel):
    url: str
    device: str
    lighthouse: str
    fetched: str
    warnings: list[str]
    metrics: dict[str, str]
    categories: list[DigestCategory]
    audits: list[DigestAudit]


def rating(audit: dict) -> Rating | None:
    # psi.md's rule: what the PSI page lists with the failed audits, and its colour
    mode = audit.get("scoreDisplayMode")
    if mode in ("informative", "error"):
        return mode
    if mode not in SCORED:
        return None
    score = audit.get("score")
    if score is not None and score >= 0.9:
        return "warning" if audit.get("warnings") else None
    return "average" if score is not None and score >= 0.5 else "fail"


def fraction(refs: list[dict], audits: dict) -> str:
    # passable skips hidden, manual, notApplicable and informative audits
    modes = NOT_SHOWN | {"informative"}
    passable = [audits[r["id"]] for r in refs if r["id"] in audits and r.get("group") != "hidden"
                and audits[r["id"]].get("scoreDisplayMode") not in modes]
    passed = [a for a in passable if (a.get("score") or 0) >= 0.9]
    return f"{len(passed)}/{len(passable)}"


def text(value) -> str | None:
    return None if value is None else str(value)[:MAX_TEXT]


def number(value) -> float | None:
    value = value.get("value") if isinstance(value, dict) else value
    return value if isinstance(value, int | float) else None


def kib(n: float) -> str:
    return f"{n / 1024:,.1f} KiB"


def duration(ms: float) -> str:
    # cache lifetimes run to days, timings to milliseconds: one readable unit for both
    for size, unit in ((86_400_000, "d"), (3_600_000, "h"), (60_000, "min")):
        if ms >= size:
            return f"{ms / size:.3g} {unit}"
    return f"{ms / 1000:.3g} s" if ms >= 1000 else f"{ms:.0f} ms"


def element(node: dict) -> dict:
    # explanation is axe's failure summary: the renderer hides it, the model needs it
    found = {"label": node.get("nodeLabel"), "selector": node.get("selector"),
             "snippet": text(node.get("snippet")), "why": text(node.get("explanation"))}
    return {k: v for k, v in found.items() if v}


def cell(value, value_type: str | None):
    # a cell's own type wins over its column's
    kind = (value.get("type") if isinstance(value, dict) else None) or value_type
    raw = value.get("value") if isinstance(value, dict) else value
    match kind:
        case "node":
            return element(value) if isinstance(value, dict) else None
        case "source-location":
            if isinstance(value, dict) and value.get("url"):
                return f"{value['url']}:{value.get('line')}:{value.get('column')}"
            return None
        case "bytes":
            n = number(value)
            return kib(n) if n is not None else None
        case "ms" | "timespanMs":
            n = number(value)
            return duration(n) if n is not None else None
        case "numeric":
            n = number(value)
            return f"{n:.4g}" if n is not None else None
        case "link":
            return f"{value.get('text')} ({value.get('url')})" if isinstance(value, dict) else None
        case "baseline-status":
            return value.get("displayString") if isinstance(value, dict) else None
        case "thumbnail" | "multi" | "debugdata":
            return None
    return text(raw) if isinstance(raw, str | int | float) else None


def table_row(row: dict, headings: list[dict]) -> dict:
    out = {}
    for heading in headings:
        key = heading.get("key")
        if key in row and (value := cell(row[key], heading.get("valueType"))) is not None:
            out[heading.get("label") or key] = value
    # a sub-row column takes the parent column's fields unless it has its own
    sub_headings = [{**h, **h["subItemsHeading"],
                     "label": h.get("label") if h["subItemsHeading"].get("key") == h.get("key")
                     else h["subItemsHeading"].get("key")}
                    for h in headings if h.get("subItemsHeading")]
    subs = [r for sub in (row.get("subItems") or {}).get("items") or []
            if (r := table_row(sub, sub_headings))]
    if subs:
        out["details"] = subs[:MAX_SUB_ROWS]
        if len(subs) > MAX_SUB_ROWS:
            out["more details"] = len(subs) - MAX_SUB_ROWS
    return out


def chain_rows(chains: dict, depth: int = 0) -> list[dict]:
    # the request tree, depth first: depth 0 is the page, each level waited for its parent
    rows = []
    for node in chains.values():
        rows.append({"request": node.get("url"), "depth": depth,
                     "ends at": duration(node.get("navStartToEndTime") or 0),
                     "size": kib(node.get("transferSize") or 0)})
        rows += chain_rows(node.get("children") or {}, depth + 1)
    return rows


def read_tables(details, title: str | None = None) -> list[DigestTable]:
    # any details shape, per lighthouse.md: lists of sections, tables, checklists, trees, nodes
    kind = details.get("type") if isinstance(details, dict) else None
    if kind == "list":
        tables = []
        for part in details.get("items") or []:
            section = isinstance(part, dict) and part.get("type") == "list-section"
            tables += read_tables(part.get("value") if section else part,
                                  part.get("title") if section else title)
        return tables
    if kind in ("table", "opportunity"):
        rows = [table_row(row, details.get("headings") or []) for row in details.get("items") or []]
    elif kind == "checklist" and isinstance(details.get("items"), dict):
        rows = [{"check": line.get("label"), "passed": bool(line.get("value"))}
                for line in details["items"].values()]
    elif kind == "network-tree":
        rows = chain_rows(details.get("chains") or {})
        longest = number((details.get("longestChain") or {}).get("duration"))
        if longest is not None:
            title = f"Request chains, longest {duration(longest)}"
    elif kind == "node":
        rows = [{"element": element(details)}]
    elif kind == "text":
        rows = [{"text": text(details.get("value"))}]
    else:
        return []
    rows = [r for r in rows if r]
    if not rows:
        return []
    return [DigestTable(title=title, rows=rows[:MAX_ROWS], more=max(0, len(rows) - MAX_ROWS))]


def plain(description: str | None) -> str:
    # markdown links become their text: the model needs what the audit checks, not the URL
    return re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", description or "")[:MAX_TEXT * 2]


def digest_audit(audit_id: str, audit: dict, rated: Rating, categories: list[str]) -> DigestAudit:
    return DigestAudit(
        id=audit_id,
        title=audit.get("title") or audit_id,
        categories=categories,
        rating=rated,
        result=audit.get("displayValue"),
        savings=audit.get("metricSavings"),
        description=plain(audit.get("description")),
        tables=read_tables(audit.get("details")),
        warnings=[text(w) for w in audit.get("warnings") or []],
        error=audit.get("errorMessage"),
    )


def build_digest(report: dict) -> Digest:
    lighthouse = report["lighthouseResult"]
    audits = lighthouse["audits"]
    metrics, categories, shown = {}, [], {}
    for category_id, category in lighthouse["categories"].items():
        listed = []
        # PSI lists failed audits by weight, highest first
        refs = sorted(category["auditRefs"], key=lambda r: -(r.get("weight") or 0))
        for ref in refs:
            audit = audits.get(ref["id"])
            if audit is None:
                continue
            if ref.get("group") == "metrics":
                metrics[ref.get("acronym") or audit.get("title")] = audit.get("displayValue")
                continue
            if ref.get("group") in NOT_CHECKS or not (rated := rating(audit)):
                continue
            listed.append(ref["id"])
            # an audit in several categories is described once and names all of them
            if ref["id"] in shown:
                shown[ref["id"]][1].append(category_id)
            else:
                shown[ref["id"]] = (rated, [category_id])
        is_fraction = category.get("categoryScoreDisplayMode") == "fraction"
        categories.append(DigestCategory(
            id=category_id, title=category.get("title") or category_id,
            score=category.get("score"),
            passed=fraction(category["auditRefs"], audits) if is_fraction else None,
            audit_ids=listed))
    return Digest(
        url=lighthouse.get("finalUrl") or lighthouse.get("requestedUrl"),
        device=lighthouse.get("configSettings", {}).get("formFactor", ""),
        lighthouse=lighthouse.get("lighthouseVersion", ""),
        fetched=lighthouse.get("fetchTime", ""),
        warnings=lighthouse.get("runWarnings") or [],
        metrics=metrics,
        categories=categories,
        audits=[digest_audit(i, audits[i], rated, cats) for i, (rated, cats) in shown.items()],
    )


def final_screenshot(report: dict) -> tuple[str, bytes] | None:
    # the viewport at the end of PSI's load, as a data URL: (mime type, image bytes)
    audit = report["lighthouseResult"]["audits"].get("final-screenshot") or {}
    data = (audit.get("details") or {}).get("data") or ""
    match = re.match(r"data:(image/[\w.+-]+);base64,(.*)", data, re.S)
    return (match[1], base64.b64decode(match[2])) if match else None
