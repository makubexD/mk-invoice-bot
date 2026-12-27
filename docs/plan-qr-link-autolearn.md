# The bot follows an unknown QR link and learns it (D254)

Its two-receipt rule was changed by D256 (`docs/plan-qr-link-first-proof.md`).

Owner, 2026-12-24, after live capture #108: the receipt's QR link points at a portal the bot does not know, so today
the admins only get the link (BR-F31, D253) and someone has to open it, fix it and send the PDF. The owner wants the
bot to follow the link by itself once SUNAT says the receipt is valid, try it with its values written other ways,
download the files, tell the admins, remember what worked for that issuer and approve it by itself once it has
worked twice.

The decision is D254 in `specs/05-open-questions.md`; the measurements are in `specs/spikes/qr-link-autolearn.md`.
This plan builds it. The spec text of the rules (BR-F31, BR-S12) lands in step 1 with the rule catalog, because
`tests/unit/test_rules_parity.py` fails when a rule row has no catalog entry.

## The owner's answers

1. Follow a QR link on an unknown host once SUNAT answers code 1.
2. Two receipts prove a link; then it is approved by itself. The owner keeps a veto.
3. The database is the home. A repo file by pull request is wanted too; it is not in this plan but in
   `docs/plan-qr-link-repo-file.md` (D255).
4. At most 6 tries per receipt, one change at a time.
5. What is learned serves every receipt of the issuer, with or without a QR.

## What the code does today

- `fetchers/qr_url.py`: plain `httpx`. It fetches only hosts of `config/portals/*.yaml` and SUNAT; any other host is
  `guard_blocked`. The URL must return the file itself: an HTML page is `not_found`.
- `pipeline/fetch.py`: after `qr_url` ends `guard_blocked`, `_report_blocked_link` sends BR-F31. Perunio is taken out
  of the registry unless the stored SUNAT answer is code 1 (`_perunio_gate`, D250).
- The portal probe (`fetchers/browser/probe*.py`, D193, D219) opens a taught link in sandboxed Chromium, fills its
  form, submits and downloads. On the portal of capture #108 it ends `no_submit` (two submit buttons), and with the
  corrected link it breaks, because the page searches by itself. It finds a download only by `pdf` or `xml` in a
  control's text or address; this portal's PDF link has neither.
- `learned_portals` (D219) holds a form entry per issuer, tied to a taught link's version. It is not changed here.

## What the spike showed

The page builds its result with scripts, so plain HTTP gets nothing and a browser is needed to render it. The result
is three ordinary links on the same host; the bot's guarded HTTP client downloads them with no cookie, and the XML
and the PDF both match the receipt. The link as read answers "not found" because the QR writes the total with a
comma; with the total as `118.50` or `118.5` the files show in about 2 s. A variant the page refuses to search (the
number without zero padding) shows nothing until the wait ends.

## Design

A new fetcher, `qr_link`, listed in a flow after `portal_registry`, so a store's own portal and a taught one go
first. It follows the existing rules for a fetcher: a new module behind the `Fetcher` port, registered in `app.py`'s
builder map.

SUNAT's code 1 proves the receipt, not the link: anyone can print another QR on a real receipt. So a link is trusted
only as far as a receipt itself points at it, a file is trusted only by its own content, and the admins hear every
time.

- **When it runs.** Only with a stored SUNAT code 1 (the fetch step drops it from the registry otherwise, as it does
  Perunio). Not for an issuer with a store file (the directory decides there), and not after the owner's veto.
- **Tries**, at most 6, equal links once: the issuer's learned template filled with this receipt's values; the QR
  link as read; then the QR link with one value written another way, in this order: the total (`118.50`, `118.5`,
  `118,50`, `118,5`), the number (plain, or 8 digits), the date (`2026-11-05`, `05/11/2026`, `05-11-2026`).
- **One try.** Every link tried must pass `taught_url_refusal` (https, default port, no user info, no fragment, a
  plain host, at most 300 visible ASCII characters), hold no backslash, and have a host of letters, digits, dots and
  hyphens only. The bot first asks for the link itself with the guarded client, in case it is the file. If it is
  not, a new browser helper opens it behind the guard proxy, aborts what the page asks from another site, waits up
  to 10 s and prints only the visible links on that site, or that the page says not found. It types, clicks and
  submits nothing. The bot filters those links again, downloads at most 8 of them through the guarded client and
  keeps a PDF only when its own text names the issuer's RUC, the serie-número and the total (`names_invoice`,
  `need_issuer=True`), and an XML only when `xml_reason` is `None`. Such an XML does not confirm the reading
  (`CONFIRMING_FETCHERS` stays as it is, D202).
- **The template.** Built by code, never from a format string in the link: the link without its query, plus one
  entry per query parameter that is either the value as read or one of 13 fixed formats of a receipt value. It is
  learned only when the query holds the receipt's serie and number.
- **Proofs.** `learned_links`, one row per issuer: template, state (`worked`, `approved`, `rejected`), proofs and
  the receipt of the newest proof. Only files that came from a link on the host of the receipt's own QR link count.
  A second receipt (another serie-número) with the same template approves it.
- **Use before approval.** A `worked` template is tried only for a receipt whose own QR link is on the template's
  host. An `approved` one is tried for every receipt of the issuer, QR or not. So one crafted photo cannot send the
  issuer's later receipts to its host, and answer 5 holds from the approval on.
- **Replacing.** A different template that works from a receipt's own link replaces a `worked` one. It replaces an
  `approved` one only when it has the same address (the link without its query), which repairs a template learned
  from an ambiguous value, such as a total where `118.50` and `118.5` read the same.
- **Notices.** BR-S12 to the admins, each naming the host and with [Rechazar]: at the first proof, at the approval,
  and whenever files came from a receipt's own link that was not saved (no serie and number in its query, or an
  address other than the approved one). Only the owner's press counts (R-10.2); it stops `qr_link` for that issuer.
- **BR-F31** is sent only when nothing followed the link: `qr_url` was blocked and `qr_link` is not registered for
  the job, or `qr_link` ended for good without files in a round where `qr_url` was blocked.

Not in this plan: the repo file and its pull request (answer 3, `docs/plan-qr-link-repo-file.md`); a PDF text check
for `qr_url` itself; the hidden submit button that stops the form probe on this portal; undoing a veto from the
chat; a cap of tries per host or per day.

Known limits, accepted (D254):

- A forged PDF that names the right RUC, number and total cannot be told from the real one. A taught link has the
  same limit today.
- Two crafted receipts of one issuer get a hostile link approved. Each needs a real receipt of that issuer and a
  photo from an enrolled sender, and the admins are told the host both times.
- The browser aborts what a page asks from another site, but Chromium follows a server redirect's hop without
  asking, so that hop can reach another public site (the guard proxy still refuses private addresses). A page that
  ends on another site is not read.
- A page that needs another site's script, a login, a click, a form or a captcha is not read. Values in the link's
  path are not learned. Two values wrong at once are not found. A link with a per-receipt token is followed but
  never saved.
- A page whose result is already in the first read, or that always shows the same links, costs the whole 10 s wait.
- A query value that is no receipt value stays in the template as read, also after `invoice forget`.
- The veto is per issuer and is undone only in the database.
- A hostile page can hold the worker for about 80 s (two opens of 40 s), and once more on the retry. A taught
  portal can do the same today.
