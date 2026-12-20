# Plan: the bank step also takes a .zip of statements (R-G55)

Owner request 2026-12-20. While "Estados de cuenta" waits for files, a `.zip` is opened and every PDF inside is
filed exactly like a PDF sent alone. Outside that step a zip is refused as before. The owner's own bank makes the
zips, so the source is trusted: only the existing media limits apply (`max_bytes.zip`, `zip_max_entries`,
`zip_max_ratio`, and `max_bytes.pdf` for each file inside).

Design:

- A zip arrives as `InboundMessage.archive` with `refused_file` still set, so every path that does not ask for it
  behaves as before.
- The front door swaps `archive` in as the only attachment when the live focus is at a file step of a module whose
  `FileSteps.zips` is true.
- The bank opens it in memory. Nothing from the archive is written to disk. A zip inside is just a file that is
  not a statement.

Texts: `BA-050` "Sin cambios, no parecen estados de cuenta: {names}." `BA-051` "No pude abrir con las claves
guardadas: {names}. Envía sin clave lo que falte." `BA-052` "No pude abrir el .zip. Si pesa mucho, envíalo en partes o manda
los PDF sueltos." `BA-053` "El .zip no tiene archivos." `BA-054` "El .zip trae demasiados archivos o pesa demasiado.
Envíalo en partes." `BA-001` ends "Envíamelos como PDF o juntos en un .zip, en cualquier orden."

The caps in `config/example.yaml`: 20 MiB a zip, 10 MiB a PDF, 20 entries, ratio 50. They are not raised.

## Step 1: the zip kind and its limits `[worker]`

Files: `src/invoicebot/channels/base.py`, `src/invoicebot/channels/media_limits.py`,
`src/invoicebot/channels/telegram/media.py`, `tests/unit/test_media_limits.py`.

- `base.py`: add `"zip"` to `AttachmentKind`; add `archive: Attachment | None = Field(default=None, exclude=True)`
  to `InboundMessage` next to `refused_file`, commented "a refused .zip, kept for a step that takes one (R-G55)".
- `media_limits.py`: `"zip": lambda caps: caps.zip` in `_BYTES_FOR_KIND` (not in `DOCUMENT_KINDS`); add
  `is_zip_document(mime: str, name: str | None) -> bool`: true for `application/zip` and
  `application/x-zip-compressed`, and for `application/octet-stream` whose name ends `.zip` in any case. Widen
  `check_zip`'s first argument to `Path | IO[bytes]`.
- `telegram/media.py`: `"zip": "application/zip"` in `_MIME_BY_KIND`.
- Tests: `max_bytes_for("zip", limits)` is the zip cap; `is_zip_document` true for both zip mimes and for
  octet-stream `A.ZIP`, false for octet-stream `a.pdf`, octet-stream with no name and `application/pdf`;
  `check_zip` accepts a `BytesIO` and still refuses one with too many entries (`zip_entries`).

Test: `uv run pytest -q tests/unit/test_media_limits.py`

## Step 2: the channels keep a refused zip `[worker]`

Files: `src/invoicebot/channels/telegram/parse.py`, `src/invoicebot/channels/whatsapp/parse.py`,
`tests/unit/test_telegram_parse.py`, `tests/unit/test_whatsapp_parse.py`.

In each `_document_content`, when the kind is None and `is_zip_document(mime, name)`, the content is still
`refused_file=True` and also carries `archive=Attachment(kind="zip", media_ref=…, mime="application/zip",
size=…, name=…)`; pass `archive` to the `InboundMessage`. No attachment is added to `attachments`.

Tests, per channel: an `application/zip` document gives `refused_file` true, `attachments == []`, an `archive` of
kind `zip` with the cleaned name; a `.docx` document gives `refused_file` true and `archive` None. Telegram only:
octet-stream `estados.zip` gives an archive.

Test: `uv run pytest -q tests/unit/test_telegram_parse.py tests/unit/test_whatsapp_parse.py`

## Step 3: the front door hands the zip to the waiting step `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/front_door.py`,
`tests/unit/test_kernel_front_door.py`.

- `FileSteps`: new last field `zips: bool = False`; its docstring says "with `zips`, a .zip sent at a file step
  reaches the module as its attachment (R-G55)".
