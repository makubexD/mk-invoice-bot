# Plan: a monthly service line is proposed with one tap (E-D883)

Brief 1229-1925, owner's go 2026-12-29. Built in one change; every step below is done.

Qualifying shape: the line's first token is letters then at least six digits that are not all zeros, matched whole
and casefolded, and an earlier line of the same direction was answered "Otro" with a typed name. Never: a generic
transfer text (no digits), an all-zero code, a code whose digits change (the tax line). A card merchant text is not
built: no real text to match yet.

## Step 1: payee code and proposal `[inline: worker unavailable]`

`unknown.payee_code`, `payee_name`, `remembered` prefers it, `question(proposed=)`, GA-719 and GA-720, spec rows
E-D883. Tests: `tests/unit/test_expenses_unknown_lines.py`, `tests/integration/test_expenses_unknown.py`,
`tests/integration/test_expenses_unknown_answers.py`.
