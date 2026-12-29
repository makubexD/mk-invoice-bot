"""R-G2, R-G9: the ERP's Drive adapter and its two errors, on a mock transport."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.kernel.storage import DriveItem, FileGone, StorageRefused, StorageUnavailable
from invoicebot.sinks.google_drive import FOLDER_MIME

pytestmark = pytest.mark.asyncio

Respond = Callable[[httpx.Request], httpx.Response]


class _Tokens:
    async def token(self) -> str:
        return "synthetic-token"


def _folders(respond: Respond) -> GoogleFolders:
    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    return GoogleFolders(http, _Tokens(), account="synthetic-google")


def _entry(file_id: str, name: str, mime: str = "image/jpeg") -> dict[str, str]:
    return {"id": file_id, "name": name, "mimeType": mime}


@pytest.mark.parametrize(
    ("listed", "expected"),
    [
        (
            [_entry("synthetic-a1", "grifo sur"), _entry("synthetic-a2", "Grifo Sur", FOLDER_MIME)],
            "synthetic-a2",
        ),
        ([_entry("synthetic-a1", "grifo sur")], None),
    ],
    ids=["exact name", "only another case"],
)
async def test_child_returns_the_exact_name_or_none(
    listed: list[dict[str, str]], expected: str | None
) -> None:
    """R-G9: a name that differs in case is another entry."""
    found = await _folders(lambda _: httpx.Response(200, json={"files": listed})).child("p", "Grifo Sur")

    assert (None if found is None else found.id) == expected


async def test_children_follows_the_next_page() -> None:
    """R-G8: every folder of a month counts, however many pages Drive uses."""

    def respond(request: httpx.Request) -> httpx.Response:
        if "pageToken" not in request.url.params:
            return httpx.Response(200, json={"files": [_entry("synthetic-a1", "x")], "nextPageToken": "2"})
        return httpx.Response(200, json={"files": [_entry("synthetic-a2", "y", FOLDER_MIME)]})

    found = await _folders(respond).children("p")

    assert found == [
        DriveItem("synthetic-a1", "x", is_folder=False),
        DriveItem("synthetic-a2", "y", is_folder=True),
    ]


@pytest.mark.parametrize("exists", [True, False], ids=["existing", "missing"])
async def test_ensure_folder_creates_only_a_missing_folder(exists: bool) -> None:
    """R-G9: an existing folder is reused."""
    posts: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(request)
            return httpx.Response(200, json={"id": "synthetic-new1"})
        return httpx.Response(200, json={"files": [{"id": "synthetic-old1"}] if exists else []})

    folder_id = await _folders(respond).ensure_folder("p", "Compras - Pagos")

    assert (folder_id, len(posts)) == (("synthetic-old1", 0) if exists else ("synthetic-new1", 1))


async def test_put_file_returns_the_new_id() -> None:
    """R-G10: the upload's id is what the document records."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"id": "synthetic-f1", "webViewLink": "https://drive.example/f1"})
        return httpx.Response(200, json={"files": []})

    assert await _folders(respond).put_file("p", "Pago_01.jpg", b"x", "image/jpeg") == "synthetic-f1"


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, StorageUnavailable), (500, StorageUnavailable), (403, StorageRefused), (404, StorageRefused)],
)
async def test_a_failed_call_raises_the_ports_error(status: int, error: type[Exception]) -> None:
    """R-G9: a retry may fix a rate limit or a server error, never a refusal."""
    folders = _folders(lambda _: httpx.Response(status))

    with pytest.raises(StorageUnavailable) as raised:
        await folders.children("p")

    assert type(raised.value) is error


