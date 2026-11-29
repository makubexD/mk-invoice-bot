# Plan: MVP phase 9t12 · portal-guard

Roadmap: `docs/plan-mvp.md`, new row 9t12 (D221). Branch `feat/portal-guard`, from `main`. One live run (step 5) against
La Leña's public consult page, the same run 9t8 made; no Telegram step.

9t8 left La Leña at `no_download` (`specs/spikes/portal-generic.md`): its page fetches the result from
`api.terceros.facturactiva.com`, a sibling of the taught `comprobantes.facturactiva.com`, and the probe's guard
(`fetchers/browser/probe_form.is_approved_host`, used by `probe_fill._guard`, the landing links and the page host check)
lets through only the taught host and its subdomains (D193). The same check also accepts any subdomain of a taught host
that is itself shared: a taught `azurewebsites.net` would let every Azure site through.

Owner, 2026-11-28 ("go" on the proposed order): widen the guard to the taught host's registrable domain, rejecting
public suffixes. The registrable domain comes from the Public Suffix List with its private section, so `tienda.com.pe`,
`portal.azurewebsites.net` and `user.github.io` stay their own sites. A hand list would miss shared hosts, so the list
comes from a vetted package.

Not in this phase: the "streamed download cap" leftover from 9t10/9t8. `session.limit_resources` already sets
`RLIMIT_FSIZE` to the largest file cap before Chromium starts, and Chromium inherits it, so no download can be written
past that size; the per-kind check after `save_as` stays as it is.

## Decision (D221, to add in step 1)

**The probe's guard allows the taught host's site** (portal-guard plan, 9t12, owner 2026-11-28; amends D193). A host
passes the guard when it is the taught host, or when the taught host has a registrable domain under the Public Suffix
List (private section included) and the host is that domain or one of its subdomains. A taught host that is an IP
address or itself a public suffix passes only itself. The list is the `publicsuffixlist` package's bundled copy; it is
never fetched at run time.

## Step 1: D221, spec rows and roadmap row `[inline: spec text]`

Files: `specs/05-open-questions.md`, `docs/plan-mvp.md`.

- `specs/05-open-questions.md`: a D221 row after D220 with the decision above; "(amended by D221)" after D193's title;
  in D193's **What it may do**, "on that host or its subdomains" becomes "on that host's site (D221)".
- `docs/plan-mvp.md`: a 9t12 row after 9t11: `portal-guard` (owner 2026-11-28; plan: `docs/plan-mvp-portal-guard.md`,
  D221), outcome "the probe's guard allows the taught host's registrable domain (Public Suffix List, private section
  included), so a portal that answers from a sibling host such as La Leña's can be learned; a shared or suffix host
  passes only itself", in the 9t11 row's column layout.

Test: `git diff --stat` shows only these two files, and `grep -c D221 specs/05-open-questions.md` is at least 1.

## Step 2: add `publicsuffixlist` `[inline: vets a new dependency with py-add-package]`

Files: `pyproject.toml`, `uv.lock`.

- Run the `py-add-package` skill for `publicsuffixlist` (runtime dependency, pinned `==` like the other parser
  dependencies). It must have no open CVE, a release within the last year, a permissive license and type hints (or a
  stub-free mypy run). If vetting fails, stop the plan and report: the fallback (another package, or a vendored list) is
  an owner decision.
- Confirm offline use:
  `uv run python -c "from publicsuffixlist import PublicSuffixList as P; p=P(); print(p.privatesuffix('api.terceros.facturactiva.com'), p.privatesuffix('com.pe'), p.privatesuffix('portal.azurewebsites.net'))"`
  prints `facturactiva.com None portal.azurewebsites.net` with the network off for the process (`unshare -rn` if
  available, else check the package reads only its bundled file).

Test: `uv run python -c "import publicsuffixlist"` and `uv run mypy src`.

## Step 3: the site check `[worker]`

Files: `src/invoicebot/fetchers/browser/probe_form.py`, `src/invoicebot/fetchers/browser/probe_fill.py`,
`tests/integration/test_browser_probe_form.py`.

