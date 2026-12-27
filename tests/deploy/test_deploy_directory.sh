#!/usr/bin/env bash
# What "deploy.sh <tag>" does about the ops repo clone DIRECTORY_DIR (R-9.6, D258). The engine is a stub and
# the "ops repo" is a local bare repository, so no container and no network is touched.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT
STUB_DIR="$TMP_ROOT/bin"
CALLS="$TMP_ROOT/calls"
SEEN="$TMP_ROOT/seen"
ARGS="$TMP_ROOT/args"
GITLOG="$TMP_ROOT/gitlog"
REAL_GIT="$(command -v git)"
FAILURES=0
DEPLOY_ARGS=()

pass() { printf 'PASS %s\n' "$*"; }
fail() {
    printf 'FAIL %s\n' "$*" >&2
    FAILURES=$((FAILURES + 1))
}

mkdir -p "$STUB_DIR"
cat >"$STUB_DIR/engine" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$CALLS"
case "$1" in
    ps) printf 'container-id\n' ;;
    inspect) printf 'healthy\n' ;;
    images) ;;
    compose)
        if [[ -n "${FAIL_ALEMBIC:-}" && "$*" == *alembic* ]]; then exit 1; fi
        ;;
    run)
        printf '%s\n' "$*" >"$ARGS"
        (cd "${4%%:*}" && find . | LC_ALL=C sort) >"$SEEN"
        exit "${CHECK_RC:-0}"
        ;;
