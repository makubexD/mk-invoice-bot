#!/usr/bin/env bash
# Deploy the invoice bot (R-9.13, D46).
#
#   deploy.sh <image_tag>              back up, migrate, switch image, health-check,
#                                      roll back to the previous image on failure;
#                                      after success, remove old images and dumps
#   deploy.sh --config <candidate>     validate a config file, install it and SIGHUP
#
# All container calls go through CONTAINER_ENGINE (default: podman if on PATH,
# else docker). Rollback means redeploying the previous image; migrations are
# expand/contract and are never downgraded.
#
# COMPOSE_PROJECT names the Compose project (default: invoicebot). When
# COMPOSE_OVERRIDE is set, compose() adds that file after the base compose file
# and DB_SECRETS_DIR must point at the directory where the live database
# password files live or are created (deploy/compose.live.yml, D148).
set -euo pipefail

COMPOSE_PROJECT="${COMPOSE_PROJECT:-invoicebot}"
COMPOSE_OVERRIDE="${COMPOSE_OVERRIDE:-}"
TAG_RE='^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'
# What a successful deploy keeps: the running image plus this many others of its
# repository, and this many pre-<tag>.sql.gz dumps.
KEEP_OTHER_IMAGES=4
KEEP_DUMPS=10

# --- engine ------------------------------------------------------------------
ENGINE="${CONTAINER_ENGINE:-}"
if [[ -z "$ENGINE" ]]; then
    if command -v podman >/dev/null 2>&1; then
        ENGINE=podman
    elif command -v docker >/dev/null 2>&1; then
        ENGINE=docker
    else
        printf 'deploy: neither podman nor docker found on PATH\n' >&2
        exit 2
    fi
fi
if ! command -v "$ENGINE" >/dev/null 2>&1; then
    printf 'deploy: CONTAINER_ENGINE=%s is not on PATH\n' "$ENGINE" >&2
    exit 2
fi

# --- settings ----------------------------------------------------------------
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="$REPO_DIR/deploy/docker-compose.yml"
APP_IMAGE_REPO="${APP_IMAGE_REPO:-localhost/invoicebot-app}"
BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
STATE_DIR="${STATE_DIR:-/data/deploy}"
CONFIG_DIR="${CONFIG_DIR:-$REPO_DIR/config}"
# A clone of the ops repo holding stores/ and portals/ (D258). Empty: the bot keeps
# reading them from CONFIG_DIR and the deploy does nothing about them.
DIRECTORY_DIR="${DIRECTORY_DIR:-}"
HEALTH_URL="${HEALTH_URL:-http://localhost:8080/health}"
HEALTH_TIMEOUT_S="${HEALTH_TIMEOUT_S:-60}"
CURRENT_TAG_FILE="$STATE_DIR/current_tag"

# APP_IMAGE and CONFIG_DIR are interpolated by docker-compose.yml.
APP_IMAGE=""
export APP_IMAGE CONFIG_DIR DIRECTORY_DIR

log() {
    printf 'deploy: %s\n' "$*" >&2
}

usage() {
    log "usage: deploy.sh <image_tag> | deploy.sh --config <candidate.yaml>"
    log "env: COMPOSE_PROJECT (default: invoicebot), COMPOSE_OVERRIDE (optional compose override),"
    log "     DB_SECRETS_DIR (required when COMPOSE_OVERRIDE is set)"
    exit 2
}

compose() {
    local -a compose_files
    compose_files=(-f "$COMPOSE_FILE")
    if [[ -n "${COMPOSE_OVERRIDE:-}" ]]; then
        compose_files+=(-f "$COMPOSE_OVERRIDE")
    fi
    "$ENGINE" compose -p "$COMPOSE_PROJECT" "${compose_files[@]}" "$@"
}

service_container() {
    local service="$1"
    "$ENGINE" ps -q \
        --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" \
        --filter "label=com.docker.compose.service=$service" |
        sed -n '1p'
}

wait_for_health() {
    local timeout_s="$1"
    local deadline=$((SECONDS + timeout_s))
    local code
    while ((SECONDS < deadline)); do
        code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$HEALTH_URL" 2>/dev/null || true)"
        if [[ "$code" == "200" ]]; then
            return 0
        fi
        sleep 2
    done
    return 1
}

read_current_tag() {
    if [[ -f "$CURRENT_TAG_FILE" ]]; then
        tr -d '[:space:]' <"$CURRENT_TAG_FILE"
    fi
}

write_current_tag() {
    local tag="$1"
    local tmp="$CURRENT_TAG_FILE.tmp.$$"
    printf '%s\n' "$tag" >"$tmp"
    chmod 644 "$tmp"
    mv -f "$tmp" "$CURRENT_TAG_FILE"
}

