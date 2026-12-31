"""Edge review 5 of the inbox: odd, repeated, stale and out-of-order input (R-I5 to R-I12)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from invoicebot.kernel import shown
from invoicebot.kernel.mail import ReadMail
from invoicebot.modules.inbox import module, records, screens, screens_link, texts_es
from invoicebot.modules.inbox.intake import entry_of

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _mail(**fields: Any) -> ReadMail:
    base: dict[str, Any] = {"id": "m1", "thread_id": "t1", "labels": frozenset(), "received": NOW}
    return ReadMail(**{**base, **fields})


def _entry(**fields: Any) -> records.Entry:
    base: dict[str, Any] = {
        "message_id": "m1",
        "thread_id": "t1",
        "sender": "a@x.example",
        "subject": "s",
        "snippet": "t",
        "files": "",
        "verified": True,
        "received_at": NOW,
        "id": 7,
    }
    return records.Entry(**{**base, **fields})


class _Ctx:
    """The part of a module context the inbox screens use; every reply is kept."""

    def __init__(self, *, expenses_on: bool = True) -> None:
        self.conn = object()
        self.person = "p1"
        self.areas = frozenset({"admin"})
        self.timezone = "America/Lima"
        self.texts = dict(texts_es.INBOX.entries)
        self.replies: list[tuple[str, list[str]]] = []
        self.jobs: list[object] = []
        self.audits: list[str] = []
        self._expenses_on = expenses_on

    async def close_focus(self) -> None:
        return None

    def module_on(self, name: str) -> bool:
        return self._expenses_on

    async def reply(self, text_id: str, **values: Any) -> None:
        self.replies.append((text_id, [b.id for b in values.get("buttons", ())]))

    async def audit(self, action: str, subject: str, data: dict[str, Any]) -> None:
        self.audits.append(action)

    def after_commit(self, job: object) -> None:
        self.jobs.append(job)

    @property
    def ids(self) -> list[str]:
        return [text_id for text_id, _ in self.replies]


def _msg(button: str | None = None) -> Any:
    return SimpleNamespace(button_id=button, text="")


# --- button ids -----------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_registered_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I19: these tests have no database; no mail is a registered one."""

    async def none(conn: object, entry_id: int) -> None:
        return None

    monkeypatch.setattr(records, "get_any", none)


@pytest.mark.parametrize("button", [None, "", "bz_", "bz_nope_1", "bz_😀_1", "bz_LIST_0", "zz_list_0"])
async def test_an_unknown_or_empty_button_opens_the_list(
    monkeypatch: pytest.MonkeyPatch, button: str | None
) -> None:
    """R-I6: anything that is not a known screen opens the list."""
    opened: list[str] = []

    async def listing(ctx: object, page: int = 0, *, look_back: bool = False) -> None:
        opened.append("list")

    async def known(ctx: object, msg: object, arg: str) -> None:
        opened.append("known")

    monkeypatch.setattr(screens, "listing", listing)
    await module._handler({"list": known})(_Ctx(), _msg(button))  # type: ignore[arg-type]

    assert opened == ["list"]


async def test_a_button_without_an_argument_reaches_its_screen_with_none() -> None:
    """R-I6: ``bz_list`` with no ``_<n>`` is not an error; the screen gets an empty argument."""
    seen: list[str] = []

    async def known(ctx: object, msg: object, arg: str) -> None:
        seen.append(arg)

    await module._handler({"list": known})(_Ctx(), _msg("bz_list"))  # type: ignore[arg-type]
    await module._handler({"open": known})(_Ctx(), _msg("bz_open_1_2"))  # type: ignore[arg-type]

    assert seen == ["", "1_2"]


@pytest.mark.parametrize(
    ("arg", "value"),
    [
        ("0", 0),
        ("12", 12),
        ("", -1),
        ("-1", -1),
        (" 5", -1),
        ("1_0", -1),
        ("²", -1),
        ("5.0", -1),
        ("9" * 18, -1),
        ("9" * 17, 10**17 - 1),
        ("٣", 3),
    ],
)
def test_a_button_number_is_a_small_whole_number_or_minus_one(arg: str, value: int) -> None:
    """R-I8: an id or page that is not a short run of digits can match nothing."""
    assert screens.number(arg) == value


