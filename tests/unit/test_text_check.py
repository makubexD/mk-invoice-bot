"""The check of an edited ERP text (admin spec R-A5, R-A6)."""

import pytest

from invoicebot.kernel.text_check import (
    EMAIL_BODY,
    EMAIL_SUBJECT,
    LABEL,
    LIST_TITLE,
    MENU_DESCRIPTION,
    MESSAGE,
    ROW_DESCRIPTION,
    SHEET_ROW,
    SIGNATURE,
    SUMMARY_LINE,
    VALUE_WORD,
    Problem,
    ProblemKind,
    TextKind,
    check_edit,
    fields,
)

_DEFAULT = "Hola {name}: {link}"


def test_fields_names_the_placeholders() -> None:
    """R-A5: the placeholders of a text are its ``{name}`` parts."""
    assert fields(_DEFAULT) == {"name", "link"}


def test_the_same_placeholders_in_another_order_pass() -> None:
    """R-A5: order is free."""
    assert check_edit(_DEFAULT, "{link} para {name}", MESSAGE) is None


def test_an_unknown_placeholder_is_named() -> None:
    """R-A5: no placeholder the default lacks, and that is said before the missing one."""
    problem = check_edit(_DEFAULT, "Hola {nombre}: {link}", MESSAGE)
    assert problem == Problem(ProblemKind.UNKNOWN, ("nombre",))


def test_a_missing_placeholder_is_named() -> None:
    """R-A5: every placeholder of the default stays."""
    assert check_edit(_DEFAULT, "Hola {name}", MESSAGE) == Problem(ProblemKind.MISSING, ("link",))


@pytest.mark.parametrize(
    "start",
    [
        "Hola {name",
        "Hola name}",
        "{name!r}",
        "{name:>9}",
        "{name:}",
        "{name.upper}",
        "{name[0]}",
        "{}",
        "{0}",
        "{{name}}",
    ],
)
def test_any_other_use_of_braces_is_refused(start: str) -> None:
    """R-A5: a placeholder is written ``{name}`` and nothing else uses braces."""
    problem = check_edit(_DEFAULT, f"{start} {{link}}", MESSAGE)
    assert problem == Problem(ProblemKind.BRACES)


def test_a_placeholder_used_too_often_is_refused() -> None:
    """R-A5: none more often than in the default."""
    problem = check_edit(_DEFAULT, "{name} {name} {link}", MESSAGE)
    assert problem == Problem(ProblemKind.REPEAT, ("name",))
    assert check_edit("{name} y {name}", "{name}, sí, {name}", MESSAGE) is None


def test_an_empty_text_is_refused() -> None:
    """R-A6: a text is not empty."""
    assert check_edit("Hola", "", MESSAGE) == Problem(ProblemKind.EMPTY)


def test_a_message_holds_600_characters() -> None:
    """R-A6: the limit of a message."""
    assert check_edit("Hola", "a" * 600, MESSAGE) is None
    assert check_edit("Hola", "a" * 601, MESSAGE) == Problem(ProblemKind.LENGTH, limit=600, length=601)


def test_a_label_is_short_and_one_line() -> None:
    """R-A6: the limits of a label."""
    assert check_edit("Ver", "a" * 20, LABEL) is None
    assert check_edit("Ver", "a" * 21, LABEL) == Problem(ProblemKind.LENGTH, limit=20, length=21)
    assert check_edit("Ver", "uno\ndos", LABEL) == Problem(ProblemKind.LINES)


def test_a_label_another_one_holds_is_refused() -> None:
    """R-A6: two equal buttons cannot be sent, whatever their case."""
    assert check_edit("Original", "VOLVER", LABEL, taken=["Volver"]) == Problem(ProblemKind.TAKEN)
    assert check_edit("Original", "Atrás", LABEL, taken=["Volver"]) is None


@pytest.mark.parametrize(
    ("kind", "limit"),
    [
        (LIST_TITLE, 20),
        (ROW_DESCRIPTION, 72),
        (MENU_DESCRIPTION, 72),
        (VALUE_WORD, 40),
        (SUMMARY_LINE, 200),
        (EMAIL_SUBJECT, 120),
        (SHEET_ROW, 120),
        (EMAIL_BODY, 2000),
        (SIGNATURE, 300),
    ],
)
def test_each_kind_takes_its_limit_and_no_more(kind: TextKind, limit: int) -> None:
    """R-A6: each kind has its own length."""
    assert check_edit("a", "a" * limit, kind) is None
    assert check_edit("a", "a" * (limit + 1), kind) == Problem(
        ProblemKind.LENGTH, limit=limit, length=limit + 1
    )


@pytest.mark.parametrize("kind", [EMAIL_BODY, SIGNATURE])
def test_a_mail_body_and_a_signature_take_line_breaks(kind: TextKind) -> None:
    """R-A6: only these two kinds, and a message, run over several lines."""
    assert check_edit("a", "a\nb", kind) is None
    assert check_edit("a", "a\nb", SHEET_ROW) == Problem(ProblemKind.LINES)


def test_text_kinds_with_equal_limits_stay_different() -> None:
    """R-A6: a list title is not a label, so it never clashes with one."""
    assert LIST_TITLE != LABEL
    assert ROW_DESCRIPTION != MENU_DESCRIPTION
