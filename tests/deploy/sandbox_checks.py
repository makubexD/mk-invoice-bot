"""Run the helper sandbox checks inside the app image (D147).

Every check runs the real argv prefix from :mod:`invoicebot.sandbox` and asserts what the
namespace wrapper isolates: no network, an empty ``/proc``, hidden config that stays hidden,
a hard OOM score, a capped ``TMPDIR``, no helper outliving its job, Chromium's own sandbox,
no orphaned browser and a working extract helper. The script prints one ``ok <name>`` or
``FAIL <name>: <why>`` line per check and exits non-zero when any of them failed; one broken
check never stops the rest.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from invoicebot.config.loader import load_config
from invoicebot.pipeline.extract import extract_helper_env, helper_argv
from invoicebot.sandbox import helper_prefixes, hidden_dirs

#: The dir the container mounts the throwaway config into; the prefix hides this parent.
RUNTIME_CONFIG = Path("/app/runtime-config")
#: The browser helper's capped scratch mount (D147).
TMP_MB = 64
#: The app's data root in the image; the browser prefix masks it but for the out dir (D150).
DATA_ROOT = Path("/data")
#: Where this script and its read-only fixtures are mounted in the container.
CHECKS = Path(__file__).resolve().parent
CONFIG = CHECKS / "config"
GOLDEN = CHECKS / "golden"
#: A check must never hang the suite; the extract helper's own limit is 50 s.
SHORT_TIMEOUT_S = 20
BROWSER_TIMEOUT_S = 60
HELPER_TIMEOUT_S = 60
STDIN_PROBE_BYTES = 200_000


class CheckFailed(Exception):
    """A check ran but did not observe the isolation it asserts."""


#: The config dir is hidden the same way app.py hides it: from the marker file's parent.
PREFIXES = helper_prefixes(True, hidden_dirs([RUNTIME_CONFIG / "marker"]), TMP_MB, DATA_ROOT)


def _base_env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}


def _browser_env(tmpdir: str) -> dict[str, str]:
    """Return the minimal browser env: PATH, the scratch mount and Playwright's browser dir."""
    return {
        **_base_env(),
        # Playwright's Node driver resolves the home dir at start (and Chromium writes there).
        "HOME": os.environ.get("HOME", "/home/bot"),
        "TMPDIR": tmpdir,
        # Playwright reads this at import time; the image sets it as ENV, but env= here replaces it.
        "PLAYWRIGHT_BROWSERS_PATH": os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/opt/ms-playwright"),
    }


def _image_env() -> dict[str, str]:
    """Return the env :func:`invoicebot.pipeline.extract.run_extract_helper` gives the helper."""
    return extract_helper_env(load_config(CONFIG / "example.yaml").limits.media)


def _run(
    argv: Sequence[str],
    env: Mapping[str, str],
    timeout_s: float,
    stdin: bytes | None = None,
) -> subprocess.CompletedProcess[Any]:
    """Run a fixed argv with a timeout, capturing its output and feeding ``stdin`` when given.

    Output is text unless binary ``stdin`` is fed, in which case it stays bytes so the input
    reaches the helper unchanged.
    """
    return subprocess.run(  # noqa: S603 - fixed argv built here, never a shell
        list(argv),
        capture_output=True,
        check=False,
        env=dict(env),
        input=stdin,
        text=stdin is None,
        timeout=timeout_s,
    )


def _comm(pid: int) -> str:
    """Return a live process's comm, or an empty string when it is gone."""
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _tree(root_pid: int) -> list[int]:
    """Return the root pid and every live descendant in the container's pid namespace."""
    found = [root_pid]
    index = 0
    while index < len(found):
        pid = found[index]
        index += 1
        try:
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text(encoding="utf-8").split()
        except OSError:
            continue
        found.extend(int(child) for child in children)
    return found


def _all_comms() -> list[str]:
    """Return the comm of every process visible in the container."""
    return [_comm(int(entry.name)) for entry in Path("/proc").glob("[0-9]*")]


