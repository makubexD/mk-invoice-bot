# Dependency updates not yet applied

Checked 2026-12-14. `pip-audit` and OSV report nothing for the locked set, but neither sees the native code
inside a wheel, so a bundled library can be old while the audit is clean. These are bigger than a patch and no
PyPI advisory requires them; each needs its own change.

| Update                                 | Why it matters                                                                                           | What to check first                            |
| -------------------------------------- | -------------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| playwright 1.64.1 to 1.66.0            | Chromium 156 to 160, which loads external portal pages; 1.65 takes Node and `cross-spawn` security fixes | Portal fetches live, not only in CI            |
| cryptography 50.0.2 to 51.0.1 (major)  | OpenSSL 4.0.3 to 4.1.1; no security note in the changelog                                                | It comes in through `pyjwt[crypto]` and `msal` |
| opencv-python-headless 5.0 to 5.1      | Reads photos; 5.1 bundles FFmpeg 9.0.2 (5.0 has 8.1.1); no security note                                 | OCR and QR reading on real photos              |
| fastapi 0.168, uvicorn 0.57, msal 1.40 | Minor releases, no advisory                                                                              | Changelogs                                     |
| setup-uv v10.4.2 (CI only)             | Minor release, no advisory                                                                               | A green CI run                                 |

Other minor updates with no advisory: cyclonedx-python-lib, filelock 4.6.1, grimp, idna, librt,
platformdirs, pytest-xdist, stevedore. `pyee` 14 to 16 is major and follows the Playwright pin.