- When `qr_link` ends `technical` or `timeout`, the fetchers after it wait for its one retry (D167).
- BR-F31 can go twice in a round: when SUNAT's answer arrives between two jobs of the round, and for an invoice
  that was in its round at the deploy.

The worker is off: every step is inline (`Route: inline:worker unavailable`).

Test data in every step is synthetic: issuer `20000000001`, buyer `20000000002`, `F001-123`, 2026-11-05, total
`118.5`, hosts `portal.example.pe` (unit) and `portal.example.test` (browser tests). Every new test's docstring
starts with `D254:` or the rule it proves.

Plan review (2026-12-24, before the first commit): `py-code-reviewer` and `py-security-auditor`, Opus, high. They
changed the design in these points: a `worked` template is no longer used for receipts that do not point at its
host, and a proof needs the receipt's own link and another serie-número (one crafted photo could otherwise steer
and approve); every file from an unsaved link is reported (it was silent); `qr_link` moved after `portal_registry`;
the shared download asks for an uncompressed body and bounds a gzip one (a 272-byte answer could fill the memory);
the page wait no longer ends on links that were there from the start, and a page that navigates by itself is read
again instead of failing; the claim "every request off the site is aborted" became the redirect limit above; the
link itself is asked for first (a link that is the PDF failed in the browser); `learned_links` keeps the receipt,
not the invoice id, and its template as JSON text, so the store imports no fetcher; BR-S12 joined `NOT_QUESTIONS`;
the veto no longer depends on `teach_via_chat`; `tests/integration/test_schema.py` joined step 3. No advisor tool
is available in this session; the two reviews stand in for it.

## Step 1: the rules and their texts `[inline: user-facing copy and spec text]`

Files: `specs/06-business-rules.md`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`.

- `06-business-rules.md`, BR-F31, the trigger cell: "A reading has a QR link that nothing followed: `qr_url` was
  blocked and `qr_link` did not run for the invoice (the flow does not list it, or there is no SUNAT code 1), or
  `qr_link` ended for good without files in a round where `qr_url` was blocked (D250, D254)". In the outcome cell,
  "one notice per fetch round" gains "(two when SUNAT's answer arrives during the round, D254)", and the sentence
  that the sender's messages do not change gains "except that BR-F07 and BR-F13 can list `Página del QR`". The
  message does not change.
- New row BR-S12 after BR-S10. Trigger: "`qr_link` got a receipt's files from the receipt's own QR link (D254)".
  Outcome: "The admins are told, with the host. A link whose query holds the serie and number is saved as `worked`
  and approved by itself at its second receipt. Only the owner's [Rechazar] counts: `qr_link` stops for that
  issuer". Message:
  `🔗 Seguí por mi cuenta el enlace del QR de {razon_social} (RUC {ruc_emisor}) y con él encontré los archivos del comprobante #{id}. Guardé cómo consultar {host}: si me sirve con otro comprobante, lo apruebo solo.`
  [Rechazar].
- Under the table, one paragraph in the form of "BR-S06's owner answers (D118), outside the catalog": "BR-S12's
  other texts (D254), outside the catalog, rule BR-S12", with these four:
  - `BR-S12_approved`, to the admins when a second receipt proves the link, with [Rechazar]:
    `✅ El enlace de {razon_social} (RUC {ruc_emisor}) en {host} también sirvió para el comprobante #{id}. Queda aprobado: lo usaré para sus comprobantes, tengan QR o no.`
  - `BR-S12_found`, to the admins when the files came from a link that was not saved, with [Rechazar]:
    `🔗 Seguí por mi cuenta el enlace del QR de {razon_social} (RUC {ruc_emisor}) y encontré los archivos del comprobante #{id} en {host}. No guardé ese enlace.`
  - `BR-S12_rejected`, to the owner after [Rechazar]:
    `Listo: no vuelvo a seguir por mi cuenta los enlaces del QR de RUC {ruc_emisor}.`
  - `BR-S12_decided`, to the owner after a press that changes nothing:
    `Los enlaces del QR de RUC {ruc_emisor} ya estaban rechazados; no cambié nada.`
- `catalog.py`: `"BR-S12": Rule("BR-S12", None, "BR-S12")`, after BR-S11.
- `messages_es.py`: the five texts above under the keys `BR-S12`, `BR-S12_approved`, `BR-S12_found`,
  `BR-S12_rejected` and `BR-S12_decided`, after `BR-S06_decided`; and `FETCHER_DESC["qr_link"] = "Página del QR"`
  (the bullet name in BR-F07 and BR-F13).

Test: `uv run pytest -q tests/unit/test_rules_parity.py`, then `npx prettier --check specs/06-business-rules.md`.

## Step 2: the link template `[worker]`

Files: `src/invoicebot/fetchers/link_template.py` (new), `tests/unit/test_fetchers_link_template.py` (new).

A pure module: no I/O, no logging, only the standard library and pydantic. Docstring: "Turn a receipt's QR link into
a template and into the links to try (D254)".

- `MAX_TRIES = 6`, `MAX_PARAMS = 20`, `MAX_NAME_CHARS = 80`, `MAX_VALUE_CHARS = 300`.
- `LinkFormat(StrEnum)`, in this order: `RUC_EMISOR`, `TIPO`, `SERIE`, `NUMERO`, `NUMERO_8`, `FECHA_ISO`,
  `FECHA_DMY_SLASH`, `FECHA_DMY_DASH`, `TOTAL_2`, `TOTAL_SHORT`, `TOTAL_2_COMMA`, `TOTAL_SHORT_COMMA`,
  `NUM_DOC_ADQ`. Values are the lower-case names.
- `written(fmt, invoice) -> str | None`: the receipt value in that format, `None` when the invoice lacks it.
  `NUMERO` is `str(int(numero))` and `NUMERO_8` the same padded with zeros to 8 (`None` for a number that is not
  digits, or longer than 8); `FECHA_ISO` `%Y-%m-%d`, `FECHA_DMY_SLASH` `%d/%m/%Y`, `FECHA_DMY_DASH` `%d-%m-%Y`;
  `TOTAL_2` `118.50`, `TOTAL_SHORT` `118.5` (and `100` for `100.00`), the two comma formats the same with `,`;
  `NUM_DOC_ADQ` is `invoice.num_doc_adq`.
- A private map from each format to its field: the two number formats are `numero`, the three date formats `fecha`,
  the four total formats `total`, every other format its own name.
- `LinkParam` and `LinkTemplate`, frozen pydantic models with `extra="forbid"`. `LinkParam`: `name` (1 to
  `MAX_NAME_CHARS`), `literal: str | None` (at most `MAX_VALUE_CHARS`), `fmt: LinkFormat | None`, a validator that
  exactly one of the two is set, and one that `name` and `literal` hold no control character (below U+0020, or
  U+007F): Postgres refuses U+0000 in `jsonb`. `LinkTemplate`: `base` (at most `MAX_VALUE_CHARS`; an `https` URL
  with no query and no fragment, checked by a validator) and `params: tuple[LinkParam, ...]` (at most `MAX_PARAMS`).
