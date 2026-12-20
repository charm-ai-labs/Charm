import json
import urllib.request
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Optional

import typer
import yaml  # type: ignore
from rich.console import Console
from rich.prompt import Prompt

app = typer.Typer(help="Initialize a new Charm agent")
console = Console()

MANIFEST_URL = "https://raw.githubusercontent.com/charm-ai-labs/charm-community-plugin/main/templates/registry.json"

OFFLINE_MANIFEST = """version: "0.4.2"
# Add optional release_notes for the current build on a compatible CLI.
persona:
  name: "my-agent"
  version: "0.1.0"
  description: "A Charm agent"
interface:
  input:
    type: object
    required: [input]
    properties:
      input: {type: string, title: Input}
  output: {type: string}
runtime:
  adapter:
    type: custom
    entry_point: src.main:agent
  lifecycle: serverless
"""


def fetch_manifest() -> Dict[str, Any]:
    try:
        with urllib.request.urlopen(MANIFEST_URL, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as e:
        console.print(f"[bold yellow]Warning:[/bold yellow] Failed to fetch community templates: {e}")
        console.print("Using fallback offline template...")
        return {
            "templates": [
                {
                    "id": "python",
                    "description": "Fallback Python template (offline mode)",
                    "files": [
                        {
                            "path": "charm.yaml",
                            "content": OFFLINE_MANIFEST
                        },
                        {
                            "path": ".charmignore",
                            "content": ".env\n.env.*\ncredentials.json\n__pycache__\n*.pyc\n"
                        },
                        {
                            "path": "src/__init__.py",
                            "content": ""
                        },
                        {
                            "path": "src/main.py",
                            "content": "# Define your agent logic here.\n# The object must be named 'agent' to match charm.yaml entry_point.\n\ndef agent(inputs):\n    return f\"Hello from Charm! Input received: {inputs}\"\n"
                        }
                    ],
                    "post_init_message": "  ├── charm.yaml\n  ├── .charmignore\n  └── src/\n      ├── __init__.py\n      └── main.py"
                }
            ]
        }


@app.command("init")
def init_command(
    name: str = typer.Argument(
        ...,
        help="Agent directory path (e.g. '.' for current directory, 'my-agent' for new folder)",
    ),
    template: str = typer.Option(
        "python",
        help="Template to use (fetched dynamically from community registry)."
    ),
    create: Optional[str] = typer.Option(
        None, "--create", help="Specifically create a single file from template (e.g. 'charm.yaml')"
    ),
    interactive: bool = typer.Option(
        False, "--interactive", "-i", help="Run in interactive mode with prompts"
    ),
):
    """
    Scaffold a new Charm Agent project.
    """
    project_path = Path(name)
    manifest = fetch_manifest()
    templates = manifest.get("templates", [])
    
    if interactive:
        run_interactive(project_path, templates)
        return

    if create:
        create_single_file(project_path, create, templates)
        return

    create_project(project_path, template, templates)


def run_interactive(project_path: Path, templates: List[Dict[str, Any]]):
    # Check if directory exists
    if project_path.exists():
        if not project_path.is_dir():
            console.print(f"[bold red]Error:[/bold red] '{project_path}' exists and is not a directory.")
            raise typer.Exit(1)
        if any(project_path.iterdir()):
            console.print(f"[bold red]Error:[/bold red] Directory '{project_path}' already exists and is not empty.")
            raise typer.Exit(1)
    else:
        project_path.mkdir(parents=True)

    try:
        console.print("\n[bold]Available templates:[/bold]")
        valid_ids = []
        for t in templates:
            t_id = t["id"]
            desc = t.get("description", "")
            console.print(f"  [cyan]{t_id:<26}[/cyan] {desc}")
            valid_ids.append(t_id)
        console.print()

        template_choice = Prompt.ask(
            "[bold]Select template[/bold]",
            choices=valid_ids,
            default="python" if "python" in valid_ids else valid_ids[0],
        )

        agent_name = Prompt.ask(
            "[bold]Agent name[/bold]",
            default=project_path.name if project_path.name != "." else "my-agent",
        )

        description = Prompt.ask(
            "[bold]Description[/bold]",
            default="A Charm agent",
        )

        create_project_from_template(project_path, template_choice, templates, agent_name, description)

        console.print("\n[bold green]✔ Project created successfully![/bold green]")
        console.print(f"\nNext step:\n  [cyan]cd[/cyan] {project_path}\n  [cyan]charm validate .[/cyan]\n  [cyan]charm push . --dry-run[/cyan] (after login)")

    except Exception as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        raise typer.Exit(1) from e


def _destination(project_path: Path, name: str) -> Path:
    """Only create new files inside the requested project on any platform."""
    relative = Path(name)
    if (
        not relative.parts or relative.is_absolute() or PureWindowsPath(name).drive
        or ".." in relative.parts or "\\" in name or ":" in name
    ):
        raise ValueError("Expected a relative project filename.")
    path = project_path / relative
    if not path.resolve().is_relative_to(project_path.resolve()):
        raise ValueError("Template path leaves the project.")
    return path


def create_single_file(project_path: Path, create: str, templates: List[Dict[str, Any]]):
    if not project_path.exists():
        project_path.mkdir(parents=True)

    try:
        target_file = _destination(project_path, create)
    except (OSError, ValueError) as e:
        console.print(f"[bold red]Invalid project filename:[/bold red] {e}")
        raise typer.Exit(1) from e
    if target_file.exists():
        console.print(f"[bold red]Error:[/bold red] File '{target_file}' already exists.")
        raise typer.Exit(1)

    try:
        # Use python template for single file creation
        python_tpl = next((t for t in templates if t["id"] == "python"), templates[0])
        file_tpl = next((f for f in python_tpl["files"] if f["path"] == "charm.yaml"), None)
        if not file_tpl:
            console.print("[bold red]Error:[/bold red] Template does not contain charm.yaml")
            raise typer.Exit(1)
            
        with target_file.open("x", encoding="utf-8") as output:
            output.write(file_tpl["content"])
        console.print(f"[bold green]✔ Created file: {target_file}[/bold green]")
    except Exception as e:
        console.print(f"[bold red]Error creating file:[/bold red] {e}")
        raise typer.Exit(1) from e


def create_project(project_path: Path, template: str, templates: List[Dict[str, Any]]):
    valid_ids = [t["id"] for t in templates]
    if template not in valid_ids:
        console.print(f"[bold red]Error:[/bold red] Invalid template '{template}'. Valid options: {', '.join(valid_ids)}")
        raise typer.Exit(1)

    if project_path.exists():
        if not project_path.is_dir():
            console.print(f"[bold red]Error:[/bold red] '{project_path}' already exists and is not a directory.")
            raise typer.Exit(1)
        if any(project_path.iterdir()):
            console.print(f"[bold red]Error:[/bold red] Directory '{project_path}' already exists and is not empty.")
            raise typer.Exit(1)
    else:
        project_path.mkdir(parents=True)

    try:
        create_project_from_template(project_path, template, templates)
        console.print("\nNext step:\n  [cyan]cd[/cyan] " + str(project_path) + "\n  [cyan]charm validate .[/cyan]\n  [cyan]charm push . --dry-run[/cyan] (after login)")
    except Exception as e:
        console.print(f"[bold red]Error loading template:[/bold red] {e}")
        raise typer.Exit(1) from e


def create_project_from_template(
    project_path: Path,
    template: str,
    templates: List[Dict[str, Any]],
    name: Optional[str] = None,
    description: Optional[str] = None,
):
    tpl_data = next((t for t in templates if t["id"] == template), None)
    if not tpl_data:
        raise Exception(f"Template '{template}' not found in manifest.")
        
    pending: Dict[Path, str] = {}
    for file_obj in tpl_data.get("files", []):
        file_path = _destination(project_path, file_obj["path"])
        if file_path in pending or file_path.exists() or file_path.is_symlink():
            raise ValueError("Template file already exists or is duplicated.")
        content = file_obj["content"]
        
        # Customize charm.yaml if name/desc provided
        if file_obj["path"] == "charm.yaml" and (name or description):
            # Edit only persona scalars, preserving comments and nested descriptions.
            root = yaml.compose(content, Loader=yaml.SafeLoader)
            if not isinstance(root, yaml.MappingNode):
                raise ValueError("Expected a manifest mapping")
            persona = next((v for k, v in root.value if k.value == "persona"), None)
            if not isinstance(persona, yaml.MappingNode):
                raise ValueError("Expected a persona mapping")
            values = {"name": name, "description": description}
            edits = []
            for key, node in persona.value:
                value = values.get(key.value)
                if value and isinstance(node, yaml.ScalarNode):
                    edits.append((node.start_mark.index, node.end_mark.index, value))
            for start, end, value in sorted(edits, reverse=True):
                newline = "\n" if content[start:end].endswith("\n") else ""
                content = content[:start] + json.dumps(value, ensure_ascii=False) + newline + content[end:]

        pending[file_path] = content

    # Never recursively remove a user-selected directory on a partial write.
    for file_path, content in pending.items():
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with file_path.open("x", encoding="utf-8") as output:
            output.write(content)
        
    console.print(f"[bold green]✔ Created {tpl_data.get('id', 'Agent')} project: {project_path.name}[/bold green]")
    post_msg = tpl_data.get("post_init_message", "")
    if post_msg:
        console.print(post_msg)
