import typer

app = typer.Typer()


@app.callback()
def main() -> None:
    """WPI-AI: website performance investigator."""


@app.command()
def evidence(url: str) -> None:
    """Collect performance evidence for a URL (stub)."""
    typer.echo(f"evidence: {url}")