- `recognise(url, invoice) -> LinkTemplate | None`. `None` when the URL is not `https`, has no query, has more than
  `MAX_PARAMS` parameters (`parse_qsl(..., keep_blank_values=True, max_num_fields=MAX_PARAMS)`), or fails the
  models. Each parameter, in order: the first format in `LinkFormat` order whose `written` value equals the decoded
  parameter value and whose field no earlier parameter took; otherwise the value stays as `literal`.
- `is_learnable(template) -> bool`: one parameter has `SERIE` and one has `NUMERO` or `NUMERO_8`.
- `filled(template, invoice) -> str | None`: `base + "?" + urlencode(pairs)`; `None` when a format has no value.
- `Candidate`, a frozen dataclass: `url: str`, `template: LinkTemplate | None`.
- `candidates(link, learned, invoice) -> tuple[Candidate, ...]`, with `link: str | None` and
  `learned: LinkTemplate | None`. In order: `learned` filled (skipped when `filled` is `None`), with `learned` as
  its template; `link` exactly as given, with its recognised template when that is learnable, else `None`; then,
  when `link` was recognised, one candidate per other format of the first `total` parameter, then of the first
  `numero` parameter, then of the first `fecha` parameter, each in `LinkFormat` order, with the changed template
  when the recognised one is learnable, else `None`. A URL already in the list is skipped; the result is cut at
  `MAX_TRIES`.
- `FollowedLink`, a frozen dataclass: `host: str`, `template: LinkTemplate | None`. Docstring: "The receipt's own QR
  link got the files: its host, and how to build it again when that could be learned".

Test cases (`uv run pytest -q tests/unit/test_fetchers_link_template.py`), with the invoice of the plan's test data
(buyer type `6`) and
`LINK = "https://portal.example.pe/consulta?doc_type=01&doc_serie=F001&doc_number=00000123&issue_date=2026-11-05&client_number=20000000002&total=118%2C5"`:

- `recognise(LINK)`: base `https://portal.example.pe/consulta`; formats, in order, `TIPO`, `SERIE`, `NUMERO_8`,
  `FECHA_ISO`, `NUM_DOC_ADQ`, `TOTAL_SHORT_COMMA`; `is_learnable` is true.
- `filled` of that template with the same invoice equals `LINK`.
- `filled` with another invoice (`F002`, `77`, 2026-12-01, `20.00`, buyer `10000000001`) ends
  `doc_serie=F002&doc_number=00000077&issue_date=2026-12-01&client_number=10000000001&total=20`; with no buyer it
  is `None`.
- A parameter that is no receipt value (`&token=abc`) stays a literal and `filled` keeps it.
- `?n=118&t=118` with number `118` and total `118.00`: `n` is `NUMERO`, `t` is `TOTAL_SHORT`.
- `recognise` is `None` for a link with no query, for `http://`, for 21 parameters, and for `LINK + "&x=%00"`.
  `?id=999` gives a template that is not learnable.
- `written`: parametrized over the 13 formats with the test invoice; `NUMERO_8` is `None` for a 9-digit number and
  `NUM_DOC_ADQ` is `None` with no buyer.
- `candidates(LINK, None, invoice)`: exactly 6 URLs: `LINK`; then `LINK` with `total=118.50`, `total=118.5`,
  `total=118%2C50`; then with `doc_number=123`; then with `issue_date=05%2F11%2F2026`. The first candidate's
  template is the recognised one; each later template differs from it in that one format.
- With `learned` set to the `TOTAL_2` template: its filled link comes first, `LINK` second, the `118.50` variant is
  not repeated, and there are 6 candidates.
- `candidates(None, learned, invoice)` is one candidate; with an invoice with no buyer it is empty.
- `candidates("https://portal.example.pe/doc?id=999", None, invoice)` is one candidate with template `None`.
- `candidates(None, None, invoice)` is empty.

## Step 3: where a learned link is kept `[worker]`

Files: `migrations/versions/0089_learned_links.py` (new), `src/invoicebot/store/learned_links.py` (new),
`tests/integration/test_store_learned_links.py` (new), `tests/integration/test_schema.py`.

- Migration, revision `0089`, down revision `0088`, plain SQL through `op.execute`, in the shape of
  `0021_learned_portals.py`: table `learned_links` with `ruc_emisor BIGINT PRIMARY KEY`, `template JSONB`,
  `state TEXT NOT NULL CHECK (state IN ('worked', 'approved', 'rejected'))`,
  `proofs INT NOT NULL DEFAULT 0 CHECK (proofs >= 0)`, `last_receipt TEXT`, `created_at` and `updated_at`
  `TIMESTAMPTZ NOT NULL DEFAULT now()`, and `CHECK (template IS NOT NULL OR state = 'rejected')` (a veto can come
  before anything was learned). The downgrade drops the table.