async def test_a_timeout_is_unavailable() -> None:
    """R-G9: a timeout is worth a retry."""

    def respond(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(StorageUnavailable) as raised:
        await _folders(respond).ensure_folder("p", "x")

    assert type(raised.value) is StorageUnavailable


async def test_a_quote_and_a_backslash_in_a_name_are_escaped() -> None:
    """R-G9: a payee's name cannot change the query; trashed entries are excluded."""
    queries: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        queries.append(request.url.params["q"])
        return httpx.Response(200, json={"files": []})

    await _folders(respond).child("p", "D'Acme \\ Sur")

    assert queries == ["'p' in parents and trashed = false and name = 'D\\'Acme \\\\ Sur'"]


async def test_a_listed_file_carries_its_checksum() -> None:
    """E-D122: the content is compared without downloading it."""

    def respond(request: httpx.Request) -> httpx.Response:
        assert "md5Checksum" in request.url.params["fields"]
        return httpx.Response(
            200, json={"files": [{**_entry("synthetic-a1", "x.jpg"), "md5Checksum": "abc"}]}
        )

    found = await _folders(respond).child("parent", "x.jpg")

    assert found is not None
    assert found.md5 == "abc"


_ALL = {"canEdit": True, "canModifyContent": True, "canAddChildren": True}
_FILE_RIGHTS = {"canEdit": True, "canModifyContent": True}


@pytest.mark.parametrize(
    ("body", "owned", "writable"),
    [
        ({"mimeType": FOLDER_MIME, "ownedByMe": True, "capabilities": _ALL}, True, True),
        ({"mimeType": FOLDER_MIME, "ownedByMe": True, "capabilities": {"canEdit": True}}, True, False),
        ({"mimeType": "application/x", "ownedByMe": False, "capabilities": _FILE_RIGHTS}, False, True),
        ({"mimeType": "application/x", "ownedByMe": True, "capabilities": {"canEdit": True}}, True, False),
        (
            {
                "mimeType": "application/x",
                "ownedByMe": True,
                "capabilities": _ALL,
                "contentRestrictions": [{"readOnly": True}],
            },
            True,
            False,
        ),
        ({"mimeType": "application/x", "capabilities": {"canAddChildren": True}}, False, False),
        ({"mimeType": "application/x", "ownedByMe": "true", "capabilities": ["canEdit"]}, False, False),
        ({"mimeType": "application/x", "ownedByMe": True}, True, False),
    ],
    ids=[
        "own folder",
        "folder closed to adds",
        "shared file",
        "content not modifiable",
        "locked file",
        "no owner",
        "odd shapes",
        "no capabilities",
    ],
)
async def test_look_trusts_only_what_drive_states_as_true(
    body: dict[str, object], owned: bool, writable: bool
) -> None:
    """R-A20: ownership and write access are read, and anything unclear counts as no."""
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        assert "ownedByMe" in request.url.params["fields"]
        assert request.url.params["supportsAllDrives"] == "true"
        return httpx.Response(200, json={"name": "Facturas", **body})

    facts = await _folders(respond).look("synthetic-a1")

    assert facts is not None
    assert (facts.name, facts.owned, facts.writable) == ("Facturas", owned, writable)
    assert facts.is_folder is (body["mimeType"] == FOLDER_MIME)
    assert methods == ["GET"]


async def test_look_finds_nothing_in_the_bin() -> None:
    """R-A20: a binned folder or sheet is not a target."""
    body = {"name": "Facturas", "mimeType": FOLDER_MIME, "trashed": True}

    assert await _folders(lambda _: httpx.Response(200, json=body)).look("synthetic-a1") is None


async def test_look_at_an_unknown_id_is_refused() -> None:
    """R-A20: a file the account cannot open is not saved."""
    with pytest.raises(StorageRefused):
        await _folders(lambda _: httpx.Response(404, json={})).look("synthetic-a1")


async def test_copy_file_copies_into_the_folder_under_the_name() -> None:
    """R-Q13: the copy is made in the named folder and its id comes back."""
    sent: list[tuple[str, str, bytes]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"files": []})
        sent.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"id": "synthetic-copy"})

    copied = await _folders(respond).copy_file("synthetic-template", "synthetic-folder", "v1")

    assert copied == "synthetic-copy"
    [(method, path, body)] = sent
    assert (method, path) == ("POST", "/drive/v3/files/synthetic-template/copy")
    assert json.loads(body) == {"name": "v1", "parents": ["synthetic-folder"]}


async def test_copy_file_keeps_a_file_of_that_name() -> None:
    """R-Q13: a retried copy makes no second file."""
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, json={"files": [{"id": "synthetic-there"}]})

    copied = await _folders(respond).copy_file("synthetic-template", "synthetic-folder", "v1")

    assert (copied, methods) == ("synthetic-there", ["GET"])


