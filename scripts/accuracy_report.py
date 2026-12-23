#!/usr/bin/env python3
"""Report a golden set's R-2.9 accuracy without exposing its invoices (R-2.9, R-9.16, D54).

Usage: ``accuracy_report.py --set DIR [--padron FILE] [--own-ruc RUC]... [--write [MD]]``.
Each image or PDF in ``DIR`` is read
with the same helper argv the pipeline uses (D78, D122), scored against its ``.json`` expected
file with ``invoicebot.extract.accuracy``, and printed as the QR rate, the OCR-only rate, the
per-field rates and a pass/fail verdict. ``--write`` also writes those numbers, the date and
the set size to a markdown file (default ``specs/spikes/accuracy.md``). The report holds rates,
counts, field names and the verdict only: no field value, RUC or file name is ever printed
(R-9.16, D54).

``--own-ruc RUC`` (repeatable) gives our own RUCs: an own RUC read as the issuer becomes the buyer first,
as in the pipeline (D222). The first one given is the owner's: a buyer RUC read up to three digits off
it, with a buyer name that matches its padrón name, becomes the buyer (D223). ``--owner-dni DNI`` is the
owner's, trusted as the buyer of a boleta (D248).
A report with any wrong-but-sure field prints ``pass: no`` (D222).

``--padron FILE`` is a private YAML mapping of RUC to razón social, kept beside the golden set:
each reading then goes through ``with_padron`` as the pipeline does (D216). Every reading then loses
its OCR hints (``without_hints``), as the pipeline stores it. The ``revisa:`` line
counts the ⚠️ Revisa noise: fields read right yet named by ``review_fields`` and fields read
wrong yet not named, over each pair's expected fields (D216).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import yaml

from invoicebot.channels.base import AttachmentKind
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.extract.accuracy import Expected, Score, Summary, load_expected, score, summarize
from invoicebot.extract.buyer_match import match_buyer, neighbour_rucs, own_match_distance
from invoicebot.extract.fields import UNCHECKED_BUYER_RUC, Reading, reading_from_json, without_hints
from invoicebot.extract.merge import same_value
from invoicebot.extract.padron import with_padron
from invoicebot.extract.parties import confirm_own_buyer, confirm_own_dni, with_own_buyer
from invoicebot.pipeline.extract import extract_helper_env, helper_argv
from invoicebot.pipeline.summary import review_fields

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "example.yaml"
RULES_PATH = REPO_ROOT / "config" / "parsing_rules.yaml"
DEFAULT_REPORT_PATH = REPO_ROOT / "specs" / "spikes" / "accuracy.md"
#: The document suffixes a set holds and the helper kind each one is read as (D122).
MEDIA_KINDS: dict[str, AttachmentKind] = {".jpg": "photo", ".png": "photo", ".pdf": "pdf"}
#: The padrón file is a small private mapping; a larger one is refused before it is read (D216).
PADRON_MAX_BYTES = 1_000_000
RUC_LENGTH = 11
DNI_LENGTH = 8


@dataclass(frozen=True)
class _Pair:
    """One set member: its document, its expected file and how the helper reads it."""

    media: Path
    expected: Path
    kind: AttachmentKind


@dataclass(frozen=True)
class FieldRate:
    """One field's accuracy over the pairs whose expected file holds it (R-2.9)."""

    name: str
    right: int
    total: int

    @property
    def rate(self) -> float:
        """Return the share of pairs that read this field right."""
        return self.right / self.total


@dataclass(frozen=True)
class Revisa:
    """The ⚠️ Revisa noise over a set: doubtful-but-right and sure-but-wrong fields (D216)."""

    right_but_doubtful: int = 0
    wrong_but_sure: int = 0
    largest: int = 0

    def plus(self, other: Revisa) -> Revisa:
        """Return the counts of both added, with the larger ``largest``."""
        return Revisa(
            right_but_doubtful=self.right_but_doubtful + other.right_but_doubtful,
            wrong_but_sure=self.wrong_but_sure + other.wrong_but_sure,
            largest=max(self.largest, other.largest),
        )


@dataclass(frozen=True)
class Report:
    """A whole set's accuracy: its size, its R-2.9 rates, per-field rates and Revisa noise."""

    pairs: int
    summary: Summary
    fields: tuple[FieldRate, ...]
    revisa: Revisa