@pytest.mark.parametrize(
    ("arg", "pair"),
    [
        ("5-6", ("5", 6)),
        ("5", ("5", -1)),
        ("5-", ("5", -1)),
        ("5-6-7", ("5", -1)),
        ("-3", ("", 3)),
        ("", ("", -1)),
    ],
)
def test_a_pair_button_argument_never_raises(arg: str, pair: tuple[str, int]) -> None:
    """R-I10: ``<mail>-<number>`` with a part missing or extra gives a number that matches nothing."""
    assert screens_link._pair(arg) == pair


# --- the list, stale and repeated buttons ---------------------------------------------------------------


async def test_a_page_past_the_end_falls_back_to_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I6: a "Más" button sent before the list shrank shows page 0, not an empty page."""
    asked: list[int] = []

    async def page(conn: object, offset: int, size: int) -> tuple[list[records.Entry], int]:
        asked.append(offset)
        return ([], 0) if offset else ([_entry()], 1)

    monkeypatch.setattr(records, "page", page)
    ctx = _Ctx()
    await screens.listing(ctx, 99)  # type: ignore[arg-type]

    assert asked == [99 * screens.PAGE, 0]
    assert ctx.ids == ["BZ-010"]


async def test_a_negative_page_is_the_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I6: page -1 (a bad button argument) reads from offset 0, never a negative offset."""
    asked: list[int] = []

    async def page(conn: object, offset: int, size: int) -> tuple[list[records.Entry], int]:
        asked.append(offset)
        return [], 0

    monkeypatch.setattr(records, "page", page)
    ctx = _Ctx()
    await screens._list(ctx, _msg(), "-1")  # type: ignore[arg-type]

    assert asked == [0]
    assert ctx.ids == ["BZ-011"]


async def test_a_mail_with_no_subject_text_or_sender_still_has_a_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-I7: an empty subject, text, files and sender show their placeholders, not blanks."""
    entry = _entry(sender="", subject="", snippet="", files="")

    async def get_open(conn: object, entry_id: int) -> records.Entry:
        return entry

    monkeypatch.setattr(records, "get_open", get_open)
    ctx = _Ctx()
    await screens.card(ctx, _msg(), "7")  # type: ignore[arg-type]

    assert ctx.replies == [("BZ-020", ["bz_seen_7", "bz_list_0"])]


async def test_seen_twice_the_second_press_says_it_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I8: "Ya está visto" pressed again finds nothing, and says so instead of failing."""
    taken: set[int] = set()

    async def mark_seen(conn: object, entry_id: int, by: str) -> bool:
        return taken.isdisjoint({entry_id}) and not taken.add(entry_id)

    async def get_open(conn: object, entry_id: int) -> None:
        return None

    async def page(conn: object, offset: int, size: int) -> tuple[list[records.Entry], int]:
        return [], 0

    monkeypatch.setattr(records, "mark_seen", mark_seen)
    monkeypatch.setattr(records, "get_open", get_open)
    monkeypatch.setattr(records, "page", page)
    ctx = _Ctx()
    await screens._seen(ctx, _msg(), "7")  # type: ignore[arg-type]
    await screens._seen(ctx, _msg(), "7")  # type: ignore[arg-type]

    assert ctx.ids == ["BZ-011", "BZ-042"]


async def test_a_stale_open_button_says_the_mail_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I6: a card button for a mail already decided, or with a junk id, answers BZ-042."""
    looked: list[int] = []

    async def get_open(conn: object, entry_id: int) -> None:
        looked.append(entry_id)

    monkeypatch.setattr(records, "get_open", get_open)
    ctx = _Ctx()
    await screens.card(ctx, _msg(), "x")  # type: ignore[arg-type]

    assert looked == [-1]
    assert ctx.replies == [("BZ-042", ["bz_list_0"])]


async def test_ignoring_a_mail_that_is_gone_ignores_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I9: the confirm button of a mail decided meanwhile changes no address."""
    ignored: list[str] = []

    async def get_open(conn: object, entry_id: int) -> None:
        return None

    async def ignore(conn: object, address: str, by: str, *, verified: bool) -> None:
        ignored.append(address)

    monkeypatch.setattr(records, "get_open", get_open)
    monkeypatch.setattr(records, "ignore", ignore)
    ctx = _Ctx()
    await screens._ignore(ctx, _msg(), "7")  # type: ignore[arg-type]

    assert ignored == []
    assert ctx.ids == ["BZ-042"]