ensure_db_secrets() {
    [[ -n "${COMPOSE_OVERRIDE:-}" ]] || return 0
    if [[ -z "${DB_SECRETS_DIR:-}" ]]; then
        log "DB_SECRETS_DIR is required when COMPOSE_OVERRIDE is set"
        exit 1
    fi

    mkdir -p "$DB_SECRETS_DIR"
    chmod 700 "$DB_SECRETS_DIR"

    local pw_file="$DB_SECRETS_DIR/postgres-password"
    local pgpass="$DB_SECRETS_DIR/pgpass"

    if [[ ! -f "$pw_file" ]]; then
        # The password stays in shell memory only: it is generated through a
        # pipe and written with a builtin under umask 077, never an argv or a log.
        local password
        password="$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
        (
            umask 077
            printf '%s\n' "$password" >"$pw_file"
            printf '*:*:*:invoicebot:%s\n' "$password" >"$pgpass"
        )
        chmod 600 "$pw_file" "$pgpass"
    fi

    # pgpass is read by the container's bot user (uid 10001), so it must be
    # owned by that uid in the host namespace.
    if [[ "$ENGINE" == podman ]]; then
        podman unshare chown 10001:10001 "$pgpass"
    else
        if ! chown 10001:10001 "$pgpass" 2>/dev/null; then
            log "run as root once: chown 10001:10001 $pgpass"
            exit 1
        fi
    fi
}

ensure_postgres() {
    log "starting postgres"
    compose up -d --no-build postgres >&2
    local deadline=$((SECONDS + HEALTH_TIMEOUT_S))
    local id status
    while ((SECONDS < deadline)); do
        id="$(service_container postgres)"
        if [[ -n "$id" ]]; then
            status="$("$ENGINE" inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id" 2>/dev/null || true)"
            if [[ "$status" == "healthy" || "$status" == "running" ]]; then
                return 0
            fi
        fi
        sleep 2
    done
    log "postgres did not become healthy within ${HEALTH_TIMEOUT_S}s"
    return 1
}

backup_database() {
    local tag="$1"
    local backup="$BACKUP_DIR/pre-$tag.sql.gz"
    local tmp="$BACKUP_DIR/.pre-$tag.sql.gz.tmp"
    mkdir -p "$BACKUP_DIR"
    log "backing up postgres to $backup"
    # Create the file private before any data is written to it.
    : >"$tmp"
    chmod 600 "$tmp"
    if ! compose exec -T postgres pg_dump -U invoicebot -d invoicebot \
        --exclude-table-data=kv | gzip -c >"$tmp"; then
        rm -f "$tmp"
        log "pg_dump failed"
        return 1
    fi
    chmod 600 "$tmp"
    # A retried tag must not replace the dump taken before its first migration.
    if [[ -f "$backup" ]]; then
        if ! mv -f "$backup" "$BACKUP_DIR/pre-$tag-$(date -u -r "$backup" +%Y%m%dT%H%M%S.%NZ).sql.gz"; then
            rm -f "$tmp"
            log "could not keep the earlier dump of $tag"
            return 1
        fi
    fi
    mv -f "$tmp" "$backup"
}

start_app() {
    local image="$1"
    APP_IMAGE="$image" compose up -d --no-build --force-recreate app >&2
}

# Remove old app images: only tags of APP_IMAGE_REPO, never by id and never with
# -f, so another repository's tag and an image in use survive.
prune_images() {
    local running="$1" listing running_id created repo tag id others=0 failed=0
    local -A kept=()
    listing="$("$ENGINE" images --format '{{.CreatedAt}}|{{.Repository}}|{{.Tag}}|{{.ID}}')" || return 1
    listing="$(LC_ALL=C sort -r <<<"$listing")" || return 1
    running_id="$(awk -F'|' -v r="$APP_IMAGE_REPO" -v t="$running" \
        '$2 == r && $3 == t { print $4; exit }' <<<"$listing")"
    # Without the running image in the list, "the others" cannot be told apart.
    [[ -n "$running_id" ]] || return 1
    kept[$running_id]=1

    while IFS='|' read -r created repo tag id; do
        [[ "$repo" == "$APP_IMAGE_REPO" && "$tag" != "<none>" ]] || continue
        [[ -z "${kept[$id]:-}" ]] || continue
        if ((others < KEEP_OTHER_IMAGES)); then
            kept[$id]=1
            others=$((others + 1))
            continue
        fi
        log "removing old image $repo:$tag (created $created)"
        "$ENGINE" rmi "$repo:$tag" </dev/null >/dev/null || failed=1
    done <<<"$listing"
    return "$failed"
}

