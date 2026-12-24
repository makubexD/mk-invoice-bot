# Accuracy report

Synthetic set (`tests/golden`, from `scripts/accuracy_report.py --set tests/golden --write`); the private set's
numbers come with the live check (`docs/archive/plan-mvp-read-more.md` § "Deferred: live check").

- Date: 2026-11-26
- Set size: 12 pair(s)
- QR rate: 100.0%
- OCR-only required-field rate: 100.0%
- Pass: yes

| field          | right | total |   rate |
| -------------- | ----: | ----: | -----: |
| base           |    10 |    12 |  83.3% |
| fecha_emision  |    12 |    12 | 100.0% |
| igv            |    12 |    12 | 100.0% |
| num_doc_adq    |    12 |    12 | 100.0% |
| numero         |    12 |    12 | 100.0% |
| ruc_emisor     |    12 |    12 | 100.0% |
| serie          |    12 |    12 | 100.0% |
| service_charge |     4 |     4 | 100.0% |
| tipo           |    12 |    12 | 100.0% |
| total          |    12 |    12 | 100.0% |

## Padrón import (S3.4, live host)

`scripts/import_padron.py` on the real `padron_reducido_ruc.zip`, run in the live app container on 2026-11-18
(9d step 9). The container has no `/usr/bin/time`, so peak RSS is the child's `ru_maxrss` from `getrusage`.

- ZIP: 377 MB (one 1.58 GB `.txt` member).
- Rows: 18,535,352 imported, 1 skipped. Wall time 480 s (142 s CPU in Python).
- Peak RSS before the fix (9d step 9): **598 MB. Misses the < 50 MB target.** The ZIP is read line by line, so the likely cause is the async
  `COPY`: psycopg 3.3's `AsyncLibpqWriter` hands rows to libpq without waiting for a flush, and libpq's output
  buffer grows while Postgres falls behind (unverified). The S3.4 test only covers a mini-ZIP, so it does not
  catch this.
- Peak disk: +3.0 GB on the host filesystem (the ZIP copied into the data volume, the 2.06 GB `padron` table with
  its index, and WAL), +2.9 GB once the import ends, before the ZIP is deleted.

After the fix (9d steps 10 and 11): one `COPY` per 10,000 rows. Rerun on 2026-11-18 on the host against the dev
database, with `/usr/bin/time -v uv run python scripts/import_padron.py`:

- Rows: 18,535,352 imported, 1 skipped. Wall time 8:00.
- Peak RSS: **64 MB**, flat for the whole run. The same script's imports and `load_config` alone peak at 53 MB (bare
  `python` 28 MB), so the import itself adds about 11 MB. The < 50 MB target is below what the process needs before
  it reads a row; the import's own memory meets it.

## Private set, baseline 2026-12

`scripts/accuracy_report.py` on the private set (D54: kept outside the repo), with its padrón file and both own RUCs,
run on 2026-12-23 in the live app image with no network. Keep the set for later runs.

- Set size: 9 photos, all read (no helper failure)
- QR rate: 87.5% (8 with a QR)
- OCR-only required-field rate: 83.3% (1 without a QR, so one field is the whole gap)
- Revisa: right-but-doubtful 12, `wrong_but_sure` 1, largest 4
- Pass: no
- Time: 74 s for the set, container start included, about 8 s per case

| field          | right | total | rate   |
| -------------- | ----- | ----- | ------ |
| base           | 8     | 9     | 88.9%  |
| discounts      | 2     | 2     | 100.0% |
| fecha_emision  | 8     | 9     | 88.9%  |
| icbper         | 1     | 1     | 100.0% |
| igv            | 9     | 9     | 100.0% |
| num_doc_adq    | 9     | 9     | 100.0% |
| numero         | 8     | 9     | 88.9%  |
| razon_social   | 9     | 9     | 100.0% |
| ruc_emisor     | 9     | 9     | 100.0% |
| serie          | 8     | 9     | 88.9%  |
| service_charge | 4     | 5     | 80.0%  |
| tipo           | 9     | 9     | 100.0% |
| total          | 9     | 9     | 100.0% |

The `wrong_but_sure` field is a `service_charge`.

On the live host, read-only, the same day:

- Extract step, from the journal (2026-11-20 to 2026-12-23, every attempt): 105 runs, median 4.4 s, largest 18.1 s;
  the 97 that ran OCR, median 4.6 s.
- Replies counted in the outbox (kept rows only): BR-E01 5, BR-R03 4, BR-R04 1; none of the other rules asked for.
- Invoices by state (10, created from 2026-11-30): BATCHED 1, CANCELLED 4, DONE 2, FETCHING_DOCS 1,
  MANUAL_REQUIRED 2.
- Fetch attempts (ok / failed): `email_inbox` 0 / 19, `portal_registry` 2 / 6, `qr_url` 0 / 8.

## Amount residuals on correct receipts, 2026-12-23

Run for D246, before amounts were confirmed only to the cent (`docs/plan-receipt-reading-2.md`, step 2). Residuals of
`total - (base + IGV + charges - discounts)` (sum) and of `IGV - base × rate` at the closest configured rate, the
product rounded to the cent (IGV). Counts only.

| Source                                                | Cases | Sum: 0 | Sum: 0.01-0.05 | Sum: above | IGV: 0 | IGV: 0.01-0.05 | IGV: above |
| ----------------------------------------------------- | ----: | -----: | -------------: | ---------: | -----: | -------------: | ---------: |
| Private XMLs at hand (samples and live data)          |    11 |     11 |              0 |          0 |     10 |              1 |          0 |
| Stored readings with base, IGV and total all from XML |     2 |      2 |              0 |          0 |      2 |              0 |          0 |