- `test_schema.py`: add `learned_links` to `EXPECTED_TABLES`.
- `store/learned_links.py`, in the shape of `store/learned_portals.py`: functions take the caller's connection and
  never commit. The store imports no fetcher: a template crosses this boundary as its JSON text, and SQL compares
  it as `jsonb`.
  - Constants `WORKED`, `APPROVED`, `REJECTED` and `PROOFS_TO_APPROVE = 2`.
  - `LearnedLinkRow`, a frozen dataclass: `ruc_emisor: int`, `template: str | None` (JSON text, `template::text`),
    `state: str`, `proofs: int`.
  - `get(conn, ruc_emisor) -> LearnedLinkRow | None`.
  - `Proof(StrEnum)`: `LEARNED`, `APPROVED`, `OTHER`, `NONE`.
  - `record_proof(conn, ruc_emisor, template, receipt) -> Proof`, with `template: str` (JSON text) and
    `receipt: str` (the caller's `tipo-serie-numero`). First `INSERT ... ON CONFLICT (ruc_emisor) DO NOTHING` of a
    `worked` row with proofs 1 (a `FOR UPDATE` locks nothing when there is no row): inserted is `LEARNED`.
    Otherwise read the row `FOR UPDATE`, with `template = %s::jsonb` and
    `template->>'base' = (%s::jsonb)->>'base'` computed in SQL, and act as the cases below say; `updated_at = now()`
    on every change.
  - `reject(conn, ruc_emisor) -> bool`: an upsert that sets `rejected` (a new row has no template); true unless the
    row was already `rejected`.
- No list of tables in `src/` names `learned_portals` (`store/reset.py`, `forget.py`, `retention.py`), so none
  needs `learned_links`: a learned link survives a reset, as a learned portal does.

Test cases (`uv run pytest -q tests/integration/test_store_learned_links.py tests/integration/test_schema.py`), with
JSON texts of two templates on one base (`A`, `A2`) and one on another base (`B`):

- No row: `record_proof(A, "01-F001-123")` inserts `worked`, proofs 1, and returns `LEARNED`; `get` returns a
  template equal to `A` as JSON.
- `A` again with the same receipt: `NONE`, proofs stay 1.
- `A` with `01-F001-124`: proofs 2, state `approved`, returns `APPROVED`.
- An `approved` row, `A`, a third receipt: proofs 3, returns `NONE`.
- A `worked` row of `A`, then `B` with another receipt: the template is `B`, proofs 1, state `worked`, `LEARNED`.
  The same with the same receipt: also replaced, `LEARNED`.
- An `approved` row of `A`, then `A2`: the template is `A2`, the state stays `approved`, returns `NONE`.
- An `approved` row of `A`, then `B`: nothing changes, returns `OTHER`.
- A `rejected` row and any template: nothing changes, `NONE`.
- `reject`: true from `worked`, from `approved` and with no row (the new row is `rejected` with no template);
  false from `rejected`.
- `get` with no row is `None`.
- `test_schema.py` passes with the new table.

## Step 4: one guarded download for both link fetchers `[worker]`

Files: `src/invoicebot/fetchers/qr_url.py`, `tests/unit/test_fetchers_qr_url.py`.

`qr_link` needs the same download, from hosts nobody chose. So the download is shared and hardened first.

- `_Reply`, `_TooManyRedirects`, `_BodyTooLarge` and `_classify` lose their underscore.
- New `https_host(url) -> str | None`: the lower-case host when the URL is `https`, on the default port, with no
  user name or password; else `None`. `is_allowed` becomes `host = https_host(url)` and
  `host is not None and (is_sunat_host(host) or host in hosts)`.
- New `UnreadableBody(Exception)`: "the answer's body has an encoding the download does not read".
- New `async def download(http, url, allowed, cap) -> Reply`, with `allowed: Callable[[str], bool]` and
  `cap: int`, from today's `_follow`, `_send` and `_read_body` (at most `MAX_REDIRECTS` hops, each checked with
  `allowed`), with these changes:
  - The request carries `Accept-Encoding: identity`.
  - A 200's body is read with `aiter_raw()`, counting the bytes on the wire against `cap` (`BodyTooLarge`). Today
    the count is taken after httpx decodes, and a small `gzip, gzip` body decodes to tens of megabytes in one
    chunk before it is counted.
  - By the `Content-Encoding` header: none or `identity` is the body as read; `gzip` alone is decoded with
    `zlib.decompressobj(wbits=31).decompress(raw, cap + 1)`, and more than `cap` bytes or an `unconsumed_tail` is
    `BodyTooLarge`, a `zlib.error` is `UnreadableBody`; any other value is `UnreadableBody`.
  - A `ValueError` from `urljoin` and an `httpx.InvalidURL` become `GuardBlocked(GuardReason.BAD_URL)`. Today
    both escape and fail the job.
- `QrUrlFetcher.fetch` calls it with `lambda each: is_allowed(each, self._hosts)` and
  `max(self._max_bytes.pdf, self._max_bytes.xml)`, and catches `UnreadableBody` where it catches `BodyTooLarge`.
  The three methods go.

Test cases (`uv run pytest -q tests/unit/test_fetchers_qr_url.py`):

- Every existing test passes with no change but the import of a renamed name.
- `test_https_host_gives_the_host_of_a_plain_https_url`, parametrized: `https://Portal.Example.pe/x` gives
  `portal.example.pe`; `http://`, `https://a.pe:8443/`, `https://u@a.pe/`, `https://u:p@a.pe/` and `notaurl` give
  `None`; `https://a.pe:443/` gives `a.pe`.
- The request the transport saw has `Accept-Encoding: identity`.
- A PDF sent with `Content-Encoding: gzip`: `OK`, and the file on disk is the PDF.
- A body of zeros, gzipped, that decodes to more than the cap: `TECHNICAL`.
- A body gzipped twice with `Content-Encoding: gzip, gzip`: `TECHNICAL`.
- `Content-Encoding: br`: `TECHNICAL`. `Content-Encoding: gzip` on bytes that are not gzip: `TECHNICAL`.
- A redirect whose `Location` is `https://[`: `GUARD_BLOCKED`.

## Step 5: the browser helper that reads a link's page `[worker]`

Files: `src/invoicebot/fetchers/browser/link_protocol.py` (new), `src/invoicebot/fetchers/browser/link.py` (new),
`src/invoicebot/fetchers/browser/probe_fill.py`, `tests/integration/test_browser_link.py` (new).

- `probe_fill.py`: `_guard` becomes `guard_site` (public), with no other change; its one call site follows.
- `link_protocol.py`, free of Playwright like `probe_protocol.py`:
  - `MAX_LINKS = 20`, `MAX_LINK_CHARS = 300`.
  - `LinkOutcome(StrEnum)`: `LINKS`, `NOT_FOUND`, `NOTHING`, `BUSY`, `GUARD_BLOCKED`, `TECHNICAL`.
  - `LinkRequest` (frozen, `extra="forbid"`): `url: str`, `max_bytes: MediaMaxBytes`, `page_timeout_ms: int` and
    `settle_ms: int`, both over 0.
  - `LinkReport` (frozen, `extra="forbid"`): `outcome`, `links` (a tuple of at most `MAX_LINKS` strings of at most
    `MAX_LINK_CHARS`, default empty), `error_class: str | None` with `ERROR_CLASS_PATTERN`.
- `link.py`, run as `python -m invoicebot.fetchers.browser.link`, in the shape of `probe.py`: read one
  `LinkRequest` from stdin, `limit_resources`, run `read_links` through `browse` with no `http` host and images
  off, print one `LinkReport`. A bad request prints `TECHNICAL`; a block the proxy reports for the host the page
  went to turns `TECHNICAL`, `BUSY` or `NOTHING` into `GUARD_BLOCKED`, as `probe.py` does. Nothing from the page is
  logged.
- `read_links(page, request) -> LinkReport`:
  1. `guard_site(page, approved_host_of(request.url), blocked)` before the navigation: a request or WebSocket the
     page makes off the link's site is aborted. (A server redirect's hop is not routed; see the known limits.)
  2. `page.goto(request.url)`. A `PlaywrightTimeoutError` is `BUSY`. An answer of 429 or 5xx is `BUSY`; any other
     status outside 2xx is `NOTHING`. Another `PlaywrightError` is kept and the reads go on: a page that searches
     by itself can interrupt its own navigation.
  3. Every 200 ms until `settle_ms` has passed, one read. If `page.url` is not on the link's site
     (`is_approved_host`), the outcome is `NOTHING` at once. Otherwise one `page.evaluate` returns the body's text
     (at most 20000 characters) and the absolute `href` of each visible `a[href]` (at most 200, each cut at 2000
     characters), validated with a frozen pydantic model as `probe_fill.py` does. A `PlaywrightError` from a read
     that is not a timeout (the page navigated under it) skips that read. Keep a link only when it is `https`, its
     host is on the link's site, it has at most `MAX_LINK_CHARS` visible ASCII characters and it is not the page's
     own address; drop repeats; keep the first `MAX_LINKS`.
  4. The links of the first read that worked are the page's own (a logo, a menu). `NOT_FOUND`: no link beyond
     those, and one of `NOT_FOUND_PHRASES` in the folded text. `LINKS`: a link beyond those, and the same links in
     5 reads in a row. When the time is up: `LINKS` if the last read had any link, else `NOTHING`.
  5. No read ever worked: `NOTHING` when `blocked` is not empty (our own guard aborted the navigation), else
     `TECHNICAL` with the `error_class` of the last error.
