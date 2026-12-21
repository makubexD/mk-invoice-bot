"""Integration tests for the partner store and its scope guard (R-PD1, R-PD2, R-PD12)."""

from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.partner import store

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def _never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
    return False


async def _company(conn: AsyncConnection[Any], name: str) -> int:
    return await store.create_company(conn, name)


async def _quote(conn: AsyncConnection[Any], number: str, operation_id: int | None) -> int:
    cur = await conn.execute(
        "INSERT INTO sales_quotes (number, customer_id, currency, created_by, operation_id) "
        "VALUES (%s, 501, 'USD', 'tester', %s) RETURNING id",
        (number, operation_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_duplicate_address_is_refused_on_another_company_ignoring_case(db_pool: Pool) -> None:
    """R-PD1: an address already on a company, in another case, is refused for another company."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        first = await _company(conn, "Empresa Correo Uno Inventada S.A.C.")
        second = await _company(conn, "Empresa Correo Dos Inventada S.A.C.")
        assert await store.add_email(conn, first, "  Despacho@Ejemplo.Test ", _never_taken) is None
        assert await store.add_email(conn, second, "despacho@ejemplo.test", _never_taken) == "on_company"
        assert await store.add_email(conn, first, "DESPACHO@EJEMPLO.TEST", _never_taken) == "on_company"


async def test_address_taken_elsewhere_is_refused(db_pool: Pool) -> None:
    """R-PD1: an address the injected checker says is taken is refused with "taken"."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Tres Inventada S.A.C.")
        seen: list[str] = []

        async def checker(_conn: AsyncConnection[Any], address: str) -> bool:
            seen.append(address)
            return address == "tarjeta@ejemplo.test"

        assert await store.add_email(conn, company, "  Tarjeta@Ejemplo.Test ", checker) == "taken"
        assert seen == ["tarjeta@ejemplo.test"]
        assert await store.add_email(conn, company, "libre@ejemplo.test", checker) is None


async def test_deactivated_company_leaves_the_person_without_company(db_pool: Pool) -> None:
    """R-PD12: a person of a deactivated company has ``company_of`` None."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        profile = "partner-store-deactivated"
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, 'Persona Inventada', 'db')",
            (profile,),
        )
        company = await _company(conn, "Empresa Inactiva Inventada S.A.C.")
        await store.set_person_company(conn, profile, company)
        assert await store.company_of(conn, profile) == company
        await store.deactivate_company(conn, company)
        assert await store.company_of(conn, profile) is None


async def test_company_cannot_see_another_company_operation_or_quotation(db_pool: Pool) -> None:
    """R-PD2: the guards reject another company's operation and quotation and accept its own."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company_a = await _company(conn, "Empresa Alcance A Inventada S.A.C.")
        company_b = await _company(conn, "Empresa Alcance B Inventada S.A.C.")
        operation_a, number = await store.create_operation(conn, company_a, 601)
        operation_b, _ = await store.create_operation(conn, company_b, 602)
        quote_a = await _quote(conn, "COT-2099-8001", operation_a)
        quote_b = await _quote(conn, "COT-2099-8002", operation_b)
        loose_quote = await _quote(conn, "COT-2099-8003", None)
        assert number != ""
        assert await store.operation_in_company(conn, operation_a, company_a) is True
        assert await store.operation_in_company(conn, operation_b, company_a) is False
        assert await store.quote_in_company(conn, quote_a, company_a) is True
        assert await store.quote_in_company(conn, quote_b, company_a) is False
        assert await store.quote_in_company(conn, loose_quote, company_a) is False


async def test_operations_of_lists_only_own_company_newest_first_and_paged(db_pool: Pool) -> None:
    """R-PD2: ``operations_of`` returns only the company's operations, newest first, paged."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company_a = await _company(conn, "Empresa Lista A Inventada S.A.C.")
        company_b = await _company(conn, "Empresa Lista B Inventada S.A.C.")
        first_id, first_number = await store.create_operation(conn, company_a, 701)
        second_id, second_number = await store.create_operation(conn, company_a, 702)
        third_id, third_number = await store.create_operation(conn, company_a, 703)
        await store.create_operation(conn, company_b, 704)
        newest = await store.operations_of(conn, company_a, 2, 0)
        older = await store.operations_of(conn, company_a, 2, 2)
        assert newest == [
            store.Operation(third_id, third_number, 703, False, company_a, None, None),
            store.Operation(second_id, second_number, 702, False, company_a, None, None),
        ]
        assert older == [store.Operation(first_id, first_number, 701, False, company_a, None, None)]


async def _operation(
    conn: AsyncConnection[Any],
    company_id: int,
    customer_id: int,
    *,
    thread_id: str | None = None,
    closed: bool = False,
) -> tuple[int, str]:
    operation_id, number = await store.create_operation(conn, company_id, customer_id)
    if thread_id is not None:
        await conn.execute(
            "UPDATE partner_operations SET thread_id = %s WHERE id = %s", (thread_id, operation_id)
        )
    if closed:
        await conn.execute("UPDATE partner_operations SET closed = true WHERE id = %s", (operation_id,))
    return operation_id, number


async def test_get_operation_reads_the_operation_and_returns_none_when_absent(db_pool: Pool) -> None:
    """R-PD10: ``get_operation`` returns the operation's read model or None for an unknown id."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Operación Uno Inventada S.A.C.")
        operation_id, number = await store.create_operation(conn, company, 801)
        found = await store.get_operation(conn, operation_id)
        assert found == store.Operation(operation_id, number, 801, False, company, None, None)
        assert await store.get_operation(conn, operation_id + 9999) is None


async def test_set_thread_sets_and_clears_the_operation_thread(db_pool: Pool) -> None:
    """R-PD10: ``set_thread`` stores the operation's thread and ``None`` clears it."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Hilo Operación Inventada S.A.C.")
        operation_id, _ = await store.create_operation(conn, company, 802)
        await store.set_thread(conn, operation_id, "thread-operation-1")
        found = await store.get_operation(conn, operation_id)
        assert found is not None
        assert found.thread_id == "thread-operation-1"
        await store.set_thread(conn, operation_id, None)
        cleared = await store.get_operation(conn, operation_id)
        assert cleared is not None
        assert cleared.thread_id is None


async def test_set_folder_sets_the_operation_folder(db_pool: Pool) -> None:
    """R-PD10: ``set_folder`` stores the operation's folder id."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Carpeta Operación Inventada S.A.C.")
        operation_id, _ = await store.create_operation(conn, company, 803)
        await store.set_folder(conn, operation_id, "folder-operation-1")
        found = await store.get_operation(conn, operation_id)
        assert found is not None
        assert found.folder_id == "folder-operation-1"


async def test_operations_open_lists_only_the_company_open_operations_paged(db_pool: Pool) -> None:
    """R-PD11: ``operations_open`` lists the company's open operations newest first, paged."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company_a = await _company(conn, "Empresa Abiertas A Inventada S.A.C.")
        company_b = await _company(conn, "Empresa Abiertas B Inventada S.A.C.")
        first_id, first_number = await _operation(conn, company_a, 811)
        second_id, second_number = await _operation(conn, company_a, 812)
        third_id, third_number = await _operation(conn, company_a, 813)
        closed_id, _ = await _operation(conn, company_a, 814, closed=True)
        await _operation(conn, company_b, 815)
        newest = await store.operations_open(conn, company_a, 2, 0)
        older = await store.operations_open(conn, company_a, 2, 2)
        assert newest == [
            store.Operation(third_id, third_number, 813, False, company_a, None, None),
            store.Operation(second_id, second_number, 812, False, company_a, None, None),
        ]
        assert older == [store.Operation(first_id, first_number, 811, False, company_a, None, None)]
        assert closed_id not in [operation.id for operation in newest + older]


async def test_operation_by_number_matches_exact_open_number_only(db_pool: Pool) -> None:
    """R-PD11: ``operation_by_number`` matches an exact open number, never a closed, unknown or partial."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Número Inventada S.A.C.")
        operation_id, number = await _operation(conn, company, 821)
        closed_id, closed_number = await _operation(conn, company, 822, closed=True)
        found = await store.operation_by_number(conn, number)
        assert found == store.Operation(operation_id, number, 821, False, company, None, None)
        assert await store.operation_by_number(conn, closed_number) is None
        assert await store.operation_by_number(conn, "OP-2099-999") is None
        assert await store.operation_by_number(conn, number[:-1]) is None
        assert await store.operation_by_number(conn, f"{number} extra") is None
        assert closed_id != operation_id


