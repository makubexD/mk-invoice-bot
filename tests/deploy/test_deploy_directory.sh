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
FAILURES=0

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
    run)
        (cd "${4%%:*}" && find . | LC_ALL=C sort) >"$SEEN"
        exit "${CHECK_RC:-0}"
        ;;
esac
STUB
cat >"$STUB_DIR/curl" <<'STUB'
#!/usr/bin/env bash
printf '200'
STUB
cp "$STUB_DIR/engine" "$STUB_DIR/podman"
cp "$STUB_DIR/engine" "$STUB_DIR/docker"
chmod 755 "$STUB_DIR"/*

G=(git -c user.name=t -c user.email=t@example.test -c commit.gpgsign=false)
CONFIG_DIR="$TMP_ROOT/config"
mkdir -p "$CONFIG_DIR"
printf 'live\n' >"$CONFIG_DIR/config.yaml"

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
}

push_second_commit() {
    (cd "$TMP_ROOT/work" && printf 'y\n' >stores/20000000010.yaml && "${G[@]}" add -A &&
        "${G[@]}" commit -q -m two && git push -q origin HEAD:main)
}

clone_head() { git -C "$TMP_ROOT/clone" rev-parse HEAD; }

# run_deploy <env assignments...>: returns deploy.sh's status.
run_deploy() {
    env "$@" CALLS="$CALLS" SEEN="$SEEN" CONFIG_DIR="$CONFIG_DIR" STATE_DIR="$TMP_ROOT/state" \
        BACKUP_DIR="$TMP_ROOT/backups" HEALTH_TIMEOUT_S=3 CONTAINER_ENGINE=engine \
        PATH="$STUB_DIR:$PATH" bash "$REPO_DIR/deploy/deploy.sh" v2 >"$TMP_ROOT/out" 2>&1
}

no_engine_compose() { ! grep -q '^compose' "$CALLS"; }

# 1. empty DIRECTORY_DIR: no git, no check of a directory.
fresh
if run_deploy DIRECTORY_DIR= && ! grep -q 'checking the store directory' "$TMP_ROOT/out"; then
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

# 5. symlink.
fresh
ln -s /etc/passwd "$TMP_ROOT/clone/portals/link.yaml"
if ! run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" && no_engine_compose; then
    pass "a symlink is refused before any compose call"
else fail "a symlink was accepted"; fi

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
    ! grep -q '\.git' "$SEEN"; then
    pass "the snapshot handed to the check has the new stores and portals and no .git"
else fail "the snapshot was wrong: $(cat "$SEEN")"; fi

# 9. offline: no fetch, the clone's own commit is checked.
fresh
push_second_commit
before="$(clone_head)"
git -C "$TMP_ROOT/clone" remote set-url origin "$TMP_ROOT/nowhere"
if run_deploy DIRECTORY_DIR="$TMP_ROOT/clone" DIRECTORY_OFFLINE=1 && [[ "$(clone_head)" == "$before" ]] &&
    ! grep -q '20000000010' "$SEEN"; then
    pass "DIRECTORY_OFFLINE=1 runs no fetch and checks the clone's commit"
else fail "DIRECTORY_OFFLINE=1 fetched or checked another commit"; fi

if ((FAILURES > 0)); then exit 1; fi
