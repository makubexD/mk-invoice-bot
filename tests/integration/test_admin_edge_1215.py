"""Admin edges from the e3b edge review (PR #520): an invite name, a stale "Dar"."""

# ruff: noqa: F811  # pytest passes the imported ``bot`` fixture by its parameter name

from integration.test_erp_join_requests import _Bot
from integration.test_live_run_admin_people import (
    ANA,
    _areas,
    _card,
    _invite_by_telegram,
    _tap,
    bot,  # noqa: F401  fixture
    erp_yaml,  # noqa: F401  fixture
    owner_prefers,  # noqa: F401  fixture
    pytestmark,  # noqa: F401  marks
)


async def test_an_invite_name_is_kept_on_one_line(bot: _Bot) -> None:
    """A name typed over two lines, with a no-break space, is stored as one tidy line."""
    ana = await _invite_by_telegram(bot, "Ana\nPérez  Ruiz", ANA)

    rows = await bot.rows("SELECT display_name FROM k_people WHERE profile_id = %s", ana)

    assert rows[0][0] == "Ana Pérez Ruiz"


async def test_a_stale_dar_writes_no_second_audit_row(bot: _Bot) -> None:
    """Pressing the same "Dar" twice leaves one grant and one audit row."""
    ana = await _invite_by_telegram(bot, "Ana", ANA)
    card = await _card(bot, "Ana")
    await _tap(bot, card, "Dar Catálogo")

    await _tap(bot, card, "Dar Catálogo")

    assert await _areas(bot, ana) == {"recibos", "catalogo"}
    rows = await bot.rows("SELECT 1 FROM k_audit WHERE action = 'grant' AND subject = %s", ana)
    assert len(rows) == 1