def _pairs(set_dir: Path) -> list[_Pair]:
    """Return each image or PDF in ``set_dir`` with its expected file, in file order."""
    pairs: list[_Pair] = []
    for media in sorted(set_dir.iterdir()):
        kind = MEDIA_KINDS.get(media.suffix.lower())
        if kind is None:
            continue
        expected = media.with_suffix(".json")
        if not expected.is_file():
            raise ValueError("a set member has no matching .json expected file")
        pairs.append(_Pair(media=media, expected=expected, kind=kind))
    return pairs


def _read_media(pair: _Pair, cfg: Config) -> Reading | None:
    """Run the extract helper over ``pair`` and return its reading, if it has one (R-2.9)."""
    completed = subprocess.run(  # noqa: S603 - fixed argv built by the pipeline, never a shell
        helper_argv(pair.kind, cfg.extraction, cfg.limits.media, RULES_PATH),
        input=pair.media.read_bytes(),
        capture_output=True,
        check=True,
        timeout=cfg.extraction.helper_timeout_s,
        env=extract_helper_env(cfg.limits.media),  # the pipeline's env: one Tesseract thread
    )
    payload = json.loads(completed.stdout)
    return None if payload["reading"] is None else reading_from_json(payload["reading"])


def _field_hits(reading: Reading | None, expected: Expected) -> dict[str, tuple[int, int]]:
    """Return each expected field's right and total count for this pair (R-2.9)."""
    hits: dict[str, tuple[int, int]] = {}
    for name, expected_value in expected.fields.items():
        actual = None if reading is None else reading.value(name)
        right = int(actual is not None and same_value(name, actual, expected_value))
        hits[name] = (right, 1)
    return hits


def revisa_counts(reading: Reading | None, expected: Expected, cfg: Config, today: date) -> Revisa:
    """Return this pair's Revisa noise; a missing field counts in neither tally (D216).

    A pair's date age is judged against its expected date, so an old golden ticket is not noise (D217).

    Raises:
        ValueError: The expected ``fecha_emision`` is not an ISO date.
    """
    if reading is None:
        return Revisa()
    emitted = expected.fields.get("fecha_emision")
    try:
        judged_on = today if emitted is None else date.fromisoformat(emitted)
    except ValueError:
        raise ValueError("expected fecha_emision is not an ISO date") from None
    doubtful = set(review_fields(reading, cfg.extraction, judged_on))
    right_but_doubtful = 0
    wrong_but_sure = 0
    for name, (right, _total) in _field_hits(reading, expected).items():
        actual = reading.value(name)
        if actual is None:
            continue
        if right and name in doubtful:
            right_but_doubtful += 1
        elif not right and name not in doubtful:
            wrong_but_sure += 1
    return Revisa(right_but_doubtful, wrong_but_sure, largest=len(doubtful))


def apply_padron(reading: Reading | None, padron: Mapping[str, str]) -> Reading | None:
    """Return ``reading`` as the pipeline sees it after the padrón lookup of its issuer (D216)."""
    if reading is None:
        return None
    ruc = reading.value("ruc_emisor")
    return with_padron(reading, None if ruc is None else padron.get(ruc))


def _with_buyer_match(
    reading: Reading, padron: Mapping[str, str], own_rucs: frozenset[str], owner_ruc: str
) -> Reading:
    """Return ``reading`` with its buyer matched to an own RUC of the private padrón (D223).

    Mirrors ``pipeline.extract._with_buyer_match`` over the private padrón mapping. That file
    holds few neighbours of the owner's RUC, so the name-margin check is looser than live.
    """
    names_by_ruc = {ruc: padron[ruc] for ruc in sorted(own_rucs) if ruc in padron}
    neighbours: dict[str, str] = {}
    distance = own_match_distance(reading, owner_ruc)
    if distance is not None:
        hint = reading.fields[UNCHECKED_BUYER_RUC].value
        neighbours = {ruc: padron[ruc] for ruc in neighbour_rucs(hint, distance) if ruc in padron}
    return match_buyer(reading, names_by_ruc, owner_ruc, neighbours)


@dataclass(frozen=True)
class OwnIds:
    """Our own identifiers, which the pipeline takes from config (D222, D223, D248)."""

    rucs: frozenset[str] = frozenset()
    owner_ruc: str | None = None
    owner_dni: str | None = None