- Split `read_links` so that no function passes the lint's complexity cap.

Test cases (`uv run pytest -q tests/integration/test_browser_link.py`), with a Chromium page whose requests to
`https://portal.example.test` the test fulfils, as `tests/integration/test_browser_probe_fill.py` does, and
`settle_ms` 2000 unless said:

- A page whose script adds two links after 300 ms (`/a.xml`, `/doc/1`): `LINKS`, both absolute, in page order,
  before the time is up.
- A page with one link from the start, and two more added after 1200 ms: `LINKS` with all three.
- A page with one link from the start and nothing more: `LINKS` with that link, only when the time is up.
- A page that shows "No se encontró resultados" and no link: `NOT_FOUND`, in under 1 s. The same page with one
  link from the start: `NOT_FOUND`.
- A page with neither, `settle_ms` 1000: `NOTHING`.
- Left out: a link to `https://elsewhere.test`, a `javascript:` link, an `http://` link, a link with
  `display:none`, a link of 301 characters, and a link to the page's own address. A link to
  `https://api.example.test` is kept.
- A page that loads a script from `https://elsewhere.test`: the test's route for that host sees no request, and
  the page's links are still reported.
- A page whose script sets `location.href` to another page of the same site, which then adds a link: `LINKS` with
  that link (no `TECHNICAL`).
- A page whose script does `location.replace("https://elsewhere.test/")`: `NOTHING`.
- The document answers 503: `BUSY`. It answers 404: `NOTHING`.
- A page with 25 links: 20 are reported.

## Step 6: the bot's side of the helper `[worker]`

Files: `src/invoicebot/fetchers/portal.py`, `src/invoicebot/fetchers/link_opener.py` (new),
`tests/integration/test_fetchers_link_opener.py` (new).

- `portal.py`: `BrowserJob` and `run_browser_job` also take `LinkReport`
  (`T: (HelperOutput, ProbeReport, LinkReport)`). Nothing else.
- `link_opener.py`:
  - `DEFAULT_LINK_COMMAND = (sys.executable, "-P", "-m", "invoicebot.fetchers.browser.link")`.
  - `LINK_SETTLE_MS = 10_000`; `LINK_HELPER_TIMEOUT_S = 40.0`, commented "one open: Chromium's start, the page
    (15 s) and the wait (10 s)".
  - `LinkOpener(Protocol)`: `async def open(self, url: str, out_dir: Path) -> LinkReport`. Its docstring states the
    invariant: every link returned is `https` on the default port with no user info, on the site of `url`; expected
    failures come back as an outcome, never as an exception.
  - `BrowserLinkOpener(max_bytes, *, helper_command=DEFAULT_LINK_COMMAND, timeout_s=LINK_HELPER_TIMEOUT_S)`: builds
    the `LinkRequest` (`PAGE_TIMEOUT_MS`, `LINK_SETTLE_MS`), runs it with `run_browser_job` under the name
    `qr_link`, and checks the report again, since the helper ran an untrusted page: a link is kept only when
    `https_host(link)` is a host on the site of `url` (`is_approved_host`) and the link has at most
    `MAX_LINK_CHARS` visible ASCII characters; repeats go. A `LINKS` report left with no link becomes `NOTHING`. A
    `FetchResult` from `run_browser_job` becomes `BUSY` for `TIMEOUT` and `TECHNICAL` otherwise. Nothing is logged
    here beyond what `run_browser_job` logs.

Test cases (`uv run pytest -q tests/integration/test_fetchers_link_opener.py`), with a fake helper script as in
`tests/integration/test_fetchers_portal_probe.py`:

- The helper prints `LINKS` with a same-site link, a link on another site, an `http://` link, a link with a user
  name and a link on port 8443: only the first is returned.
- The helper prints `LINKS` whose links are all refused: `NOTHING`.
- The helper prints `NOT_FOUND`: `NOT_FOUND`, no links.
- The helper sleeps past `timeout_s` (1 s in the test): `BUSY`.
- The helper prints text that is no report: `TECHNICAL`.
- The request the helper read has the URL, `page_timeout_ms` 15000 and `settle_ms` 10000.

## Step 7: the `qr_link` fetcher `[worker]`

Files: `src/invoicebot/fetchers/base.py`, `src/invoicebot/fetchers/qr_link.py` (new),
`tests/unit/test_fetchers_qr_link.py` (new).

- `base.py`: `FetchResult` gets `link: FollowedLink | None = None`, commented "Set by `qr_link` when the files came
  from a link on the host of the receipt's own QR link (D254)". The type is imported under `TYPE_CHECKING`, as
  `CaptchaChallenge` is.
