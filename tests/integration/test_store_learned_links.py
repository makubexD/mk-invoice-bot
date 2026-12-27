"""Integration tests for the learned links store (D254, D256)."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.store.learned_links import (
    APPROVED,
    REJECTED,
    WORKED,
    LearnedLinkRow,
    Proof,
    get,
    record_proof,
    reject,
    restore,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
#: One store call on the connection it is given.
Call = Callable[[AsyncConnection[Any]], Awaitable[Any]]

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
RUC = 20000000001
BASE = "https://portal.example.pe/consulta"
OTHER_BASE = "https://portal.example.pe/otra"
FIRST = "01-F001-123"
SECOND = "01-F001-124"
THIRD = "01-F001-125"


def _template(base: str, total_fmt: str, **literals: str) -> str:
    """Return a template's JSON; each of ``literals`` is one more parameter kept as read."""
    params = [
        {"name": "doc_serie", "literal": None, "fmt": "serie"},
        {"name": "doc_number", "literal": None, "fmt": "numero_8"},
        {"name": "total", "literal": None, "fmt": total_fmt},
        *({"name": name, "literal": value, "fmt": None} for name, value in literals.items()),
    ]
    return json.dumps({"base": base, "params": params})


#: A value kept as read, the same in every receipt: such a template is approved by a second
#: receipt, never at its first (D256).
KEPT = {"empresa": "7"}
A = _template(BASE, "total_short", **KEPT)
A2 = _template(BASE, "total_2", **KEPT)
B = _template(OTHER_BASE, "total_short", **KEPT)
#: Templates the bot writes whole: no value kept as read (D256).
WHOLE = _template(BASE, "total_short")
WHOLE_OTHER_BASE = _template(OTHER_BASE, "total_short")
#: ``WHOLE`` with its total written another way.
WHOLE_2 = _template(BASE, "total_2")
#: The same link with a value that is new in every receipt.
TOKEN_1 = _template(BASE, "total_short", ticket="aaa")
TOKEN_2 = _template(BASE, "total_short", ticket="bbb")
#: Another token in a receipt whose total also reads as another format.
TOKEN_3 = _template(BASE, "total_2", ticket="ccc")
#: The same base with another parameter.
A_OTHER_QUERY = _template(BASE, "total_short", **KEPT, sede="1")


def _total_as_read(template: str) -> str:
    """Return ``template`` with its total kept as read where it had a format."""
    data = json.loads(template)
    params = [
        {"name": "total", "literal": "1,234.50", "fmt": None} if param["name"] == "total" else param
        for param in data["params"]
    ]
    return json.dumps({**data, "params": params})


def _named(name: str) -> str:
    """Return ``WHOLE`` with one more parameter the bot writes, called ``name``."""
    data = json.loads(WHOLE)
    return json.dumps({**data, "params": [*data["params"], {"name": name, "literal": None, "fmt": "tipo"}]})


#: The same parameter names, with the total kept as read where ``A`` has a format.
A_TOTAL_AS_READ = _total_as_read(A)
#: The token of ``TOKEN_1`` in a receipt whose total is kept as read.
TOKEN_1_TOTAL_AS_READ = _total_as_read(TOKEN_1)
#: Another token in a receipt whose total is kept as read.
TOKEN_2_TOTAL_AS_READ = _total_as_read(TOKEN_2)
#: Another token under another parameter name.
TOKEN_OTHER_NAME = _template(BASE, "total_short", codigo="bbb")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_links(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test from an empty learned_links table."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_links")
    yield


async def _row(conn: AsyncConnection[Any]) -> LearnedLinkRow:
    row = await get(conn, RUC)
    assert row is not None
    return row


async def _facts(conn: AsyncConnection[Any]) -> tuple[Any, str, int]:
    """Return the row's template as JSON, its state and its proofs."""
    row = await _row(conn)
    return (None if row.template is None else json.loads(row.template), row.state, row.proofs)


async def _last_receipt(conn: AsyncConnection[Any]) -> str | None:
    """Return the receipt of the row's last proof."""
    return (await _row(conn)).last_receipt


async def _approved(conn: AsyncConnection[Any]) -> None:
    assert await record_proof(conn, RUC, A, FIRST, written=True) is Proof.LEARNED
    assert await record_proof(conn, RUC, A, SECOND, written=True) is Proof.APPROVED


