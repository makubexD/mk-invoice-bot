#!/usr/bin/env python3
"""List what the repo's SOL site file holds that a live config folder lacks (spec 03 §15).

Usage: ``check_config_drift.py <path/to/config.yaml>``. Compares ``config/sunat_sol.yaml`` with the
file beside that ``config.yaml``. The store and portal cards are not in this repo (they live in the
ops repo, D258), so they are not compared.
Read-only: live files may hold the owner's edits, so nothing is copied. It prints file and
key names from the repo, never a value. Prints ``ok`` and exits 0, else exits 1.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"
_PATTERNS = ("sunat_sol.yaml",)


def _read_mapping(path: Path) -> dict[Any, Any]:
    """Return the file's mapping, empty when it holds something else.

    Raises:
        OSError: the file cannot be read.
        Exception: whatever PyYAML raises; a bad tagged scalar gives a plain ``ValueError``.
    """
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return document if isinstance(document, dict) else {}


def _missing_keys(repo: dict[Any, Any], live: dict[Any, Any], prefix: str = "") -> Iterator[str]:
    """Yield the dotted path of each key of ``repo`` that ``live`` lacks, the topmost one only."""
    # shortcut: the entries of a list are not compared; they have no names to match them by.
    for key, value in repo.items():
        if key not in live:
            yield f"{prefix}{key}"
        elif isinstance(value, dict):
            nested = live[key] if isinstance(live[key], dict) else {}
            yield from _missing_keys(value, nested, f"{prefix}{key}.")


def _drift(live_dir: Path) -> Iterator[str]:
    """Yield one line for each repo file or key that ``live_dir`` lacks, or file it cannot read."""
    for source in (path for pattern in _PATTERNS for path in sorted(REPO_CONFIG.glob(pattern))):
        name = source.relative_to(REPO_CONFIG).as_posix()
        target = live_dir / name
        if not target.exists():
            yield f"{name}: file missing"
            continue
        try:
            live = _read_mapping(target)
        except Exception as exc:
            # Privacy boundary: PyYAML raises more than YAMLError, and its messages quote the
            # file, so whatever it is, only the class is printed.
            yield f"{name}: cannot be read ({type(exc).__name__})"
            continue
        for key in _missing_keys(_read_mapping(source), live):
            yield f"{name}: {key}"


def main(argv: list[str] | None = None) -> int:
    """Print the drift of the live folder; return 0 when there is none, else 1."""
    parser = argparse.ArgumentParser(description="List the repo config a live folder lacks.")
    parser.add_argument("config", type=Path, help="the live config.yaml")
    config: Path = parser.parse_args(argv).config
    if not config.is_file():
        print(f"error: {config} is not a file", file=sys.stderr)
        return 1
    lines = list(_drift(config.parent))
    print("\n".join(lines) or "ok")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
