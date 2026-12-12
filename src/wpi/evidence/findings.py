from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from wpi.evidence.models import Device, EvidenceItem
from wpi.runs import append_jsonl


class Finding(BaseModel):
    claim: str
    label: Literal["observed", "suspected", "unknown"]
    evidence_ids: list[str]
    # what the cited tests' screenshots showed, e.g. "cookie banner gone"
    on_screen: str | None = None


class Recorded(BaseModel):
    ok: bool
    reason: str | None = None


def get_details(items: list[EvidenceItem], item_id: str) -> EvidenceItem | None:
    return next((item for item in items if item.id == item_id), None)


def record_finding(run_dir: Path, device: Device, items: list[EvidenceItem],
                   finding: Finding) -> Recorded:
    # a claim may only point at evidence that exists
    unknown = sorted(set(finding.evidence_ids) - {item.id for item in items})
    if unknown:
        return Recorded(ok=False, reason=f"unknown evidence ids: {unknown}")
    append_jsonl(run_dir, f"findings-{device}.jsonl", finding)
    return Recorded(ok=True)