async def test_operation_by_thread_matches_only_its_thread(db_pool: Pool) -> None:
    """R-PD11: ``operation_by_thread`` finds the operation by its registered thread, else None."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Hilo Buscado Inventada S.A.C.")
        operation_id, number = await _operation(conn, company, 831, thread_id="thread-match-1")
        await _operation(conn, company, 832, thread_id="thread-other-2")
        found = await store.operation_by_thread(conn, "thread-match-1")
        assert found == store.Operation(operation_id, number, 831, False, company, "thread-match-1", None)
        assert await store.operation_by_thread(conn, "thread-unknown") is None


async def test_company_by_address_matches_only_an_active_company_ignoring_case(db_pool: Pool) -> None:
    """R-PD11: ``company_by_address`` finds the active company for an address, ignoring case."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        active = await _company(conn, "Empresa Correo Activa Inventada S.A.C.")
        inactive = await _company(conn, "Empresa Correo Inactiva Inventada S.A.C.")
        assert await store.add_email(conn, active, "Remitente@Ejemplo.Test", _never_taken) is None
        assert await store.add_email(conn, inactive, "apagada@ejemplo.test", _never_taken) is None
        await store.deactivate_company(conn, inactive)
        assert await store.company_by_address(conn, "  REMITENTE@EJEMPLO.TEST ") == await store.get_company(
            conn, active
        )
        assert await store.company_by_address(conn, "apagada@ejemplo.test") is None
        assert await store.company_by_address(conn, "nadie@ejemplo.test") is None


