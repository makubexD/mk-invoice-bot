"""D217: the trusted QR URL host list in the parsing rules."""

from pathlib import Path

import pytest
import yaml

from invoicebot.extract.parsing_rules import ParsingRules, load_rules

RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "parsing_rules.yaml"


def _rules_with_hosts(hosts: list[str]) -> ParsingRules:
    document = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))
    document["qr_url_hosts"] = hosts
    return ParsingRules.model_validate(document)


def test_repo_rules_load_with_trusted_hosts() -> None:
    """D217: the repo's parsing_rules.yaml loads and lists sy.ecomprobantes.pe."""
    assert "sy.ecomprobantes.pe" in load_rules(RULES_PATH).qr_url_hosts


def test_empty_host_list_is_refused() -> None:
    """D217: an empty qr_url_hosts list is refused."""
    with pytest.raises(ValueError, match="at least one host"):
        _rules_with_hosts([])


@pytest.mark.parametrize("entry", ["HTTPS://x.pe", "x.pe/path", "x.pe:443", "Upper.pe", "localhost"])
def test_malformed_host_is_refused(entry: str) -> None:
    """D217: a scheme, path, port, upper case or a dotless host is refused, naming the entry."""
    with pytest.raises(ValueError, match="lower-case host name"):
        _rules_with_hosts(["ok.pe", entry])


def test_duplicate_host_is_refused() -> None:
    """D217: a host listed twice is refused, naming the entry."""
    with pytest.raises(ValueError, match=r"x\.pe"):
        _rules_with_hosts(["x.pe", "y.pe", "x.pe"])
