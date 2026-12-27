"""Unit tests for the ``invoicebot portal-test`` command (S10.5, R-5.7)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from invoicebot import cli
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.cli import RESET_BUSY_MESSAGE, _parser, main
from invoicebot.config.loader import load_directory
from invoicebot.ops.forget import ForgetRefused, ForgetRequest
from invoicebot.settings import Settings
from invoicebot.sinks.onedrive import GraphError
from invoicebot.store.reset import ResetBusy

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config" / "example.yaml"
#: Synthetic stores/ and portals/ (a frozen copy of the portals, no real RUC).
DIRECTORY_PATH = REPO_ROOT / "tests" / "fixtures" / "directory"
# portals/facturactiva-la-lena.yaml is the only active portal.
PORTAL_KEY = "facturactiva-la-lena"
# portals/infofact.yaml is still todo, so ``portal-test`` must activate it for the run.
TODO_PORTAL_KEY = "infofact"
# The synthetic store card names the RUC, so the test reads it from there.
(STORE_RUC,) = [
    ruc for ruc, store in load_directory(DIRECTORY_PATH).stores.items() if store.portal == PORTAL_KEY
]
UNKNOWN_KEY = "no-such-portal"
TIPO = "01"
SERIE = "F001"
NUMERO = "4321"
FECHA = "2026-11-13"
TOTAL = "118.50"

#: A fake helper: it reads the request, writes a matching XML and a PDF, and prints one result.
#: Playwright is never imported, so the test needs no browser (R-5.6).
HELPER_SCRIPT = '''\
import hashlib
import json
import sys
from pathlib import Path

request = json.load(sys.stdin)
invoice = request["invoice"]
out_dir = Path(request["out_dir"])
out_dir.mkdir(parents=True, exist_ok=True)

XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ID>{invoice["serie"]}-{invoice["numero"]}</cbc:ID>
  <cbc:IssueDate>{invoice["fecha"]}</cbc:IssueDate>
  <cbc:InvoiceTypeCode>{invoice["tipo"]}</cbc:InvoiceTypeCode>
  <cac:AccountingSupplierParty>
    <cac:Party>
      <cac:PartyIdentification>
        <cbc:ID schemeID="6">{invoice["ruc_emisor"]}</cbc:ID>
      </cac:PartyIdentification>
    </cac:Party>
  </cac:AccountingSupplierParty>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="PEN">100.42</cbc:LineExtensionAmount>
    <cbc:PayableAmount currencyID="PEN">{invoice["total"]}</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
</Invoice>
"""


