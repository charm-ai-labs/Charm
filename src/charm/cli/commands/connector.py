"""Offline connector authoring and explicit operator installation."""

import json
from pathlib import Path
from typing import Annotated, Optional

import typer
import yaml

from charm.connectors import load_connector, load_registry

app = typer.Typer(no_args_is_help=True)


@app.command("validate")
def validate(source: Path):
    """Validate a connector without network access, execution or credential access."""
    try:
        connector = load_connector(source)
    except (ValueError, OSError):
        typer.echo("Invalid connector. Check the schema, public origins and tool definitions.", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps({**connector.public(), "tools": len(connector.tools)}))


@app.command("list")
def list_connectors(directory: Annotated[Optional[Path], typer.Option("--directory")] = None):
    """List built-ins and optionally an explicit operator connector directory."""
    try:
        registry = load_registry(directory)
    except (ValueError, OSError):
        typer.echo("Invalid installed connector directory.", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps([connector.public() for connector in registry.connectors.values()]))


@app.command("install")
def install(source: Path, directory: Annotated[Path, typer.Option("--directory")]):
    """Copy an operator-reviewed connector locally; never modify hosted deployments."""
    try:
        connector = load_connector(source)
        directory.mkdir(parents=True, exist_ok=True)
        registry = load_registry(directory)
        if connector.id in registry.connectors:
            raise ValueError("Conflicting connector ID.")
        target = directory / (connector.id + ".json")
        with target.open("xb") as stream:
            stream.write((json.dumps(connector.definition, indent=2) + "\n").encode())
    except (ValueError, OSError):
        typer.echo("Installation refused. Validate the file and use an explicit directory without conflicting IDs.", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Installed {connector.id}@{connector.version}. Configure the broker App and restart the platform to activate it.")


@app.command("nango-template")
def nango_template(source: Path):
    """Export an optional provider template for separate operator review/deployment."""
    try:
        connector = load_connector(source)
        oauth = connector.definition["oauth"]
        template = oauth.get("template")
        if not template:
            typer.echo("Use the existing Nango provider: " + oauth["provider"])
            return
        defaults = {"display_name": connector.display_name,
                    "authorization_params": {"response_type": "code"},
                    "token_params": {"grant_type": "authorization_code"},
                    "refresh_params": {"grant_type": "refresh_token"}}
        typer.echo(yaml.safe_dump({oauth["provider"]: {**defaults, **template}}, sort_keys=False))
    except (ValueError, OSError):
        typer.echo("Invalid connector provider template.", err=True)
        raise typer.Exit(1) from None
