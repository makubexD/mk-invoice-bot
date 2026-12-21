"""Integration tests for filing partner mail attachments in 5_Correos (R-PD11)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_fakes import FakeFolders
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.task_context import task_context
from invoicebot.kernel import sale_folder
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.registry import Module
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.partner import store
from invoicebot.modules.partner.mail_files import Filed, FilesSeams, file_mail_attachments

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
OWNER = "yo"
CONTACT = "despacho@ejemplo.test"
COMPANY = "Empresa Adjuntos Socio Inventada S.A.C."
CUSTOMER = "Cliente Adjuntos SL"
OPERATIONS_FOLDER = "example-operations-folder-id"
PDF = b"%PDF-1.7 factura"
PNG = b"\x89PNG\r\n\x1a\nimagen"
JPG = b"\xff\xd8\xff\xe0imagen"
Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no partner, mail, outbox or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for statement in (
                "DELETE FROM outbox",
                "DELETE FROM k_grants",
                "DELETE FROM k_audit",
                "DELETE FROM k_focus",
                "DELETE FROM k_people",
                "DELETE FROM messages",
                "DELETE FROM k_numbers",
                "DELETE FROM partner_mail",
                "DELETE FROM partner_operations",
                "DELETE FROM partner_emails",
                "DELETE FROM partner_companies",
                "DELETE FROM channel_windows",
                "DELETE FROM k_settings",
                "DELETE FROM k_texts",
            ):
                await conn.execute(statement)
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


def _build(
    folders: FakeFolders | None,
    mail: FakeMail | None,
    operations_folder_id: str | None = OPERATIONS_FOLDER,
) -> Module:
    """Build the partner module with the given Drive and mailbox seams."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        company_mail=mail,
    )
    erp = ErpConfig(
        enabled=("catalog", "partner"),
        operations_folder_id=operations_folder_id,
    )
    return partner_module.build(erp, Roles(OWNER, frozenset()), deps)


def _folders() -> FakeFolders:
    folders = FakeFolders()
    folders.add_top_folder(OPERATIONS_FOLDER)
    return folders


def _arrive(mail: FakeMail, *files: MediaFile) -> str:
    """Add a verified partner mail carrying ``files`` and return its message id."""
    message = mail.add(
        "t-mail",
        subject="Cotización",
        sender=CONTACT,
        verified=True,
        attachment_names=tuple(file.name for file in files),
    )
    mail.files[message.id] = files
    return message.id


async def _seed(pool: Pool) -> tuple[int, int, str]:
    """One catalog customer, partner company and operation; return their ids and the number."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country) "
            "VALUES ('customer', %s, 'USD', 'Perú') RETURNING id",
            (CUSTOMER,),
        )
        row = await cur.fetchone()
        assert row is not None
        customer_id = int(row[0])
        company_id = await store.create_company(conn, COMPANY)
        operation_id, number = await store.create_operation(conn, company_id, customer_id)
        await conn.commit()
    return company_id, operation_id, number


async def _filed(pool: Pool, company_id: int, operation_id: int, message_id: str) -> store.Mail:
    """File the mail row and return it as ``mail_to_do`` reads it."""
    async with pool.connection() as conn:
        await store.file_mail(conn, message_id, "t-mail", company_id, operation_id)
        await conn.commit()
        rows = await store.mail_to_do(conn)
    return next(row for row in rows if row.message_id == message_id)


async def _file(task: Any, folders: FakeFolders, mail: FakeMail, row: store.Mail) -> Filed | None:
    """Read the row's mail once and file its attachments."""
    message = await mail.read(row.message_id)
    assert message is not None
    return await file_mail_attachments(task, folders, mail, OPERATIONS_FOLDER, row, message)


async def _operation_folder(pool: Pool, operation_id: int) -> str | None:
    async with pool.connection() as conn:
        operation = await store.get_operation(conn, operation_id)
    assert operation is not None
    return operation.folder_id


async def _correos(folders: FakeFolders, operation_folder_id: str) -> dict[str, bytes]:
    subfolder = next(
        item for item in await folders.children(operation_folder_id) if item.name == sale_folder.MAIL
    )
    return folders.files_in(subfolder.id)


