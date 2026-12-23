"""Drift tests for the documentation diagrams, command list and links (D161)."""

from __future__ import annotations

import argparse
import re
import typing
from pathlib import Path

import pytest
import yaml

from invoicebot import modules, states
from invoicebot.cli import _parser
from invoicebot.config.models import Sink

ROOT = Path(__file__).resolve().parents[2]
ARCHITECTURE = ROOT / "docs" / "architecture.md"
PLATFORM_MAP = ROOT / "docs" / "platform-map.md"
EXAMPLE_CONFIG = ROOT / "config" / "example.yaml"
_MERMAID_OPEN = "```mermaid"
_FENCE = "```"
_EXCLUDED_PACKAGES = frozenset({"events"})
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_DOC_LINKS = ("README.md", "docs/architecture.md", "docs/platform-map.md", "deploy/README.md")


def _mermaid_blocks(text: str) -> list[str]:
    """Return the body of each ``mermaid`` fenced block in ``text``."""
    blocks: list[str] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        if lines[index].strip() == _MERMAID_OPEN:
            body: list[str] = []
            index += 1
            while index < len(lines) and lines[index].strip() != _FENCE:
                body.append(lines[index])
                index += 1
            blocks.append("\n".join(body))
        index += 1
    return blocks


def _first_block(text: str, marker: str) -> str:
    """Return the first mermaid block whose body starts with ``marker``."""
    for body in _mermaid_blocks(text):
        if body.strip().startswith(marker):
            return body
    raise AssertionError(f"no mermaid block starts with {marker}")


def _names_whole_word(text: str, names: list[str]) -> list[str]:
    """Return the names missing from ``text`` as a whole word."""
    return [name for name in names if re.search(rf"\b{re.escape(name)}\b", text) is None]


def _table_cell_names_missing(text: str, names: list[str]) -> list[str]:
    """Return the names not present as a backticked table cell in ``text``."""
    return [name for name in names if re.search(rf"\|\s*`{re.escape(name)}`\s*\|", text) is None]


def _has_node(body: str, name: str) -> bool:
    """True when ``body`` defines a node with id ``name``, not just a label that mentions it."""
    return re.search(rf"^\s*{re.escape(name)}\s*[\[(]", body, re.MULTILINE) is not None


def _state_names() -> list[str]:
    """Return the module-level state constants, whose value equals their name."""
    return sorted(value for name, value in vars(states).items() if isinstance(value, str) and value == name)


def _package_names() -> list[str]:
    """Return the packages under ``src/invoicebot`` the component diagram must name."""
    package_root = ROOT / "src" / "invoicebot"
    return sorted(
        path.name
        for path in package_root.iterdir()
        if path.is_dir()
        and path.name != "__pycache__"
        and path.name not in _EXCLUDED_PACKAGES
        and (path / "__init__.py").is_file()
    )


def _subcommands() -> list[str]:
    """Return the subcommand names of the ``invoicebot`` parser."""
    for action in _parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            return sorted(action.choices)
    raise AssertionError("invoicebot has no subcommands")


def test_state_diagram_names_every_state() -> None:
    """D161 the state diagram names every state in ``invoicebot.states``."""
    body = _first_block(ARCHITECTURE.read_text(encoding="utf-8"), "stateDiagram-v2")
    names = _state_names()

    assert names, "no state constants found in invoicebot.states"
    missing = _names_whole_word(body, names)
    assert not missing, f"states missing from the diagram: {missing}"


def test_component_diagram_names_every_package() -> None:
    """D161 the component diagram names every package under ``src/invoicebot``."""
    body = _first_block(ARCHITECTURE.read_text(encoding="utf-8"), "flowchart")
    names = _package_names()

    assert names, "no packages found under src/invoicebot"
    missing = [name for name in names if not _has_node(body, name)]
    assert not missing, f"packages without a node in the diagram: {missing}"


def test_readme_lists_every_cli_command() -> None:
    """D161 the README names every ``invoicebot`` subcommand."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    names = _subcommands()

    assert names, "invoicebot has no subcommands"
    missing = [name for name in names if f"invoicebot {name}" not in text]
    assert not missing, f"commands missing from README.md: {missing}"


def _flow_keys() -> list[str]:
    """Return the flow keys under ``flows:`` in the example config."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    return sorted(data["flows"])


def _sink_kinds() -> list[str]:
    """Return the ``kind`` literals of the sink discriminated union."""
    annotated = typing.get_args(Sink.__value__)[0]
    kinds: list[str] = []
    for model in typing.get_args(annotated):
        kinds.extend(typing.get_args(model.model_fields["kind"].annotation))
    return sorted(kinds)


def test_platform_map_names_every_module() -> None:
    """D161 the platform map names every module in ``invoicebot.modules.AVAILABLE``."""
    text = PLATFORM_MAP.read_text(encoding="utf-8")
    names = sorted(modules.AVAILABLE)

    assert names, "invoicebot.modules.AVAILABLE is empty"
    missing = _table_cell_names_missing(text, names)
    assert not missing, f"modules missing from platform-map.md: {missing}"


def test_platform_map_names_every_flow() -> None:
    """D161 the platform map names every flow key under ``flows:`` in ``config/example.yaml``."""
    text = PLATFORM_MAP.read_text(encoding="utf-8")
    names = _flow_keys()

    assert names, "config/example.yaml has no flows"
    missing = _table_cell_names_missing(text, names)
    assert not missing, f"flows missing from platform-map.md: {missing}"


def test_platform_map_states_every_flows_required_docs() -> None:
    """D161 each flow's row in the platform map states the ``required_docs`` of ``config/example.yaml``."""
    rows = [line for line in PLATFORM_MAP.read_text(encoding="utf-8").splitlines() if line.startswith("|")]
    flows = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))["flows"]

    wrong = [
        key
        for key, flow in flows.items()
        if not any(
            f"`{key}`" in row and f"`required_docs: [{', '.join(flow['required_docs'])}]`" in row
            for row in rows
        )
    ]
    assert not wrong, f"required_docs stale in platform-map.md: {wrong}"


def test_platform_map_names_every_sink_kind() -> None:
    """D161 the platform map names every sink kind of the sink discriminated union."""
    text = PLATFORM_MAP.read_text(encoding="utf-8")
    names = _sink_kinds()

    assert names, "no sink kinds found in invoicebot.config.models.Sink"
    missing = _table_cell_names_missing(text, names)
    assert not missing, f"sink kinds missing from platform-map.md: {missing}"


@pytest.mark.parametrize("doc", _DOC_LINKS)
def test_doc_links_resolve(doc: str) -> None:
    """D161 every relative markdown link in the docs points at a file on disk."""
    path = ROOT / doc
    text = path.read_text(encoding="utf-8")
    broken = []
    for target in _LINK.findall(text):
        if target.startswith("#") or _SCHEME.match(target):
            continue
        relative = target.split("#", 1)[0]
        if relative and not (path.parent / relative).exists():
            broken.append(target)
    assert not broken, f"{doc}: broken links {broken}"
