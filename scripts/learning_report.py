#!/usr/bin/env python3
"""Summarise the telemetry of the exported receipt cases (R-2.16).

Usage: ``learning_report.py --set DIR``, over the folder ``export_learning_set.py`` wrote.
Prints counts, field names, rule ids and times only, never a value.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from invoicebot.extract.fields import REQUIRED
from invoicebot.extract.merge import same_value


@dataclass
class _Tally:
    """The counts over every case read."""

    cases: int = 0
    silent: int = 0
    typed_unknown: int = 0
    unreadable: int = 0
    questions: Counter[str] = field(default_factory=Counter)
    fetch: Counter[str] = field(default_factory=Counter)
    flows: Counter[str] = field(default_factory=Counter)
    chosen: Counter[str] = field(default_factory=Counter)
    sources: defaultdict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    qr: Counter[str] = field(default_factory=Counter)
    typed: Counter[str] = field(default_factory=Counter)
    first: Counter[int] = field(default_factory=Counter)
    first_required: Counter[int] = field(default_factory=Counter)
    different: Counter[int] = field(default_factory=Counter)
    pass_ms: defaultdict[int, list[int]] = field(default_factory=lambda: defaultdict(list))


def main(argv: list[str] | None = None) -> int:
    """Read ``DIR/telemetry/*.json`` and print the report (R-2.16)."""
    parser = argparse.ArgumentParser(description="Report on the exported receipt cases.")
    parser.add_argument("--set", dest="folder", type=Path, required=True, help="the exported folder")
    folder = parser.parse_args(argv).folder
    tally = _Tally()
    for path in sorted((folder / "telemetry").glob("*.json")):
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            tally.unreadable += 1
            continue
        _add(tally, case)
    print("\n".join(_lines(tally)))
    return 0


def _add(tally: _Tally, case: dict[str, Any]) -> None:
    """Count one case."""
    tally.cases += 1
    _add_outcome(tally, case)
    _add_flow(tally, case)
    for name in REQUIRED:
        final = case["fields"].get(name)
        tally.sources[name]["none" if final is None else final["source"]] += 1
    record = case["record"]
    _add_qr(tally, record)
    if record is not None:
        _add_passes(tally, case, record.get("passes", []))


def _add_outcome(tally: _Tally, case: dict[str, Any]) -> None:
    """Count the questions, the typed fields, the fetches and whether it was filed silently."""
    typed = case["typed"]
    tally.typed_unknown += typed is None
    tally.typed.update(typed or [])
    tally.questions.update(rule_id for rule_id, _ in case["questions"])
    tally.fetch.update(f"{fetcher} {'ok' if ok else 'failed'}" for fetcher, ok, _ in case["fetch"])
    by_hand = any(fetcher == "manual" for fetcher, _, _ in case["fetch"])
    tally.silent += case["state"] == "DONE" and not case["questions"] and typed == [] and not by_hand


def _add_flow(tally: _Tally, case: dict[str, Any]) -> None:
    """Count the case's flow and how it was chosen."""
    if case["flow_id"] is None:
        tally.flows["none"] += 1
        return
    tally.flows[case["flow_id"]] += 1
    answers = case["answers"]
    if answers.get("flow"):
        tally.chosen["picked"] += 1
    elif answers.get("buyer_ok") is True:
        tally.chosen["buyer confirmed"] += 1
    else:
        tally.chosen["by rule"] += 1


def _add_qr(tally: _Tally, record: dict[str, Any] | None) -> None:
    """Count the QR outcome; no record means a crash, a timeout or a PDF."""
    if record is None:
        tally.qr["no record"] += 1
        return
    status = record.get("qr")
    if status == "checksum_failed":
        tally.qr["located, checksum failed"] += 1
    elif status == "not_found":
        tally.qr["not located"] += 1
    elif record.get("decoder") is None:
        tally.qr["decoded, no fields" if status == "decoded" else "not decoded"] += 1
    else:
        tally.qr[f"{record.get('variant')} {record['decoder']}"] += 1


def _add_passes(tally: _Tally, case: dict[str, Any], passes: list[dict[str, Any]]) -> None:
    """Count, per pass position, the proven fields it gave first or gave differently."""
    for position, read in enumerate(passes, start=1):
        tally.pass_ms[position].append(read["ms"])
    for name in case["proven"]:
        final = case["fields"][name]["value"]
        found = False
        for position, read in enumerate(passes, start=1):
            seen = read["fields"].get(name)
            if seen is None:
                continue
            if not same_value(name, seen["value"], final):
                tally.different[position] += 1
            elif not found:
                found = True
                tally.first[position] += 1
                tally.first_required[position] += name in REQUIRED


def _lines(tally: _Tally) -> list[str]:
    """Return the report's lines."""
    lines = [
        f"cases: {tally.cases}",
        f"unreadable: {tally.unreadable}",
        f"filed with no question: {tally.silent}",
        f"typed unknown: {tally.typed_unknown}",
        f"questions: {_counts(tally.questions)}",
        f"fetch: {_counts(tally.fetch)}",
        f"flow: {_counts(tally.flows)}",
        f"flow chosen: {_counts(tally.chosen)}",
        *(f"source of {name}: {_counts(tally.sources[name])}" for name in REQUIRED),
        f"qr: {_counts(tally.qr)}",
    ]
    lines += [
        f"pass {position}: first={tally.first[position]} different={tally.different[position]} "
        f"median ms={statistics.median(times):g} max ms={max(times)}"
        for position, times in sorted(tally.pass_ms.items())
    ]
    never_first = [str(position) for position in sorted(tally.pass_ms) if not tally.first_required[position]]
    lines += [
        f"look at typed: {_counts(dict(tally.typed.most_common(3)))}",
        f"look at question: {_counts(dict(tally.questions.most_common(1)))}",
        f"look at passes never first: {', '.join(never_first) or 'none'}",
    ]
    return lines


def _counts(counts: dict[str, int]) -> str:
    """Return ``name=count`` pairs in name order, or ``none``."""
    return ", ".join(f"{name}={count}" for name, count in sorted(counts.items())) or "none"


if __name__ == "__main__":
    sys.exit(main())