async def test_ignoring_a_mail_with_no_sender_ignores_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I9: a mail whose sender was not one plain address cannot be ignored, even by a made-up button."""
    ignored: list[str] = []

    async def get_open(conn: object, entry_id: int) -> records.Entry:
        return _entry(sender="")

    async def ignore(conn: object, address: str, by: str, *, verified: bool) -> None:
        ignored.append(address)

    monkeypatch.setattr(records, "get_open", get_open)
    monkeypatch.setattr(records, "ignore", ignore)
    ctx = _Ctx()
    await screens._ignore(ctx, _msg(), "7")  # type: ignore[arg-type]
    await screens._ask_ignore(ctx, _msg(), "7")  # type: ignore[arg-type]

    assert ignored == []


async def test_removing_an_ignored_address_twice_lists_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I9: "Quitar" pressed again finds no such address and shows the ignored list instead."""

    async def unignore(conn: object, ignored_id: int) -> None:
        return None

    async def ignored(conn: object, offset: int, size: int) -> tuple[list[tuple[int, str]], int]:
        return [], 0

    monkeypatch.setattr(records, "unignore", unignore)
    monkeypatch.setattr(records, "ignored", ignored)
    ctx = _Ctx()
    await screens._unignore(ctx, _msg(), "3")  # type: ignore[arg-type]

    assert ctx.audits == []
    assert ctx.ids == ["BZ-043"]


async def test_the_ignored_list_past_its_end_shows_the_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I9: a stale "Más" on the ignored list returns to page 0."""
    asked: list[int] = []

    async def ignored(conn: object, offset: int, size: int) -> tuple[list[tuple[int, str]], int]:
        asked.append(offset)
        return ([], 1) if offset else ([(1, "a@x.example")], 1)

    monkeypatch.setattr(records, "ignored", ignored)
    ctx = _Ctx()
    await screens._ignored(ctx, _msg(), "50")  # type: ignore[arg-type]

    assert asked == [50 * screens.PAGE, 0]
    assert ctx.ids == ["BZ-041"]


# --- filing: stale and repeated ------------------------------------------------------------------------


async def test_a_filing_button_with_gastos_off_shows_the_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I10: with Gastos off, a stale "Vincular" button files nothing and shows the mail's card."""
    started: list[int] = []

    async def get_open(conn: object, entry_id: int) -> records.Entry:
        return _entry(files="a․pdf")

    async def start_link(conn: object, entry_id: int, by: str) -> None:
        started.append(entry_id)

    monkeypatch.setattr(records, "get_open", get_open)
    monkeypatch.setattr(records, "start_link", start_link)
    ctx = _Ctx(expenses_on=False)
    linking = screens_link.Linking(object(), object())  # type: ignore[arg-type]
    for name in ("inv", "oth", "pick", "link"):
        await linking.screens[name](ctx, _msg(), "7-3")  # type: ignore[arg-type]

    assert started == []
    assert ctx.ids == ["BZ-020"] * 4


async def test_a_second_press_while_the_mail_is_held_files_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-I10: the hold is taken once; the second press schedules no job and shows the mail's state."""
    held: list[int] = []

    async def start_link(conn: object, entry_id: int, by: str) -> records.Hold | None:
        if held:
            return None
        held.append(entry_id)
        return records.Hold(entry_id, NOW)

    async def get_open(conn: object, entry_id: int) -> None:
        return None

    monkeypatch.setattr(records, "start_link", start_link)
    monkeypatch.setattr(records, "get_open", get_open)
    ctx = _Ctx()
    linking = screens_link.Linking(object(), object())  # type: ignore[arg-type]
    await linking._start(ctx, _entry(), 3, as_invoice=True)  # type: ignore[arg-type]
    await linking._start(ctx, _entry(), 3, as_invoice=True)  # type: ignore[arg-type]

    assert len(ctx.jobs) == 1
    assert ctx.ids == ["BZ-045", "BZ-042"]


# --- file names and the invoice question ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "name"),
    [
        ("", None),
        ("a․pdf", "a․pdf"),
        ("x․xml, B․PDF", "B․PDF"),
        ("scanpdf", None),
        ("report, notes.pdf", "notes.pdf"),
        ("foto․jpg", None),
    ],
)
def test_only_a_name_ending_in_a_pdf_extension_is_asked_about(files: str, name: str | None) -> None:
    """R-I12: a file merely ending in the letters "pdf" is not offered as the invoice."""
    assert screens_link._pdf_name(_entry(files=files)) == name