async def test_get_without_a_row_is_none(db_pool: Pool) -> None:
    """D254: an issuer with nothing learned has no row."""
    async with db_pool.connection() as conn:
        assert await get(conn, RUC) is None


@pytest.mark.parametrize(
    "template", [A, _template(BASE, "total_short", empresa="")], ids=["a value", "a blank value"]
)
async def test_first_proof_saves_a_template_with_a_value_as_read_as_worked(
    db_pool: Pool, template: str
) -> None:
    """D254, D256: the first receipt of a link with a value kept as read, a blank one too, saves the
    template as `worked` with one proof."""
    async with db_pool.connection() as conn:
        proof = await record_proof(conn, RUC, template, FIRST, written=True)
        row = await _row(conn)

    assert proof is Proof.LEARNED
    assert row.ruc_emisor == RUC
    assert row.template is not None
    assert json.loads(row.template) == json.loads(template)
    assert (row.state, row.proofs) == (WORKED, 1)


async def test_first_proof_approves_a_template_the_bot_wrote_whole(db_pool: Pool) -> None:
    """D256: the first receipt of a link with no value kept as read, written by the bot, approves it."""
    async with db_pool.connection() as conn:
        proof = await record_proof(conn, RUC, WHOLE, FIRST, written=True)
        facts = await _facts(conn)
        last_receipt = await _last_receipt(conn)

    assert proof is Proof.APPROVED_FIRST
    assert facts == (json.loads(WHOLE), APPROVED, 1)
    assert last_receipt == FIRST


async def test_first_proof_of_a_link_the_bot_did_not_write_is_worked(db_pool: Pool) -> None:
    """D256: a link that got the files as read and is not what the bot writes is not approved at once."""
    async with db_pool.connection() as conn:
        proof = await record_proof(conn, RUC, WHOLE, FIRST, written=False)
        facts = await _facts(conn)

    assert proof is Proof.LEARNED
    assert facts == (json.loads(WHOLE), WORKED, 1)


@pytest.mark.parametrize(
    ("path", "proof", "state"),
    [
        pytest.param("/consulta/cpe", Proof.APPROVED_FIRST, APPROVED, id="short words"),
        pytest.param("/v123/consulta", Proof.APPROVED_FIRST, APPROVED, id="three digits"),
        pytest.param("/abcdefghijklmno/consulta", Proof.APPROVED_FIRST, APPROVED, id="fifteen characters"),
        pytest.param("/cpe/2026/consulta", Proof.LEARNED, WORKED, id="four digits"),
        pytest.param("/cpe/a%31%32%33%34", Proof.LEARNED, WORKED, id="four escaped digits"),
        pytest.param("/abcdefghijklmnop/consulta", Proof.LEARNED, WORKED, id="sixteen characters"),
    ],
)
async def test_first_proof_reads_the_path_of_the_base(
    db_pool: Pool, path: str, proof: Proof, state: str
) -> None:
    """D256: a path that can carry a token or a person's document (four digits in a row, a part of
    sixteen characters) is not the bot's, so its link is not approved at the first receipt."""
    template = _template(f"https://portal.example.pe{path}", "total_short")
    async with db_pool.connection() as conn:
        got = await record_proof(conn, RUC, template, FIRST, written=True)
        facts = await _facts(conn)

    assert got is proof
    assert facts == (json.loads(template), state, 1)