def as_stored(
    reading: Reading | None,
    padron: Mapping[str, str] | None,
    own_rucs: frozenset[str] = frozenset(),
    owner_ruc: str | None = None,
    owner_dni: str | None = None,
) -> Reading | None:
    """Return ``reading`` as the pipeline stores it, in its order (D216, D222, D223).

    A buyer D248 trusts is confirmed, then our own RUC read as the issuer moves to the buyer, then
    the padrón lookup, if given, then the
    buyer match against the own RUCs found in the padrón (only with ``owner_ruc``), then no OCR hints.
    """
    if reading is None:
        return None
    reading = confirm_own_dni(confirm_own_buyer(reading, own_rucs), owner_dni)
    reading = with_own_buyer(reading, own_rucs)
    if padron is not None:
        reading = apply_padron(reading, padron)
        if reading is not None and owner_ruc is not None and UNCHECKED_BUYER_RUC in reading.fields:
            reading = _with_buyer_match(reading, padron, own_rucs, owner_ruc)
    return None if reading is None else without_hints(reading)


def load_padron(path: Path) -> dict[str, str]:
    """Return the RUC to razón social mapping in ``path``; raise ValueError, echoing nothing (D216)."""
    if path.stat().st_size > PADRON_MAX_BYTES:
        raise ValueError("the padron file is too large")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError("the padron file is not valid YAML") from exc
    if not isinstance(raw, dict):
        raise ValueError("the padron file must map each RUC to a razon social")
    padron: dict[str, str] = {}
    for key, name in raw.items():
        # An unquoted RUC loads as an int; a bool is not a RUC.
        ruc = str(key) if isinstance(key, int) and not isinstance(key, bool) else key
        if not (isinstance(ruc, str) and len(ruc) == RUC_LENGTH and ruc.isascii() and ruc.isdigit()):
            raise ValueError("every padron key must be an 11-digit RUC")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("every padron value must be a non-empty razon social")
        padron[ruc] = name
    return padron


def build_report(
    set_dir: Path,
    cfg: Config,
    today: date,
    padron: Mapping[str, str] | None = None,
    own: OwnIds | None = None,
) -> Report:
    """Score every pair in ``set_dir`` and return the set's aggregate report (R-2.9)."""
    own = own or OwnIds()
    pairs = _pairs(set_dir)
    scores: list[Score] = []
    counts: dict[str, tuple[int, int]] = {}
    revisa = Revisa()
    for pair in pairs:
        expected = load_expected(pair.expected)
        reading = as_stored(_read_media(pair, cfg), padron, own.rucs, own.owner_ruc, own.owner_dni)
        revisa = revisa.plus(revisa_counts(reading, expected, cfg, today))
        scores.append(score(reading, expected))
        for name, (right, total) in _field_hits(reading, expected).items():
            seen_right, seen_total = counts.get(name, (0, 0))
            counts[name] = (seen_right + right, seen_total + total)
    fields = tuple(
        FieldRate(name=name, right=counts[name][0], total=counts[name][1]) for name in sorted(counts)
    )
    return Report(pairs=len(pairs), summary=summarize(scores), fields=fields, revisa=revisa)


def _percent(rate: float) -> str:
    """Return ``rate`` as a one-decimal percentage."""
    return f"{rate * 100:.1f}%"


def _passes(report: Report) -> bool:
    """Return whether the set reaches the R-2.9 targets with no wrong-but-sure field (D222)."""
    return report.summary.passes() and report.revisa.wrong_but_sure == 0


def _verdict(report: Report) -> str:
    """Return ``yes`` or ``no`` for whether the set passes (D222)."""
    return "yes" if _passes(report) else "no"


def _revisa_text(revisa: Revisa) -> str:
    """Return the Revisa counts as the report prints them (D216)."""
    return (
        f"right-but-doubtful {revisa.right_but_doubtful}, "
        f"wrong-but-sure {revisa.wrong_but_sure}, largest {revisa.largest}"
    )


