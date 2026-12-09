#!/usr/bin/env bash
# Tests for the cleanup after a successful deploy (R-9.13): old app images and
# old pre-<tag>.sql.gz dumps. Everything the engine would do is a stub, so no
# container, image or volume is touched.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT
STUB_DIR="$TMP_ROOT/bin"
IMAGES="$TMP_ROOT/images"
CALLS="$TMP_ROOT/calls"
OUT="$TMP_ROOT/out"
REPO="localhost/invoicebot-app"
FAILURES=0

pass() {
    printf 'PASS %s\n' "$*"
}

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
    images) [[ -z "${FAIL_IMAGES:-}" ]] || exit 1; cat "$IMAGES" ;;
    rmi) [[ -z "${FAIL_RMI:-}" ]] || exit 1 ;;
esac
STUB
cat >"$STUB_DIR/curl" <<'STUB'
#!/usr/bin/env bash
printf '%s' "${HEALTH_CODE:-200}"
STUB
# A mistake in the test must never reach a real engine.
cp "$STUB_DIR/engine" "$STUB_DIR/podman"
cp "$STUB_DIR/engine" "$STUB_DIR/docker"
chmod 755 "$STUB_DIR"/*

image_row() { # <day> <repo> <tag> <id>
    printf '2026-01-%s 10:00:00 +0000 UTC|%s|%s|%s\n' "$1" "$2" "$3" "$4" >>"$IMAGES"
}

# Seven app images (v1 oldest), other projects' images and 12 dumps (day 1 oldest).
setup() {
    local n
    BACKUP_DIR="$TMP_ROOT/backups"
    rm -rf "$BACKUP_DIR" "$IMAGES" "$CALLS" "$TMP_ROOT/state"
    mkdir -p "$BACKUP_DIR/pre-dir.sql.gz"
    : >"$CALLS"
    for n in 1 2 3 4 5 6 7; do
        image_row "0$n" "$REPO" "v$n" "id$n"
    done
    image_row 01 "$REPO-test" t-good other1
    image_row 01 localhost/visa-scheduler latest other2
    image_row 01 "$REPO" "<none>" other3
    for n in 01 02 03 04 05 06 07 08 09 10 11 12; do
        touch -d "2026-02-$n" "$BACKUP_DIR/pre-d$n.sql.gz"
    done
    for n in "${OTHER_FILES[@]}"; do
        touch -d "2025-01-01" "$BACKUP_DIR/$n"
    done
}

deploy() { # <tag> [VAR=value...]
    local tag="$1"
    shift
    env -i PATH="$STUB_DIR:/usr/bin:/bin" CONTAINER_ENGINE="$STUB_DIR/engine" \
        CALLS="$CALLS" IMAGES="$IMAGES" BACKUP_DIR="$BACKUP_DIR" \
        STATE_DIR="$TMP_ROOT/state" CONFIG_DIR="$TMP_ROOT/config" HEALTH_TIMEOUT_S=1 \
        "$@" bash "$REPO_DIR/deploy/deploy.sh" "$tag" >"$OUT" 2>&1
}

removed_images() {
    sed -n 's/^rmi //p' "$CALLS" | sort | tr '\n' ' '
}

expect() { # <case> <expected> <actual>
    if [[ "$2" == "$3" ]]; then
        pass "$1"
    else
        fail "$1: expected [$2], got [$3]"
        cat "$OUT" >&2
    fi
}

dumps() {
    find "$BACKUP_DIR" -mindepth 1 -printf '%f\n' | LC_ALL=C sort | tr '\n' ' '
}

OTHER_FILES=(.pre-x.sql.gz.tmp nightly.sql.gz notes.txt "pre-by hand.sql.gz" pre-d00.sql.gz.age)

# 1. The running image and the 4 newest others stay; the 10 newest dumps stay,
#    counting the one this deploy writes.
setup
rc=0 && deploy v7 || rc=$?
expect "deploy succeeds" 0 "$rc"
expect "old images removed" "$REPO:v1 $REPO:v2 " "$(removed_images)"
expected="$({
    printf 'pre-d%s.sql.gz\n' 04 05 06 07 08 09 10 11 12
    printf '%s\n' pre-v7.sql.gz pre-dir.sql.gz "${OTHER_FILES[@]}"
} | LC_ALL=C sort | tr '\n' ' ')"
expect "old dumps removed, other files kept" "$expected" "$(dumps)"

# 2. Redeploying the oldest tag keeps it plus the 4 newest others.
setup
rc=0 && deploy v1 || rc=$?
expect "old running image kept" "$REPO:v2 $REPO:v3 " "$(removed_images)"

# 3. A second tag of a kept image stays and does not use up a kept place.
setup
image_row 07 "$REPO" latest id7
rc=0 && deploy v7 || rc=$?
expect "two tags of one image count once" "$REPO:v1 $REPO:v2 " "$(removed_images)"

# 4. An rmi that fails does not fail the deploy, and the other removals still run.
setup
rc=0 && deploy v7 FAIL_RMI=1 || rc=$?
expect "failed rmi keeps the deploy successful" 0 "$rc"
expect "failed rmi tries the rest" "$REPO:v1 $REPO:v2 " "$(removed_images)"
expect "failed rmi still prunes dumps" 0 "$([[ -e "$BACKUP_DIR/pre-d01.sql.gz" ]] && echo 1 || echo 0)"

# 5. No image list, or no running image in it: remove nothing, still succeed.
setup
rc=0 && deploy v7 FAIL_IMAGES=1 || rc=$?
expect "failed listing succeeds and removes no image" "0 " "$rc $(removed_images)"
setup
rc=0 && deploy v9 || rc=$?
expect "unlisted running image removes no image" "0 " "$rc $(removed_images)"

# 6. A deploy that fails cleans nothing.
setup
rc=0 && deploy v7 HEALTH_CODE=503 || rc=$?
expect "failed deploy removes no image" "1 " "$rc $(removed_images)"
expect "failed deploy keeps the dumps" 1 "$([[ -e "$BACKUP_DIR/pre-d01.sql.gz" ]] && echo 1 || echo 0)"

# 7. A retried tag keeps its earlier dump under another name, which counts toward the 10.
setup
printf 'before the migration' >"$BACKUP_DIR/pre-v7.sql.gz"
touch -d "2026-02-13 10:00:00" "$BACKUP_DIR/pre-v7.sql.gz"
rc=0 && deploy v7 || rc=$?
kept="$(find "$BACKUP_DIR" -maxdepth 1 -name 'pre-v7-20260213T*.sql.gz')"
expect "retried tag keeps the earlier dump" "before the migration" "$([[ -n "$kept" ]] && cat "$kept")"
expect "retried tag writes a new dump" 0 "$(gzip -t "$BACKUP_DIR/pre-v7.sql.gz" && echo 0 || echo 1)"
expect "the earlier dump counts toward the 10" 0 "$([[ -e "$BACKUP_DIR/pre-d04.sql.gz" ]] && echo 1 || echo 0)"

if ((FAILURES > 0)); then
    printf '%s case(s) failed\n' "$FAILURES" >&2
    exit 1
fi
printf 'all prune cases passed\n'
