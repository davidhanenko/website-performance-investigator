import asyncio
from urllib.parse import urlparse

import typer

from wpi.evidence.psi import fetch_psi
from wpi.evidence.psi_extract import build_bundle
from wpi.runs import create_run_dir, create_run_file

app = typer.Typer()

DEVICES = ["mobile", "desktop"]


async def fetch_all(url: str) -> list[dict]:
    return await asyncio.gather(*(fetch_psi(url, device) for device in DEVICES))


@app.callback()
def main() -> None:
    """WPI-AI: website performance investigator."""


@app.command()
def evidence(url: str) -> None:
    """Collect performance evidence for a URL."""

    reports = asyncio.run(fetch_all(url))
    run_dir = create_run_dir(urlparse(url).hostname)

    for device, report in zip(DEVICES, reports, strict=True):
        create_run_file(run_dir, f"psi-{device}.json", report)
        bundle = build_bundle(report, device)
        create_run_file(run_dir, f"bundle-{device}.json", bundle.model_dump())
        typer.echo(bundle.model_dump_json(indent=2))
