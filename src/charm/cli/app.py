import json
import logging
import time
from pathlib import Path
from typing import Optional

import typer
from packaging.version import Version

from .. import __version__
from . import state
from .commands import auth, config, connector, init, logs, push, run, validate

# Initialize the main Typer application with help text.
app = typer.Typer(
    name="charm",
    help="Charm CLI - The Universal Agent Runtime Manager",
    add_completion=False,
    no_args_is_help=True,
)

# Register command groups (sub-commands).
app.add_typer(auth.app, name="auth", help="Login, logout, and manage credentials")
app.add_typer(config.app, name="config", help="Manage local configuration")
app.add_typer(connector.app, name="connector", help="Validate and install reviewed OAuth connectors")

# Register top-level commands.
app.command(name="init")(init.init_command)
app.command(name="run")(run.run_command)
app.command(name="validate")(validate.validate_command)
app.command(name="push")(push.push_command)
app.command(name="logs")(logs.logs_command)


def version_callback(value: bool):
    """Callback to display the current CLI version."""
    if value:
        # Check for updates first
        check_for_updates()
        typer.echo(f"Charm CLI Version: {__version__}")
        raise typer.Exit()


def check_for_updates():
    """Silently check PyPI for updates at most once a day."""
    try:
        import httpx
        from rich.console import Console

        current_version_str = __version__
        current_ver = Version(current_version_str)
        cache_file = Path.home() / ".charm" / ".update_check.json"

        if cache_file.exists():
            try:
                data = json.loads(cache_file.read_text())
                if time.time() - data.get("last_check", 0) < 86400:
                    return
            except Exception:
                pass

        # Fast network check (1 second timeout to avoid CLI hanging)
        with httpx.Client(timeout=1.0) as client:
            resp = client.get("https://pypi.org/pypi/charmos/json")
            if resp.status_code == 200:
                latest_version_str = resp.json()["info"]["version"]
                latest_ver = Version(latest_version_str)

                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps({"last_check": time.time()}))

                if latest_ver > current_ver:
                    console = Console()
                    console.print(
                        f"\n[bold yellow]Notice:[/bold yellow] A new version of Charm is available: [bold red]{current_version_str}[/bold red] -> [bold green]{latest_version_str}[/bold green]"
                    )
                    console.print(
                        "Run [bold cyan]uv pip install --upgrade charmos[/bold cyan] to update.\n"
                    )
    except Exception:
        pass


@app.callback()
def main(
    ctx: typer.Context,
    version: Optional[bool] = typer.Option(
        None,
        "--version",
        "-v",
        help="Show the CLI version and exit.",
        callback=version_callback,
    ),
    debug: bool = typer.Option(
        False,
        "--debug",
        help="Enable debug mode with detailed logs and stack traces.",
    ),
):
    """
    Main callback for handling global options like --version and --debug.
    """
    if debug:
        state.DEBUG_MODE = True
        logging.basicConfig(level=logging.DEBUG)

    if ctx.invoked_subcommand != "connector":
        check_for_updates()


if __name__ == "__main__":
    app()
