# Load, limits and failure behavior of the live path

Measured 2026-12-09 on the dev machine (Postgres in a container, pool of 5, fake WhatsApp channel, fake Drive and
media), through the real intake and the ERP front door. Numbers are one run; they show shape, not a benchmark.

| Case                                                               | Result                                                                                                                                                                                                                                                                                                                                               |
| ------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 50 text messages, one sender, one after another                    | 0.8 s in all, about 17 ms each; 50 answers                                                                                                                                                                                                                                                                                                           |
| 50 text messages, one sender, all at once                          | 1.0 s; none lost, no pool timeout (pool of 5)                                                                                                                                                                                                                                                                                                        |
| 50 photos, one sender, all at once (cap 10 in the test, BR-S01)    | 0.7 s; exactly 10 invoices and 10 jobs, 10 "recibido" (BR-S09) and 40 BR-S01 answers                                                                                                                                                                                                                                                                 |
| 2 senders, 1 MB PDF each, at once                                  | 0.02 s; each got its "recibido" and its own job                                                                                                                                                                                                                                                                                                      |
| 20 MB PDF                                                          | Intake answers "recibido" at once (0.05 s) because the size is not in the payload; the download is capped while it streams (`channels/media_limits.py`, with `limits.media.max_bytes.pdf`: 10 MB in the example config) and the person gets BR-E07, tested in `test_whatsapp_media.py` and `test_telegram_media.py`. No 20 MB body is held in memory |
| Database connection killed (`pg_terminate_backend`) under the pool | The next query on the pool succeeded in 1 ms: the pool drops the broken connection                                                                                                                                                                                                                                                                   |
| Drive call failing                                                 | The receipts approval answers RC-031 ("No pude guardarlo en la carpeta. Inténtalo en un momento.") and leave the work pending; covered by the `fail("put_file")` tests                                                                                                                                                                               |

## What changed

One regression test: `test_a_burst_of_photos_at_once_queues_no_more_than_the_cap` (`tests/integration/test_intake.py`)
proves the per-sender cap holds when 50 photos arrive concurrently on separate connections (the profile lock does its
job). No defect was found, so no code changed.

## Not measured, and why

- **A restart of Postgres itself.** The dev database is shared with other test runs; killing its connections (above)
  is the safe proxy. A restart in the live stack is part of `deploy.sh`'s health check and rollback.
- **A slow (not failing) Drive or Gmail call.** The fakes cannot be slow and the real clients carry their timeouts
  (`google.timeout_s`, 30 s in the example config; WhatsApp and Telegram `REQUEST_TIMEOUT_SECONDS`). A real slow call
  needs the live run.

## Open

- A burst gets one BR-S01 answer per refused message (40 for 50 photos). It follows BR-S01 as written, but the person
  receives a wall of identical messages. Suggested: answer once per minute per sender; a spec change, so left to the
  owner.
