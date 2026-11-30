#!/usr/bin/env python3
"""Scenario files and reply checks for the live Telegram regression runner (D230);
dev only, never imported by `src/`.

A scenario is a YAML file: ``name`` and a list of ``steps``. Each step has exactly one of ``send`` (a photo
path, resolved against the scenario file's folder), ``text`` or ``press`` (a button label), and optionally
``as_file`` (send only), ``expect`` and ``reject`` (lists of substrings matched case-insensitively against the
step's replies), ``wait`` and ``idle`` (seconds). The Telegram driver is the sibling ``e2e_telegram.py``.

Usage: ``uv run scripts/regress_telegram.py [--reset] [--report-dir DIR] SCENARIO...``. It is run as a
script, so its folder is on ``sys.path`` for the ``e2e_telegram`` import. Exit 0 when every step passes, 1
when a step or the reset fails, 2 on a setup error (bad scenario file, credentials, session).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import e2e_telegram
import yaml

from invoicebot.rules.messages_es import RESET_DONE

MAX_SCENARIO_BYTES = 64 * 1024
ACTION_KEYS = ("send", "text", "press")
OPTIONAL_KEYS = ("as_file", "expect", "reject", "wait", "idle")
NO_REPLY = "no reply"
RESET_TEXT = "/reiniciar BORRAR"
RESET_WAIT_S = 300.0
RESET_IDLE_S = 60.0
RESET_FAILURE = "reset not confirmed"
RESET_DONE_PREFIX = RESET_DONE.split("{", 1)[0]
DEFAULT_REPORT_DIR = Path.home() / ".local" / "state" / "invoicebot-e2e" / "regress"
REPORT_DIR_MODE = 0o700
REPORT_FILE_MODE = 0o600
EXIT_FAILED = 1
EXIT_SETUP = 2

Perform = Callable[[e2e_telegram.Action], Awaitable[list[str] | None]]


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


@dataclass(frozen=True)
class StepResult:
    """The outcome of one step: what the bot replied and why it failed, if it did."""

    scenario: str
    number: int
    step: Step
    replies: tuple[str, ...]
    failures: tuple[str, ...]


async def run_reset(perform: Perform) -> list[str]:
    """Send the reset command; return the failures, empty once a reply starts with the reset-done prefix."""
    action = e2e_telegram.Action("text", RESET_TEXT, wait=RESET_WAIT_S, idle=RESET_IDLE_S)
    replies = await perform(action) or []
    if any(reply.lstrip().startswith(RESET_DONE_PREFIX) for reply in replies):
        return []
    return [RESET_FAILURE]


async def _run_scenario(perform: Perform, scenario: Scenario) -> list[StepResult]:
    results: list[StepResult] = []
    for number, step in enumerate(scenario.steps, 1):
        replies = await perform(step.action)
        failures = check(step, replies)
        results.append(StepResult(scenario.name, number, step, tuple(replies or ()), tuple(failures)))
        if failures:
            break
    return results


async def run_scenarios(perform: Perform, scenarios: Sequence[Scenario]) -> list[StepResult]:
    """Run every scenario in order; a scenario stops at its first failing step, the next one still runs."""
    results: list[StepResult] = []
    for scenario in scenarios:
        results += await _run_scenario(perform, scenario)
    return results


def _format_result(result: StepResult) -> list[str]:
    verdict = "FAIL" if result.failures else "PASS"
    lines = [f"### {result.number}. {verdict}: {result.step.action.kind} `{result.step.action.value}`", ""]
    lines += [f"- {failure}" for failure in result.failures]
    lines += ["", "```", *result.replies, "```", ""]
    return lines


def format_report(results: Sequence[StepResult], reset_failures: Sequence[str] | None) -> str:
    """Render the run as Markdown: a reset section when ``--reset`` ran, then a section per scenario."""
    lines = ["# Regression run", ""]
    if reset_failures is not None:
        lines += ["## Reset", "", "FAIL: " + ", ".join(reset_failures) if reset_failures else "PASS", ""]
    current = None
    for result in results:
        if result.scenario != current:
            current = result.scenario
            lines += [f"## {current}", ""]
        lines += _format_result(result)
    return "\n".join(lines)


def _step_line(result: StepResult) -> str:
    label = f"{result.scenario}#{result.number}"
    if result.failures:
        return f"FAIL {label}: {'; '.join(result.failures)}"
    return f"PASS {label}"


def write_report(report_dir: Path, text: str, now: datetime) -> Path:
    """Write ``text`` to a new ``<UTC timestamp>.md`` (mode 0600) in ``report_dir`` (created, mode 0700)."""
    report_dir.mkdir(parents=True, exist_ok=True)
    report_dir.chmod(REPORT_DIR_MODE)
    path = report_dir / f"{now.astimezone(UTC):%Y%m%dT%H%M%SZ}.md"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, REPORT_FILE_MODE)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


async def _run(scenarios: Sequence[Scenario], reset: bool) -> tuple[list[StepResult], list[str] | None]:
    credentials = e2e_telegram.load_credentials(e2e_telegram.read_document())
    async with e2e_telegram.connect(credentials) as client:

        async def perform(action: e2e_telegram.Action) -> list[str] | None:
            return await e2e_telegram.perform(client, credentials.bot, action)

        reset_failures = await run_reset(perform) if reset else None
        if reset_failures:
            return [], reset_failures
        return await run_scenarios(perform, scenarios), reset_failures


def _read_scenarios(paths: Sequence[Path]) -> list[Scenario] | None:
    scenarios = []
    for path in paths:
        try:
            scenarios.append(read_scenario(path))
        except (ValueError, OSError, yaml.YAMLError) as err:
            print(f"error: {path}: {err}", file=sys.stderr)
            return None
    return scenarios


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run live Telegram regression scenarios (D230).")
    parser.add_argument("--reset", action="store_true", help="send /reiniciar BORRAR first")
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
    parser.add_argument("scenarios", nargs="+", type=Path, metavar="SCENARIO")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the scenarios, print a line per step, write the report; return the exit code."""
    args = _parser().parse_args(argv)
    scenarios = _read_scenarios(args.scenarios)
    if scenarios is None:
        return EXIT_SETUP
    try:
        results, reset_failures = asyncio.run(_run(scenarios, args.reset))
    except (OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_SETUP
    for result in results:
        print(_step_line(result))
    report = write_report(args.report_dir, format_report(results, reset_failures), datetime.now(UTC))
    print(f"report: {report}")
    failed = bool(reset_failures) or any(result.failures for result in results)
    return EXIT_FAILED if failed else 0


if __name__ == "__main__":
    sys.exit(main())