async def _done_at(pool: Pool, message_id: str) -> Any:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT done_at FROM partner_mail WHERE message_id = %s", (message_id,))
        row = await cur.fetchone()
    assert row is not None
    return row[0]


async def test_a_pdf_is_saved_in_correos_of_the_operation_folder(db_pool: Pool) -> None:
    """R-PD11: a mail's PDF is saved in 5_Correos of the operation's folder and the row is not done."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, number = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    row = await _filed(db_pool, company_id, operation_id, message_id)
    task = task_context(db_pool, _build(folders, mail), NOW)

    filed = await _file(task, folders, mail, row)

    assert filed == Filed((f"{number}_correo.pdf",), ())
    folder_id = await _operation_folder(db_pool, operation_id)
    assert folder_id is not None
    assert [item.name for item in await folders.children(OPERATIONS_FOLDER)] == [f"{number}_{CUSTOMER}"]
    assert await _correos(folders, folder_id) == {f"{number}_correo.pdf": PDF}
    assert await _done_at(db_pool, message_id) is None


async def test_oversized_and_wrong_type_files_are_left_out(db_pool: Pool) -> None:
    """R-PD11: an oversized file and another type are not saved and are listed in left_out."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, number = await _seed(db_pool)
    oversized = b"%PDF-" + bytes(sale_folder.MAX_BYTES)
    message_id = _arrive(
        mail,
        MediaFile(oversized, "application/pdf", "grande.pdf"),
        MediaFile(b"nota", "text/plain", "nota.txt"),
        MediaFile(PDF, "application/pdf", "factura.pdf"),
    )
    row = await _filed(db_pool, company_id, operation_id, message_id)
    task = task_context(db_pool, _build(folders, mail), NOW)

    filed = await _file(task, folders, mail, row)

    assert filed == Filed((f"{number}_correo.pdf",), ("grande.pdf", "nota.txt"))
    folder_id = await _operation_folder(db_pool, operation_id)
    assert folder_id is not None
    assert await _correos(folders, folder_id) == {f"{number}_correo.pdf": PDF}


async def test_a_pdf_whose_bytes_do_not_agree_is_left_out(db_pool: Pool) -> None:
    """R-PD11: a file declared a PDF whose bytes lack %PDF- is left out and nothing is saved."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(b"MZ\x90", "application/pdf", "falso.pdf"))
    row = await _filed(db_pool, company_id, operation_id, message_id)
    task = task_context(db_pool, _build(folders, mail), NOW)

    filed = await _file(task, folders, mail, row)

    assert filed == Filed((), ("falso.pdf",))
    folder_id = await _operation_folder(db_pool, operation_id)
    assert folder_id is not None
    assert await folders.children(folder_id) == []


async def test_png_and_jpg_whose_bytes_do_not_agree_are_left_out(db_pool: Pool) -> None:
    """R-PD11: images declared PNG or JPEG whose bytes lack the magic are left out."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(
        mail,
        MediaFile(b"not-png", "image/png", "falso.png"),
        MediaFile(b"not-jpg", "image/jpeg", "falso.jpg"),
    )
    row = await _filed(db_pool, company_id, operation_id, message_id)
    task = task_context(db_pool, _build(folders, mail), NOW)

    filed = await _file(task, folders, mail, row)

    assert filed == Filed((), ("falso.png", "falso.jpg"))
    folder_id = await _operation_folder(db_pool, operation_id)
    assert folder_id is not None
    assert await folders.children(folder_id) == []


