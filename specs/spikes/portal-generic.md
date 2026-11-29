# Spike: portal-generic live check (9t8, D219)

Date: 2026-11-28. Plan: `docs/plan-mvp-portal-generic.md`, step 14. A scratchpad script ran the bot's own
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

## Deferred

- The end-to-end chat run (teach a URL in Telegram, answer the captcha) needs the owner's Telegram. Not run.