def _wait_until(predicate: Callable[[], bool], timeout_s: float) -> bool:
    """Poll ``predicate`` until it holds or ``timeout_s`` passes."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def check_image_no_network() -> None:
    """The image prefix has no route out, so a TCP connect fails with ENETUNREACH."""
    snippet = "import socket; socket.create_connection(('1.1.1.1', 80), timeout=5)"
    done = _run([*PREFIXES.image, sys.executable, "-P", "-c", snippet], _base_env(), SHORT_TIMEOUT_S)
    if done.returncode == 0:
        raise CheckFailed("the connect succeeded")
    if "Network is unreachable" not in done.stderr:
        raise CheckFailed(f"no ENETUNREACH in stderr: {done.stderr.strip()!r}")


def check_image_no_proc() -> None:
    """The image prefix mounts an empty tmpfs over ``/proc``."""
    done = _run([*PREFIXES.image, "ls", "-A", "/proc"], _base_env(), SHORT_TIMEOUT_S)
    if done.returncode != 0:
        raise CheckFailed(f"ls exited {done.returncode}: {done.stderr.strip()!r}")
    if done.stdout.strip():
        raise CheckFailed(f"/proc is visible: {done.stdout.strip()!r}")


def check_image_config_hidden() -> None:
    """The image prefix mounts an empty tmpfs over the runtime-config dir."""
    done = _run([*PREFIXES.image, "ls", "-A", str(RUNTIME_CONFIG)], _base_env(), SHORT_TIMEOUT_S)
    if done.returncode != 0:
        raise CheckFailed(f"ls exited {done.returncode}: {done.stderr.strip()!r}")
    if done.stdout.strip():
        raise CheckFailed(f"{RUNTIME_CONFIG} is visible: {done.stdout.strip()!r}")


def check_image_data_masked() -> None:
    """The image prefix masks the data root, so listing it shows nothing (D158)."""
    photos = DATA_ROOT / "photos"
    photos.mkdir(parents=True)
    (photos / "x.jpg").write_bytes(b"x")
    try:
        done = _run([*PREFIXES.image, "ls", "-A", str(DATA_ROOT)], _base_env(), SHORT_TIMEOUT_S)
    finally:
        shutil.rmtree(photos, ignore_errors=True)
    if done.returncode != 0:
        raise CheckFailed(f"ls exited {done.returncode}: {done.stderr.strip()!r}")
    if done.stdout.strip():
        raise CheckFailed(f"{DATA_ROOT} is visible: {done.stdout.strip()!r}")


def check_image_oom() -> None:
    """The image prefix scores its helper 1000, so the kernel kills it before the app."""
    process = subprocess.Popen(  # noqa: S603 - fixed argv built here, never a shell
        [*PREFIXES.image, "sleep", "5"],
        env=_base_env(),
        stderr=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    )
    try:
        time.sleep(1)

        def _scored_sleep() -> bool:
            return any(
                _comm(pid) == "sleep"
                and Path(f"/proc/{pid}/oom_score_adj").read_text(encoding="utf-8").strip() == "1000"
                for pid in _tree(process.pid)
            )

        if not _wait_until(_scored_sleep, SHORT_TIMEOUT_S):
            raise CheckFailed("no sandboxed sleep with oom_score_adj 1000")
    finally:
        process.kill()
        process.wait(timeout=SHORT_TIMEOUT_S)


def check_browser_config_hidden_oom() -> None:
    """The browser prefix hides the config and scores its helper 1000 in one run."""
    with tempfile.TemporaryDirectory() as tmpdir:
        script = f"ls -A {RUNTIME_CONFIG}; cat /proc/self/oom_score_adj"
        done = _run([*PREFIXES.browser, "sh", "-c", script], _browser_env(tmpdir), SHORT_TIMEOUT_S)
    if done.returncode != 0:
        raise CheckFailed(f"sh exited {done.returncode}: {done.stderr.strip()!r}")
    if done.stdout.split() != ["1000"]:
        raise CheckFailed(f"expected only 1000, got {done.stdout.strip()!r}")


def check_browser_tmp_cap() -> None:
    """The browser prefix's ``$TMPDIR`` is a tmpfs that refuses more than 64 MiB."""
    with tempfile.TemporaryDirectory() as tmpdir:
        script = 'head -c 80M /dev/zero > "$TMPDIR/big"'
        done = _run([*PREFIXES.browser, "sh", "-c", script], _browser_env(tmpdir), SHORT_TIMEOUT_S)
    if done.returncode == 0:
        raise CheckFailed("writing 80 MiB to $TMPDIR succeeded")


