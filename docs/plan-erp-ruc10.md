# Plan: keep a natural person's RUC out of gap issues

Owner approved 2026-12-07. A RUC that starts with `10` is `10` + the person's DNI + a check digit, so it
must never appear in a gap issue, for a buyer or an issuer. Records D235, amending D120 and D233.

- Only what leaves for GitHub changes. Fingerprints, subjects and admin alerts on the host keep the RUC.
- Rendering hides it, so rows queued before the deploy are covered too.
- A buyer with such a RUC joins the shared `unrouted:persona` gap, like a DNI (D233).
- An issuer's hidden marker is not unique, so `create_issue` skips the marker search for it. A crash
  between the POST and the stored URL can then open a second issue. Accepted: no migration, no new secret.

## Step 1: spec wording `[inline: spec wording]`

Files: `specs/02-requirements.md` (R-11.12), `specs/06-business-rules.md` (§3 privacy list),
`specs/05-open-questions.md` (D235).

Test: `plan-next --check docs/plan-erp-ruc10.md`

## Step 2: hide the RUC in everything rendered `[inline: no mk-exec in this task]`

Files: new `src/invoicebot/gaps/privacy.py`, `src/invoicebot/github/issue_text.py`,
`src/invoicebot/github/probe_text.py`, and their unit tests.

`privacy.py` holds `PERSON_MARKER = "persona"` and `hide_person_rucs(text)`, which replaces every run of
exactly 11 digits starting with `10`. `render_issue` (title and body), `issue_marker`,
`render_hint_comment` and `render_probe` pass their result through it.

Cases:

- an issuer `10…` RUC: title `RUC persona`, body and marker without the digits;
- a queued `unrouted:10…` row: no digits in title or marker;
- a learned portal key `learned-10…` and a portal URL holding the RUC: hidden in issue, comment and probe;
- a `20…` RUC and a longer digit run that holds `10…`: unchanged.

Test: `uv run pytest -q tests/unit/test_github_issue_text.py tests/unit/test_github_probe_text.py`

## Step 3: no shared-marker reuse, and the buyer joins `persona` `[inline: no mk-exec in this task]`

Files: `src/invoicebot/github/transport.py`, `src/invoicebot/pipeline/route.py`,
`tests/unit/test_github_transport.py`, `tests/integration/test_pipeline_route.py`.

Cases:

- `create_issue` for a `10…` issuer posts a new issue without listing issues, even if another person's
  issue holds the same hidden marker; the hook still gets the real fingerprint;
- a `20…` issuer still reuses the issue holding its marker;
- a `10…` buyer raises `unrouted:persona`; its stored subject still names the RUC.

Test: `uv run pytest -q tests/unit/test_github_transport.py tests/integration/test_pipeline_route.py`