- `qr_link.py`:
  - `QR_LINK_FETCHER = "qr_link"`, `MAX_TRY_DOWNLOADS = 8`, `MAX_FETCH_DOWNLOADS = 16`, `MAX_BROKEN_OPENS = 2`.
  - `LearnedLink`, a frozen dataclass: `template: LinkTemplate | None`, `approved: bool`, `rejected: bool`.
  - `LearnedLinks(Protocol)`: `async def link_for(self, ruc_emisor: str) -> LearnedLink | None`; implementers hold
    no resource across the fetch.
  - `QrLinkDeps`, a frozen dataclass: `http: httpx.AsyncClient`, `opener: LinkOpener`, `learned: LearnedLinks`,
    `reader: FileReader`, `known_hosts: frozenset[str]`, `store_rucs: frozenset[str]`, `max_bytes: MediaMaxBytes`,
    `timeout_s: float`.
  - `followable(url) -> bool`: `taught_url_refusal` refuses nothing, the URL holds no backslash, and its
    `https_host` matches `[a-z0-9.-]+`.
  - `QrLinkFetcher(deps)` with `fetch(invoice, out_dir)`. Every result has `portal_key=None`. In this order:
    1. The issuer's learned link is `rejected`, or the issuer is in `store_rucs`: `NO_URL`.
    2. The receipt's link is `invoice.document_url` when it is set, `followable`, and not
       `is_allowed(url, known_hosts)` (`qr_url` owns that one); else there is none.
    3. The learned template is used when it is `approved`, or when the receipt's link is on the host of the
       template's `base` (`https_host` of both, equal); else it is left out.
    4. `candidates(link, template, invoice)`, keeping the `followable` ones; none is `NO_URL`.
    5. Under one `asyncio.timeout(timeout_s)`, each candidate in order, as one try (below). A try that kept a file
       ends the fetch as `OK`, with `link = FollowedLink(host, candidate.template)` when the candidate's host is
       the host of the receipt's link, else `None`. A `GUARD_BLOCKED` open ends the fetch as `GUARD_BLOCKED`. The
       second open that ends `BUSY` or `TECHNICAL` ends the fetch as `TECHNICAL`.
    6. No candidate gave files: `TECHNICAL` when an open broke, else `NOT_FOUND`. The deadline is `TIMEOUT`, and
       its `TimeoutError`, like a cancellation, is caught nowhere below `fetch`. Every ending without files leaves
       `out_dir` without a file of this fetch.
  - One try: first the candidate's own URL is taken as a file (below). If nothing was kept, `opener.open`, and on
    `LINKS` its links are taken: those whose address holds `pdf` or `xml` (any case) first, then the others, both
    in page order; links already asked for in this fetch are skipped; at most `MAX_TRY_DOWNLOADS` in a try and
    `MAX_FETCH_DOWNLOADS` in a fetch (the candidates' own URLs do not count).
  - Taking a link: `download` of `qr_url.py`, allowed when `https_host` is on the site of the candidate
    (`is_approved_host`), with the larger of the PDF and XML caps. `GuardBlocked`, `TooManyRedirects`,
    `BodyTooLarge`, `UnreadableBody` and `httpx.HTTPError` skip the link, as does an answer that is not 200. By
    `classify`: a `pdf` within the PDF cap is kept as `out_dir / "pdf.pdf"` when
    `names_invoice(reader, data, invoice, need_issuer=True)`; an `xml` within the XML cap is written as
    `out_dir / "xml.xml"` and kept when `xml_reason` is `None`, else removed; anything else is dropped. Only the
    first PDF and the first XML that pass are kept. The try stops once a PDF is kept and either an XML is kept or
    `invoice.xml_required` is false. Files are returned as `FetchedFile` with `sha256_hex`.
  - Logs carry only outcome names, counts and exception class names: never a link, a host or a receipt value
    (R-9.16).
  - Split the work into small functions (the lint caps complexity at 10 and arguments at 6); a small frozen
    dataclass may carry one fetch's state.

Test cases (`uv run pytest -q tests/unit/test_fetchers_qr_link.py`), with `httpx.MockTransport` (the page URLs
answer HTML unless said), a fake opener that answers per URL and records its calls, a fake `LearnedLinks`, a fake
`FileReader` whose text is set per test, and the `LINK` of step 2:

- A rejected learned link: `NO_URL`; no request, no open.
- An issuer with a store file: `NO_URL`.
- No QR link and nothing learned: `NO_URL`.
- A QR link on a host in `known_hosts`, nothing learned: `NO_URL`.
- A QR link that is not followable (parametrized: `http://`, port 8443, an IP literal, a fragment, 301 characters,
  a backslash in the host part, a host with a comma, a host with `*`), nothing learned: `NO_URL`; no request, no
  open.
- The link as read gives `LINKS` with an XML that matches and a PDF whose text names the receipt: `OK` with both
  files, `portal_key` `None`, `link` with host `portal.example.pe` and the template `recognise(LINK, invoice)`; one
  open.
- As read `NOT_FOUND`, then `total=118.50` gives the files: `OK`; `link.template` has `TOTAL_2` for `total`; the
  opener was called with exactly those two URLs.
- The QR link itself answers a PDF that names the receipt: `OK`, no open; `link.template` is `None` for
  `https://portal.example.pe/doc?id=999`.
- All six candidates `NOT_FOUND`: `NOT_FOUND`, six opens, `out_dir` is empty.
- A PDF whose text lacks the issuer's RUC, and one that names another number: not kept, and with no other file the
  fetch ends `NOT_FOUND`.
- An XML of another invoice beside a PDF that passes: `OK` with the PDF only, and no `xml.xml` is left.
- `xml_required=False`: the try stops after the PDF passes; a later link is never requested.
- Ten links: eight requests for them, the ones with `.xml` or `pdf` in their address first.
- A link seen in the first try is not requested again in the second. Three tries of ten new links each: sixteen
  link requests in all.
- A link that answers 500, one that fails to connect, one over the cap, one with `Content-Encoding: br` and one
  that redirects off the site are skipped, and a good link after them is still kept.
- The opener answers `GUARD_BLOCKED` on the first try: `GUARD_BLOCKED`, one open.
- The opener answers `TECHNICAL` twice: `TECHNICAL` after two opens. `BUSY` once, then `NOT_FOUND` on the rest:
  `TECHNICAL`. `TECHNICAL` once and then `LINKS` with good files: `OK`.
- The deadline passes during the second try: `TIMEOUT`, `out_dir` is empty.
- An `approved` template and no QR link: one open, with the filled template; `OK` with `link` `None`.
- An `approved` template on `portal.example.pe` and a QR link on `other.example.pe`: the filled template is tried
  first and gives the files; `OK` with `link` `None`; `other.example.pe` gets no request.
- A `worked` template on `portal.example.pe`: with no QR link, `NO_URL`; with a QR link on `other.example.pe`, the
  template is not tried (no request to `portal.example.pe`); with `LINK`, it is tried first and `OK` carries
  `link` with that template.
- An `approved` template that needs the buyer, an invoice with no buyer, no QR link: `NO_URL`.
- Every result that is not `OK` has no files and `portal_key` `None` (asserted in the cases above).
- With `caplog.set_level(logging.DEBUG, logger="invoicebot")`, a fetch that finds files and one that fails: no
  message or `extra` value of an `invoicebot.*` record holds `portal.example.pe`, `F001` or `20000000001`.

## Step 8: the fetch step waits for SUNAT and reports only an unfollowed link `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

- `_perunio_gate` becomes `_sunat_gate(conn, invoice_id, fetchers) -> dict[str, int | None]`: for the fetchers of
  the module tuple `_SUNAT_GATED = (PERUNIO_FETCHER, QR_LINK_FETCHER)` that the flow lists, `{}` when SUNAT accepted
  the receipt, else one `"<fetcher>_gated": code` each (`perunio_gated` keeps its name). It does not read the answer
  when the flow lists none of them. `handle` drops from the registry every fetcher whose `"<name>_gated"` key is in
  the gate, and logs the gate as today.
- `_Inputs` gets `link_follows: bool`, commented "`qr_link` is registered for this job, after the SUNAT gate
  (D254)": `QR_LINK_FETCHER in registry`.
- `_record_run`: the BR-F31 line becomes `if _link_not_followed(inputs, call.fetcher, ran)`. The new function is
  true when `qr_url` ended `GUARD_BLOCKED` and `inputs.link_follows` is false; or when the fetcher is `qr_link`,
  its result is not `ok`, it gets no retry (not a technical reason with `ran.delay` set), and `inputs.attempts`
  holds a `qr_url` attempt with `GUARD_BLOCKED`.
- `CONFIRMING_FETCHERS` does not change; its comment gains "the XML `qr_link` found on a host nobody approved
  confirms nothing (D254)".
- `_report_blocked_link`'s docstring: "Send the admins the QR link that nothing followed, as plain text (BR-F31,
  D253, D254)". The module docstring gets one sentence on the SUNAT gate of `qr_link`.

Test cases (`uv run pytest -q tests/integration/test_pipeline_fetch.py -k "qr_link or link_notice or perunio"`),
with a flow `fetchers: [qr_url, qr_link, manual]`, a fake `qr_url` that answers `guard_blocked` and a fake
`qr_link`, modelled on `test_perunio_is_not_tried_without_sunat_code_1` and
`test_blocked_qr_link_reaches_each_admin_as_plain_text`:

- `test_qr_link_is_not_tried_without_sunat_code_1`: no SUNAT answer; the fake `qr_link` is never called, the
  `step done` log carries `qr_link_gated`, and BR-F31 goes to the admins after `qr_url`'s block.
