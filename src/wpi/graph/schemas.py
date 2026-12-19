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


class Answer(BaseModel):
    # one failing metric: code adds the numbers table, what was run and the frames around it
    metric: Metric
    issue: str = Field(
        description="What goes wrong and where on the page, one or two sentences with numbers")
    cause: str = Field(
        description="The most likely cause in plain words, even when only suspected; "
                    "for unknown, what is missing")
    label: Literal["observed", "suspected", "unknown"] = Field(
        description="How sure the cause is")
    fix: str = Field(
        description="What to change; empty if the evidence points to nothing")
    evidence_ids: list[str] = Field(
        description="Ids this answer rests on, at least one")


class Report(BaseModel):
    answers: list[Answer] = Field(
        description="One per failing metric, the clearest answer first")
