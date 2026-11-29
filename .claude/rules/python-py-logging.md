---
paths:
  - "**/*.py"
---

# Logging (Python)

## Logging

- No `INFO` or above per item inside a loop; per-item detail is `DEBUG` or nothing.
- `print` (or `click.echo`/`rich`) only for output the CLI user is meant to read.
- No PII in messages or `extra` (watch request objects and whole user records).
