# Plan: housekeeping must not delete a WhatsApp download folder

A WhatsApp media id is all digits, and `channels/whatsapp/media.py` names the download folder
`data/tmp/<media_id>`. Daily housekeeping reads every all-digit name there as an invoice id. No invoice has that id,
so it removes the folder, even while the photo is still being processed. If the number matches a real invoice, the
folder is treated as that invoice's own.

The fix names the folder as Telegram already does: `<media_id>-<32 hex>`. Housekeeping leaves any other name alone.

## Step 1: give each WhatsApp download its own folder `[inline: four small edits, no worker by owner rule]`

Files: `src/invoicebot/channels/whatsapp/media.py`, `tests/unit/test_whatsapp_media.py`,
`tests/integration/test_ops_housekeeping.py`, `specs/05-open-questions.md`. Added by the review:
`tests/integration/test_pipeline_handlers.py` (asserted the old folder name).

- `download_media`: `directory = dest_root / f"{media_id}-{uuid.uuid4().hex}"`. The docstring says the item goes
  into its own directory under `dest_root`.
- Unit tests, with an all-digit media id:
  - the folder name is the media id, a dash and 32 hex characters, so it is not all digits;
  - two downloads of the same media id land in different folders, and both files exist.
- `test_housekeep_skips_a_name_that_is_not_an_invoice_id`: add a `<digits>-<32 hex>` folder; it survives.
- Add D234 to `specs/05-open-questions.md` with the cause, the fix and the follow-up below.

Test: `uv run pytest -q -n 4 tests/unit/test_whatsapp_media.py tests/integration/test_ops_housekeeping.py`

## Not in this plan

- Housekeeping does not clean media download folders of either channel: Telegram's names were never invoice ids, and
  WhatsApp's no longer look like one. Delivery removes the files but leaves the empty folder, and a cancelled
  invoice's photo stays until `forget` or `reset`. A retention rule for these folders is a separate change.
- Folders already on the host under the old all-digit names. WhatsApp is off in the live config.