# Remove old pre-deploy dumps, newest kept. Other files in BACKUP_DIR stay.
prune_dumps() {
    local listing _mtime name tag seen=0 failed=0
    listing="$(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'pre-*.sql.gz' -printf '%T@|%f\n')" || return 1
    listing="$(LC_ALL=C sort -t'|' -k1,1nr <<<"$listing")" || return 1
    while IFS='|' read -r _mtime name; do
        # Only names this script writes: pre-<tag>.sql.gz and a retried tag's pre-<tag>-<time>.sql.gz.
        tag="${name#pre-}"
        [[ "${tag%.sql.gz}" =~ $TAG_RE ]] || continue
        seen=$((seen + 1))
        ((seen > KEEP_DUMPS)) || continue
        log "removing old dump $name"
        rm -f -- "$BACKUP_DIR/$name" || failed=1
    done <<<"$listing"
    return "$failed"
}

deploy_tag() {
    local tag="$1"
    if [[ ! "$tag" =~ $TAG_RE ]]; then
        log "invalid image tag: $tag"
        usage
    fi

    local image="$APP_IMAGE_REPO:$tag"
    local previous
    previous="$(read_current_tag)"
    mkdir -p "$STATE_DIR"
    log "deploying $image (previous: ${previous:-none})"

    if ! refresh_directory "$image"; then
        log "deploy aborted: the config or the store directory is not usable; the running app is untouched"
        exit 1
    fi
    ensure_db_secrets
    if ! ensure_postgres; then
        log "deploy aborted: postgres is not healthy"
        exit 1
    fi
    if ! backup_database "$tag"; then
        log "deploy aborted: no database backup"
        exit 1
    fi

    log "running alembic upgrade head with $image"
    if ! APP_IMAGE="$image" compose run --rm -T --no-deps app alembic upgrade head >&2; then
        log "deploy aborted: migrations failed; the previous app keeps running"
        exit 1
    fi

    log "starting app with $image"
    local healthy=0
    if start_app "$image"; then
        if wait_for_health "$HEALTH_TIMEOUT_S"; then
            healthy=1
        fi
    else
        log "starting the app failed"
    fi

    if ((healthy)); then
        write_current_tag "$tag"
        log "deploy succeeded: $tag"
        # Cleanup never changes the result of a deploy that succeeded.
        prune_images "$tag" || log "warning: could not clean up old images"
        prune_dumps || log "warning: could not clean up old dumps"
        exit 0
    fi

    log "app is not healthy after ${HEALTH_TIMEOUT_S}s; recent logs:"
    compose logs --tail=50 app >&2 || true

    if [[ -n "$previous" ]]; then
        log "rolling back to $previous"
        if start_app "$APP_IMAGE_REPO:$previous" && wait_for_health "$HEALTH_TIMEOUT_S"; then
            log "rollback complete: $previous is healthy"
        else
            log "rollback failed: $previous is not healthy"
        fi
    else
        log "no previous tag recorded; nothing to roll back to"
    fi
    log "deploy failed: $tag"
    exit 1
}

# validate_in_image <image> <config-file> [<directory>]: run check_config.py of
# <image> over a readable copy of <config-file> with the store files beside it:
# those of CONFIG_DIR, or the stores/ and portals/ of <directory> when it is given
# (sunat_sol.yaml always comes from CONFIG_DIR). Returns the check's status.
validate_in_image() {
    local image="$1" candidate="$2" directory="${3:-}"
    # Validate a readable copy: the image runs as an unprivileged user and the
    # candidate's own directory may not be traversable from inside the container.
    local check_dir rc=0
    check_dir="$(mktemp -d)"
    chmod 755 "$check_dir"
    # The app reads these beside config.yaml, and some checks span both (D47).
    local beside
    for beside in stores portals sunat_sol.yaml; do
        local from="$CONFIG_DIR"
        if [[ -n "$directory" && "$beside" != sunat_sol.yaml ]]; then
            from="$directory"
        fi
        if [[ -e "$from/$beside" ]]; then
            cp -r "$from/$beside" "$check_dir/"
        fi
    done
    cp "$candidate" "$check_dir/config.yaml"
    chmod -R a+rX "$check_dir"
    log "validating $candidate with $image"
    local args=(/candidate/config.yaml)
    if [[ -n "$directory" ]]; then
        args+=(--directory /candidate)
    fi
    "$ENGINE" run --rm -v "$check_dir:/candidate:ro" "$image" \
        python scripts/check_config.py "${args[@]}" >&2 || rc=$?
    rm -rf "$check_dir"
    return "$rc"
}

