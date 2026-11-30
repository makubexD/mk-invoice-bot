#!/usr/bin/env python3
"""Scenario files and reply checks for the live Telegram regression runner (D230);
dev only, never imported by `src/`.

A scenario is a YAML file: ``name`` and a list of ``steps``. Each step has exactly one of ``send`` (a photo
path, resolved against the scenario file's folder), ``text`` or ``press`` (a button label), and optionally
``as_file`` (send only), ``expect`` and ``reject`` (lists of substrings matched case-insensitively against the
step's replies), ``wait`` and ``idle`` (seconds). The Telegram driver is the sibling ``e2e_telegram.py``.

Usage: ``regress_telegram.py`` is run as a script, so its folder is on ``sys.path`` for that import.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import e2e_telegram
import yaml

MAX_SCENARIO_BYTES = 64 * 1024
ACTION_KEYS = ("send", "text", "press")
OPTIONAL_KEYS = ("as_file", "expect", "reject", "wait", "idle")
NO_REPLY = "no reply"


@dataclass(frozen=True)
class Step:
    """An action plus the substrings its replies must (``expect``) or must not (``reject``) hold."""

    action: e2e_telegram.Action
    expect: tuple[str, ...]
    reject: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    """A named, ordered list of steps."""

    name: str
    steps: tuple[Step, ...]


def _strings(raw: object, label: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(s, str) and s for s in raw):
        raise ValueError(f"{label}: must be a list of non-empty strings")
    return tuple(raw)


def _seconds(raw: object, label: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
        raise ValueError(f"{label}: must be a positive number")
    return float(raw)


def _action_key(step: Mapping[str, object], label: str) -> str:
    found = [key for key in ACTION_KEYS if key in step]
    if len(found) != 1:
        raise ValueError(f"{label}: needs exactly one of {', '.join(ACTION_KEYS)}")
    return found[0]


def _action_value(kind: str, raw: object, base: Path, label: str) -> str:
    if not isinstance(raw, str) or not raw:
        raise ValueError(f'{label}: "{kind}" must be a non-empty string')
    if kind != "send":
        return raw
    path = (base / raw).resolve()
    if not path.is_file():
        raise ValueError(f'{label}: "send" path is not an existing file')
    return str(path)


def _load_step(raw: object, base: Path, number: int) -> Step:
    label = f"step {number}"
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label}: must be a mapping")
    for key in raw:
        if key not in ACTION_KEYS + OPTIONAL_KEYS:
            raise ValueError(f'{label}: unknown key "{key}"')
    kind = _action_key(raw, label)
    as_file = raw.get("as_file", False)
    if not isinstance(as_file, bool):
        raise ValueError(f'{label}: "as_file" must be true or false')
    if as_file and kind != "send":
        raise ValueError(f'{label}: "as_file" only applies to "send"')
    action = e2e_telegram.Action(
        kind=kind,
        value=_action_value(kind, raw[kind], base, label),
        as_file=as_file,
        wait=_seconds(raw.get("wait", e2e_telegram.DEFAULT_WAIT), f'{label}: "wait"'),
        idle=_seconds(raw.get("idle", e2e_telegram.DEFAULT_IDLE), f'{label}: "idle"'),
    )
    return Step(
        action=action,
        expect=_strings(raw.get("expect", []), f'{label}: "expect"'),
        reject=_strings(raw.get("reject", []), f'{label}: "reject"'),
    )


def load_scenario(data: Mapping[str, object], base: Path) -> Scenario:
    """Validate parsed YAML into a `Scenario`; a `send` path is resolved against ``base``.

    Raises:
        ValueError: naming the step number (1-based) and the key at fault, never a value.
    """
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError('scenario: "name" must be a non-empty string')
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError('scenario: "steps" must be a non-empty list')
    return Scenario(name, tuple(_load_step(raw, base, n) for n, raw in enumerate(steps, 1)))


def read_scenario(path: Path) -> Scenario:
    """Read and validate a scenario file (at most 64 KiB).

    Raises:
        ValueError: when the file is too big, is not a mapping or fails validation.
    """
    if path.stat().st_size > MAX_SCENARIO_BYTES:
        raise ValueError(f"scenario file is over {MAX_SCENARIO_BYTES} bytes")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError("scenario: the file must hold a mapping")
    return load_scenario(data, path.parent)


def check(step: Step, replies: Sequence[str] | None) -> list[str]:
    """Return the failures of a step's replies, empty when it passes; matching ignores case."""
    if replies is None:
        return [f'no button "{step.action.value}"']
    if not replies:
        return [NO_REPLY] if step.expect else []
    joined = "\n".join(replies).casefold()
    failures = [f'missing: "{s}"' for s in step.expect if s.casefold() not in joined]
    failures += [f'unexpected: "{s}"' for s in step.reject if s.casefold() in joined]
    return failures
