"""The PDF unlock helper: removes a bank statement's password in its own process (E-D037)."""

#: Characters of text one PDF may give. The helper refuses more, since the caller scans the text outside the
#: helper's limits, and the client sizes the answer it accepts from it (R-9.1).
MAX_TEXT_CHARS = 1_000_000