- `test_blocked_qr_link_waits_for_qr_link`: SUNAT code 1; after `qr_url`'s job no BR-F31 is queued.
- `test_qr_link_that_finds_the_files_sends_no_link_notice`: `qr_link` answers `ok` with a PDF; the invoice is
  `DELIVERING` and no BR-F31 was queued.
- `test_qr_link_that_finds_nothing_sends_the_link_notice`, parametrized over `not_found` and `no_url`: one BR-F31
  per admin, its text as today.
- `test_qr_link_technical_retry_reports_the_link_only_at_the_end`: the first `technical` queues the retry and no
  notice; the second sends BR-F31.
- `test_qr_link_failure_without_a_blocked_qr_url_sends_no_notice`: a reading with no QR link; `qr_url` and
  `qr_link` answer `no_url`; no BR-F31.
- `test_qr_link_xml_does_not_confirm_the_reading`: a flow that needs the XML; `qr_link` answers `ok` with a PDF
  and an XML; the found notice is the one a mailbox XML gets (modelled on the existing D202 test of a mailbox
  XML), not the confirmed one.
- The Perunio gate tests and the BR-F31 tests of flows without `qr_link` pass unchanged.

## Step 9: proofs and the admins' notices `[worker]`

Files: `src/invoicebot/pipeline/link_learning.py` (new), `src/invoicebot/pipeline/teach.py`,
`tests/integration/test_pipeline_link_learning.py` (new).

- `link_learning.py`, docstring "Count a learned link's proofs, tell the admins and take the owner's veto (BR-S12,
  D254)". It does not import `teach.py`.
  - `RULE_LINK_LEARNED = "BR-S12"`, `MESSAGE_APPROVED = "BR-S12_approved"`, `MESSAGE_FOUND = "BR-S12_found"`,
    `MESSAGE_REJECTED = "BR-S12_rejected"`, `MESSAGE_DECIDED = "BR-S12_decided"`.
  - The veto's button id is `q<ruc>:no`, the whole pattern `q([0-9]{11}):no`. `is_link_press(button_id) -> bool`
    is a full match of it. No other button id starts with `q`.
  - `FoundByLink`, a frozen dataclass: `invoice_id: int`, `ruc_emisor: int`, `razon_social: str | None`,
    `receipt: str`, `link: FollowedLink`.
  - `record_found(conn, profiles, found) -> None`. With `found.link.template` `None`: the `BR-S12_found` notice.
    Otherwise `learned_links.record_proof` with `template.model_dump_json()`: `LEARNED` queues BR-S12, `APPROVED`
    queues `BR-S12_approved`, `OTHER` queues `BR-S12_found`, `NONE` queues nothing. Every notice goes through
    `queue_admin_alert(..., buttons=(veto,), invoice_id=...)` under rule `BR-S12`, with `{host}` from
    `found.link.host`, `{razon_social}` falling back to `UNKNOWN_ISSUER`, and the button titled `BUTTON_REJECT`.
    The caller owns the transaction.
  - `handle_press(conn, msg, owner_profile) -> None`, with `owner_profile: str | None`: a button id that does not
    match the pattern, or a profile that is not the owner, is logged (`"ignored BR-S12 press"`, the profile id
    only) and changes nothing. Otherwise `learned_links.reject`: true answers `BR-S12_rejected`, false
    `BR-S12_decided`, to the pressing profile on the message's channel, under rule `BR-S12`.
- `teach.py`: `NOT_QUESTIONS` gains `RULE_LINK_LEARNED`, and its comment "BR-S12 tells an admin what the bot did by
  itself (D254)". Without it a BR-S12 would become the owner's newest question, and their typed captcha or portal
  link would miss its own.

Test cases (`uv run pytest -q tests/integration/test_pipeline_link_learning.py`), with two admin profiles, one of
them the owner:

- First proof: the row is `worked`; each admin gets the BR-S12 text with the issuer's name, RUC, the invoice id
  and `portal.example.pe`, and one button `q20000000001:no` titled `Rechazar`.
- Another receipt with the same template: the row is `approved`; each admin gets `BR-S12_approved`, with the host
  and the button.
- The same receipt again, under another invoice id: nothing is queued and the row stays `worked`.
- A third receipt on an approved row: nothing is queued.
- A link with no template: each admin gets `BR-S12_found` with the host and the button; no row is written.
- An approved row and a template on another address: `BR-S12_found`; the row does not change.
- No `razon_social`: the text says `este emisor`.
- The owner presses `q20000000001:no`: the row is `rejected` and the owner gets `BR-S12_rejected`.
- The owner presses it for an issuer with no row: a `rejected` row exists and the owner gets `BR-S12_rejected`.
- The other admin presses it: the row stays and nothing is queued.
- The owner presses again: `BR-S12_decided`.
- `q123:no` and `q20000000001:ok` change nothing and queue nothing; `is_link_press` is false for both.
- A BR-S12 queued to the owner after a pending question: `last_question(..., NOT_QUESTIONS)` still returns that
  question (modelled on the BR-F31 case in `tests/integration/test_pipeline_fetch.py`, near
  `test_blocked_qr_link_reaches_each_admin_as_plain_text`).

## Step 10: the fetch step records a proof, and the intake routes the veto `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/pipeline/intake.py`,
`src/invoicebot/pipeline/intake_config.py`, `tests/integration/test_pipeline_link_learning.py`.

- `fetch.py`, `_record_found`: after `_prove_learned_entry`, when `result.link` is not `None`, call `record_found`
  with `inputs.cfg.profiles` and a `FoundByLink` of the job's invoice, `int(inputs.invoice.ruc_emisor)`,
  `reading.value("razon_social")`, the receipt `f"{tipo}-{serie}-{numero}"` of `inputs.invoice` (the number without
  leading zeros) and `result.link`.
- `intake.py`: `IntakeRoles` gets `owner_profile: str | None = None`, documented "the owner's profile, for presses
  only the owner may make (BR-S12); None for a caller without config". Beside the teach branch:
  `if is_link_press(button_id):` call `handle_link_press(conn, msg, roles.owner_profile)` and return `None`
  (`handle_press` imported as `handle_link_press`). The veto does not depend on `gaps.teach_via_chat`.
- `intake_config.py`: the roles are built with `owner_profile=cfg.owner.profile`.

Test cases (`uv run pytest -q tests/integration/test_pipeline_link_learning.py`):

- Through `make_fetch_handler`, with a fake `qr_link` that answers `ok` with a PDF and `link` set, SUNAT code 1:
  the invoice is `DELIVERING`, `learned_links` has the `worked` row with `last_receipt` `01-F001-123`, and BR-S12
  is queued, all in the one job.
- The same with `link` `None` (an approved template served a receipt with no QR): no row changes, nothing queued.
- Through the intake, an inbound press of `q20000000001:no` from the owner sets the row `rejected`, with
  `gaps.teach_via_chat` on and off.
- With `NO_ROLES`, the press changes nothing.

## Step 11: wiring `[worker]`

Files: `src/invoicebot/app.py`, `config/example.yaml`, `tests/unit/test_app_wiring.py`,
`tests/integration/test_app_learned_portals.py`.