async def _mail(conn: AsyncConnection[Any], message_id: str) -> dict[str, Any]:
    cur = await conn.execute(
        "SELECT message_id, thread_id, company_id, operation_id, state, done_at, created_at "
        "FROM partner_mail WHERE message_id = %s",
        (message_id,),
    )
    row = await cur.fetchone()
    assert row is not None, message_id
    return {
        "message_id": row[0],
        "thread_id": row[1],
        "company_id": row[2],
        "operation_id": row[3],
        "state": row[4],
        "done_at": row[5],
        "created_at": row[6],
    }


async def test_hold_mail_stores_a_held_row_once(db_pool: Pool) -> None:
    """R-PD11: ``hold_mail`` stores a held row and a second call changes nothing."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Retenido Inventada S.A.C.")
        other = await _company(conn, "Empresa Correo Otro Inventada S.A.C.")
        await store.hold_mail(conn, "msg-held-1", "thread-held-1", company)
        first = await _mail(conn, "msg-held-1")
        assert first["state"] == "held"
        assert first["thread_id"] == "thread-held-1"
        assert first["company_id"] == company
        assert first["operation_id"] is None
        assert first["done_at"] is None
        assert first["created_at"] is not None
        await store.hold_mail(conn, "msg-held-1", "thread-changed", other)
        assert await _mail(conn, "msg-held-1") == first


async def test_file_mail_inserts_filed_once_and_moves_held_to_filed(db_pool: Pool) -> None:
    """R-PD11: ``file_mail`` files a new or held mail once and ignores a second call."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Archivado Inventada S.A.C.")
        operation_id, _ = await _operation(conn, company, 841)
        other_id, _ = await _operation(conn, company, 842)
        await store.file_mail(conn, "msg-filed-1", "thread-filed-1", company, operation_id)
        first = await _mail(conn, "msg-filed-1")
        assert first["state"] == "filed"
        assert first["operation_id"] == operation_id
        assert first["thread_id"] == "thread-filed-1"
        assert first["company_id"] == company
        await store.file_mail(conn, "msg-filed-1", "thread-changed", company, other_id)
        assert await _mail(conn, "msg-filed-1") == first
        await store.hold_mail(conn, "msg-held-2", "thread-held-2", company)
        await store.hold_mail(conn, "msg-held-2", "thread-held-2", company)
        await store.file_mail(conn, "msg-held-2", "thread-held-2", company, operation_id)
        moved = await _mail(conn, "msg-held-2")
        assert moved["state"] == "filed"
        assert moved["operation_id"] == operation_id
        await store.hold_mail(conn, "msg-held-2", "thread-late", company)
        assert await _mail(conn, "msg-held-2") == moved