async def test_rename_folder_changes_only_the_name() -> None:
    """R-Q13: one PATCH with the new name."""
    sent: list[tuple[str, str, bytes]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"id": "synthetic-folder"})

    await _folders(respond).rename_folder("synthetic-folder", "01_grifo")

    [(method, path, body)] = sent
    assert (method, path) == ("PATCH", "/drive/v3/files/synthetic-folder")
    assert json.loads(body) == {"name": "01_grifo"}


async def test_trash_file_sends_one_patch_with_trashed_true() -> None:
    """R-G10: undo trashes a file the tool made, never deletes it."""
    sent: list[tuple[str, str, bytes]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"id": "synthetic-file"})

    await _folders(respond).trash_file("synthetic-file")

    [(method, path, body)] = sent
    assert (method, path) == ("PATCH", "/drive/v3/files/synthetic-file")
    assert json.loads(body) == {"trashed": True}


async def test_trash_file_raises_unavailable_on_a_server_error() -> None:
    """R-G9: a 500 is worth a retry."""
    with pytest.raises(StorageUnavailable) as raised:
        await _folders(lambda _: httpx.Response(500)).trash_file("synthetic-file")

    assert type(raised.value) is StorageUnavailable


async def test_trash_file_on_an_unknown_id_is_refused() -> None:
    """R-G9: a 404 is refused, as ``rename_folder`` refuses it."""
    with pytest.raises(StorageRefused) as raised:
        await _folders(lambda _: httpx.Response(404)).trash_file("synthetic-file")

    assert type(raised.value) is StorageRefused


def _place(parents: list[str], name: str, *, trashed: bool = False) -> httpx.Response:
    return httpx.Response(200, json={"parents": parents, "name": name, "trashed": trashed})


async def test_move_file_changes_the_parent_and_the_name_in_one_patch() -> None:
    """E-D882: the file is read, then one PATCH adds the new folder, removes the old one and renames."""
    sent: list[tuple[str, str, dict[str, str], bytes]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, request.url.path, dict(request.url.params), request.content))
        if request.method == "GET":
            return _place(["synthetic-inbox"], "2026-11-22_synthetic.pdf")
        return httpx.Response(200, json={"id": "synthetic-file"})

    name = await _folders(respond).move_file("synthetic-file", "synthetic-expense", "Factura_F001-7.pdf")

    [(_, read_path, read_params, _), (method, path, params, body)] = sent
    assert name == "Factura_F001-7.pdf"
    assert (read_path, read_params["fields"]) == ("/drive/v3/files/synthetic-file", "parents,name,trashed")
    assert (method, path) == ("PATCH", "/drive/v3/files/synthetic-file")
    assert (params["addParents"], params["removeParents"]) == ("synthetic-expense", "synthetic-inbox")
    assert json.loads(body) == {"name": "Factura_F001-7.pdf"}


async def test_move_file_leaves_a_file_already_in_the_folder() -> None:
    """E-D882: a file already there keeps its name, which is returned; nothing is written."""
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return _place(["synthetic-expense"], "Factura_F001-7_02.pdf")

    name = await _folders(respond).move_file("synthetic-file", "synthetic-expense", "Factura_F001-7.pdf")

    assert (name, methods) == ("Factura_F001-7_02.pdf", ["GET"])


@pytest.mark.parametrize(
    "found",
    [httpx.Response(404), _place(["synthetic-inbox"], "x.pdf", trashed=True)],
    ids=["deleted", "in the bin"],
)
async def test_move_file_of_a_file_that_is_gone_says_so(found: httpx.Response) -> None:
    """E-D882: a deleted file and one in the bin are both gone, and nothing is written."""
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return found

    with pytest.raises(FileGone):
        await _folders(respond).move_file("synthetic-file", "synthetic-expense", "Factura_F001-7.pdf")

    assert methods == ["GET"]


