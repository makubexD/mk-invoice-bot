"""Tests for the ERP module config file and ``check_erp_config.py`` (R-K17)."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import ValidationError

from invoicebot.kernel.config import load_erp_config

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_DIR = ROOT / "config"
SCRIPT = ROOT / "scripts" / "check_erp_config.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_erp_config", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_erp_config = _load_script()


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    """R-K17: a missing erp.yaml enables no module."""
    cfg = load_erp_config(tmp_path)
    assert cfg.enabled == ()
    assert cfg.focus_timeout_minutes == 120


def test_example_enables_admin(tmp_path: Path) -> None:
    """R-K17: the example file enables the admin module."""
    (tmp_path / "erp.yaml").write_text((EXAMPLE_DIR / "erp.example.yaml").read_text(encoding="utf-8"))
    assert load_erp_config(tmp_path).enabled == ("admin",)


def test_zero_timeout_is_invalid(tmp_path: Path) -> None:
    """R-K17: focus_timeout_minutes below 1 fails validation."""
    (tmp_path / "erp.yaml").write_text("focus_timeout_minutes: 0\n")
    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_bot_username_is_read(tmp_path: Path) -> None:
    """E-D012: telegram_bot_username names the bot invite links point to."""
    (tmp_path / "erp.yaml").write_text("telegram_bot_username: demo_invoice_bot\n")
    assert load_erp_config(tmp_path).telegram_bot_username == "demo_invoice_bot"


@pytest.mark.parametrize("username", ["abcd", "a" * 33, "bad-name", "@demo_bot"])
def test_bad_bot_username_is_invalid(tmp_path: Path, username: str) -> None:
    """E-D012: a bot username outside 5 to 32 letters, digits or underscores fails validation."""
    (tmp_path / "erp.yaml").write_text(f'telegram_bot_username: "{username}"\n')
    with pytest.raises(ValidationError, match="telegram_bot_username"):
        load_erp_config(tmp_path)


def test_unknown_key_is_invalid(tmp_path: Path) -> None:
    """R-K17: an unknown key fails validation."""
    (tmp_path / "erp.yaml").write_text("bogus: 1\n")
    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_script_accepts_the_example(capsys: pytest.CaptureFixture[str]) -> None:
    """R-K17: the check script exits 0 on the example file."""
    assert check_erp_config.main([str(EXAMPLE_DIR / "erp.example.yaml")]) == 0
    assert capsys.readouterr().out.strip() == "ok"


def test_script_rejects_a_bad_file(tmp_path: Path) -> None:
    """R-K17: the check script exits 1 on an invalid file."""
    bad = tmp_path / "erp.yaml"
    bad.write_text("focus_timeout_minutes: -5\n")
    assert check_erp_config.main([str(bad)]) == 1


@pytest.mark.parametrize(
    "section",
    ["doubt_threshold: 0.95", "dictionary: /nonexistent/dictionary.yaml"],
)
def test_script_rejects_a_bad_catalog_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], section: str
) -> None:
    """E-D025: an enabled catalog with a bad setting or a missing dictionary exits 1 on one line."""
    bad = tmp_path / "erp.yaml"
    bad.write_text(f"enabled: [catalog]\nmodules:\n  catalog:\n    {section}\n")
    assert check_erp_config.main([str(bad)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("modules.catalog:")


def test_script_skips_the_section_of_an_off_catalog(tmp_path: Path) -> None:
    """E-D025: the section of a module that is not enabled is not checked."""
    off = tmp_path / "erp.yaml"
    off.write_text("enabled: [admin]\nmodules:\n  catalog:\n    doubt_threshold: 0.95\n")
    assert check_erp_config.main([str(off)]) == 0


def _example_with_the_bank() -> str:
    """The example file with its ``bank`` block uncommented and the module enabled."""
    text = (EXAMPLE_DIR / "erp.example.yaml").read_text(encoding="utf-8")
    head, block = text.split("  # bank:\n")
    head = head.replace("  # - bank\n", "  - bank\n").replace("modules: {}\n", "modules:\n")
    return f"{head}  bank:\n" + re.sub(r"(?m)^  # ", "  ", block)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("", "", "ok"),
        ('last4: "1234"', 'last4: "12a4"', "modules.bank:"),
    ],
    ids=["as-written", "bad-last4"],
)
def test_script_checks_the_example_bank_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], old: str, new: str, message: str
) -> None:
    """R-G30: the example's bank block is valid, and a bad account is named on one line."""
    path = tmp_path / "erp.yaml"
    path.write_text(_example_with_the_bank().replace(old, new), encoding="utf-8")

    assert check_erp_config.main([str(path)]) == (0 if message == "ok" else 1)
    [line] = capsys.readouterr().out.splitlines()
    assert line.startswith(message)