@pytest.mark.parametrize(
    ("template", "proof", "state"),
    [
        pytest.param(
            _template("https://u123.example.pe/consulta", "total_short"),
            Proof.APPROVED_FIRST,
            APPROVED,
            id="three digits in the host",
        ),
        pytest.param(_named("campo123"), Proof.APPROVED_FIRST, APPROVED, id="three digits in a name"),
        pytest.param(_named("a" * 31), Proof.APPROVED_FIRST, APPROVED, id="a name of 31 characters"),
        pytest.param(
            _template("https://u1234.example.pe/consulta", "total_short"),
            Proof.LEARNED,
            WORKED,
            id="four digits in the host",
        ),
        pytest.param(
            _template("https://portal.example.pe:443/consulta", "total_short"),
            Proof.LEARNED,
            WORKED,
            id="a port",
        ),
        pytest.param(
            _template("https://portal.example.pe/u/ana@example.pe/c", "total_short"),
            Proof.LEARNED,
            WORKED,
            id="a mail address in the path",
        ),
        pytest.param(
            _template("https://portal.example.pe/u/a%40b.pe/c", "total_short"),
            Proof.LEARNED,
            WORKED,
            id="an escaped mail address in the path",
        ),
        pytest.param(_named("dni1234"), Proof.LEARNED, WORKED, id="four digits in a name"),
        pytest.param(_named("d%31%32%33%34"), Proof.LEARNED, WORKED, id="four escaped digits in a name"),
        pytest.param(_named("ana@example.pe"), Proof.LEARNED, WORKED, id="a mail address in a name"),
        pytest.param(_named("a" * 32), Proof.LEARNED, WORKED, id="a name of 32 characters"),
    ],
)
async def test_first_proof_reads_the_host_and_the_names_too(
    db_pool: Pool, template: str, proof: Proof, state: str
) -> None:
    """D256: a host or a parameter's name that can carry a person's document, a mail address or a
    token, and a base with a port, which the ops repo's file refuses, is not approved at the first
    receipt."""
    async with db_pool.connection() as conn:
        got = await record_proof(conn, RUC, template, FIRST, written=True)
        facts = await _facts(conn)

    assert got is proof
    assert facts == (json.loads(template), state, 1)


async def test_a_template_approved_at_its_first_receipt_counts_the_next_quietly(db_pool: Pool) -> None:
    """D256: the receipt that approved a link is not counted twice, and the next one adds a proof and
    tells nothing."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, WHOLE, FIRST, written=True)
        again = await record_proof(conn, RUC, WHOLE, FIRST, written=True)
        after_again = await _facts(conn)
        second = await record_proof(conn, RUC, WHOLE, SECOND, written=True)
        facts = await _facts(conn)

    assert again is Proof.NONE
    assert after_again == (json.loads(WHOLE), APPROVED, 1)
    assert second is Proof.NONE
    assert facts == (json.loads(WHOLE), APPROVED, 2)


async def test_a_worked_template_the_bot_writes_whole_still_needs_a_second_receipt(db_pool: Pool) -> None:
    """D256: a link saved as `worked` before the rule, with no value kept as read, is not approved by
    its own receipt again; another receipt approves it."""
    async with db_pool.connection() as conn:
        await restore(conn, LearnedLinkRow(RUC, WHOLE, WORKED, 1, FIRST, RESTORED_AT))
        again = await record_proof(conn, RUC, WHOLE, FIRST, written=True)
        after_again = await _facts(conn)
        second = await record_proof(conn, RUC, WHOLE, SECOND, written=True)
        facts = await _facts(conn)

    assert again is Proof.NONE
    assert after_again == (json.loads(WHOLE), WORKED, 1)
    assert second is Proof.APPROVED
    assert facts == (json.loads(WHOLE), APPROVED, 2)


async def test_the_same_receipt_is_not_a_second_proof(db_pool: Pool) -> None:
    """D254: the receipt that taught the template does not prove it again."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        proof = await record_proof(conn, RUC, A, FIRST, written=True)
        facts = await _facts(conn)

    assert proof is Proof.NONE
    assert facts == (json.loads(A), WORKED, 1)


async def test_a_second_receipt_approves_the_template(db_pool: Pool) -> None:
    """D254: a second receipt (another serie-número) with the same template approves it."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        proof = await record_proof(conn, RUC, A, SECOND, written=True)
        facts = await _facts(conn)

    assert proof is Proof.APPROVED
    assert facts == (json.loads(A), APPROVED, 2)


async def test_an_approved_template_counts_a_third_receipt_quietly(db_pool: Pool) -> None:
    """D254: a later receipt of an approved template adds a proof and tells nothing."""
    async with db_pool.connection() as conn:
        await _approved(conn)
        proof = await record_proof(conn, RUC, A, THIRD, written=True)
        facts = await _facts(conn)

    assert proof is Proof.NONE
    assert facts == (json.loads(A), APPROVED, 3)


@pytest.mark.parametrize("receipt", [SECOND, FIRST], ids=["another receipt", "the same receipt"])
async def test_another_template_replaces_a_worked_one(db_pool: Pool, receipt: str) -> None:
    """D254: a different template that works from a receipt's own link replaces a `worked` one."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        proof = await record_proof(conn, RUC, B, receipt, written=True)
        facts = await _facts(conn)

    assert proof is Proof.LEARNED
    assert facts == (json.loads(B), WORKED, 1)


