"""R-E44: SUNAT's observations on an accepted document are shown short, one line each."""

from invoicebot.modules.exports.issue_filed import observations


def test_no_observations_add_nothing() -> None:
    """R-E44: EM-092 ends at the document when SUNAT said nothing more."""
    assert observations(None) == ""
    assert observations("") == ""
    assert observations("\n  \n") == ""


def test_each_observation_is_one_short_line() -> None:
    """R-E44: SUNAT's text is untrusted: spaces are folded and each line is cut at 200 characters."""
    shown = observations("4287  El precio\tunitario\n" + "x" * 400)

    assert shown == "\n4287 El precio unitario\n" + "x" * 200


def test_at_most_ten_observations_are_listed() -> None:
    """R-E44: a long list stops at ten, so the test mark after it (EM-547) still fits the message."""
    shown = observations("\n".join(f"obs {n}" for n in range(1, 31)))

    assert shown.splitlines()[1:] == [f"obs {n}" for n in range(1, 11)]
