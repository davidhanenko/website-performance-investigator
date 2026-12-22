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


Area = Literal["performance", "caching", "images and media", "javascript", "network",
               "page structure and accessibility", "seo", "best practices", "agent readiness"]


class OverviewItem(BaseModel):
    # one problem PageSpeed found: code adds the scores, the screenshot and the full audit list
    area: Area
    title: str = Field(description="The problem in a few words")
    observed: str = Field(
        description="What PageSpeed found, with its numbers, files and elements")
    impact: str = Field(description="Why it matters for visitors, speed or search, one sentence")
    fix: str = Field(description="What to change, concretely")
    priority: Literal["high", "medium", "low"]
    audit_ids: list[str] = Field(description="Ids of the audits this rests on, at least one")


class Overview(BaseModel):
    summary: str = Field(
        description="First impression of the page in 2-4 sentences: what it is, what works, "
                    "what to fix first")
    items: list[OverviewItem] = Field(
        description="Every problem worth fixing, most important first")