- `probe_form.is_approved_host(host, approved_host)` keeps its signature. New rule, in order:
  1. `host == approved_host` → True.
  2. `approved_host` is an IP literal (`ipaddress.ip_address` parses it) → False.
  3. `site = _suffix_list().privatesuffix(approved_host)`; `None` (the taught host is a public suffix) → False.
  4. True when `host == site` or `host.endswith(f".{site}")`, else False.
- `_suffix_list()` is a private function decorated with `functools.cache` returning `PublicSuffixList()` (the bundled
  list; the default keeps the private section). No module-level instance.
- Docstrings: `is_approved_host` says "the taught host's site: its registrable domain under the Public Suffix List
  (D193, D221)"; `probe_fill._guard`'s first line says "a host outside the approved host's site (D193, D221)".
- Tests: replace the existing host-check cases, if any, with one parametrized
  `test_is_approved_host_allows_only_the_taught_hosts_site` (docstring `D193, D221:`), `(host, approved, expected)`:
  - `comprobantes.facturactiva.com`, `comprobantes.facturactiva.com` → True
  - `api.terceros.facturactiva.com`, `comprobantes.facturactiva.com` → True
  - `facturactiva.com`, `comprobantes.facturactiva.com` → True
  - `evil-facturactiva.com`, `comprobantes.facturactiva.com` → False
  - `facturactiva.com.evil.pe`, `comprobantes.facturactiva.com` → False
  - `otra.com.pe`, `tienda.com.pe` → False
  - `pagos.tienda.com.pe`, `tienda.com.pe` → True
  - `other.azurewebsites.net`, `portal.azurewebsites.net` → False
  - `api.portal.azurewebsites.net`, `portal.azurewebsites.net` → True
  - `anything.com.pe`, `com.pe` → False
  - `com.pe`, `com.pe` → True
  - `10.0.0.2`, `10.0.0.1` → False
  - `10.0.0.1`, `10.0.0.1` → True
  - `someone.github.io`, `me.github.io` → False

Test: `uv run pytest -q tests/integration/test_browser_probe_form.py tests/integration/test_browser_probe_fill.py`

## Step 4: the guard lets a sibling through end to end `[worker]`

Files: `tests/integration/test_browser_probe_fill.py`.

Call `_guard` directly (docstrings `D193, D221:`), with the smallest fake `Route`/`WebSocketRoute` the handler
needs (an object with `request.url`, `request.method`, `fallback()`, `abort()`; `url`, `connect_to_server()`,
`close()`), capturing the handlers passed to `page.context.route` and `route_web_socket` on a fake page. The tests
go in the integration file because a unit file of the same basename clashes at collection; they need no browser.

- with the approved host `comprobantes.facturactiva.com`, a request to `https://api.terceros.facturactiva.com/x` falls
  back (is let through) and `blocked` stays empty;
- a request to `https://evil-facturactiva.com/x` is aborted and `blocked` gets its method;
- a WebSocket to `wss://api.terceros.facturactiva.com/s` connects; one to `wss://other.example/s` closes and `blocked`
  gets the WebSocket marker.

Test: `uv run pytest -q tests/integration/test_browser_probe_fill.py`

## Step 5: La Leña live run `[inline: live run against a public portal]`

Files: `specs/spikes/portal-generic.md`.

- Build the helper image locally if the probe runs in it, then rerun the 9t8 La Leña probe exactly as its spike records
  (the same La Leña ticket values from the private samples folder; nothing from it committed).
- Record in the spike, under a new `## 9t12 rerun (D221)` heading: the probe outcome, whether the result shows the
  download controls, and the `PortalFetcher` result of the drafted entry (`ok` with PDF/XML, or what failed). Only
  outcomes and selectors; no RUC, número, name or file content.
- If the probe now ends `ok`, compare the drafted entry with `config/portals/facturactiva-la-lena.yaml` and note the
  differences; do not replace the hand-written file in this phase.

Test: the spike section exists and names an outcome for both the probe and the fetch.