async def test_a_whole_template_on_another_base_replaces_a_worked_one_as_worked(db_pool: Pool) -> None:
    """D256: one receipt cannot put a link on another address in an issuer's row and have it approved
    at once: it replaces a `worked` one as `worked`."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        proof = await record_proof(conn, RUC, WHOLE_OTHER_BASE, SECOND, written=True)
        facts = await _facts(conn)

    assert proof is Proof.LEARNED
    assert facts == (json.loads(WHOLE_OTHER_BASE), WORKED, 1)


async def test_a_whole_template_in_another_format_replaces_a_worked_one_as_worked(db_pool: Pool) -> None:
    """D256: one receipt that writes a value another way does not approve a `worked` link: its
    template replaces the saved one as `worked`."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, WHOLE, FIRST, written=False)
        proof = await record_proof(conn, RUC, WHOLE_2, SECOND, written=True)
        facts = await _facts(conn)

    assert proof is Proof.LEARNED
    assert facts == (json.loads(WHOLE_2), WORKED, 1)


async def test_the_receipt_of_a_worked_row_does_not_approve_other_parameters(db_pool: Pool) -> None:
    """D256: one receipt is one proof: sent again with other parameters on the address, the receipt
    that saved a `worked` link starts the new template as `worked`, and another receipt approves it."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        again = await record_proof(conn, RUC, WHOLE, FIRST, written=True)
        after_again = await _facts(conn)
        second = await record_proof(conn, RUC, WHOLE, SECOND, written=True)
        facts = await _facts(conn)

    assert again is Proof.LEARNED
    assert after_again == (json.loads(WHOLE), WORKED, 1)
    assert second is Proof.APPROVED
    assert facts == (json.loads(WHOLE), APPROVED, 2)


@pytest.mark.parametrize("approved", [False, True], ids=["worked", "approved"])
async def test_a_whole_template_with_other_parameters_on_the_base_is_approved_at_once(
    db_pool: Pool, approved: bool
) -> None:
    """D256: other parameters on the saved link's address start as a first receipt's do, in either
    state: with no value kept as read the new template is approved with one proof."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        if approved:
            await record_proof(conn, RUC, A, SECOND, written=True)
        proof = await record_proof(conn, RUC, WHOLE, THIRD, written=True)
        facts = await _facts(conn)
        last_receipt = await _last_receipt(conn)

    assert proof is Proof.APPROVED_FIRST
    assert facts == (json.loads(WHOLE), APPROVED, 1)
    assert last_receipt == THIRD


async def test_a_replaced_template_needs_its_own_second_receipt(db_pool: Pool) -> None:
    """D254: after a replacement the receipt that replaced it is the newest proof, not a second one."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        await record_proof(conn, RUC, B, SECOND, written=True)
        again = await record_proof(conn, RUC, B, SECOND, written=True)
        proof = await record_proof(conn, RUC, B, THIRD, written=True)
        facts = await _facts(conn)

    assert again is Proof.NONE
    assert proof is Proof.APPROVED
    assert facts == (json.loads(B), APPROVED, 2)


async def test_an_approved_template_takes_another_format_and_tells(db_pool: Pool) -> None:
    """D254: the same link with one value written another way replaces an approved one, which stays
    approved, and the admins are told."""
    async with db_pool.connection() as conn:
        await _approved(conn)
        proof = await record_proof(conn, RUC, A2, THIRD, written=True)
        again = await record_proof(conn, RUC, A2, THIRD, written=True)
        facts = await _facts(conn)

    assert proof is Proof.APPROVED
    assert again is Proof.NONE
    assert facts == (json.loads(A2), APPROVED, 2)


@pytest.mark.parametrize(
    "template", [A_OTHER_QUERY, A_TOTAL_AS_READ], ids=["one more parameter", "a format now kept as read"]
)
async def test_an_approved_template_starts_again_on_other_parameters(db_pool: Pool, template: str) -> None:
    """D254, D256: one receipt with other parameters on the same address, one of them kept as read,
    does not stay approved: the new template is `worked` with one proof until a second receipt
    proves it."""
    async with db_pool.connection() as conn:
        await _approved(conn)
        proof = await record_proof(conn, RUC, template, THIRD, written=True)
        facts = await _facts(conn)

    assert proof is Proof.LEARNED
    assert facts == (json.loads(template), WORKED, 1)


async def test_a_link_with_a_token_per_receipt_is_never_approved(db_pool: Pool) -> None:
    """D254: a second receipt whose link differs only in a value kept as read (a token) neither
    proves nor replaces the saved template, and is reported as not saved."""
    async with db_pool.connection() as conn:
        first = await record_proof(conn, RUC, TOKEN_1, FIRST, written=True)
        second = await record_proof(conn, RUC, TOKEN_2, SECOND, written=True)
        facts = await _facts(conn)

    assert first is Proof.LEARNED
    assert second is Proof.OTHER
    assert facts == (json.loads(TOKEN_1), WORKED, 1)


async def test_a_token_link_is_not_learned_again_when_a_format_differs_too(db_pool: Pool) -> None:
    """D254: another token stays "not saved" when the receipt's total also reads as another format."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, TOKEN_1, FIRST, written=True)
        proof = await record_proof(conn, RUC, TOKEN_3, SECOND, written=True)
        facts = await _facts(conn)

    assert proof is Proof.OTHER
    assert facts == (json.loads(TOKEN_1), WORKED, 1)


