import re
import tarfile
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from charm.cli.commands import init, push
from charm.contracts.uac import CharmConfig

ROOT = Path(__file__).parents[1]


def test_offline_interactive_manifest_preserves_nested_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(init.urllib.request, "urlopen", Mock(side_effect=OSError("offline")))
    templates = init.fetch_manifest()["templates"]
    template = templates[0]["files"][0]
    template["content"] += 'release_notes: "Keep description: text"\n'
    template["content"] = template["content"].replace(
        "title: Input", 'title: Input, description: "User input"'
    )
    name = 'My "Agent" #1'
    description = r"Keep \1: yes"
    init.create_project_from_template(tmp_path, "python", templates, name, description)
    model = CharmConfig.model_validate(yaml.safe_load((tmp_path / "charm.yaml").read_text()))
    assert model.persona.name == name
    assert model.persona.description == description
    assert model.interface.input["properties"]["input"]["description"] == "User input"
    assert model.release_notes == "Keep description: text"
    assert (tmp_path / "src/main.py").is_file()


def test_first_push_preserves_identity_when_persona_precedes_contract(tmp_path):
    path = tmp_path / "charm.yaml"
    text = init.OFFLINE_MANIFEST.split("\n", 1)[1] + 'version: "0.4.2"\n'
    path.write_text(text)
    obj = yaml.safe_load(text)
    identity = push.ensure_agent_id(path, obj)
    model = CharmConfig.model_validate(yaml.safe_load(path.read_text()))
    assert identity == model.id
    assert push.ensure_agent_id(path, yaml.safe_load(path.read_text())) == identity
    assert model.persona.version == "0.1.0"


def test_unsaved_agent_id_aborts_push(tmp_path, monkeypatch):
    path = tmp_path / "charm.yaml"
    path.write_text(init.OFFLINE_MANIFEST)
    monkeypatch.setattr(Path, "write_text", Mock(side_effect=OSError("read only")))
    with pytest.raises(ValueError, match="top-level Agent ID"):
        push.ensure_agent_id(path, yaml.safe_load(init.OFFLINE_MANIFEST))


def test_exclude_env_variants_and_directory_patterns(tmp_path):
    (tmp_path / ".charmignore").write_text("private/\n")
    (tmp_path / "private").mkdir()
    for name in ("private/data.txt", ".env.dev", "credentials.json", ".gitignore", "charm.yaml"):
        (tmp_path / name).write_text("fixture")
    with tarfile.open(fileobj=BytesIO(push.create_bundle(tmp_path))) as bundle:
        assert set(bundle.getnames()) == {"charm.yaml"}


class UniqueKeyLoader(yaml.SafeLoader):
    """A duplicate YAML field silently overrides an earlier example value."""

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise ValueError(f"Duplicate mapping key near line {node.start_mark.line + 1}")
        return result


def test_documented_duplicate_entry_points_are_rejected():
    with pytest.raises(ValueError, match="Duplicate mapping key"):
        yaml.load("adapter:\n  entry_point: src.main:agent\n  entry_point: ''", Loader=UniqueKeyLoader)


def test_documented_manifest_examples_parse():
    checked = set()
    for path in (ROOT / "docs").rglob("*.mdx"):
        for src in re.findall(r"^```(?:yaml|yml)[^\n]*\n([\s\S]*?)^```", path.read_text(), re.M):
            data = yaml.load(src, Loader=UniqueKeyLoader)
            if isinstance(data, dict) and {"version", "persona", "runtime"} <= data.keys():
                config = CharmConfig.model_validate(data)
                if path.name == "manifest.mdx":
                    assert config.runtime.adapter.entry_point == "src.main:my_crew"
                    assert not config.runtime.adapter.environment_variables.models
                    assert not config.runtime.adapter.environment_variables.tools
                checked.add(path.name)
    assert "manifest.mdx" in checked
    for path in (ROOT / "examples").glob("*/charm.yaml"):
        data = yaml.load(path.read_text(), Loader=UniqueKeyLoader)
        model = CharmConfig.model_validate(data)
        assert model.release_notes and not model.id
        assert "mode" not in data["runtime"]


def test_release_tutorials_do_not_default_to_live_publication():
    for path in (ROOT / "docs").rglob("*.mdx"):
        for commands in re.findall(r"^```(?:bash|sh)\n([\s\S]*?)^```", path.read_text(), re.M):
            assert not re.search(r"^charm push(?: \.)?\s*$", commands, re.M), path


def test_internal_mdx_page_links_resolve():
    docs = ROOT / "docs"
    for page in docs.rglob("*.mdx"):
        for link in re.findall(r"\]\(([^)]+)\)", page.read_text()):
            if not link.startswith(("/", "./", "../")):
                continue
            target = link.split("#", 1)[0].split("?", 1)[0]
            path = docs / target[1:] if target.startswith("/") else page.parent / target
            assert path.exists() or Path(f"{path}.mdx").is_file(), (page, link)


def test_init_checks_all_destinations_before_writing(tmp_path):
    files = [{"path": "charm.yaml", "content": init.OFFLINE_MANIFEST}]
    for bad in ("../other", "C:/other", "charm.yaml", str(tmp_path / "absolute")):
        templates = [{"id": "python", "files": [*files, {"path": bad, "content": ""}]}]
        with pytest.raises(ValueError):
            init.create_project_from_template(tmp_path, "python", templates)
        assert not list(tmp_path.iterdir())


def test_init_failure_preserves_existing_directory(tmp_path, monkeypatch):
    import typer

    def interrupted(*args, **kwargs):
        (tmp_path / "unrelated.txt").write_text("keep")
        raise OSError("interrupted")

    monkeypatch.setattr(init, "create_project_from_template", interrupted)
    with pytest.raises(typer.Exit):
        init.create_project(tmp_path, "python", [{"id": "python"}])
    assert (tmp_path / "unrelated.txt").read_text() == "keep"


def test_packaging_requires_readable_exclusions(tmp_path):
    policy = tmp_path / ".charmignore"
    policy.write_bytes(b"\xff")
    with pytest.raises(UnicodeDecodeError):
        push.create_bundle(tmp_path)
    policy.write_text("omit.txt", encoding="utf-8-sig")
    (tmp_path / "omit.txt").write_text("fixture")
    with tarfile.open(fileobj=BytesIO(push.create_bundle(tmp_path))) as archive:
        assert "omit.txt" not in archive.getnames()
