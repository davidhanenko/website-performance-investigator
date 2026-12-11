from typing import Literal

from pydantic import BaseModel, Field

Metric = Literal["lcp", "inp", "cls", "fcp", "ttfb", "tbt", "si"]


class MetricFinding(BaseModel):
    metric: Metric
    failing_in: list[Literal["field", "lab"]] = Field(
        description="Where the metric fails")
    explained: Literal["yes", "partly", "no"] = Field(
        description="Does the trace explain the failure?")
    work: str = Field(
        description="The browser work behind it, one sentence; empty if unknown")
    label: Literal["observed", "suspected", "unknown"]
    evidence_ids: list[str] = Field(
        description="Ids of the evidence items this finding rests on")
    missing: list[str] = Field(
        description="Evidence that would confirm or rule this out")


class Comparison(BaseModel):
    findings: list[MetricFinding] = Field(
        description="One per failing metric; empty if none fail")