def test_script_rejects_an_enabled_bank_without_its_section(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-G30: ``bank`` enabled with nothing to read exits 1."""
    bad = tmp_path / "erp.yaml"
    bad.write_text("enabled: [bank]\n")

    assert check_erp_config.main([str(bad)]) == 1
    assert capsys.readouterr().out.strip() == "modules.bank: modules.bank is missing"


def test_script_skips_the_section_of_an_off_bank(tmp_path: Path) -> None:
    """R-G30: a bank that is not enabled is not checked."""
    off = tmp_path / "erp.yaml"
    off.write_text("enabled: [admin]\nmodules:\n  bank:\n    reminder_day: 99\n")

    assert check_erp_config.main([str(off)]) == 0


def test_mail_is_read_with_its_default_poll(tmp_path: Path) -> None:
    """R-Q2: the company mailbox is named in host config and polled every 5 minutes by default."""
    (tmp_path / "erp.yaml").write_text("mail:\n  account: company\n")

    mail = load_erp_config(tmp_path).mail

    assert mail is not None
    assert (mail.account, mail.poll_minutes) == ("company", 5)


def test_the_erp_mail_switch_is_off_unless_set(tmp_path: Path) -> None:
    """Q38: ``send_enabled`` defaults to off and the recipient list to none."""
    (tmp_path / "erp.yaml").write_text("mail:\n  account: company\n")

    mail = load_erp_config(tmp_path).mail

    assert mail is not None
    assert (mail.send_enabled, mail.send_only_to) == (False, ())


def test_the_recipient_list_is_read_in_lower_case(tmp_path: Path) -> None:
    """Q38: ``send_only_to`` holds plain addresses, compared in lower case."""
    (tmp_path / "erp.yaml").write_text(
        "mail:\n  account: company\n  send_enabled: true\n  send_only_to: [Cliente@Example.com]\n"
    )

    mail = load_erp_config(tmp_path).mail

    assert mail is not None
    assert (mail.send_enabled, mail.send_only_to) == (True, ("cliente@example.com",))


@pytest.mark.parametrize(
    "entry", ["not-an-address", "'a@example.com b@example.com'", "'<a@example.com>'", "''"]
)
def test_a_bad_recipient_address_is_invalid(tmp_path: Path, entry: str) -> None:
    """Q38: an entry that is not one plain address fails validation."""
    (tmp_path / "erp.yaml").write_text(f"mail:\n  account: company\n  send_only_to: [{entry}]\n")

    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_no_mail_section_means_no_mailbox(tmp_path: Path) -> None:
    """R-Q2: ``mail`` is optional."""
    (tmp_path / "erp.yaml").write_text("enabled: []\n")

    assert load_erp_config(tmp_path).mail is None


@pytest.mark.parametrize(
    "body",
    [
        "mail: {}\n",
        "mail:\n  account: ''\n",
        "mail:\n  account: company\n  poll_minutes: 0\n",
        "mail:\n  account: company\n  address: a@example.com\n",
    ],
)
def test_a_bad_mail_section_is_invalid(tmp_path: Path, body: str) -> None:
    """R-Q2: no account, a poll under a minute or an unknown key fails validation."""
    (tmp_path / "erp.yaml").write_text(body)

    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_operations_folder_and_notice_template_are_read(tmp_path: Path) -> None:
    """R-Q2: the operations folder and the WhatsApp notice template are host settings."""
    (tmp_path / "erp.yaml").write_text(
        "operations_folder_id: example-operations-folder-id\n"
        "notices:\n  whatsapp_template:\n    name: example_notices\n    language: es_PE\n"
    )

    cfg = load_erp_config(tmp_path)

    assert cfg.operations_folder_id == "example-operations-folder-id"
    template = cfg.notices.whatsapp_template
    assert template is not None
    assert (template.name, template.language) == ("example_notices", "es_PE")


def test_the_new_host_keys_are_optional(tmp_path: Path) -> None:
    """R-Q2: without them there is no operations folder and no notice template."""
    cfg = load_erp_config(tmp_path)

    assert (cfg.operations_folder_id, cfg.notices.whatsapp_template) == (None, None)


@pytest.mark.parametrize(
    "body",
    [
        "operations_folder_id: https://drive.google.com/drive/folders/x\n",
        "notices:\n  summary_at: '08:00'\n",
        "notices:\n  whatsapp_template:\n    name: example_notices\n",
        "notices:\n  whatsapp_template:\n    name: Bad Name\n    language: es\n",
    ],
)
def test_a_bad_notice_or_folder_setting_is_invalid(tmp_path: Path, body: str) -> None:
    """R-Q2: a pasted link, an unknown key or a template Meta could not hold fails validation."""
    (tmp_path / "erp.yaml").write_text(body)

    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_the_example_with_the_new_keys_uncommented_loads(tmp_path: Path) -> None:
    """R-Q2: the commented examples are valid once uncommented."""
    text = (EXAMPLE_DIR / "erp.example.yaml").read_text(encoding="utf-8")
    start, end = text.index("# mail:"), text.index("# Per-module sections")
    block = [line for line in text[start:end].splitlines() if re.match(r"# (\w|  )", line)]
    keys = [line for line in block if re.match(r"# ( +)?[a-z_]+:", line)]
    (tmp_path / "erp.yaml").write_text("\n".join(line.removeprefix("# ") for line in keys) + "\n")

    cfg = load_erp_config(tmp_path)

    assert cfg.mail is not None
    assert cfg.operations_folder_id is not None
    assert cfg.notices.whatsapp_template is not None


def test_idle_minutes_default(tmp_path: Path) -> None:
    """R-K47: the idle gap is 2 minutes: warnings at 2 and 4, the close at 6."""
    assert load_erp_config(tmp_path).idle_minutes == 2


@pytest.mark.parametrize("value", [0, 121])
def test_idle_minutes_out_of_range_is_invalid(tmp_path: Path, value: int) -> None:
    """R-K47: the gap is 1 to 120 minutes."""
    (tmp_path / "erp.yaml").write_text(f"idle_minutes: {value}\n")
    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_idle_minutes_is_read(tmp_path: Path) -> None:
    """R-K47: the host sets the gap in erp.yaml."""
    (tmp_path / "erp.yaml").write_text("idle_minutes: 5\n")
    assert load_erp_config(tmp_path).idle_minutes == 5


def test_idle_more_minutes_default_range_and_fit(tmp_path: Path) -> None:
    """R-K47: the hold defaults to 2, is 1 to 120, and 3 gaps plus it must fit the focus timeout."""
    assert load_erp_config(tmp_path).idle_more_minutes == 2
    for text in (
        "idle_more_minutes: 0\n",
        "idle_more_minutes: 121\n",
        "idle_minutes: 39\nidle_more_minutes: 4\n",
    ):
        (tmp_path / "erp.yaml").write_text(text)
        with pytest.raises(ValidationError):
            load_erp_config(tmp_path)
    (tmp_path / "erp.yaml").write_text("idle_minutes: 39\nidle_more_minutes: 3\n")
    assert load_erp_config(tmp_path).idle_more_minutes == 3


def test_idle_close_past_the_focus_timeout_is_invalid(tmp_path: Path) -> None:
    """R-K47: 3 gaps of 41 minutes would end after the 120-minute focus timeout: refused."""
    (tmp_path / "erp.yaml").write_text("idle_minutes: 41\n")
    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)