# refresh_directory <image> [<config-file>]: bring the ops repo clone (DIRECTORY_DIR) to the
# newest main, checked first (D258, R-9.6); <config-file> is the one checked with it
# (default: the live config). The running app has the clone
# mounted, so nothing may move it before <image>'s check_config.py passed over a
# snapshot of the new commit; then, and only then, it is fast-forwarded. Any
# failure returns 1 with the clone where it was. DIRECTORY_OFFLINE=1 skips the
# fetch and checks the clone's current commit. Does nothing when DIRECTORY_DIR is empty.
refresh_directory() {
    local image="$1" config_file="${2:-$CONFIG_DIR/config.yaml}"
    [[ -n "$DIRECTORY_DIR" ]] || return 0
    local -a git=(git -C "$DIRECTORY_DIR")
    local target=HEAD

    if ! "${git[@]}" rev-parse --git-dir >/dev/null 2>&1; then
        log "$DIRECTORY_DIR is not a git clone"
        return 1
    fi
    if [[ "$("${git[@]}" rev-parse --abbrev-ref HEAD)" != main ]]; then
        log "the clone is not on main"
        return 1
    fi
    if [[ -n "$("${git[@]}" status --porcelain)" ]]; then
        log "the clone has local changes"
        return 1
    fi
    if [[ -n "$(find "$DIRECTORY_DIR" -path "$DIRECTORY_DIR/.git" -prune -o -type l -print -quit)" ]]; then
        log "the clone holds a symbolic link"
        return 1
    fi
    if [[ "${DIRECTORY_OFFLINE:-}" != 1 ]]; then
        if ! GIT_TERMINAL_PROMPT=0 git -c 'credential.helper=!gh auth git-credential' \
            -C "$DIRECTORY_DIR" fetch -q origin main >&2; then
            log "could not fetch the ops repo"
            return 1
        fi
        target=FETCH_HEAD
    fi
    if [[ "$("${git[@]}" rev-list --count "$target..HEAD")" != 0 ]]; then
        log "the clone has commits that are not in the ops repo"
        return 1
    fi

    local snapshot rc=0
    snapshot="$(mktemp -d)"
    chmod 755 "$snapshot"
    if ! "${git[@]}" archive "$target" | tar -x -C "$snapshot"; then
        rm -rf "$snapshot"
        log "could not export the ops repo snapshot"
        return 1
    fi
    if [[ -n "$(find "$snapshot" -type l -print -quit)" ]]; then
        rm -rf "$snapshot"
        log "the ops repo holds a symbolic link"
        return 1
    fi
    log "checking the store directory at $("${git[@]}" rev-parse --short "$target")"
    validate_in_image "$image" "$config_file" "$snapshot" || rc=$?
    rm -rf "$snapshot"
    if ((rc != 0)); then
        log "the store directory was rejected; the clone stays where it was"
        return 1
    fi
    if [[ "$target" == FETCH_HEAD ]] && ! "${git[@]}" merge -q --ff-only FETCH_HEAD >&2; then
        log "could not move the clone to the checked commit"
        return 1
    fi
}

update_config() {
    local candidate="$1"
    if [[ ! -f "$candidate" ]]; then
        log "candidate config not found: $candidate"
        usage
    fi

    local previous
    previous="$(read_current_tag)"
    if [[ -z "$previous" ]]; then
        log "no deployed image recorded in $CURRENT_TAG_FILE"
        exit 1
    fi
    local image="$APP_IMAGE_REPO:$previous"

    local app_id
    app_id="$(service_container app)"
    if [[ -z "$app_id" ]]; then
        log "app container is not running"
        exit 1
    fi

    if [[ -n "$DIRECTORY_DIR" ]]; then
        # The candidate is checked with the new store directory, which moves with it.
        if ! refresh_directory "$image" "$candidate"; then
            log "config rejected: $candidate, or the store directory is not usable"
            exit 1
        fi
    elif ! validate_in_image "$image" "$candidate"; then
        log "config rejected: $candidate"
        exit 1
    fi

    mkdir -p "$CONFIG_DIR"
    local tmp="$CONFIG_DIR/.config.yaml.tmp.$$"
    cp "$candidate" "$tmp"
    chmod 644 "$tmp"
    mv -f "$tmp" "$CONFIG_DIR/config.yaml"
    log "installed $CONFIG_DIR/config.yaml"

    # Signal PID 1 from inside: `podman kill` marks the container stopped by the
    # user, so the restart policy would not bring back the app a good reload ends (D155).
    "$ENGINE" exec "$app_id" sh -c 'kill -HUP 1' >&2
    log "sent SIGHUP to the app; config reload requested"
    exit 0
}

main() {
    if (($# == 0)); then
        usage
    fi
    case "$1" in
        --config)
            (($# == 2)) || usage
            update_config "$2"
            ;;
        -h | --help)
            log "usage: deploy.sh <image_tag> | deploy.sh --config <candidate.yaml>"
            exit 0
            ;;
        *)
            (($# == 1)) || usage
            deploy_tag "$1"
            ;;
    esac
}

main "$@"
