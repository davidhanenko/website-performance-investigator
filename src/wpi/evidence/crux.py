from typing import Literal
from urllib.parse import urlparse

import httpx

from wpi.config import settings
from wpi.evidence.models import CwvCheck, Device, EvidenceItem

CRUX = "https://chromeuxreport.googleapis.com/v1/records:queryRecord"
FORM_FACTORS = {"mobile": "PHONE", "desktop": "DESKTOP"}
# CrUX metric names -> our short names
METRICS = {
    "largest_contentful_paint": "lcp",
    "interaction_to_next_paint": "inp",
    "cumulative_layout_shift": "cls",
}


async def query_crux(target: dict, device: Device) -> dict | None:
    body = {
        **target, "formFactor": FORM_FACTORS[device], "metrics": list(METRICS)}
    # the key goes in a header, so error messages (which quote the URL) never contain it
    headers = {"X-Goog-Api-Key": settings.psi_api_key}
    async with httpx.AsyncClient(timeout=10) as client:
        res = await client.post(CRUX, headers=headers, json=body)
    # 404 is CrUX's answer for "not enough real-user traffic", not a failure
    if res.status_code == 404:
        return None
    res.raise_for_status()
    return res.json()


async def fetch_cwv(url: str, device: Device) -> tuple[str, dict | None]:
    record = await query_crux({"url": url}, device)
    if record:
        return "url", record
    record = await query_crux({"origin": origin(url)}, device)
    return ("origin", record) if record else ("none", None)


def origin(url: str) -> str:
    parts = urlparse(url)
    # CrUX keeps origins lowercase: Example.com would find no record
    return f"{parts.scheme}://{parts.netloc}".lower()


async def field_cwv(url: str, level: Literal["url", "origin"],
                    device: Device) -> list[EvidenceItem]:
    target = {"url": url} if level == "url" else {"origin": origin(url)}
    record = await query_crux(target, device)
    found = {i.id.removeprefix("crux."): i.data for i in cwv_items(record, level)} if record else {}
    items = []
    # one item per metric even without data, so "no real-user data" is a fact to point at
    for name in METRICS.values():
        data = found.get(name) or {
            "p75": None, "rating": None, "level": level,
            # 404: no record at this level; a record can still lack a metric (e.g. INP)
            "no_data": "no record" if record is None else "metric missing"}
        # level and device in the id: the gate's crux.lcp is another fact
        items.append(EvidenceItem(id=f"crux.{level}.{device}.{name}", source="crux",
                                  kind="metric", data=data))
    return items


# 75th-percentile limits: up to GOOD is good, above POOR is poor
GOOD = {"lcp": 2500, "inp": 200, "cls": 0.1}
POOR = {"lcp": 4000, "inp": 500, "cls": 0.25}
# a CrUX histogram's three bins, in order: they end at the GOOD and the POOR limit
BINS = ("good", "needs-improvement", "poor")


def rating(name: str, p75: float) -> str:
    if p75 <= GOOD[name]:
        return "good"
    return "poor" if p75 > POOR[name] else "needs-improvement"


def cwv_items(record: dict, level: str) -> list[EvidenceItem]:
    metrics = record["record"]["metrics"]
    items = []
    for crux_name, name in METRICS.items():
        if crux_name not in metrics:
            continue
        # CrUX sends CLS p75 as a string ("0.01")
        p75 = float(metrics[crux_name]["percentiles"]["p75"])
        # the share of visits in each bin: how many users the p75 speaks for
        shares = {bin_name: b["density"] for bin_name, b in
                  zip(BINS, metrics[crux_name]["histogram"], strict=True)}
        items.append(EvidenceItem(
            id=f"crux.{name}",
            source="crux", kind="metric",
            data={"p75": p75, "rating": rating(name, p75), "level": level, "shares": shares}))
    return items


def judge(level: str, record: dict | None) -> CwvCheck:
    if record is None:
        return CwvCheck(level="none", outcome="unknown")
    items = cwv_items(record, level)
    failing = [i.id.removeprefix("crux.")
               for i in items if i.data["rating"] != "good"]
    has_core = {"crux.lcp", "crux.cls"} <= {i.id for i in items}
    if failing:
        outcome = "fail"
    elif level == "url" and has_core:
        outcome = "pass"
    else:
        # site-level data alone never passes a page: a fast site can still have a slow page
        outcome = "unknown"
    return CwvCheck(level=level, outcome=outcome, failing=failing, items=items)