async def test_png_and_jpg_with_magic_are_saved(db_pool: Pool) -> None:
    """R-PD11: PNG and JPEG bytes with the right magic are saved under their extension."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, number = await _seed(db_pool)
    message_id = _arrive(
        mail,
        MediaFile(PNG, "image/png", "foto.png"),
        MediaFile(JPG, "image/jpeg", "foto.jpg"),
    )
    row = await _filed(db_pool, company_id, operation_id, message_id)
    task = task_context(db_pool, _build(folders, mail), NOW)

    filed = await _file(task, folders, mail, row)

    assert filed == Filed((f"{number}_correo.png", f"{number}_correo.jpg"), ())
    folder_id = await _operation_folder(db_pool, operation_id)
    assert folder_id is not None
    assert await _correos(folders, folder_id) == {
        f"{number}_correo.png": PNG,
        f"{number}_correo.jpg": JPG,
    }


async def test_an_oversized_mail_is_unread_and_saves_nothing(db_pool: Pool) -> None:
    """R-PD11: an oversized mail is marked unread without reading attachments or touching Drive."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message = mail.add(
        "t-mail",
        subject="Cotización",
        sender=CONTACT,
        verified=True,
        attachment_names=("factura.pdf",),
        oversized=True,
    )
    mail.files[message.id] = (MediaFile(PDF, "application/pdf", "factura.pdf"),)
    mail.fail["attachments"] = [StorageUnavailable("attachments must not be read")]
    row = await _filed(db_pool, company_id, operation_id, message.id)
    task = task_context(db_pool, _build(folders, mail), NOW)

    filed = await _file(task, folders, mail, row)

    assert filed == Filed((), (), True)
    assert await _operation_folder(db_pool, operation_id) is None
    assert await folders.children(OPERATIONS_FOLDER) == []


@pytest.mark.parametrize("error", [SignInNeeded("sign in"), StorageRefused("refused")])
async def test_refused_or_signed_out_failures_are_re_raised(db_pool: Pool, error: Exception) -> None:
    """R-PD11: SignInNeeded and StorageRefused are not swallowed, so the job can degrade."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    row = await _filed(db_pool, company_id, operation_id, message_id)
    mail.fail["attachments"] = [error]
    task = task_context(db_pool, _build(folders, mail), NOW)

    with pytest.raises(type(error)):
        await _file(task, folders, mail, row)


class _LostPutFolders(FakeFolders):
    """A Drive whose first ``put_file`` saves the file and then fails, as a lost answer."""

    def __init__(self) -> None:
        super().__init__()
        self.lost = False

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        file_id = await super().put_file(folder_id, name, data, mime)
        if not self.lost:
            self.lost = True
            raise StorageUnavailable("the answer was lost")
        return file_id


async def test_a_retry_after_a_drive_failure_saves_once_without_a_copy(db_pool: Pool) -> None:
    """R-PD11: after a Drive failure the retry reuses the saved file and makes no _2 copy."""
    folders, mail = _LostPutFolders(), FakeMail()
    folders.add_top_folder(OPERATIONS_FOLDER)
    company_id, operation_id, number = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    row = await _filed(db_pool, company_id, operation_id, message_id)
    task = task_context(db_pool, _build(folders, mail), NOW)

    first = await _file(task, folders, mail, row)
    assert first is None
    assert await _operation_folder(db_pool, operation_id) is None
    assert await _done_at(db_pool, message_id) is None

    second = await _file(task, folders, mail, row)

    assert second == Filed((f"{number}_correo.pdf",), ())
    folder_id = await _operation_folder(db_pool, operation_id)
    assert folder_id is not None
    assert await _correos(folders, folder_id) == {f"{number}_correo.pdf": PDF}


@pytest.mark.parametrize(
    ("folders", "mail", "operations_folder_id"),
    [
        (None, FakeMail(), OPERATIONS_FOLDER),
        (FakeFolders(), None, OPERATIONS_FOLDER),
        (FakeFolders(), FakeMail(), None),
    ],
)
async def test_without_file_seams_partner_stays_on(
    folders: FakeFolders | None, mail: FakeMail | None, operations_folder_id: str | None
) -> None:
    """R-PD11: without Drive, mailbox or operations folder, partner builds with no FilesSeams."""
    module = _build(folders, mail, operations_folder_id)

    assert module.handle.files is None


async def test_file_seams_are_built_when_drive_mail_and_folder_exist() -> None:
    """R-PD11: with Drive, mailbox and operations folder, partner exposes their FilesSeams."""
    folders, mail = FakeFolders(), FakeMail()

    module = _build(folders, mail)

    assert module.handle.files == FilesSeams(folders, mail, OPERATIONS_FOLDER)