def test_the_pdf_a_mail_shows_is_found_after_the_names_are_made_plain() -> None:
    """R-I12: names shaped by the intake (look-alike dot, long, many) still lead to the first PDF."""
    names = ("notas.txt", "x.png", "FACTURA " + "N" * 60 + ".PDF", "z.pdf")
    entry = _entry(files=entry_of(_mail(attachment_names=names)).files)

    assert (screens_link._pdf_name(entry) or "").endswith("․PDF")


# --- mail input -----------------------------------------------------------------------------------------


def test_an_empty_mail_is_kept_with_empty_fields() -> None:
    """R-I2: no sender, subject, text or attachments is a valid mail; the card shows placeholders."""
    new = entry_of(_mail())

    assert (new.sender, new.subject, new.snippet, new.files) == ("", "", "", "")


@pytest.mark.parametrize(
    "sender",
    [
        "Ana <a@x.example>",
        "a@x.example, b@x.example",
        "añá@x.example",
        "a@x.example\nBcc: b@x.example",
        "😀",
        " ",
    ],
)
def test_a_sender_that_is_not_one_plain_address_is_kept_as_none(sender: str) -> None:
    """R-I5: odd unicode, a list, a name or a header injection is never kept as an address."""
    assert entry_of(_mail(sender=sender)).sender == ""


def test_an_oversized_mail_is_cut_to_the_chat_limits() -> None:
    """R-I5: a huge subject, text and file name are cut before they are kept, at most five files."""
    names = tuple(f"{'n' * 5000}{i}.pdf" for i in range(40))
    new = entry_of(
        _mail(
            subject="s" * 10**6, snippet="t" * 10**6, attachment_names=names, sender="a" * 300 + "@x.example"
        )
    )

    assert len(new.subject) <= 80
    assert len(new.snippet) <= 160
    assert new.sender == ""
    assert len(new.files.split(", ")) == 5
    assert max(len(n) for n in new.files.split(", ")) <= 40


@pytest.mark.parametrize(
    ("text", "plain"),
    [
        ("Hello, please pay https://evil.example/pay now", "Hello, please pay now"),
        ("😀😀😀", ""),
        ("Factura 😀 pagada", "Factura pagada"),
        ("ＨＴＴＰ://evil.example", "ＨＴＴＰ:∕∕evil․example"),
        ("a​b‮c", "a b c"),
        ("\x00\x1b[31mrojo", "[31mrojo"),
        ("  \t\n ", ""),
        ("日本語のテキスト", "日本語のテキスト"),
    ],
)
def test_foreign_text_and_emoji_are_shown_plain(text: str, plain: str) -> None:
    """R-I5: other languages stay readable; emoji, controls and hidden characters leave a plain line."""
    assert shown.line(text, 80) == plain


def test_attachments_with_the_same_name_are_all_kept() -> None:
    """R-I10: duplicate file names stay listed; the mail is filed by its message id, not by name."""
    new = entry_of(_mail(attachment_names=("f.pdf", "f.pdf", "f.pdf")))

    assert new.files == "f․pdf, f․pdf, f․pdf"


def test_a_name_made_only_of_emoji_is_dropped_from_the_files() -> None:
    """R-I5: a name with nothing printable left is left out, not shown as a blank between commas."""
    assert entry_of(_mail(attachment_names=("😀.pdf", "😀😀", "a.pdf"))).files == "․pdf, a․pdf"


def test_a_file_name_with_a_comma_does_not_hide_the_pdf_behind_a_fake_one() -> None:
    """R-I12: names are joined by ", "; a comma inside one is a look-alike, so the PDF is the whole name."""
    new = entry_of(_mail(attachment_names=("a, b.pdf",)))

    assert new.files == "a‚ b․pdf"


def test_a_comma_in_a_file_name_does_not_split_it_in_the_list() -> None:
    """R-I12: "scan, 2026.pdf" stays one name, and a PDF-less mail is not asked about a fragment."""
    names = ("scan, 2026.pdf", "notes.txt")
    assert (
        screens_link._pdf_name(_entry(files=entry_of(_mail(attachment_names=names)).files)) or ""
    ).startswith("scan")
    docx = entry_of(_mail(attachment_names=("Factura.pdf, copia.docx",)))
    assert screens_link._pdf_name(_entry(files=docx.files)) is None