esac
STUB
cat >"$STUB_DIR/curl" <<'STUB'
#!/usr/bin/env bash
printf '200'
STUB
# A git that logs its use and then runs the real one.
cat >"$STUB_DIR/git" <<STUB
#!/usr/bin/env bash
printf '%s\\n' "\$*" >>"$GITLOG"
exec "$REAL_GIT" "\$@"
STUB
cat >"$STUB_DIR/flock" <<'STUB'
#!/usr/bin/env bash
exit 0
STUB
cp "$STUB_DIR/engine" "$STUB_DIR/podman"
cp "$STUB_DIR/engine" "$STUB_DIR/docker"
chmod 755 "$STUB_DIR"/*

G=(git -c user.name=t -c user.email=t@example.test -c commit.gpgsign=false)
CONFIG_DIR="$TMP_ROOT/config"
mkdir -p "$CONFIG_DIR"
mkdir -p "$CONFIG_DIR/stores"
printf 'live\n' >"$CONFIG_DIR/config.yaml"
printf 'x\n' >"$CONFIG_DIR/sunat_sol.yaml"
printf 'x\n' >"$CONFIG_DIR/stores/20000000099.yaml"

# A fresh origin with one commit holding stores/ and portals/, and a clone of it.
fresh() {
    rm -rf "$TMP_ROOT/origin" "$TMP_ROOT/work" "$TMP_ROOT/clone" "$TMP_ROOT/state" "$TMP_ROOT/backups"
    git init -q --bare -b main "$TMP_ROOT/origin"
    git clone -q "$TMP_ROOT/origin" "$TMP_ROOT/work" 2>/dev/null
    mkdir -p "$TMP_ROOT/work/stores" "$TMP_ROOT/work/portals"
    printf 'x\n' >"$TMP_ROOT/work/stores/20000000001.yaml"
    printf 'x\n' >"$TMP_ROOT/work/portals/demo.yaml"
    (cd "$TMP_ROOT/work" && "${G[@]}" add -A && "${G[@]}" commit -q -m one && git push -q origin HEAD:main)
    git clone -q "$TMP_ROOT/origin" "$TMP_ROOT/clone" 2>/dev/null
    mkdir -p "$TMP_ROOT/state"
    printf 'v1\n' >"$TMP_ROOT/state/current_tag"
    : >"$CALLS"
    : >"$SEEN"
    : >"$ARGS"
    : >"$GITLOG"
}

push_second_commit() {
    (cd "$TMP_ROOT/work" && printf 'y\n' >stores/20000000010.yaml && "${G[@]}" add -A &&
        "${G[@]}" commit -q -m two && git push -q origin HEAD:main)
}

clone_head() { git -C "$TMP_ROOT/clone" rev-parse HEAD; }

# run_deploy <env assignments...>: returns deploy.sh's status.
run_deploy() {
    env "$@" CALLS="$CALLS" SEEN="$SEEN" ARGS="$ARGS" GITLOG="$GITLOG" CONFIG_DIR="$CONFIG_DIR" STATE_DIR="$TMP_ROOT/state" \
        BACKUP_DIR="$TMP_ROOT/backups" HEALTH_TIMEOUT_S=3 CONTAINER_ENGINE=engine \
        PATH="$STUB_DIR:$PATH" bash "$REPO_DIR/deploy/deploy.sh" "${DEPLOY_ARGS[@]:-v2}" >"$TMP_ROOT/out" 2>&1
}

no_engine_compose() { ! grep -q '^compose' "$CALLS"; }

# 1. empty DIRECTORY_DIR: no git, no check of a directory.
fresh
if run_deploy DIRECTORY_DIR= && [[ ! -s "$GITLOG" ]]; then
    pass "an empty DIRECTORY_DIR touches nothing"
else fail "an empty DIRECTORY_DIR touched the directory"; fi

# 2. not a git clone.
fresh
rm -rf "$TMP_ROOT/clone/.git"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose; then
    pass "a folder with no .git is refused before any compose call"
else fail "a folder with no .git was accepted"; fi

# 3. dirty tree.
fresh
printf 'z\n' >>"$TMP_ROOT/clone/stores/20000000001.yaml"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose; then
    pass "a dirty tree is refused before any compose call"
else fail "a dirty tree was accepted"; fi

# 4. other branch.
fresh
git -C "$TMP_ROOT/clone" checkout -q -b side
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose; then
    pass "a branch other than main is refused before any compose call"
else fail "a branch other than main was accepted"; fi

# 5. a symlink in the clone's own tree (untracked) and one committed in the ops repo.
fresh
ln -s /etc/passwd "$TMP_ROOT/clone/portals/link.yaml"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose; then
    pass "an untracked file in the clone is refused before any compose call"
else fail "an untracked file was accepted"; fi
fresh
(cd "$TMP_ROOT/work" && ln -s /etc/passwd portals/link.yaml && "${G[@]}" add -A &&
    "${G[@]}" commit -q -m link && git push -q origin HEAD:main)
before="$(clone_head)"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose && [[ "$(clone_head)" == "$before" ]] &&
    grep -q 'symbolic link' "$TMP_ROOT/out"; then
    pass "a committed symlink is refused as a symbolic link and the clone stays"
else fail "a committed symlink was accepted"; fi

# 5b. a local commit on the clone, online and offline.
fresh
(cd "$TMP_ROOT/clone" && printf 'q\n' >stores/20000000077.yaml && "${G[@]}" add -A && "${G[@]}" commit -q -m local)
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose &&
    grep -q 'not in the ops repo' "$TMP_ROOT/out"; then
    pass "a local commit is refused"
else fail "a local commit was accepted"; fi
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" DIRECTORY_OFFLINE=1 && no_engine_compose &&
    grep -q 'not in the ops repo' "$TMP_ROOT/out"; then
    pass "a local commit is refused offline too"
else fail "a local commit was accepted offline"; fi

# 6. failing fetch leaves HEAD.
fresh
before="$(clone_head)"
git -C "$TMP_ROOT/clone" remote set-url origin "$TMP_ROOT/nowhere"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose && [[ "$(clone_head)" == "$before" ]]; then
    pass "a failing fetch exits 1 and leaves HEAD where it was"
else fail "a failing fetch moved or accepted the clone"; fi

# 7. failing check leaves HEAD (no merge).
fresh
push_second_commit
before="$(clone_head)"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" CHECK_RC=1 && no_engine_compose &&
    [[ "$(clone_head)" == "$before" ]]; then
    pass "a failing check exits 1 and the clone is not merged"
else fail "a failing check moved or accepted the clone"; fi

# 8. all passing: merged, snapshot has stores and portals and no .git, backup reached.
fresh
push_second_commit
before="$(clone_head)"
if run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && [[ "$(clone_head)" != "$before" ]] &&
    grep -q 'pg_dump' "$CALLS"; then
    pass "a passing check merges the clone and reaches the backup"
else fail "a passing deploy did not merge or reach the backup"; fi
if grep -q '^./stores/20000000010.yaml$' "$SEEN" && grep -q '^./portals/demo.yaml$' "$SEEN" &&
    grep -q '^./sunat_sol.yaml$' "$SEEN" && ! grep -q '20000000099' "$SEEN" && ! grep -q '\.git' "$SEEN" &&
    grep -q -- '--directory /candidate' "$ARGS"; then
    pass "the snapshot has the new cards, the SOL file of CONFIG_DIR, no CONFIG_DIR card and no .git"
else fail "the snapshot was wrong: $(cat "$SEEN")"; fi

# 9. offline: no fetch, the clone's own commit is checked.
fresh
push_second_commit
before="$(clone_head)"
git -C "$TMP_ROOT/clone" remote set-url origin "$TMP_ROOT/nowhere"
if run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" DIRECTORY_OFFLINE=1 && [[ "$(clone_head)" == "$before" ]] &&
    grep -q '^./stores/20000000001.yaml$' "$SEEN" && ! grep -q '20000000010' "$SEEN"; then
    pass "DIRECTORY_OFFLINE=1 runs no fetch and checks the clone's commit"
else fail "DIRECTORY_OFFLINE=1 fetched or checked another commit"; fi

# 9b. a failing migration leaves the clone where it was; the merge comes after alembic.
fresh
push_second_commit
before="$(clone_head)"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" FAIL_ALEMBIC=1 && [[ "$(clone_head)" == "$before" ]]; then
    pass "a failing migration leaves the clone where it was"
else fail "a failing migration moved the clone"; fi
fresh
push_second_commit
run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" || true
if [[ "$(grep -n 'alembic' "$CALLS" | head -1 | cut -d: -f1)" -lt "$(grep -n 'up -d --no-build --force-recreate app' "$CALLS" | head -1 | cut -d: -f1)" ]] &&
    [[ "$(clone_head)" == "$(git -C "$TMP_ROOT/origin" rev-parse main)" ]]; then
    pass "the clone reaches the checked commit by the time the app starts"
else fail "the clone did not reach the checked commit"; fi

# 9c. an export-ignore card is still checked: the snapshot is what a checkout writes.
fresh
(cd "$TMP_ROOT/work" && printf 'z\n' >stores/20000000055.yaml &&
    printf 'stores/20000000055.yaml export-ignore\n' >.gitattributes && "${G[@]}" add -A &&
    "${G[@]}" commit -q -m ignore && git push -q origin HEAD:main)
run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" || true
if grep -q '^./stores/20000000055.yaml$' "$SEEN"; then
    pass "a card marked export-ignore is in the checked snapshot"
else fail "an export-ignore card escaped the check"; fi

# 9d. an ignored file, a hidden change and a folder inside another repository are refused.
fresh
printf 'stores/20000000066.yaml\n' >"$TMP_ROOT/clone/.git/info/exclude"
printf 'q\n' >"$TMP_ROOT/clone/stores/20000000066.yaml"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose; then
    pass "an ignored file in the clone is refused"
else fail "an ignored file was accepted"; fi
fresh
git -C "$TMP_ROOT/clone" update-index --assume-unchanged stores/20000000001.yaml
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose; then
    pass "an assume-unchanged file is refused"
else fail "an assume-unchanged file was accepted"; fi
fresh
mkdir "$TMP_ROOT/inner"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/inner" && no_engine_compose; then
    pass "a folder that is not a clone of its own is refused"
else fail "a plain folder was accepted"; fi
git init -q "$TMP_ROOT/outer" && mkdir "$TMP_ROOT/outer/inner"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/outer/inner" && no_engine_compose; then
    pass "a folder inside another repository is refused"
else fail "a folder inside another repository was accepted"; fi
rm -rf "$TMP_ROOT/outer" "$TMP_ROOT/inner"

# 10. a failing health check puts the clone back where it was.
fresh
push_second_commit
before="$(clone_head)"
cat >"$STUB_DIR/curl" <<'STUB'
#!/usr/bin/env bash
printf '500'
STUB
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && [[ "$(clone_head)" == "$before" ]] &&
    grep -q 'store directory is back' "$TMP_ROOT/out"; then
    pass "an unhealthy start puts the clone back"
else fail "an unhealthy start left the clone moved"; fi
printf "#!/usr/bin/env bash\nprintf '200'\n" >"$STUB_DIR/curl"

# 11. --config with DIRECTORY_DIR set: pass merges and installs, a failing check does neither.
printf 'candidate\n' >"$TMP_ROOT/candidate.yaml"
fresh
push_second_commit
before="$(clone_head)"
DEPLOY_ARGS=(--config "$TMP_ROOT/candidate.yaml")
if run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && [[ "$(clone_head)" != "$before" ]] &&
    [[ "$(cat "$CONFIG_DIR/config.yaml")" == candidate ]]; then
    pass "--config merges the clone and installs the candidate"
else fail "--config did not merge and install"; fi
printf 'live\n' >"$CONFIG_DIR/config.yaml"
fresh
push_second_commit
before="$(clone_head)"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" CHECK_RC=1 && [[ "$(clone_head)" == "$before" ]] &&
    [[ "$(cat "$CONFIG_DIR/config.yaml")" == live ]]; then
    pass "--config with a failing check leaves the clone and the config alone"
else fail "--config with a failing check changed something"; fi
DEPLOY_ARGS=()

if ((FAILURES > 0)); then exit 1; fi
