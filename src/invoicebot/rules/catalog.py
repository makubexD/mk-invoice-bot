"""Business-rule catalog (spec 06): each BR-* rule's state and message key.

R-11.1: every stop, warning or reroute references a rule ID from
``specs/06-business-rules.md`` and sends that rule's catalogued message. The
parity test in ``tests/unit/test_rules_parity.py`` keeps this table and
``messages_es.py`` in sync with the spec.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    """One business rule.

    ``state`` is the invoice state the rule leads to (the spec's Result
    column), or ``None`` when it does not change the state. ``message_key``
    indexes ``MESSAGES`` and is ``None`` only for rules whose spec row carries
    no chat message.
    """

    id: str
    state: str | None
    message_key: str | None


RULES: dict[str, Rule] = {
    "BR-R01": Rule("BR-R01", None, "BR-R01"),
    "BR-R02": Rule("BR-R02", None, "BR-R02"),
    "BR-R03": Rule("BR-R03", "CONFIRMING", "BR-R03"),
    "BR-R04": Rule("BR-R04", "CONFIRMING", "BR-R04"),
    "BR-R05": Rule("BR-R05", "CANCELLED", "BR-R05"),
    "BR-R06": Rule("BR-R06", "CONFIRMING", None),
    "BR-R07": Rule("BR-R07", "CANCELLED", "BR-R07"),
    "BR-R08": Rule("BR-R08", "CANCELLED", "BR-R08"),
    "BR-R09": Rule("BR-R09", "CONFIRMING", "BR-R09"),
    "BR-R10": Rule("BR-R10", None, "BR-R10"),
    "BR-E01": Rule("BR-E01", "EXTRACT_FAILED", "BR-E01"),
    "BR-E02": Rule("BR-E02", "EXTRACT_FAILED", "BR-E02"),
    "BR-E03": Rule("BR-E03", "CONFIRMING", "BR-E03"),
    "BR-E04": Rule("BR-E04", "CANCELLED", "BR-E04"),
    "BR-E05": Rule("BR-E05", "CANCELLED", "BR-E05"),
    "BR-E06": Rule("BR-E06", None, None),
    "BR-E07": Rule("BR-E07", "CANCELLED", "BR-E07"),
    "BR-E08": Rule("BR-E08", "EXTRACT_FAILED", "BR-E08"),
    "BR-E09": Rule("BR-E09", None, "BR-E09"),
    "BR-E10": Rule("BR-E10", None, "BR-E10"),
    "BR-E11": Rule("BR-E11", None, "BR-E11"),
    "BR-V01": Rule("BR-V01", None, "BR-V01"),
    "BR-V02": Rule("BR-V02", "CONFIRM_INVALID", "BR-V02"),
    "BR-V03": Rule("BR-V03", None, "BR-V03"),
    "BR-V04": Rule("BR-V04", None, "BR-V04"),
    "BR-V05": Rule("BR-V05", None, "BR-V05"),
    "BR-V06": Rule("BR-V06", "CONFIRM_INVALID", "BR-V06"),
    "BR-F01": Rule("BR-F01", None, "BR-F01"),
    "BR-F02": Rule("BR-F02", None, "BR-F02"),
    "BR-F03": Rule("BR-F03", None, "BR-F03"),
    "BR-F04": Rule("BR-F04", None, "BR-F04"),
    "BR-F05": Rule("BR-F05", None, "BR-F05"),
    "BR-F06": Rule("BR-F06", None, "BR-F06"),
    "BR-F08": Rule("BR-F08", None, "BR-F08"),
    "BR-F09": Rule("BR-F09", None, "BR-F09"),
    "BR-F11": Rule("BR-F11", None, "BR-F11"),
    "BR-F10": Rule("BR-F10", None, "BR-F10"),
    "BR-F12": Rule("BR-F12", None, "BR-F12"),
    "BR-F13": Rule("BR-F13", "MANUAL_REQUIRED", "BR-F13"),
    "BR-F14": Rule("BR-F14", None, "BR-F14"),
    "BR-F15": Rule("BR-F15", None, "BR-F15"),
    "BR-F16": Rule("BR-F16", None, "BR-F16"),
    "BR-F17": Rule("BR-F17", None, "BR-F17"),
    "BR-F18": Rule("BR-F18", "WAITING_CAPTCHA", "BR-F18"),
    "BR-F19": Rule("BR-F19", None, "BR-F19"),
    "BR-F20": Rule("BR-F20", None, "BR-F20"),
    "BR-F21": Rule("BR-F21", None, "BR-F21"),
    "BR-F22": Rule("BR-F22", None, "BR-F22"),
    "BR-F23": Rule("BR-F23", None, "BR-F23"),
    "BR-F24": Rule("BR-F24", None, "BR-F24"),
    "BR-F25": Rule("BR-F25", None, "BR-F25"),
    "BR-F26": Rule("BR-F26", None, "BR-F26"),
    "BR-F27": Rule("BR-F27", None, "BR-F27"),
    "BR-F28": Rule("BR-F28", None, "BR-F28"),
    "BR-F29": Rule("BR-F29", None, "BR-F29"),
    "BR-F07": Rule("BR-F07", "MANUAL_REQUIRED", "BR-F07"),
    "BR-K01": Rule("BR-K01", "RECEIVED", "BR-K01"),
    "BR-K02": Rule("BR-K02", None, "BR-K02"),
    "BR-K03": Rule("BR-K03", "MANUAL_REQUIRED", "BR-K03"),
    "BR-K04": Rule("BR-K04", None, "BR-K04"),
    "BR-K05": Rule("BR-K05", "MANUAL_REQUIRED", "BR-K05"),
    "BR-K06": Rule("BR-K06", None, "BR-K06"),
    "BR-K07": Rule("BR-K07", None, "BR-K07"),
    "BR-D01": Rule("BR-D01", "PENDING_AUTH", "BR-D01"),
    "BR-D02": Rule("BR-D02", "MANUAL_REQUIRED", "BR-D02"),
    "BR-D03": Rule("BR-D03", None, "BR-D03"),
    "BR-D04": Rule("BR-D04", None, "BR-D04"),
    "BR-D05": Rule("BR-D05", None, "BR-D05"),
    "BR-D06": Rule("BR-D06", "CONFIRMING", "BR-D06"),
    "BR-D07": Rule("BR-D07", None, "BR-D07"),
    "BR-D08": Rule("BR-D08", "DONE", "BR-D08"),
    "BR-D09": Rule("BR-D09", None, "BR-D09"),
    "BR-D10": Rule("BR-D10", "DONE", "BR-D10"),
    "BR-D11": Rule("BR-D11", None, "BR-D11"),
    "BR-D12": Rule("BR-D12", None, "BR-D12"),
    "BR-D13": Rule("BR-D13", "DONE", "BR-D13"),
    "BR-D14": Rule("BR-D14", None, "BR-D14"),
    "BR-D15": Rule("BR-D15", None, "BR-D15"),
    "BR-D16": Rule("BR-D16", "DONE", "BR-D16"),
    "BR-D17": Rule("BR-D17", "DONE", "BR-D17"),
    "BR-D18": Rule("BR-D18", "DONE", "BR-D18"),
    "BR-D19": Rule("BR-D19", "BATCHED", "BR-D19"),
    "BR-D20": Rule("BR-D20", None, "BR-D20"),
    "BR-D21": Rule("BR-D21", "DELIVERING", "BR-D21"),
    "BR-D22": Rule("BR-D22", None, "BR-D22"),
    "BR-D23": Rule("BR-D23", "CANCELLED", None),
    "BR-D24": Rule("BR-D24", None, None),
    "BR-D25": Rule("BR-D25", None, "BR-D25"),
    "BR-D26": Rule("BR-D26", None, "BR-D26"),
    "BR-D27": Rule("BR-D27", None, "BR-D27"),
    "BR-D28": Rule("BR-D28", None, "BR-D28"),
    "BR-D29": Rule("BR-D29", None, "BR-D29"),
    "BR-P01": Rule("BR-P01", None, "BR-P01"),
    "BR-P02": Rule("BR-P02", None, "BR-P02"),
    "BR-P03": Rule("BR-P03", None, "BR-P03"),
    "BR-P04": Rule("BR-P04", None, "BR-P04"),
    "BR-S01": Rule("BR-S01", None, "BR-S01"),
    "BR-S02": Rule("BR-S02", None, "BR-S02"),
    "BR-S03": Rule("BR-S03", "FAILED", "BR-S03"),
    "BR-S04": Rule("BR-S04", None, "BR-S04"),
    "BR-S05": Rule("BR-S05", None, "BR-S05"),
    "BR-S06": Rule("BR-S06", None, "BR-S06"),
    "BR-S07": Rule("BR-S07", None, "BR-S07"),
    "BR-S08": Rule("BR-S08", "PENDING_USER", "BR-S08"),
    "BR-S09": Rule("BR-S09", "RECEIVED", "BR-S09"),
    "BR-S10": Rule("BR-S10", "CONFIRMING", "BR-S10"),
    "BR-O01": Rule("BR-O01", None, "BR-O01"),
    "BR-O02": Rule("BR-O02", None, "BR-O02"),
    "BR-O03": Rule("BR-O03", None, "BR-O03"),
    "BR-O04": Rule("BR-O04", None, "BR-O04"),
    "BR-O05": Rule("BR-O05", None, "BR-O05"),
    "BR-O06": Rule("BR-O06", None, "BR-O06"),
    "BR-O07": Rule("BR-O07", None, "BR-O07"),
    "BR-O08": Rule("BR-O08", None, "BR-O08"),
    "BR-O09": Rule("BR-O09", None, "BR-O09"),
    "BR-O10": Rule("BR-O10", None, "BR-O10"),
}