def write(kind, name, data):
    path = out_dir / name
    path.write_bytes(data)
    return {
        "kind": kind,
        "path": str(path),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


files = [
    write("xml", "invoice.xml", XML.encode("utf-8")),
    write("pdf", "invoice.pdf", b"%PDF-1.4 synthetic"),
]
print(json.dumps({"reason": "ok", "files": files}))
'''


def _write_sample(tmp_path: Path, ruc: str) -> Path:
    """Write the sample YAML whose fields match the fake helper's XML."""
    path = tmp_path / "sample.yaml"
    path.write_text(
        f'ruc_emisor: "{ruc}"\ntipo: "{TIPO}"\nserie: "{SERIE}"\n'
        f'numero: "{NUMERO}"\nfecha: "{FECHA}"\ntotal: "{TOTAL}"\n',
        encoding="utf-8",
    )
    return path


def _write_helper(tmp_path: Path) -> Path:
    """Write the fake browser helper script."""
    path = tmp_path / "helper.py"
    path.write_text(HELPER_SCRIPT, encoding="utf-8")
    return path


def _helper_command(script: Path) -> tuple[str, str]:
    """Return the fetcher's helper command for the fake script."""
    return (sys.executable, str(script))


def test_portal_test_ok_exits_zero_with_two_file_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-5.7: a matching sample exits 0 and prints one line per downloaded file."""
    monkeypatch.setenv("CONFIG_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("DIRECTORY_PATH", str(DIRECTORY_PATH))
    sample = _write_sample(tmp_path, STORE_RUC)
    helper = _write_helper(tmp_path)

    code = main(
        ["portal-test", PORTAL_KEY, "--sample", str(sample)],
        helper_command=_helper_command(helper),
    )

    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    file_lines = [line for line in lines if line.endswith(" bytes")]
    assert len(file_lines) == 2
    assert {line.split(" ", 1)[0] for line in file_lines} == {"pdf", "xml"}
    assert lines[0] == "reason: ok"
    assert lines[-1] == "xml matches: yes"


def test_portal_test_todo_portal_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-5.7: a portal whose status is todo can be tried before it goes live."""
    monkeypatch.setenv("CONFIG_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("DIRECTORY_PATH", str(DIRECTORY_PATH))
    sample = _write_sample(tmp_path, STORE_RUC)
    helper = _write_helper(tmp_path)

    code = main(
        ["portal-test", TODO_PORTAL_KEY, "--sample", str(sample)],
        helper_command=_helper_command(helper),
    )

    assert code == 0
    assert capsys.readouterr().out.splitlines()[0] == "reason: ok"


def test_portal_test_unknown_key_exits_two_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-5.7: an unknown portal key exits 2 and the message names the key."""
    monkeypatch.setenv("CONFIG_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("DIRECTORY_PATH", str(DIRECTORY_PATH))
    sample = _write_sample(tmp_path, STORE_RUC)

    with pytest.raises(SystemExit) as exit_info:
        main(["portal-test", UNKNOWN_KEY, "--sample", str(sample)])

    assert exit_info.value.code == 2
    assert UNKNOWN_KEY in capsys.readouterr().err


def test_portal_test_output_holds_no_sample_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-5.7: stdout and stderr never hold an invoice field value or the sample path."""
    monkeypatch.setenv("CONFIG_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("DIRECTORY_PATH", str(DIRECTORY_PATH))
    sample = _write_sample(tmp_path, STORE_RUC)
    helper = _write_helper(tmp_path)

    code = main(
        ["portal-test", PORTAL_KEY, "--sample", str(sample)],
        helper_command=_helper_command(helper),
    )

    assert code == 0
    captured = capsys.readouterr()
    output = captured.out + captured.err
    for value in (STORE_RUC, SERIE, NUMERO, TOTAL):
        assert value not in output
    assert str(sample) not in output


class _FakePool:
    """A pool stand-in: the forget command only opens and closes it."""

    async def open(self, wait: bool = False) -> None:
        """Accept the open call without a database."""

    async def close(self) -> None:
        """Accept the close call without a database."""


def _patch_forget(
    monkeypatch: pytest.MonkeyPatch, outcome: list[str] | Exception
) -> list[tuple[bool, bool, bool, bool]]:
    """Fake the pool, the drive and ``forget``; return what each call received."""
    monkeypatch.setenv("CONFIG_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("DIRECTORY_PATH", str(DIRECTORY_PATH))
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    calls: list[tuple[bool, bool, bool, bool]] = []

    async def fake_forget(pool: object, data_dir: object, drive: object, request: ForgetRequest) -> list[str]:
        calls.append((drive is not None, request.drive, request.purge, request.apply))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr("invoicebot.cli.create_pool", lambda url: _FakePool())
    monkeypatch.setattr("invoicebot.cli.personal_drive", lambda settings, cfg, http: object())
    monkeypatch.setattr("invoicebot.cli.forget", fake_forget)
    return calls


def test_invoice_forget_defaults_change_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D196: ``invoice forget 34`` asks for a dry run without the drive and prints the lines."""
    calls = _patch_forget(monkeypatch, ["would delete 2 file(s)"])

    code = main(["invoice", "forget", "34"])

    assert code == 0
    assert calls == [(False, False, False, False)]
    assert "would delete 2 file(s)" in capsys.readouterr().out


def test_invoice_forget_flags_are_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """D196: ``--drive --purge --yes`` reach ``forget`` as true and the drive is built."""
    calls = _patch_forget(monkeypatch, [])

    code = main(["invoice", "forget", "34", "--drive", "--purge", "--yes"])

    assert code == 0
    assert calls == [(True, True, True, True)]


def test_invoice_forget_refused_exits_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D196: a refusal exits 2 with its reason on stderr."""
    _patch_forget(monkeypatch, ForgetRefused("not terminal"))

    code = main(["invoice", "forget", "34"])

    assert code == 2
    assert "not terminal" in capsys.readouterr().err


def test_invoice_forget_auth_required_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D196: a missing Microsoft sign-in exits 1 and names the auth command."""
    _patch_forget(monkeypatch, AuthRequired("personal"))

    code = main(["invoice", "forget", "34", "--drive"])

    assert code == 1
    assert "auth-microsoft --account personal" in capsys.readouterr().err


def test_invoice_forget_graph_error_exits_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D196: a Graph failure exits 1 with one stderr line and no traceback."""
    _patch_forget(monkeypatch, GraphError(500))

    code = main(["invoice", "forget", "34", "--drive"])

    err = capsys.readouterr().err
    assert code == 1
    assert err.startswith("the OneDrive delete failed:")
    assert len(err.splitlines()) == 1


def test_invoice_forget_late_refusal_prints_done_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D196: a refusal after the drive delete prints the done lines on stdout and exits 2."""
    _patch_forget(monkeypatch, ForgetRefused("x", done=("drive: deleted /a",)))

    code = main(["invoice", "forget", "34", "--drive"])

    captured = capsys.readouterr()
    assert code == 2
    assert "drive: deleted /a" in captured.out
    assert "x" in captured.err


def test_invoice_forget_needs_database_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D196: without DATABASE_URL the command is a parser error."""
    monkeypatch.setenv("CONFIG_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("DIRECTORY_PATH", str(DIRECTORY_PATH))
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(SystemExit) as exit_info:
        main(["invoice", "forget", "34"], settings=Settings(database_url=None))

    assert exit_info.value.code == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def _patch_reset(monkeypatch: pytest.MonkeyPatch, outcome: list[str] | Exception) -> list[tuple[bool, bool]]:
    """Fake the pool, the drive and ``reset``; return (drive given, apply) per call."""
    monkeypatch.setenv("CONFIG_PATH", str(CONFIG_PATH))
    monkeypatch.setenv("DIRECTORY_PATH", str(DIRECTORY_PATH))
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    calls: list[tuple[bool, bool]] = []

    async def fake_reset(pool: object, data_dir: object, drive: object, *, apply: bool) -> list[str]:
        calls.append((drive is not None, apply))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr("invoicebot.cli.create_pool", lambda url: _FakePool())
    monkeypatch.setattr("invoicebot.cli.personal_drive", lambda settings, cfg, http: object())
    monkeypatch.setattr("invoicebot.cli.reset", fake_reset)
    return calls


def test_reset_parser_accepts_with_and_without_yes() -> None:
    """D229: the parser accepts ``reset`` and ``reset --yes``."""
    parser = _parser()

    assert parser.parse_args(["reset"]).yes is False
    assert parser.parse_args(["reset", "--yes"]).yes is True


def test_reset_apply_matches_yes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """D229: ``reset`` is a dry run and ``reset --yes`` applies; the report lines are printed."""
    calls = _patch_reset(monkeypatch, ["would delete 3 row(s)"])

    assert main(["reset"]) == 0
    assert main(["reset", "--yes"]) == 0

    assert calls == [(True, False), (True, True)]
    assert "would delete 3 row(s)" in capsys.readouterr().out


def test_reset_busy_exits_one(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """D229: a running job exits 1 with the busy line."""
    _patch_reset(monkeypatch, ResetBusy())

    code = main(["reset", "--yes"])

    assert code == 1
    assert RESET_BUSY_MESSAGE in capsys.readouterr().err


def _config_with_catalog_account(tmp_path: Path) -> Path:
    """Copy the example config with a pinned Google account that no flow names."""
    text = (CONFIG_PATH.parent / "example.yaml").read_text(encoding="utf-8")
    pinned = "accounts: { owner: owner@example.com, invoices_a: invoices@example.com }"
    assert pinned in text
    path = tmp_path / "example.yaml"
    path.write_text(
        text.replace(pinned, pinned[:-2] + ", catalogo: catalogo@example.com }"), encoding="utf-8"
    )
    return path


def test_auth_google_help_lists_the_catalog_load_flag(capsys: pytest.CaptureFixture[str]) -> None:
    """R-C23: the command's help names --catalog-load."""
    with pytest.raises(SystemExit) as stop:
        main(["auth-google", "--help"])

    assert stop.value.code == 0
    assert "--catalog-load" in capsys.readouterr().out


def test_auth_google_refuses_an_account_no_flow_names_without_the_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-C23: without --catalog-load an account no flow names exits 2 as it did."""
    settings = Settings(config_path=_config_with_catalog_account(tmp_path), database_url=None)

    with pytest.raises(SystemExit) as stop:
        main(["auth-google", "--account", "catalogo"], settings=settings)

    assert stop.value.code == 2
    assert "is not configured" in capsys.readouterr().err


def test_auth_google_accepts_an_account_no_flow_names_with_the_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-C23: with --catalog-load a pinned account no flow names passes the account check."""
    settings = Settings(config_path=_config_with_catalog_account(tmp_path), database_url=None)

    with pytest.raises(SystemExit) as stop:
        main(["auth-google", "--account", "catalogo", "--catalog-load"], settings=settings)

    assert stop.value.code == 2
    error = capsys.readouterr().err
    assert "is not configured" not in error
    assert "DATABASE_URL" in error


def test_run_installs_log_redaction_before_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A CLI command's log line with a bot token is redacted on stderr; stdout is untouched."""
    token = "bot" + "123456789" + ":" + "AAFakeToken_ForTests-abc"
    saved = (logging.getLogger().handlers[:], logging.getLogger().level)

    def fake_main() -> int:
        logging.getLogger("httpx").warning("HTTP Request: %s", f"https://api.telegram.org/{token}/getMe")
        return 0

    monkeypatch.setattr(cli, "main", fake_main)
    try:
        with pytest.raises(SystemExit) as exit_info:
            cli.run()
    finally:
        root = logging.getLogger()
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
    assert exit_info.value.code == 0
    captured = capsys.readouterr()
    assert token not in captured.err
    assert "bot***" in captured.err
    assert captured.out == ""