async def test_file_mail_never_leaves_an_ignored_or_done_mail(db_pool: Pool) -> None:
    """R-PD11: ``file_mail`` and ``hold_mail`` never move a mail out of ignored or done."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Cerrado Inventada S.A.C.")
        operation_id, _ = await _operation(conn, company, 851)
        other_id, _ = await _operation(conn, company, 852)
        await store.hold_mail(conn, "msg-ignored-1", "thread-ignored-1", company)
        await store.ignore_mail(conn, "msg-ignored-1")
        ignored = await _mail(conn, "msg-ignored-1")
        await store.file_mail(conn, "msg-ignored-1", "thread-ignored-1", company, operation_id)
        await store.hold_mail(conn, "msg-ignored-1", "thread-new", company)
        assert await _mail(conn, "msg-ignored-1") == ignored
        await store.file_mail(conn, "msg-done-1", "thread-done-1", company, operation_id)
        await store.mark_done(conn, "msg-done-1")
        done = await _mail(conn, "msg-done-1")
        await store.file_mail(conn, "msg-done-1", "thread-done-1", company, other_id)
        await store.hold_mail(conn, "msg-done-1", "thread-new", company)
        assert await _mail(conn, "msg-done-1") == done


async def test_ignore_mail_marks_ignored_once_and_keeps_done_at(db_pool: Pool) -> None:
    """R-PD11: ``ignore_mail`` marks a mail ignored once and keeps a done mail's ``done_at``."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Ignorado Inventada S.A.C.")
        operation_id, _ = await _operation(conn, company, 861)
        await store.file_mail(conn, "msg-ignore-1", "thread-ignore-1", company, operation_id)
        await store.ignore_mail(conn, "msg-ignore-1")
        ignored = await _mail(conn, "msg-ignore-1")
        assert ignored["state"] == "ignored"
        assert ignored["done_at"] is None
        await store.ignore_mail(conn, "msg-ignore-1")
        assert await _mail(conn, "msg-ignore-1") == ignored
        await store.mark_done(conn, "msg-ignore-1")
        assert (await _mail(conn, "msg-ignore-1"))["done_at"] is None
        await store.file_mail(conn, "msg-ignore-done-1", "thread-ignore-done-1", company, operation_id)
        await store.mark_done(conn, "msg-ignore-done-1")
        done = await _mail(conn, "msg-ignore-done-1")
        await store.ignore_mail(conn, "msg-ignore-done-1")
        after = await _mail(conn, "msg-ignore-done-1")
        assert after["state"] == "ignored"
        assert after["done_at"] == done["done_at"]
        assert after["done_at"] is not None


async def test_mark_done_sets_done_at_once_and_only_on_filed_mail(db_pool: Pool) -> None:
    """R-PD11: ``mark_done`` stamps a filed mail's ``done_at`` once and ignores held or ignored mail."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Listo Inventada S.A.C.")
        operation_id, _ = await _operation(conn, company, 871)
        await store.hold_mail(conn, "msg-held-done-1", "thread-held-done-1", company)
        await store.mark_done(conn, "msg-held-done-1")
        assert (await _mail(conn, "msg-held-done-1"))["done_at"] is None
        await store.file_mail(conn, "msg-done-2", "thread-done-2", company, operation_id)
        await store.mark_done(conn, "msg-done-2")
        done = await _mail(conn, "msg-done-2")
        assert done["done_at"] is not None
        await store.mark_done(conn, "msg-done-2")
        assert (await _mail(conn, "msg-done-2"))["done_at"] == done["done_at"]


async def test_mail_to_do_lists_filed_mail_not_done(db_pool: Pool) -> None:
    """R-PD11: ``mail_to_do`` lists only filed mail whose ``done_at`` is not set."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Pendiente Inventada S.A.C.")
        operation_id, _ = await _operation(conn, company, 881)
        await store.hold_mail(conn, "msg-todo-held", "thread-a", company)
        await store.file_mail(conn, "msg-todo-a", "thread-a", company, operation_id)
        await store.file_mail(conn, "msg-todo-b", "thread-b", company, operation_id)
        await store.mark_done(conn, "msg-todo-b")
        await store.file_mail(conn, "msg-todo-c", "thread-c", company, operation_id)
        await store.ignore_mail(conn, "msg-todo-c")
        pending = await store.mail_to_do(conn)
        assert pending == [store.Mail("msg-todo-a", "thread-a", company, operation_id)]
        await store.mark_done(conn, "msg-todo-a")
        assert await store.mail_to_do(conn) == []
        await store.file_mail(conn, "msg-todo-e", "thread-e", company, operation_id)
        assert await store.mail_to_do(conn) == [store.Mail("msg-todo-e", "thread-e", company, operation_id)]
