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
    # one failing metric, culprit first: code adds the numbers, frames and ids around it
    metric: Metric
    headline: str = Field(
        description="The answer in a few plain words: what goes wrong and what causes it")
    label: Literal["observed", "suspected", "unknown"] = Field(
        description="How sure the cause is")
    label_why: str = Field(
        description="Why this label, a few words: what showed the cause and what hasn't tested it")
    seen: str = Field(
        description="What this run measured or saw, one or two sentences of facts with numbers")
    cause: str = Field(
        description="The most likely cause in plain words, even when only suspected; "
                    "for unknown, what is missing")
    where: str = Field(
        description="The page section in plain words; empty if no element is involved")
    fix: str = Field(
        description="What to change or check first; empty if the evidence points to nothing")
    confirm: str = Field(
        description="The test or check that would confirm the cause; empty if a test already did")
    ruled_out: list[str] = Field(
        description="What the tests showed is not the cause, a few words each")
    evidence_ids: list[str] = Field(
        description="Ids this answer rests on, at least one")


class TestNote(BaseModel):
    id: str = Field(description="The test's id, exp.N")
    showed: str = Field(description="What the test showed, a few words")


class Report(BaseModel):
    outcome: Literal["explained", "partly explained", "inconclusive"]
    summary: str = Field(
        description="One sentence per failing metric: its cause, or that it is unknown")
    answers: list[Answer] = Field(
        description="One per failing metric, the clearest answer first")
    tests: list[TestNote] = Field(description="One per test (exp.*); empty if none ran")
    caveats: list[str] = Field(
        description="What limits the whole run, at most 3, one sentence each")
