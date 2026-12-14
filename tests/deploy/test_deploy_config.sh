#!/usr/bin/env bash
# What "deploy.sh --config" validates (R-9.6, D47). The engine is a stub, so no container is touched.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP_ROOT="$(mktemp -d)"
trap 'rm -rf "$TMP_ROOT"' EXIT
STUB_DIR="$TMP_ROOT/bin"
SEEN="$TMP_ROOT/seen"
CONFIG_DIR="$TMP_ROOT/config"

mkdir -p "$STUB_DIR" "$CONFIG_DIR/stores" "$CONFIG_DIR/portals"
# "run -v <dir>:/candidate:ro" records what the validator would be given.
cat >"$STUB_DIR/engine" <<'STUB'
#!/usr/bin/env bash
case "$1" in
    ps) printf 'container-id\n' ;;
    images) printf '2026-01-01|localhost/invoicebot-app|v1|id1\n' ;;
    run) (cd "${4%%:*}" && find . -type f | LC_ALL=C sort) >"$SEEN" ;;
esac
STUB
# A mistake in the test must never reach a real engine.
cp "$STUB_DIR/engine" "$STUB_DIR/podman"
cp "$STUB_DIR/engine" "$STUB_DIR/docker"
chmod 755 "$STUB_DIR"/*

printf 'live\n' >"$CONFIG_DIR/config.yaml"
printf 'x\n' >"$CONFIG_DIR/stores/20000000001.yaml"
printf 'x\n' >"$CONFIG_DIR/portals/demo.yaml"
printf 'x\n' >"$CONFIG_DIR/sunat_sol.yaml"
printf 'secret\n' >"$CONFIG_DIR/age-identity.txt"
printf 'secret\n' >"$CONFIG_DIR/secrets.age"
printf 'candidate\n' >"$TMP_ROOT/candidate.yaml"
printf 'v1\n' >"$TMP_ROOT/current_tag"

SEEN="$SEEN" CONFIG_DIR="$CONFIG_DIR" STATE_DIR="$TMP_ROOT" BACKUP_DIR="$TMP_ROOT/backups" \
    CONTAINER_ENGINE=engine PATH="$STUB_DIR:$PATH" \
    bash "$REPO_DIR/deploy/deploy.sh" --config "$TMP_ROOT/candidate.yaml"

expected='./config.yaml
./portals/demo.yaml
./stores/20000000001.yaml
./sunat_sol.yaml'
if [[ "$(cat "$SEEN")" != "$expected" ]]; then
    printf 'FAIL the validator was given:\n%s\n' "$(cat "$SEEN")" >&2
    exit 1
fi
printf 'PASS the candidate is validated beside the live store files, and nothing else\n'