def report_lines(report: Report, today: date) -> list[str]:
    """Return the report as the lines the command prints (R-9.16, D54)."""
    lines = [
        f"accuracy report: {report.pairs} pair(s), {today.isoformat()}",
        f"qr rate: {_percent(report.summary.qr_rate)}",
        f"ocr-only required-field rate: {_percent(report.summary.required_rate)}",
        "per-field rates:",
    ]
    lines.extend(
        f"  {field.name}: {_percent(field.rate)} ({field.right}/{field.total})" for field in report.fields
    )
    lines.append(f"revisa: {_revisa_text(report.revisa)}")
    lines.append(f"pass: {_verdict(report)}")
    return lines


def render_markdown(report: Report, today: date) -> str:
    """Return the report as the markdown file ``--write`` stores (R-9.16, D54)."""
    lines = [
        "# Accuracy report",
        "",
        f"- Date: {today.isoformat()}",
        f"- Set size: {report.pairs} pair(s)",
        f"- QR rate: {_percent(report.summary.qr_rate)}",
        f"- OCR-only required-field rate: {_percent(report.summary.required_rate)}",
        f"- Revisa: {_revisa_text(report.revisa)}",
        f"- Pass: {_verdict(report)}",
        "",
        "| field | right | total | rate |",
        "|---|---:|---:|---:|",
    ]
    lines.extend(
        f"| {field.name} | {field.right} | {field.total} | {_percent(field.rate)} |"
        for field in report.fields
    )
    return "\n".join(lines) + "\n"


def _own_ruc(value: str) -> str:
    """Return ``value`` when it is an 11-digit RUC; the error echoes nothing (D222)."""
    if not (len(value) == RUC_LENGTH and value.isascii() and value.isdigit()):
        raise argparse.ArgumentTypeError("an own RUC must be 11 digits")
    return value


def _owner_dni(value: str) -> str:
    """Return ``value`` when it is an 8-digit DNI; the error echoes nothing (D248)."""
    if not (len(value) == DNI_LENGTH and value.isascii() and value.isdigit()):
        raise argparse.ArgumentTypeError("the owner's DNI must be 8 digits")
    return value


def _parser() -> argparse.ArgumentParser:
    """Return the command-line parser for the accuracy report."""
    parser = argparse.ArgumentParser(description="Report a golden set's R-2.9 accuracy.")
    parser.add_argument("--set", type=Path, required=True, help="directory of image/PDF and .json pairs")
    parser.add_argument(
        "--padron",
        type=Path,
        default=None,
        help="private YAML mapping of RUC to razon social; quote each RUC key",
    )
    parser.add_argument(
        "--own-ruc",
        type=_own_ruc,
        action="append",
        default=[],
        help=(
            "one of our own RUCs (11 digits, repeatable); read as the issuer it becomes the buyer (D222); "
            "the first is the owner's, for the buyer match (D223)"
        ),
    )
    parser.add_argument(
        "--owner-dni",
        type=_owner_dni,
        default=None,
        help="the owner's DNI (8 digits), trusted as the buyer of a boleta (D248)",
    )
    parser.add_argument(
        "--write",
        type=Path,
        nargs="?",
        const=DEFAULT_REPORT_PATH,
        default=None,
        help="also write the numbers as markdown (default: specs/spikes/accuracy.md)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Print the report and return 0 when the set passes, 1 otherwise (R-2.9)."""
    args = _parser().parse_args(argv)
    today = datetime.now(UTC).astimezone().date()
    try:
        padron = None if args.padron is None else load_padron(args.padron)
    except OSError as exc:
        print(f"error: {type(exc).__name__} while reading the padron file", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)  # a fixed message that echoes no value
        return 1
    try:
        report = build_report(
            args.set,
            load_config(CONFIG_PATH),
            today,
            padron,
            OwnIds(
                frozenset(args.own_ruc),
                args.own_ruc[0] if args.own_ruc else None,
                args.owner_dni,
            ),
        )
    except subprocess.SubprocessError:
        print("error: the extract helper failed for one pair", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        # The type only: an OSError names the file and a pydantic error echoes the input (D54).
        print(f"error: {type(exc).__name__} while reading the set", file=sys.stderr)
        return 1
    print("\n".join(report_lines(report, today)))
    if args.write is not None:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        args.write.write_text(render_markdown(report, today), encoding="utf-8")
    return 0 if _passes(report) else 1


if __name__ == "__main__":
    sys.exit(main())
