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


@pytest.mark.parametrize(
    ("line", "matches"),
    [
        ("CONSULTADO EN;", True),
        ("Consulte en:", True),
        ("ESTE DOCUMENTO PUEDE SER VALIDADO EN:", True),
        ("ESTE DOCUMENTO 1 IEDE SER VALIDADO EN: |", True),
        ("ESTE DOCUMENTO + JEDE SER VALIDADO EN: !", True),
        ("Este comprobarite puede ser consultado en“: Su", True),
        ("Este comprobante puede ser consultado en :", True),
        ("validado en https://sfe.example.pe", False),
        ("consultado en la tienda", False),
        ("Consulte en: www", False),
        ("consulte en: htt", False),
        ("TOTAL EN SOLES", False),
        ("VALIDADO POR", False),
    ],
)
def test_printed_url_anchor_takes_consult_and_validado_lines_only(line: str, matches: bool) -> None:
    """D266: the anchor matches a consult or validado line ending at `en`, with OCR noise after it."""
    assert (load_rules(RULES_PATH).anchor_pattern.search(line) is not None) is matches
