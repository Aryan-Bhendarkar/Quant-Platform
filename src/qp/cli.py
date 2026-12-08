"""Command-line entry point (`qp`). Commands are added by ticket P1-10."""

import typer

from qp import __version__

app = typer.Typer(help="Quant platform command-line tool.", no_args_is_help=True)


@app.callback()
def main() -> None:
    """Quant platform command-line tool."""


@app.command()
def status() -> None:
    """Print the installed version (placeholder until P1-10)."""
    typer.echo(f"qp {__version__}")


if __name__ == "__main__":
    app()
