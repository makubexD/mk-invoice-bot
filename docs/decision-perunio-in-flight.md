# Decision D268: a Perunio call in flight, and "this round"

Source: the two Low rows "found in the review of #858" in `docs/security-notes.md` (R-S5). Decided by the session,
analysed first, no owner question (their standing rule); the owner is told afterwards.

## Case A: a press, an edit or /reprocesar commits while a Perunio call is still running

The old job holds no transaction during the call. The press commits a new round and a new fetch job. The new job's
chain drops Perunio only when an attempt of Perunio already ended `missing_docs` (`without_unconfirmed_perunio`); the
old call has not recorded one yet, so Perunio stays in the new chain and a second paid call can start.

| Option                                   | Cost                                                                                                                                                                                                           |
| ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| (a) in-flight marker in `flow_data_json` | one tiny write before the call and one clear after; no connection held across the outbound call                                                                                                                |
| (b) advisory lock held across the call   | a pooled connection held for the whole Perunio call, on a 2 GB host with a small pool; store functions never own the transaction (the project's rule), so the lock would live in `pipeline/` against that rule |

**Pick (a).** No reason found against it. Shape:

- Key `perunio_inflight` = `{"job": <job id>, "until": <epoch seconds>}`, written in its own short transaction
  just before a Perunio call. That transaction takes the invoice lock and checks `is_superseded`: a job superseded
  before the marker is written does not call (so a press either commits before the marker, and the old job stops, or
  after it, and the new round sees the marker).
- The new round drops Perunio from its chain while a marker of another job is set and not past `until` (10 minutes
  after it was written, longer than the fetcher's own limit). A marker of the job itself is ignored, so a retried job is
  not blocked by its own crashed call.
- Cleared in the commit transaction of the call (by the same job only), in the superseded branch too. A call that
  raises or fails to commit clears it best effort, else `until` does.
- Effect on the new round: it runs without Perunio, so the sender sees the result without it (and its BR-F07 has no press; the next one has); when the old call ends
  `missing_docs`, the lost-try path records it and the unconfirmed press is offered (R-S5). A chosen press made in the
  window runs an empty chain and ends as "not found"; accepted, the window is the length of one call.

## Case B: "this round" compares `at` with `fetch_round_at`

Both are transaction-start `now()` values, so a write that began before a round and committed after it is read as
inside the new round (and the reverse). The effect is one round more or less keeping Perunio in its chain, never a
missed attempt. The in-flight marker of case A needs no round id (it holds a job id), so a counter would be a change
of its own, past the bound set for it. **Accepted**, no change; the security-notes row says "accepted, see D268".