def check_browser_data_masked() -> None:
    """The browser prefix masks the data root but binds back only ``HELPER_OUT_DIR`` (D150)."""
    photos = DATA_ROOT / "photos"
    out_dir = DATA_ROOT / "tmp/1/a"
    fixtures = (photos, DATA_ROOT / "tmp")
    photos.mkdir(parents=True)
    out_dir.mkdir(parents=True)
    (photos / "x.jpg").write_bytes(b"x")
    (out_dir / "in.txt").write_text("in\n", encoding="utf-8")
    try:
        script = (
            "set -e\n"
            f"cat {out_dir}/in.txt\n"
            f"echo y > {out_dir}/new\n"
            f"if ls {photos}; then exit 1; fi\n"
            f"if cat {photos}/x.jpg; then exit 1; fi\n"
            f"if touch {DATA_ROOT}/z; then exit 1; fi\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {**_browser_env(tmpdir), "HELPER_OUT_DIR": str(out_dir)}
            done = _run([*PREFIXES.browser, "sh", "-c", script], env, SHORT_TIMEOUT_S)
        if done.returncode != 0:
            raise CheckFailed(f"sh exited {done.returncode}: {done.stderr.strip()!r}")
        new = out_dir / "new"
        if not new.is_file() or new.read_text(encoding="utf-8").strip() != "y":
            raise CheckFailed(f"the write to the out dir is not visible: {new.is_file()}")
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {**_browser_env(tmpdir), "HELPER_OUT_DIR": "/etc"}
            done = _run([*PREFIXES.browser, "true"], env, SHORT_TIMEOUT_S)
        if done.returncode == 0:
            raise CheckFailed("an out dir outside the data root was accepted")
    finally:
        for fixture in fixtures:
            shutil.rmtree(fixture, ignore_errors=True)


def check_browser_data_masked_no_out_dir() -> None:
    """With no ``HELPER_OUT_DIR`` the browser prefix leaves nothing of the data root readable or
    writable: how the link helper runs (D150, D254)."""
    photos = DATA_ROOT / "photos"
    photos.mkdir(parents=True)
    (photos / "x.jpg").write_bytes(b"x")
    try:
        script = (
            "set -e\n"
            f"if ls {photos}; then exit 1; fi\n"
            f"if cat {photos}/x.jpg; then exit 1; fi\n"
            f"if touch {DATA_ROOT}/z; then exit 1; fi\n"
            f"if mkdir {DATA_ROOT}/d; then exit 1; fi\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            done = _run([*PREFIXES.browser, "sh", "-c", script], _browser_env(tmpdir), SHORT_TIMEOUT_S)
        if done.returncode != 0:
            raise CheckFailed(f"sh exited {done.returncode}: {done.stderr.strip()!r}")
    finally:
        shutil.rmtree(photos, ignore_errors=True)


def check_browser_out_dir_parent() -> None:
    """The browser prefix refuses an out dir with a ``..`` component (D150)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        env = {**_browser_env(tmpdir), "HELPER_OUT_DIR": f"{DATA_ROOT}/../x"}
        done = _run([*PREFIXES.browser, "true"], env, SHORT_TIMEOUT_S)
    if done.returncode == 0:
        raise CheckFailed("an out dir with .. was accepted")
    if "out dir has .." not in done.stderr:
        raise CheckFailed(f"no 'out dir has ..' in stderr: {done.stderr.strip()!r}")


#: A helper that drops its parent-death signal and leaves the process group, then waits.
ESCAPE_SNIPPET = (
    "import ctypes, os, time\n"
    "libc = ctypes.CDLL(None)\n"
    "libc.prctl(1, 0, 0, 0, 0)  # PR_SET_PDEATHSIG off\n"
    "libc.prctl(15, b'escapee', 0, 0, 0)  # PR_SET_NAME\n"
    "os.setsid()\n"
    "time.sleep(60)\n"
)


def _check_umount_refused(prefix: Sequence[str]) -> None:
    """A helper under ``prefix`` cannot unmount the mask over the runtime-config dir."""
    with tempfile.TemporaryDirectory() as tmpdir:
        script = f"umount {RUNTIME_CONFIG}; ls -A {RUNTIME_CONFIG}"
        done = _run([*prefix, "sh", "-c", script], _browser_env(tmpdir), SHORT_TIMEOUT_S)
    if done.stdout.strip():
        raise CheckFailed(f"umount revealed {RUNTIME_CONFIG}: {done.stdout.strip()!r}")
    if "must be superuser" not in done.stderr:
        raise CheckFailed(f"umount was not refused: {done.stderr.strip()!r}")


def check_image_umount_refused() -> None:
    """The extract helper runs without capabilities, so its masks stay on."""
    _check_umount_refused(PREFIXES.image)


def check_browser_umount_refused() -> None:
    """The browser helper runs unprivileged, so its masks stay on."""
    _check_umount_refused(PREFIXES.browser)


def _check_no_escape(prefix: Sequence[str]) -> None:
    """Killing the wrapper's process group kills a helper that left it (R-9.2)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        process = subprocess.Popen(  # noqa: S603 - fixed argv built here, never a shell
            [*prefix, sys.executable, "-P", "-c", ESCAPE_SNIPPET],
            env=_browser_env(tmpdir),
            start_new_session=True,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        try:
            if not _wait_until(lambda: "escapee" in _all_comms(), SHORT_TIMEOUT_S):
                raise CheckFailed("the escaping helper never started")
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=SHORT_TIMEOUT_S)
            if not _wait_until(lambda: "escapee" not in _all_comms(), SHORT_TIMEOUT_S):
                raise CheckFailed("a helper that left its process group outlived the job")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=SHORT_TIMEOUT_S)