- `app.py`: `PoolLearnedLinks`, beside `PoolLearnedPortals` and in its shape: `link_for(ruc_emisor)` opens a
  connection only for the lookup and returns `None` for a RUC that is not digits or has no row. Otherwise it
  returns a `LearnedLink` whose `approved` and `rejected` say whether the row's state is `APPROVED` or `REJECTED`,
  and whose template is the row's JSON validated with `LinkTemplate.model_validate_json` (`None` when the row has
  none). A stored template that no longer validates is logged by its error class and returned as no template.
- `_fetcher_builders`: build one `QrLinkFetcher` and add `QR_LINK_FETCHER: lambda _name, _flow: qr_link` to the
  map. Its `QrLinkDeps`: `http` is `guarded_http`; `opener` is a `BrowserLinkOpener` of `cfg.limits.media.max_bytes`
  whose `helper_command` is `browser_command(shared.prefixes, DEFAULT_LINK_COMMAND)`; `learned` is
  `PoolLearnedLinks(shared.pool)`; `reader` is the builder's `reader`; `known_hosts` is `allowed_hosts(directory)`;
  `store_rucs` is `frozenset(directory.stores)`; `max_bytes` is `cfg.limits.media.max_bytes`; `timeout_s` is
  `cfg.retrieval.portal_timeout_s`.
- `config/example.yaml`: the two flows that list `portal_registry` get `qr_link` right after it, with the comment
  "qr_link (D254): follows a QR link on an unknown host after SUNAT code 1; keep it after portal_registry". If a
  test pins the example's fetcher list, update that list and name the test in the summary.

Test cases (`uv run pytest -q tests/unit/test_app_wiring.py -k "qr_link or perunio"`, then
`uv run pytest -q tests/integration/test_app_learned_portals.py`):

- New `test_qr_link_is_in_a_flows_registry_only_when_the_flow_lists_it`, modelled on
  `test_perunio_is_in_a_flows_registry_only_when_the_flow_lists_it`.
- `PoolLearnedLinks`, beside the three `PoolLearnedPortals` cases: a `worked` row gives its template with
  `approved` and `rejected` false; an `approved` row gives `approved` true; a `rejected` row with no template
  gives `rejected` true and no template; no row, and a RUC that is not digits, give `None`.
- `uv run pytest -q tests/unit -k "example"` still passes.

## Step 12: the documents say what is built `[inline: docs]`

Files: `docs/platform-map.md`, `docs/architecture.md`, `docs/plan-receipt-download.md`, `specs/02-requirements.md`,
`specs/03-design.md`.

- `platform-map.md`, section 1: before "A QR link not followed (BR-F31)", a paragraph "**An unknown QR link
  (D254).**": after SUNAT code 1, `qr_link` opens the link in the sandboxed browser, as read and then with one
  value written another way (6 tries), downloads the files the page lists and keeps the ones that match; what
  worked is saved per issuer and approved by itself after two receipts, and from then on serves that issuer's
  receipts with or without a QR; the admins are told every time and the owner can reject it (BR-S12). The BR-F31
  paragraph: "When nothing followed the link (`qr_url` blocked it and `qr_link` did not run or found nothing)".
  Section 5: remove the bullet "Following an unknown QR link (D254)".
- `architecture.md`: the fetchers box (line 43) reads `qr_url, portal, qr_link, sunat_sol, mail inbox`; the two
  sequence diagrams' `Src` participants (lines 484 and 511) gain `qr_link`.
- `03-design.md`: the example flows that list fetchers (line 330 and its sibling) get `qr_link` after
  `portal_registry`, as `config/example.yaml`.
- `plan-receipt-download.md`: "planned and not built" becomes "built (`docs/plan-qr-link-autolearn.md`)".
- `02-requirements.md`, R-5.2: the default order for flow A reads
  `qr_url, portal_registry, qr_link, email_inbox, perunio, manual`.

Test: `npx prettier --check` on the five files.

## Finish

- Checks: each step's test command, `uv run ruff check src tests scripts migrations`,
  `uv run ruff format --check src tests scripts migrations`, `uv run mypy src`, `uv run lint-imports`. The full
  suite runs in CI only (owner, 2026-12-14).
- Review: full tier (untrusted input, outbound requests, a migration, user-facing texts): `py-code-reviewer` and
  `py-security-auditor`, Opus, high, on the whole diff. Points to put to the auditor: can a QR link make the bot
  reach a host or a file it should not; can one crafted receipt change what happens to another receipt; can a
  page's links or text reach a log, a chat message or a file name; can a template be made to render something the
  code did not build; does the download bound what a hostile server sends.
- `specs/05-open-questions.md`, D254: "specified, built by that plan" becomes "built by that plan".
- Memory: update `qr-link-autolearn-analysis` with what was built and what is left (the open points of
  "Open (2026-12-24)").

### Changed by the finish review (2026-12-24)

The steps above are as they were built. The review changed four points, and D254's row has the rules as they are:

- Step 3: a template is compared with the saved one by its parameters, then by its values kept as read, then by its
  formats. Another value kept as read (a per-receipt token) changes nothing and is reported as not saved. One
  receipt changes an `approved` template only in its formats, and the admins are told; other parameters on the same
  address start again as `worked`.
- Step 7, point 5: a `GUARD_BLOCKED` open no longer ends the fetch. That host is not tried again, the links on other
  hosts are, and the fetch is `GUARD_BLOCKED` only when every link was on such a host.
- Step 11: `qr_link` asks through the guarded client that keeps no cookies (D192's), not the one `qr_url` uses.

CI, the first full run, found two faults of the build: step 5's integration tests are in
`tests/integration/test_browser_link_page.py`, since a unit test file already had the other name; and
`tests/integration/test_gap_resume_flow.py` gives `qr_link` its reason, now that step 12 lists it in the example
flows.

Left open, all Low: no test with two connections for `record_proof` and `reject`; the followed link's XML is parsed
on the event loop; a flow that lists `qr_link` before `qr_url` can lose BR-F31; a QR link that is itself an
unreadable PDF may end `technical`; the link helper gets a writable out directory and a browser context that accepts
downloads, and needs neither; a token link is still learned again when one of its parameters also changes between a
format and a value kept as read.

## After merge (host steps)

1. `git log <live tag>..origin/main`: a deploy must add only this plan's PR. Otherwise tell the owner the list
   first.
2. Deploy; migration `0089` creates `learned_links`.
3. In the live config, add `qr_link` right after `portal_registry` in every flow that lists it, reload, and check
   the journal for a clean reload.
4. Capture #108 was still `FETCHING_DOCS` on 2026-12-24, waiting for the mailbox. If it still is, its next fetch
   job runs `qr_link` by itself, since that fetcher has no attempt in the round. Expected: a `qr_link` attempt
   `ok`, found on the second try; the invoice delivered with its PDF; one `worked` row in `learned_links`; BR-S12
   to the admins with [Rechazar]. If it ended in `MANUAL_REQUIRED`, the owner's [🔄 Reintentar] starts a new round
   with the same result. If the attempt is not `ok`, say so with its reason: the plan's claim does not hold.
5. Ask the owner: to read BR-S12's texts; to send the next receipt of that store when there is one (expected:
   found on the first try, then `BR-S12_approved`); and the open points of "Open (2026-12-24)".