async def _token_row(conn: AsyncConnection[Any], *, approved: bool) -> tuple[str, int, str]:
    """Save ``TOKEN_1`` as worked or approved; return the row's state, proofs and last receipt."""
    assert await record_proof(conn, RUC, TOKEN_1, FIRST, written=True) is Proof.LEARNED
    if not approved:
        return WORKED, 1, FIRST
    assert await record_proof(conn, RUC, TOKEN_1, SECOND, written=True) is Proof.APPROVED
    return APPROVED, 2, SECOND


@pytest.mark.parametrize("approved", [False, True], ids=["worked", "approved"])
async def test_a_token_link_stays_unsaved_when_another_parameter_is_now_kept_as_read(
    db_pool: Pool, approved: bool
) -> None:
    """D254: another token is never the saved link, also when the receipt's total is kept as read
    where the saved template has a format: the row stays as it was and the link is reported."""
    async with db_pool.connection() as conn:
        state, proofs, last = await _token_row(conn, approved=approved)
        proof = await record_proof(conn, RUC, TOKEN_2_TOTAL_AS_READ, THIRD, written=True)
        facts = await _facts(conn)
        last_receipt = await _last_receipt(conn)

    assert proof is Proof.OTHER
    assert facts == (json.loads(TOKEN_1), state, proofs)
    assert last_receipt == last


@pytest.mark.parametrize("approved", [False, True], ids=["worked", "approved"])
async def test_the_same_token_with_another_parameter_kept_as_read_starts_again(
    db_pool: Pool, approved: bool
) -> None:
    """D254: with every shared value as read unchanged, a parameter that is now kept as read is
    other parameters on the same address: the new template is `worked` with one proof."""
    async with db_pool.connection() as conn:
        await _token_row(conn, approved=approved)
        proof = await record_proof(conn, RUC, TOKEN_1_TOTAL_AS_READ, THIRD, written=True)
        facts = await _facts(conn)
        last_receipt = await _last_receipt(conn)

    assert proof is Proof.LEARNED
    assert facts == (json.loads(TOKEN_1_TOTAL_AS_READ), WORKED, 1)
    assert last_receipt == THIRD


async def test_another_token_under_another_name_replaces_a_worked_template(db_pool: Pool) -> None:
    """D254: parameter names are compared first, so a value under another name is another link."""
    async with db_pool.connection() as conn:
        await _token_row(conn, approved=False)
        proof = await record_proof(conn, RUC, TOKEN_OTHER_NAME, SECOND, written=True)
        facts = await _facts(conn)
        last_receipt = await _last_receipt(conn)

    assert proof is Proof.LEARNED
    assert facts == (json.loads(TOKEN_OTHER_NAME), WORKED, 1)
    assert last_receipt == SECOND


