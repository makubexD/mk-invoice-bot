# Spike: portal-generic live check (9t8, D219)

Date: 2026-11-28. Plan: `docs/archive/plan-mvp-portal-generic.md`, step 14. A scratchpad script ran the bot's own
`PortalProber` (the probe helper, `python -m invoicebot.fetchers.browser.probe`) on each site's URL, then
`draft_portal` on the report, with the invoice values read from the owner's private samples (never printed, never
committed). The probe does not read `config/portals/`, so no portal file was in its view. No chat was involved.

| Site                                   | Sample          | Outcome                                 | `draft_portal` |
| -------------------------------------- | --------------- | --------------------------------------- | -------------- |
| La Leña (`facturactiva-la-lena`)       | Oct 2026 ticket | `unmatched_field` at «Tipo comprobante» | `None`         |
| apisunat (`apisunat.com/buscar`)       | sample A (D218) | `unmatched_field` at «buscar doc type»  | `None`         |
| lalucha (`comprobantes.ddns.net`, D76) | Apr 2026 ticket | `guard_blocked`                         | `None`         |

## Findings

- **La Leña:** the probe sees five fields (`Tipo comprobante` as a `pick`, then `Serie`, `Correlativo`, `Fecha`,
  `Monto Total`) but no pick option matches the tipo, the same stop as in 9t3. The `pick` support this phase added
  (step on `FieldKind.pick`) does not yet handle this site's control. No entry to compare with the hand-written file.
- **apisunat:** the probe sees the issuer RUC, two unlabeled picks (tipo and buyer document type), serie, a número
  field labelled by its placeholder (`00000000`) and the buyer document number. It stops at the buyer-type pick
  («buscar doc type»), so the buyer-type mapping by SUNAT code does not match this site's options yet. No entry.
- **lalucha:** the site is plain http. Only its hand-written file may allow that (`allow_http`, D76); a taught link
  must be https (R-11.4) and the probe's guard blocks the navigation. So a lalucha entry can never be learned from a
  taught link, by design, and the captcha selector comparison could not run. Its hand-written file stays the way in.
- **Not covered by these tests:** the unit and integration tests pass with synthetic pages; the real pick controls
  differ from them. The fix needs a look at each site's live DOM (the option list markup and labels) before changing
  `probe_fill`.

## After step 15 (same day)

Root causes, found on the live DOM with read-only scripts (dropdowns opened, nothing typed or sent):

- **rc-select options.** Both sites use rc-select (Ant Design; apisunat with the `light-` prefix). Its
  `[role=option]` elements are a hidden accessibility list of two or three options at a time whose text is the
  option _value_ (`01`, `03`); the label is in `aria-label`. ArrowDown moves the input's `aria-activedescendant`
  through every option. The visible items carry no role but `title="<label>"`. The page-wide `role=option` read also
  mixed apisunat's two dropdowns.
- **Unlabelled dropdowns.** apisunat's two dropdowns have no label; their placeholder («Tipo de documento», «RUC /
  DNI / Otros») sits beside the input. The buyer-type id (`buscar_adquirente_tipo_id`) has the buyer word, its
  placeholder the document words, so neither matched alone.
- **Zipped XML.** The probe saved apisunat's XML zip as is (D218); the XML check failed and ended `not_found`.
- **Unnamed download links.** apisunat's links have no id or name, so the drafted entry had no download selectors and
  its fetch was `technical`.

Fixed in step 15: picks read the combobox by `aria-activedescendant` and click the visible item by `title`; options
are scoped to the control's `aria-controls` listbox; an unlabelled combobox takes its shown text as label; the buyer
match reads label and name together; the probe unzips XML as the fetch does; a download control without id or name is
named `a:has-text('<text>')`.

| Site     | Probe                                   | Learned entry through `PortalFetcher`          |
| -------- | --------------------------------------- | ---------------------------------------------- |
| apisunat | `ok`, PDF and XML, matched to sample A  | `ok`, PDF and XML                              |
| La Leña  | fills (calendar learned), `no_download` | `technical`: guard blocks the sibling API host |
| lalucha  | `guard_blocked` (plain http, by design) | n/a                                            |

La Leña's `#fecha` is `readonly`: typing into it times out. Its hand-written file steps an Ant calendar
(`calendar: {cell, prev}`). The probe needs to learn that calendar (step 16).

Step 16 (2026-11-28): a read-only `fecha` is now filled by its calendar. The probe clicks it, checks for a visible
`td[title]` holding an ISO date and one `[class*='-picker-header-prev-btn']`, and learns
`calendar: {cell: "td[title='{fecha:%Y-%m-%d}'] >> visible=true", prev: "[class*='-picker-header-prev-btn'] >> visible=true"}`.
Rerun on La Leña: all five fields plan and fill (the date is the invoice's), the drafted `#fecha` is that
`CalendarField`, and the probe still ends `no_download`. The cause is not the form: the page fetches the result from
`api.terceros.facturactiva.com`, a sibling of the taught host `comprobantes.facturactiva.com`, and the probe's guard
lets through only the taught host and its subdomains (D193), so it aborts that call (GET and POST). Without the guard
the same fill shows `Descargar PDF` and `Descargar XML`. The learned entry's fetch is `technical`, as it has no
download selectors. Learning La Leña needs a decision on the guard (for example, allow the taught host's parent
domain); it is not changed here.

## 9t12 rerun (D221)

Date: 2026-11-29. Plan: `docs/plan-mvp-portal-guard.md`, step 5. The same scratchpad flow as 9t8 (the bot's
`PortalProber` on the site's URL, then `draft_portal`, then `PortalFetcher` with only the drafted entry, served as a
learned portal), on the same Oct 2026 La Leña ticket. The guard now allows the taught host's site under the Public
Suffix List (D221), so `api.terceros.facturactiva.com` is let through.

| Step                           | Result                                                    |
| ------------------------------ | --------------------------------------------------------- |
| Probe                          | `ok`, PDF and XML (the XML passed the probe's match)      |
| Result page                    | shows `Descargar PDF` and `Descargar XML`                 |
| `draft_portal`                 | an active `generic_form` entry with both download buttons |
| `PortalFetcher`, drafted entry | `ok`, two files                                           |

Drafted entry against `config/portals/facturactiva-la-lena.yaml` (the hand-written file stays as it is):

- **Same:** the five field ids, `{serie}`, `{numero}`, `{total:.2f}`, `tipo_labels`, `captcha: none`, the submit
  button and both download selectors.
- **Pick option:** drafted `[class*='-item-option'][title='{tipo_label}'] >> visible=true`, hand-written
  `.ant-select-item-option[title='{tipo_label}']`. The drafted one is prefix-free (it also fits `light-` sites).
- **Calendar:** drafted `td[title='{fecha:%Y-%m-%d}'] >> visible=true` and
  `[class*='-picker-header-prev-btn'] >> visible=true`; hand-written scopes both to `.ant-picker-dropdown`.
- **Not found:** drafted is the generic text match `text=/no se encontr|no existe|no hay registros|no encontramos/i`;
  hand-written is the site's toast, `.ant-message-notice:has-text('No se encontró')`.
- **Retry schedule:** drafted `1h, 6h, 1d, 3d`, hand-written `1h, 6h, 24h, 72h`: the same delays.
- **Only drafted:** `allow_http: false`, an empty `doc_adq_labels` and the learned-entry note.

## Deferred

- The end-to-end chat run (teach a URL in Telegram, answer the captcha) needs the owner's Telegram. Not run.
