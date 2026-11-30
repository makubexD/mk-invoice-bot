#!/usr/bin/env python3
"""Scenario files and reply checks for the live Telegram regression runner (D230);
dev only, never imported by `src/`.

A scenario is a YAML file: ``name`` and a list of ``steps``. Each step has exactly one of ``send`` (a photo
path, resolved against the scenario file's folder), ``text`` or ``press`` (a button label), and optionally
``as_file`` (send only), ``expect`` and ``reject`` (lists of substrings matched case-insensitively against the
step's replies), ``wait`` and ``idle`` (seconds), and ``capture`` (a name to a one-group regex; the first
match in the replies, case-sensitive unless the regex says ``(?i)``, is kept for the rest of the scenario and
fills ``{name}`` in a later ``text`` or ``press``). The Telegram driver is the sibling ``e2e_telegram.py``.

Usage: ``uv run python scripts/regress_telegram.py [--reset] [--report-dir DIR] SCENARIO...``. It is run as a
script, so its folder is on ``sys.path`` for the ``e2e_telegram`` import. Exit 0 when every step passes, 1
when a step or the reset fails or the run stops on an error (its report is still written), 2 on a setup
error (bad scenario file, credentials, session).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import stat
import sys
import typing
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import e2e_telegram
import yaml

from invoicebot.rules.messages_es import RESET_DONE

MAX_SCENARIO_BYTES = 64 * 1024
MAX_SEND_BYTES = 20 * 1024 * 1024
SEND_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".pdf", ".xml")
ACTION_KEYS: tuple[e2e_telegram.ActionKind, ...] = typing.get_args(e2e_telegram.ActionKind)
OPTIONAL_KEYS = ("as_file", "expect", "reject", "wait", "idle", "capture")
CAPTURE_NAME = re.compile(r"[a-z_]+")
PLACEHOLDER = re.compile(rf"\{{({CAPTURE_NAME.pattern})\}}")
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
    capture: tuple[tuple[str, str], ...] = ()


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


def _captures(raw: object, label: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, Mapping):
        raise ValueError(f'{label}: "capture" must be a mapping of names to regexes')
    for name, pattern in raw.items():
        if not isinstance(name, str) or not CAPTURE_NAME.fullmatch(name):
            raise ValueError(f'{label}: "capture" names must be lowercase letters and underscores')
        if not isinstance(pattern, str):
            raise ValueError(f'{label}: "capture" regexes must be strings')
        try:
            groups = re.compile(pattern).groups
        except re.error:
            raise ValueError(f'{label}: "capture" regex does not compile') from None
        if groups != 1:
            raise ValueError(f'{label}: "capture" regex needs exactly one group')
    return tuple(raw.items())


def _action_key(step: Mapping[str, object], label: str) -> e2e_telegram.ActionKind:
    found = [key for key in ACTION_KEYS if key in step]
    if len(found) != 1:
        raise ValueError(f"{label}: needs exactly one of {', '.join(ACTION_KEYS)}")
    return found[0]


def _send_path(raw: str, base: Path, label: str) -> str:
    path = (base / raw).resolve()
    if path.suffix.lower() not in SEND_SUFFIXES:
        raise ValueError(f'{label}: "send" must be one of {", ".join(SEND_SUFFIXES)}')
    if not path.is_file():
        raise ValueError(f'{label}: "send" path is not an existing file')
    if path.stat().st_size > MAX_SEND_BYTES:
        raise ValueError(f'{label}: "send" file is over {MAX_SEND_BYTES} bytes')
    if path.is_relative_to(e2e_telegram.CONFIG_DIR.resolve()):
        raise ValueError(f'{label}: "send" path must not be in the credentials folder')
    return str(path)


def _action_value(kind: str, raw: object, base: Path, label: str) -> str:
    if not isinstance(raw, str) or not raw:
        raise ValueError(f'{label}: "{kind}" must be a non-empty string')
    return _send_path(raw, base, label) if kind == "send" else raw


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
        capture=_captures(raw.get("capture", {}), label),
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
    """Read and validate a scenario file (a regular file of at most 64 KiB, read through one handle).

    Raises:
        ValueError: when the file is not regular, too big, not UTF-8, not a mapping or fails validation.
    """
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)  # non-blocking, so a FIFO cannot hang the open
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError("scenario file must be a regular file")
    except ValueError:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "rb") as handle:
        raw = handle.read(MAX_SCENARIO_BYTES + 1)
    if len(raw) > MAX_SCENARIO_BYTES:
        raise ValueError(f"scenario file is over {MAX_SCENARIO_BYTES} bytes")
    data = yaml.safe_load(raw.decode("utf-8"))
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
    captured: tuple[tuple[str, str], ...] = ()


async def run_reset(perform: Perform) -> list[str]:
    """Send the reset command; return the failures, empty once a reply starts with the reset-done prefix."""
    action = e2e_telegram.Action("text", RESET_TEXT, wait=RESET_WAIT_S, idle=RESET_IDLE_S)
    replies = await perform(action) or []
    if any(reply.lstrip().startswith(RESET_DONE_PREFIX) for reply in replies):
        return []
    return [RESET_FAILURE]


def _fill(action: e2e_telegram.Action, captures: Mapping[str, str]) -> e2e_telegram.Action:
    """Replace ``{name}`` in a text or press value; raise ``KeyError(name)`` for an unknown name."""
    if action.kind == "send":
        return action
    return replace(action, value=PLACEHOLDER.sub(lambda m: captures[m.group(1)], action.value))


def _capture(step: Step, replies: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    joined = "\n".join(replies)
    found: dict[str, str] = {}
    failures: list[str] = []
    for name, pattern in step.capture:
        match = re.search(pattern, joined)
        # An optional or alternated group can match without a value: that is not a capture.
        if match is None or not match.group(1):
            failures.append(f'capture: "{name}" not found')
        else:
            found[name] = match.group(1)
    return found, failures


async def _run_step(perform: Perform, step: Step, captures: dict[str, str]) -> StepResult:
    """Run one step; its captured values are added to ``captures`` when it passes."""
    try:
        action = _fill(step.action, captures)
    except KeyError as unknown:
        return StepResult("", 0, step, (), (f'unknown capture "{unknown.args[0]}"',))
    replies = await perform(action)
    failures = check(step, replies)
    found: dict[str, str] = {}
    if not failures:
        found, failures = _capture(step, replies or ())
    if failures:
        found = {}
    captures.update(found)
    return StepResult("", 0, step, tuple(replies or ()), tuple(failures), tuple(found.items()))


async def _run_scenario(perform: Perform, scenario: Scenario, results: list[StepResult]) -> None:
    captures: dict[str, str] = {}
    for number, step in enumerate(scenario.steps, 1):
        result = replace(await _run_step(perform, step, captures), scenario=scenario.name, number=number)
        results.append(result)
        if result.failures:
            break


async def run_scenarios(perform: Perform, scenarios: Sequence[Scenario], results: list[StepResult]) -> None:
    """Run every scenario in order, appending to the caller's ``results`` as each step ends.

    A scenario stops at its first failing step, the next one still runs. The caller keeps what was gathered
    when a step raises.
    """
    for scenario in scenarios:
        await _run_scenario(perform, scenario, results)


def _format_result(result: StepResult) -> list[str]:
    verdict = "FAIL" if result.failures else "PASS"
    lines = [f"### {result.number}. {verdict}: {result.step.action.kind} `{result.step.action.value}`", ""]
    lines += [f"- {failure}" for failure in result.failures]
    lines += [f"- captured: {name} = {value}" for name, value in result.captured]
    lines += ["", "```", *result.replies, "```", ""]
    return lines


def format_report(
    results: Sequence[StepResult], reset_failures: Sequence[str] | None, stopped: str | None = None
) -> str:
    """Render the run as Markdown: a reset section when ``--reset`` ran, a section per scenario, then
    a ``Stopped`` section when an error ended the run."""
    lines = ["# Regression run", ""]
    if reset_failures is not None:
        lines += ["## Reset", "", "FAIL: " + ", ".join(reset_failures) if reset_failures else "PASS", ""]
    current = None
    for result in results:
        if result.scenario != current:
            current = result.scenario
            lines += [f"## {current}", ""]
        lines += _format_result(result)
    if stopped is not None:
        lines += ["## Stopped", "", stopped, ""]
    return "\n".join(lines)


def _step_line(result: StepResult) -> str:
    label = f"{result.scenario}#{result.number}"
    if result.failures:
        return f"FAIL {label}: {'; '.join(result.failures)}"
    return f"PASS {label}"


def write_report(report_dir: Path, text: str, now: datetime) -> Path:
    """Write ``text`` to a new ``<UTC timestamp>.md`` (mode 0600) in ``report_dir``.

    A missing folder is created with mode 0700; an existing one is left as it is.
    """
    if not report_dir.exists():
        report_dir.mkdir(parents=True, mode=REPORT_DIR_MODE)
    path = report_dir / f"{now.astimezone(UTC):%Y%m%dT%H%M%S%fZ}.md"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, REPORT_FILE_MODE)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


@dataclass
class RunState:
    """What a run has gathered so far; the caller owns it, so an error mid-run loses nothing."""

    results: list[StepResult] = field(default_factory=list)
    reset_failures: list[str] | None = None
    connected: bool = False


async def _run(scenarios: Sequence[Scenario], reset: bool, state: RunState) -> None:
    credentials = e2e_telegram.load_credentials(e2e_telegram.read_document())
    async with e2e_telegram.connect(credentials) as client:
        state.connected = True

        async def perform(action: e2e_telegram.Action) -> list[str] | None:
            return await e2e_telegram.perform(client, credentials.bot, action)

        if reset:
            state.reset_failures = await run_reset(perform)
            if state.reset_failures:
                return
        await run_scenarios(perform, scenarios, state.results)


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
    state = RunState()
    stopped = None
    try:
        asyncio.run(_run(scenarios, args.reset, state))
    except Exception as err:  # CLI top-level boundary: keep what was gathered and still write the report
        if not state.connected:
            print(f"error: {err}", file=sys.stderr)
            return EXIT_SETUP
        stopped = f"{type(err).__name__}: {err}"
        print(f"ERROR run stopped: {stopped}")
    for result in state.results:
        print(_step_line(result))
    report_text = format_report(state.results, state.reset_failures, stopped)
    print(f"report: {write_report(args.report_dir, report_text, datetime.now(UTC))}")
    failed = stopped is not None or bool(state.reset_failures) or any(r.failures for r in state.results)
    return EXIT_FAILED if failed else 0


if __name__ == "__main__":
    sys.exit(main())