@pytest.mark.parametrize("template", [TOKEN_2, TOKEN_3], ids=["same formats", "another format too"])
async def test_an_approved_template_keeps_its_values_as_read(db_pool: Pool, template: str) -> None:
    """D254: one receipt cannot put another value kept as read into an approved template."""
    async with db_pool.connection() as conn:
        assert await record_proof(conn, RUC, TOKEN_1, FIRST, written=True) is Proof.LEARNED
        assert await record_proof(conn, RUC, TOKEN_1, SECOND, written=True) is Proof.APPROVED
        proof = await record_proof(conn, RUC, template, THIRD, written=True)
        facts = await _facts(conn)

    assert proof is Proof.OTHER
    assert facts == (json.loads(TOKEN_1), APPROVED, 2)


async def test_an_approved_template_is_not_replaced_from_another_base(db_pool: Pool) -> None:
    """D254: files from another address change nothing of an approved template, and are reported."""
    async with db_pool.connection() as conn:
        await _approved(conn)
        proof = await record_proof(conn, RUC, B, THIRD, written=True)
        facts = await _facts(conn)

    assert proof is Proof.OTHER
    assert facts == (json.loads(A), APPROVED, 2)


@pytest.mark.parametrize(
    "template", [A, B, WHOLE], ids=["its template", "another template", "one the bot wrote whole"]
)
async def test_a_rejected_row_takes_no_proof(db_pool: Pool, template: str) -> None:
    """D254, D256: after the owner's veto no template is learned, proved or approved."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        await reject(conn, RUC)
        proof = await record_proof(conn, RUC, template, SECOND, written=True)
        facts = await _facts(conn)

    assert proof is Proof.NONE
    assert facts == (json.loads(A), REJECTED, 1)


async def test_reject_from_worked(db_pool: Pool) -> None:
    """D254: [Rechazar] vetoes a `worked` template."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
        changed = await reject(conn, RUC)
        row = await _row(conn)

    assert changed is True
    assert row.state == REJECTED


async def test_reject_from_approved(db_pool: Pool) -> None:
    """D254: [Rechazar] vetoes an approved template."""
    async with db_pool.connection() as conn:
        await _approved(conn)
        changed = await reject(conn, RUC)
        row = await _row(conn)

    assert changed is True
    assert row.state == REJECTED


async def test_reject_with_no_row_saves_a_veto_without_a_template(db_pool: Pool) -> None:
    """D254: a veto can come before anything was learned."""
    async with db_pool.connection() as conn:
        changed = await reject(conn, RUC)
        facts = await _facts(conn)
        proof = await record_proof(conn, RUC, A, FIRST, written=True)
        after = await _facts(conn)

    assert changed is True
    assert facts == (None, REJECTED, 0)
    assert proof is Proof.NONE
    assert after == (None, REJECTED, 0)


async def test_reject_twice_changes_nothing_the_second_time(db_pool: Pool) -> None:
    """D254: a press on an issuer already vetoed reports that nothing changed."""
    async with db_pool.connection() as conn:
        await reject(conn, RUC)
        changed = await reject(conn, RUC)

    assert changed is False


#: The test's own row lock, so that removing the store's ``FOR UPDATE`` does not remove this one.
ROW_LOCK_SQL = "SELECT 1 FROM learned_links WHERE ruc_emisor = %s FOR UPDATE"


def _proof(receipt: str, template: str = A) -> Call:
    return lambda conn: record_proof(conn, RUC, template, receipt, written=True)


async def _veto(conn: AsyncConnection[Any]) -> bool:
    return await reject(conn, RUC)


async def _row_lock(conn: AsyncConnection[Any]) -> None:
    await conn.execute(ROW_LOCK_SQL, (RUC,))


async def _worked(db_pool: Pool) -> None:
    """Commit ``A`` as worked, proven by ``FIRST``."""
    async with db_pool.connection() as conn:
        assert await record_proof(conn, RUC, A, FIRST, written=True) is Proof.LEARNED


async def _until_waiting(
    watch: AsyncConnection[Any], waiting: AsyncConnection[Any], task: asyncio.Task[Any]
) -> None:
    """Return once ``waiting`` is blocked by another transaction; a task that ended did not wait."""
    async with asyncio.timeout(5):
        while True:
            assert not task.done()
            cur = await watch.execute("SELECT cardinality(pg_blocking_pids(%s))", (waiting.info.backend_pid,))
            row = await cur.fetchone()
            if row is not None and row[0]:
                return
            await asyncio.sleep(0.02)