def check_image_no_escape() -> None:
    """An extract helper that calls setsid still dies with its job."""
    _check_no_escape(PREFIXES.image)


def check_browser_no_escape() -> None:
    """A browser helper that calls setsid still dies with its job."""
    _check_no_escape(PREFIXES.browser)


def check_chromium_sandbox() -> None:
    """Chromium starts with its own sandbox inside the browser prefix and renders text."""
    snippet = (
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as playwright:\n"
        "    browser = playwright.chromium.launch(chromium_sandbox=True)\n"
        "    page = browser.new_page()\n"
        "    page.set_content('<p>x</p>')\n"
        "    print(page.inner_text('p'))\n"
        "    browser.close()\n"
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        done = _run(
            [*PREFIXES.browser, sys.executable, "-P", "-c", snippet],
            _browser_env(tmpdir),
            BROWSER_TIMEOUT_S,
        )
    if done.returncode != 0:
        raise CheckFailed(f"chromium exited {done.returncode}: {done.stderr.strip()!r}")
    if done.stdout.strip() != "x":
        raise CheckFailed(f"expected x, got {done.stdout.strip()!r}")


def check_no_orphan_chromium() -> None:
    """Killing the browser helper's process group leaves no Chromium process behind."""
    snippet = (
        "import time\n"
        "from playwright.sync_api import sync_playwright\n"
        "playwright = sync_playwright().start()\n"
        "playwright.chromium.launch(chromium_sandbox=True)\n"
        "time.sleep(60)\n"
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        process = subprocess.Popen(  # noqa: S603 - fixed argv built here, never a shell
            [*PREFIXES.browser, sys.executable, "-P", "-c", snippet],
            env=_browser_env(tmpdir),
            start_new_session=True,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        try:
            if not _wait_until(lambda: any("chrome" in comm for comm in _all_comms()), BROWSER_TIMEOUT_S):
                raise CheckFailed("no chromium process started")
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=SHORT_TIMEOUT_S)
            time.sleep(2)
            if any("chrome" in comm for comm in _all_comms()):
                raise CheckFailed("a chromium process outlived its process group")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=SHORT_TIMEOUT_S)


def check_extract_helper() -> None:
    """The image prefix reads the golden set's first image from stdin and prints one JSON line."""
    config = load_config(CONFIG / "example.yaml")
    image = sorted(GOLDEN.glob("*.json"))[0].with_suffix(".jpg")
    argv = helper_argv("photo", config.extraction, config.limits.media, CONFIG / "parsing_rules.yaml")
    done = _run([*PREFIXES.image, *argv], _image_env(), HELPER_TIMEOUT_S, stdin=image.read_bytes())
    if done.returncode != 0:
        raise CheckFailed(f"helper exited {done.returncode}: {done.stderr!r}")
    try:
        result = json.loads(done.stdout)
    except json.JSONDecodeError:
        raise CheckFailed(f"stdout is not JSON: {done.stdout!r}") from None
    if not isinstance(result, dict):
        raise CheckFailed(f"stdout is not a JSON object: {done.stdout!r}")
    # An empty stdin also prints valid JSON ("unreadable"), so require a reading (9k finding).
    if result.get("error") is not None or result.get("reading") is None:
        raise CheckFailed(f"helper read nothing: error={result.get('error')!r}")


def _check_stdin_reaches_helper(prefix: Sequence[str], env: Mapping[str, str]) -> None:
    """Every byte fed to the wrapper reaches the helper's stdin (D158)."""
    payload = b"x" * STDIN_PROBE_BYTES
    done = _run([*prefix, "wc", "-c"], env, SHORT_TIMEOUT_S, stdin=payload)
    if done.returncode != 0 or done.stdout.strip() != str(len(payload)).encode():
        raise CheckFailed(f"helper saw {done.stdout.strip()!r} of {len(payload)} bytes")


def check_image_stdin() -> None:
    """The image prefix hands its stdin to the helper; dash gives a background job /dev/null."""
    _check_stdin_reaches_helper(PREFIXES.image, _base_env())


def check_browser_stdin() -> None:
    """The browser prefix hands its stdin to the helper (the SOL helper reads credentials there)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        _check_stdin_reaches_helper(PREFIXES.browser, _browser_env(tmpdir))


#: Prints whether fd 3 is open; ``/proc`` is empty under the image prefix, so it probes with a redirect.
FD3_PROBE = "( true <&3 ) 2>/dev/null && echo open || echo closed"


def _check_fd3_closed(prefix: Sequence[str], env: Mapping[str, str]) -> None:
    """The wrapper's saved stdin (fd 3) is closed before the helper runs (D158)."""
    done = _run([*prefix, "sh", "-c", FD3_PROBE], env, SHORT_TIMEOUT_S)
    if done.returncode != 0 or done.stdout.strip() != "closed":
        raise CheckFailed(f"fd 3 is {done.stdout.strip()!r} in the helper (exit {done.returncode})")


def check_image_fd3_closed() -> None:
    """The image prefix closes fd 3 for the helper."""
    _check_fd3_closed(PREFIXES.image, _base_env())


def check_browser_fd3_closed() -> None:
    """The browser prefix closes fd 3 for the helper."""
    with tempfile.TemporaryDirectory() as tmpdir:
        _check_fd3_closed(PREFIXES.browser, _browser_env(tmpdir))


CHECKS_BY_NAME: dict[str, Callable[[], None]] = {
    "image-no-network": check_image_no_network,
    "image-no-proc": check_image_no_proc,
    "image-config-hidden": check_image_config_hidden,
    "image-data-masked": check_image_data_masked,
    "image-oom": check_image_oom,
    "browser-config-hidden-oom": check_browser_config_hidden_oom,
    "browser-tmp-cap": check_browser_tmp_cap,
    "browser-data-masked": check_browser_data_masked,
    "browser-data-masked-no-out-dir": check_browser_data_masked_no_out_dir,
    "browser-out-dir-parent": check_browser_out_dir_parent,
    "image-umount-refused": check_image_umount_refused,
    "browser-umount-refused": check_browser_umount_refused,
    "image-no-escape": check_image_no_escape,
    "browser-no-escape": check_browser_no_escape,
    "chromium-sandbox": check_chromium_sandbox,
    "no-orphan-chromium": check_no_orphan_chromium,
    "extract-helper": check_extract_helper,
    "image-stdin": check_image_stdin,
    "browser-stdin": check_browser_stdin,
    "image-fd3-closed": check_image_fd3_closed,
    "browser-fd3-closed": check_browser_fd3_closed,
}


def main() -> int:
    """Run every check, print one result line each, and return the exit code."""
    failures = 0
    for name, check in CHECKS_BY_NAME.items():
        try:
            check()
        except Exception as err:  # every check reports on its own; one must not hide the rest
            failures += 1
            print(f"FAIL {name}: {err}", file=sys.stderr)  # noqa: T201 - the test reads this line
        else:
            print(f"ok {name}")  # noqa: T201 - the test reads this line
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