@pytest.mark.parametrize(
    ("status", "error"),
    [(403, StorageRefused), (404, FileGone), (500, StorageUnavailable)],
    ids=["refused", "gone meanwhile", "server error"],
)
async def test_move_file_maps_a_failed_patch(status: int, error: type[Exception]) -> None:
    """E-D882, R-G9: a 403 is the refusal the caller falls back on; a 500 is worth a retry."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return _place(["synthetic-inbox"], "x.pdf")
        return httpx.Response(status)

    with pytest.raises(error) as raised:
        await _folders(respond).move_file("synthetic-file", "synthetic-expense", "Factura_F001-7.pdf")

    assert type(raised.value) is error


async def test_move_file_refused_at_the_read_is_a_refusal() -> None:
    """E-D882: a 403 on the read is the plain refusal, not a gone file."""
    with pytest.raises(StorageRefused) as raised:
        await _folders(lambda _: httpx.Response(403)).move_file("synthetic-file", "synthetic-e", "x.pdf")

    assert type(raised.value) is StorageRefused


@pytest.mark.parametrize(("status", "error"), [(404, StorageRefused), (503, StorageUnavailable)])
@pytest.mark.parametrize("method", ["copy_file", "rename_folder"])
async def test_new_drive_calls_map_a_failure(method: str, status: int, error: type[Exception]) -> None:
    """R-Q13, R-G9: the same two errors as the other methods."""
    folders = _folders(lambda _: httpx.Response(status))

    with pytest.raises(error) as raised:
        if method == "copy_file":
            await folders.copy_file("synthetic-template", "synthetic-folder", "v1")
        else:
            await folders.rename_folder("synthetic-folder", "01_grifo")

    assert type(raised.value) is error


async def test_replace_file_sends_the_new_bytes_to_the_same_id() -> None:
    """R-Q30: one media upload onto the file, no second file."""
    sent: list[tuple[str, str, str, bytes]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, request.url.path, request.headers["content-type"], request.content))
        return httpx.Response(200, json={"id": "synthetic-pdf"})

    await _folders(respond).replace_file("synthetic-pdf", b"%PDF-new", "application/pdf")

    assert sent == [("PATCH", "/upload/drive/v3/files/synthetic-pdf", "application/pdf", b"%PDF-new")]


@pytest.mark.parametrize(
    ("cap", "expected"), [(10, b"%PDF-12345"), (4, b"%PDF-")], ids=["within the cap", "over the cap"]
)
async def test_read_file_stops_one_byte_past_the_cap(cap: int, expected: bytes) -> None:
    """R-W19: the bytes come back whole, or one past the cap so the caller can tell."""
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"%PDF-12345")

    assert await _folders(respond).read_file("synthetic-a1", cap) == expected
    assert seen[0].url.params["alt"] == "media"


async def test_read_file_that_drive_cannot_serve_is_unavailable() -> None:
    """R-W19: a server error is one a retry may fix."""
    with pytest.raises(StorageUnavailable):
        await _folders(lambda _: httpx.Response(503)).read_file("synthetic-a1", 10)


async def test_read_file_that_runs_past_its_deadline_is_unavailable() -> None:
    """R-W19: a download that never ends is given up, and a retry may fix it."""

    def respond(_: httpx.Request) -> httpx.Response:
        raise TimeoutError

    with pytest.raises(StorageUnavailable):
        await _folders(respond).read_file("synthetic-a1", 10)


async def test_create_spreadsheet_creates_one_in_the_folder() -> None:
    """R-E37: an empty file of Drive's spreadsheet type."""
    posts: list[bytes] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(request.content)
            return httpx.Response(200, json={"id": "synthetic-sheet"})
        return httpx.Response(200, json={"files": []})

    created = await _folders(respond).create_spreadsheet("synthetic-folder", "PL 001")

    assert created == "synthetic-sheet"
    assert [json.loads(body) for body in posts] == [
        {
            "name": "PL 001",
            "parents": ["synthetic-folder"],
            "mimeType": "application/vnd.google-apps.spreadsheet",
        }
    ]


async def test_create_spreadsheet_makes_no_second_file() -> None:
    """R-E37: a retried call returns the file already there."""
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, json={"files": [_entry("synthetic-there", "PL 001")]})

    created = await _folders(respond).create_spreadsheet("synthetic-folder", "PL 001")

    assert (created, methods) == ("synthetic-there", ["GET"])


@pytest.mark.parametrize(("status", "error"), [(403, StorageRefused), (503, StorageUnavailable)])
async def test_create_spreadsheet_maps_a_failed_create(status: int, error: type[Exception]) -> None:
    """R-E37, R-G9: the same two errors as the other methods."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(status)
        return httpx.Response(200, json={"files": []})

    with pytest.raises(error) as raised:
        await _folders(respond).create_spreadsheet("synthetic-folder", "PL 001")

    assert type(raised.value) is error