async def _race(
    db_pool: Pool, first: Call, second: Call, *, then: Call | None = None, commit: bool = True
) -> tuple[Any, Any, Any]:
    """Run ``first`` in one transaction, see ``second`` wait for it in another, then end the first.

    ``then`` runs in the first transaction while the second waits. Returns what ``first``,
    ``then`` and ``second`` returned.
    """
    async with db_pool.connection() as one, db_pool.connection() as two:
        started = await first(one)
        task = asyncio.create_task(second(two))
        try:
            await _until_waiting(one, two, task)
            after = None if then is None else await then(one)
            await (one.commit() if commit else one.rollback())
            async with asyncio.timeout(5):
                return started, after, await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _stored(db_pool: Pool) -> tuple[Any, str, int, str | None]:
    """Return the row's template, state, proofs and last receipt, read after both transactions."""
    async with db_pool.connection() as conn:
        return (*await _facts(conn), await _last_receipt(conn))


async def test_record_proof_two_first_proofs_at_once_approve_the_template(db_pool: Pool) -> None:
    """D254: the second of two first proofs waits for the first one's insert and is its second receipt."""
    first, _, second = await _race(db_pool, _proof(FIRST), _proof(SECOND))

    assert (first, second) == (Proof.LEARNED, Proof.APPROVED)
    assert await _stored(db_pool) == (json.loads(A), APPROVED, 2, SECOND)


async def test_record_proof_two_first_proofs_of_a_whole_template_approve_it_once(db_pool: Pool) -> None:
    """D256: of two first proofs at once of a link the bot wrote whole, one approves it and the one
    that waited adds a proof and tells nothing."""
    first, _, second = await _race(db_pool, _proof(FIRST, WHOLE), _proof(SECOND, WHOLE))

    assert (first, second) == (Proof.APPROVED_FIRST, Proof.NONE)
    assert await _stored(db_pool) == (json.loads(WHOLE), APPROVED, 2, SECOND)


async def test_record_proof_after_a_first_proof_rolled_back_is_the_first(db_pool: Pool) -> None:
    """D254: a first proof that is rolled back counts for nothing: the waiting one saves the row."""
    first, _, second = await _race(db_pool, _proof(FIRST), _proof(SECOND), commit=False)

    assert (first, second) == (Proof.LEARNED, Proof.LEARNED)
    assert await _stored(db_pool) == (json.loads(A), WORKED, 1, SECOND)


async def test_record_proof_waiting_for_an_approval_is_counted_after_it(db_pool: Pool) -> None:
    """D254: a third receipt that waits for the approving one tells nothing and loses no proof."""
    await _worked(db_pool)

    first, _, second = await _race(db_pool, _proof(SECOND), _proof(THIRD))

    assert (first, second) == (Proof.APPROVED, Proof.NONE)
    assert await _stored(db_pool) == (json.loads(A), APPROVED, 3, THIRD)


async def test_record_proof_waiting_for_a_veto_changes_nothing(db_pool: Pool) -> None:
    """D254: a proof that waits for the owner's veto finds the veto and leaves the row alone."""
    await _worked(db_pool)

    first, _, second = await _race(db_pool, _veto, _proof(SECOND))

    assert (first, second) == (True, Proof.NONE)
    assert await _stored(db_pool) == (json.loads(A), REJECTED, 1, FIRST)


async def test_reject_waiting_for_a_proof_vetoes_the_approved_template(db_pool: Pool) -> None:
    """D254: a veto that waits for an approving proof is set after it: the veto wins."""
    await _worked(db_pool)

    first, _, second = await _race(db_pool, _proof(SECOND), _veto)

    assert (first, second) == (Proof.APPROVED, True)
    assert await _stored(db_pool) == (json.loads(A), REJECTED, 2, SECOND)


async def test_record_proof_waiting_for_a_veto_with_no_row_saves_no_template(db_pool: Pool) -> None:
    """D254: a first proof that waits for a veto's new row finds the veto: nothing is learned."""
    first, _, second = await _race(db_pool, _veto, _proof(FIRST))

    assert (first, second) == (True, Proof.NONE)
    template, state, _, last_receipt = await _stored(db_pool)
    assert (template, state, last_receipt) == (None, REJECTED, None)


