---
paths:
  - "**/pyproject.toml"
---

# Packaging (Python)

## Audit the Locked Set

Run `pip-audit` against the locked dependency set before a release or a deploy; it checks the
resolved environment against the PyPA advisory database:

```bash
uv export --format requirements-txt | pip-audit -r -
```

See `py-audit-deps` for the full dependency audit.

## Published Packages Only

The rest of this rule applies only to a project that is built and published as a package: its
`pyproject.toml` has a `[build-system]` table and a release uploads it to an index. An application
that is deployed as a container, a service or a script needs none of it: never add a build backend,
a `py.typed` marker or a publish step to one.

- **Build backend.** Declare a PEP 517 backend in `[build-system]` (`hatchling`, `setuptools`, or
  `poetry-core` when the project already uses Poetry); never rely on an implicit `setup.py` build.
- **One version source.** Read the version from one place (`__version__`, or git tags through
  `hatch-vcs` / `setuptools-scm`); a hand-kept `version =` in `pyproject.toml` drifts from the tag.
- **sdist and wheel.** Build both (`uv build` or `python -m build`) and check that the sdist holds
  everything needed to build from source.
- **Publishing.** Prefer PyPI Trusted Publishing (OIDC) over a stored token; otherwise use a
  project-scoped API token kept as a CI secret, never a personal password. Publish to TestPyPI first
  for a new package or a change to packaging.
- **`py.typed`.** A package that ships type hints includes an empty `py.typed` marker and declares
  it as package data, or type checkers treat the installed package as untyped.

See `py-release` (python-library pack) for the release workflow.