The two sources overlap, so they are not added up. 3 duplicate XML files and 8 readings with an amount from another
source were left out. SUNAT's published sample XMLs and test fixtures were not counted. The sample is small. The IGV
tolerance stays at 0.05.

## QR rescue, 2026-12-23

Receipt reading phase 3 (D247), in the app image with no network. Counts and times only.

- The failed live receipt, at the helper's size cap: decoded by the rescue, 893 ms for the whole QR search.
- 30 perturbed copies of it (small turn, scale, brightness, noise, JPEG), with the 2 s rescue cap:

| Direct | Rescued | Failed | Wrong text | Median ms | Worst ms |
| -----: | ------: | -----: | ---------: | --------: | -------: |
|      0 |      19 |     11 |          0 |       765 |     2305 |

Every failed copy ended as `checksum_failed`. The receipt's code is version 13. These counts were run again after
the review fixes and did not change.

Synthetic codes of a plain SUNAT payload (versions 4 and 5), 60 per level, bent by a seeded crease at 5 px per module:

| Level | Direct | Rescued | Failed | Wrong text |
| ----- | -----: | ------: | -----: | ---------: |
| M     |     10 |       9 |     41 |          0 |
| Q     |     10 |      11 |     39 |          0 |

- Accuracy run before and after this phase (the private set, 9 photos, and the golden set, 12 pairs): the same lines.
  No field rate fell. Private set `wrong_but_sure` stays 1, as at the baseline. Its right-but-doubtful count is 13
  against the baseline's 12, before this phase as well as after.

2026-12-24, the rescue from any variant (D252). The photo of the live cases #104 to #106, shrunk to the 2000 px size
cap, and 30 perturbed copies of it (seed 7: small turn, scale, brightness, noise, JPEG), read by `read_invoice_qr`
with the 2 s rescue cap. Run on the dev machine, outside the image, with OpenCV on one thread as in the helper, once
with the code of `main` and once with this change, on the same pixels. The times are for the whole QR search.

| Code        | Direct | Rescued | Failed | Wrong text | Median ms | Worst ms |
| ----------- | -----: | ------: | -----: | ---------: | --------: | -------: |
| `main`      |      0 |      17 |     13 |          0 |       742 |     1813 |
| This change |      0 |      28 |      2 |          0 |       750 |     2487 |

None of the 17 was lost. Every failed copy ended as `checksum_failed`. A text counts as wrong when it differs from the
one read on the photo at full size. The photo itself at the cap: `checksum_failed` in 471 ms on `main`, rescued in
752 ms with this change.

Synthetic codes bent by the tests' seeded crease, 22 seeds each (0 to 21), the crease and blur scaled with the module
size: how many the rescue read, and the median time of those reads. The rest of the 22 were read directly or failed.

| Version | Module px | `main` rescued | `main` ms | This change rescued | This change ms |
| ------: | --------: | -------------: | --------: | ------------------: | -------------: |
|       5 |         5 |              5 |       433 |                   6 |            372 |
|       5 |         7 |              5 |      1315 |                   5 |            973 |
|       5 |         8 |              5 |      1483 |                   5 |           1000 |
|       5 |        10 |              4 |      1530 |                   4 |            998 |
|       8 |         5 |              4 |       808 |                   4 |           1106 |
|       8 |         8 |              5 |       804 |                   5 |           1006 |
|      11 |         5 |              7 |       202 |                   8 |            205 |
|      11 |         8 |              7 |       242 |                   8 |            251 |
|      15 |         5 |              8 |       493 |                   8 |            940 |
|      15 |         7 |              8 |       569 |                   8 |           1004 |

No code `main` reads is lost. Versions 8 and 15 are read later than on `main`: the typical versions of three
positions are tried before them.

## Flow from what is read, 2026-12-23

- The failed live receipt, run with the live config: no question. Its buyer comes from the rescued QR and is exactly
  the owner's, so BR-R01 decides and it goes to flow A (D248).
- The `tipo` is still flagged `inferred`; no refusal hangs on it, so it is not asked.

## Private set, tilted views (D249), 2026-12-23

The same 9 photos, with the padrón file, both own RUCs and the DNI, in throwaway containers of the live app image with
no network: the image's own code against the same image with the phase 5 `src/` mounted. One run each.

| measure                | before | with the tilted views |
| ---------------------- | ------ | --------------------- |
| `serie` right          | 8/9    | 9/9                   |
| `numero` right         | 8/9    | 9/9                   |
| QR rate                | 87.5%  | 100.0%                |
| OCR-only required rate | 83.3%  | 83.3%                 |
| right-but-doubtful     | 13     | 14                    |
| wrong-but-sure         | 1      | 1 (`service_charge`)  |

No other per-field rate changed. The new doubtful fields are `serie` and `numero` on the photo that now reads them,
where `tipo` is no longer doubtful. Still not right: `fecha_emision` on one photo (missing), `base` on one, and
`service_charge` on one.

The "before" column is this run's own, on the build then live, so it is not compared with the baseline above.

The views are read only while a required field is missing, and only fill missing required fields. Two photos pay for
them: +1.1 and +2.0 s on one run each with the machine idle (slowest read 16.4 s before, 16.1 s after, on a photo that
never reaches them). On 6 altered copies of the gaining photo (turned, scaled, JPEG 60, brighter), read with the local
Tesseract and an earlier version of the views, the tilt changed neither `serie` nor `numero`. The phase stays open
until the kept live set is measured.