async def test_record_proof_waiting_for_the_row_lock_reads_the_row_after_it(db_pool: Pool) -> None:
    """D254: a proof reads the row under its lock: one that waited for an approval sees it, so it
    neither approves a second time nor loses the other receipt's proof."""
    await _worked(db_pool)

    _, approving, waiting = await _race(db_pool, _row_lock, _proof(THIRD), then=_proof(SECOND))

    assert (approving, waiting) == (Proof.APPROVED, Proof.NONE)
    assert await _stored(db_pool) == (json.loads(A), APPROVED, 3, THIRD)


async def test_get_gives_the_last_receipt_and_the_time_of_the_last_proof(db_pool: Pool) -> None:
    """R-5.11: the row carries the second receipt and the database's time of that proof."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, FIRST, written=True)
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, A, SECOND, written=True)
        cur = await conn.execute("SELECT now()")
        clock = await cur.fetchone()
        row = await _row(conn)

    assert row.last_receipt == SECOND
    assert clock is not None
    assert row.updated_at == clock[0]
    assert row.updated_at.utcoffset() is not None


async def test_get_after_a_veto_with_nothing_learned_has_no_receipt(db_pool: Pool) -> None:
    """R-5.11: a veto before anything was learned has no last receipt."""
    async with db_pool.connection() as conn:
        await reject(conn, RUC)
        row = await _row(conn)

    assert row.last_receipt is None


RESTORED_AT = datetime(2026, 12, 24, 22, 20, 0, 123456, tzinfo=UTC)
RESTORED_APPROVED = LearnedLinkRow(RUC, A, APPROVED, 2, SECOND, RESTORED_AT)
RESTORED_VETO = LearnedLinkRow(RUC, None, REJECTED, 0, None, RESTORED_AT)


def _parsed(row: LearnedLinkRow) -> LearnedLinkRow:
    """Return ``row`` with its template parsed: the database gives the text back with other spacing."""
    return replace(row, template=None if row.template is None else json.loads(row.template))


@pytest.mark.parametrize("given", [RESTORED_APPROVED, RESTORED_VETO], ids=["approved", "veto"])
async def test_restore_into_no_row_inserts_the_row_as_given(db_pool: Pool, given: LearnedLinkRow) -> None:
    """R-5.11: a restored row keeps its template, state, proofs, receipt and time."""
    async with db_pool.connection() as conn:
        inserted = await restore(conn, given)
        row = await _row(conn)

    assert inserted is True
    assert _parsed(row) == _parsed(given)


async def test_restore_over_an_existing_row_changes_nothing(db_pool: Pool) -> None:
    """R-5.11: the database is the home, so a file never replaces a row that exists."""
    async with db_pool.connection() as conn:
        await record_proof(conn, RUC, B, FIRST, written=True)
        before = await _row(conn)
        inserted = await restore(conn, RESTORED_APPROVED)
        after = await _row(conn)

    assert inserted is False
    assert after == before


async def test_a_restored_approved_row_counts_another_receipt(db_pool: Pool) -> None:
    """R-5.11: a restored approved link takes a later receipt as an approved one does."""
    async with db_pool.connection() as conn:
        await restore(conn, RESTORED_APPROVED)
        proof = await record_proof(conn, RUC, A, THIRD, written=True)
        facts = await _facts(conn)

    assert proof is Proof.NONE
    assert facts == (json.loads(A), APPROVED, 3)


async def test_a_restored_veto_learns_nothing(db_pool: Pool) -> None:
    """R-5.11: a restored veto stops a proof as the owner's press does."""
    async with db_pool.connection() as conn:
        await restore(conn, RESTORED_VETO)
        proof = await record_proof(conn, RUC, A, FIRST, written=True)
        facts = await _facts(conn)

    assert proof is Proof.NONE
    assert facts == (None, REJECTED, 0)


async def test_a_restored_approved_row_can_be_vetoed(db_pool: Pool) -> None:
    """R-5.11: the owner's veto holds over a restored approved link."""
    async with db_pool.connection() as conn:
        await restore(conn, RESTORED_APPROVED)
        vetoed = await reject(conn, RUC)
        row = await _row(conn)

    assert vetoed is True
    assert row.state == REJECTED