- `front_door.py`: a module function `_open_archive(msg, registry, focus, timeout) -> InboundMessage`. With no
  `msg.archive` return `msg`. Else copy `msg` with `attachments=[msg.archive]`, `refused_file=False`; return the
  copy only when `_file_decision` on it is a `Claim` with `via == "focus"` whose module has `files.zips`; else
  return `msg`. `FrontDoor.__call__` calls it after reading the focus and before `decide`, and uses the result.

Tests: a zip at a `zips` file step is claimed and the handler sees one `zip` attachment; at a step of a module
without `zips`, with no focus, with a stale focus and at another step, the message is unchanged (`refused_file`
true, no attachments).

Test: `uv run pytest -q tests/unit/test_kernel_front_door.py`

## Step 4: unpack a statement zip `[worker]`

Files: new `src/invoicebot/kernel/zip_files.py`, new `tests/unit/test_kernel_zip_files.py` (the kernel, because a
module may not import `channels` or `config`, R-C2).

`unpack(data: bytes, limits: MediaLimits) -> list[Entry] | Unopened`, `Entry(name: str, data: bytes | None)` frozen
dataclass, `Unopened` a `StrEnum` with `BROKEN` and `TOO_BIG`. `name` is the entry's base name, cleaned with the
same helper the channels use for file names. `data` is None for a file that is not `*.pdf` (any case) and for a PDF
larger than `limits.max_bytes.pdf`, which is not read. Directories, names starting with `.` and anything under
`__MACOSX/` are skipped. `BROKEN` when the zip is broken or encrypted (`ZIP_READ_ERRORS`); `TOO_BIG` when
`check_zip` raises `MediaRejected` for `zip_entries` or `zip_ratio` (`unsupported_type` is `BROKEN`). Entries keep
the archive's order. Nothing is written to disk.

Tests: two PDFs and a `.txt` give three entries, the `.txt` with `data` None; folder, `.DS_Store` and
`__MACOSX/x.pdf` are skipped; a path `a/b/e.PDF` gives name `e.PDF` with data; not a zip and a member flagged
encrypted give `BROKEN`; too many entries gives `TOO_BIG`; a PDF over the pdf cap has `data` None while the other
entries keep theirs; an empty zip gives `[]`.

Test: `uv run pytest -q tests/unit/test_kernel_zip_files.py`

## Step 5: the media limits reach the bank `[worker]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/app.py`, `src/invoicebot/modules/bank/api.py`,
`src/invoicebot/modules/bank/intake.py`.

`ModuleDeps.media_limits: MediaLimits | None = None` (`kernel/wiring.py`), set from `cfg.limits.media` where `app.py` builds the deps
with `media=late.media`. `intake.Seams` gets a last field
`unzip: Callable[[bytes], list[Entry] | Unopened] | None = None` (from `kernel.zip_files`); `api.build` fills it
with `partial(zip_files.unpack, limits=deps.media_limits)` when `media_limits` is set, and the bank's `FileSteps`
has `zips=deps.media_limits is not None`. `modules.bank` imports neither `config` nor `channels`.

Test: `uv run pytest -q tests/unit/test_bank_settings.py tests/unit/test_erp_seams_bank.py`

## Step 6: file each PDF of the zip `[inline: user-facing copy and the intake's answer design]`

Files: `src/invoicebot/modules/bank/intake.py`, `src/invoicebot/modules/bank/texts_es.py`.

`take_statement` takes kind `zip` as well as `pdf`. After the commit, under the same `reading` lock: read, unpack
in a thread, then run each PDF through the same unlock, match and file path as a single PDF.

- The whole zip fails (download refused, broken, encrypted: `BA-052`; over a cap: `BA-054`) with one answer.
- One file fails (not a PDF, over the PDF cap, unreadable, no account; or no password opens it) and it is collected
  and named once at the end (`BA-050`, `BA-051`); the others go on.
- The zip path never offers "Es una factura": its button would hand capture the zip.
- Wrong currency, not one month and already filed answer as they do today.

Test: `uv run pytest -q tests/integration/test_bank_intake.py`

## Step 7: the intake's tests `[worker]`

Files: `tests/integration/test_bank_intake.py`.

Cases: two statements in one zip give two filed rows and two `BA-002`/`BA-011` answers; a `.txt` and a
non-statement PDF are named in one `BA-050`, with no button, and nothing is filed for them; a PDF no password opens
is named in `BA-051` while a good one beside it is filed; a broken zip answers `BA-052`; one over the entry cap
`BA-054`; an empty zip `BA-053`.

Test: `uv run pytest -q tests/integration/test_bank_intake.py`
