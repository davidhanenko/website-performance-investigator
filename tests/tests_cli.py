from typer.testing import CliRunner

from wpi.cli import app

runner = CliRunner()


def test_help_lists_evidence() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "evidence" in result.output
