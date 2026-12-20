#!/usr/bin/env bash
# Watch the Telegram webhook from Telegram's side and repair it (D201), and keep
# WhatsApp's callback on the same tunnel (D237).
#
# Run by invoicebot-webhook-watch.timer. Each run: make sure the current tunnel
# answers, make sure Telegram points at it, then ask the bot CLI whether
# updates are stuck. A stuck webhook restarts the current tunnel, then tries
# the other one, and alerts the owner on the desktop and on Telegram (BR-O11,
# D240) when both fail. Logs go to stdout (the journal).
#
# However the Telegram part ends, WhatsApp's callback is then compared with the
# current tunnel and re-pointed when it differs. A WhatsApp failure is logged
# and alerted on both the desktop and Telegram, and never changes the Telegram
# repair or the exit status. A run that dies on a failed command is alerted
# too, since nothing else watches this script; a missing app container is not,
# and a missing app container or database sends no Telegram message.
#
# Exit: 0 ok or recovered, 1 stuck after every repair or Telegram unreachable,
# other = a command failed (for example 125 when the app container is missing).
#
# PODMAN, TUNNEL and NOTIFY name the commands to run, so tests can stub them.
set -euo pipefail

PODMAN="${PODMAN:-podman}"
TUNNEL="${TUNNEL:-$(dirname "${BASH_SOURCE[0]}")/tunnel.sh}"
NOTIFY="${NOTIFY:-notify-send}"
APP_CONTAINER="invoicebot-live-app-1"
WEBHOOK_PATH="/webhook/telegram"
WHATSAPP_PATH="/webhook/whatsapp"
STUCK=3          # exit code of --check when updates are stuck
CHANNEL_OFF=4    # exit code of `whatsapp webhook` with no WhatsApp channel
NO_CONTAINER=125 # exit code of podman exec when the app container is missing

# 1 once main has chosen its own exit status, so any other non-zero is a death.
deliberate=0

log() {
    printf 'webhook-watch: %s\n' "$*"
}

cli() {
    "$PODMAN" exec "$APP_CONTAINER" invoicebot telegram webhook "$@"
}

whatsapp_cli() {
    "$PODMAN" exec "$APP_CONTAINER" invoicebot whatsapp webhook "$@" 2>&1
}

# Queue BR-O11 to the owner's Telegram through the app; failures are logged
# and change nothing else (D240).
telegram_alert() {
    "$PODMAN" exec "$APP_CONTAINER" invoicebot telegram alert "$1" ||
        log "telegram alert failed"
}

whatsapp_failed() {
    log "whatsapp webhook: $*"
    "$NOTIFY" "invoicebot: WhatsApp webhook not updated" \
        "Check: journalctl --user -u invoicebot-webhook-watch" ||
        log "notify failed"
    telegram_alert whatsapp
}

# Keep WhatsApp's callback on the current tunnel (D237). Runs on exit as
# `sync_whatsapp || true`, which makes bash ignore errexit in here, so every
# failure is handled here.
sync_whatsapp() {
    local out base rc=0
    out="$(whatsapp_cli --info)" || rc=$?
    if ((rc == CHANNEL_OFF)); then
        return 0
    elif ((rc == NO_CONTAINER)); then
        log "whatsapp webhook: app container missing"
        return 0
    elif ((rc != 0)); then
        whatsapp_failed "--info failed with exit $rc: $out"
        return 0
    fi
    if ! base="$("$TUNNEL" url)"; then
        log "whatsapp webhook: no tunnel URL, left as it is"
        return 0
    fi
    if [[ "$(sed -n 's/^url: //p' <<<"$out")" == "$base$WHATSAPP_PATH" ]]; then
        return 0
    fi
    log "re-pointing whatsapp webhook"
    out="$(whatsapp_cli --url "$base$WHATSAPP_PATH")" || rc=$?
    if ((rc != 0)); then
        whatsapp_failed "--url failed with exit $rc: $out"
    fi
}

other_tunnel() {
    if [[ "$1" == funnel ]]; then
        echo cloudflare
    else
        echo funnel
    fi
}

# Point Telegram at the tunnel base URL, whatever it points at now.
point() {
    cli --url "$1$WEBHOOK_PATH"
}

# Bring a tunnel up, re-point the webhook at it and check again.
# Return 0 recovered, STUCK when the tunnel did not come up or the check says
# stuck, any other code from --url or --check as is.
restart() {
    local name="$1" base rc=0
    if ! base="$("$TUNNEL" up "$name")"; then
        log "tunnel $name did not come up"
        return "$STUCK"
    fi
    point "$base" || return $?
    cli --check || rc=$?
    return "$rc"
}

# Put the previous tunnel back after both failed; failures here are ignored.
restore() {
    local name="$1" base
    base="$("$TUNNEL" up "$name")" || return 0
    point "$base" || true
}

# Try the other tunnel; 0 recovered, STUCK both failed, else a failing code.
switch_to() {
    local name="$1" other="$2" rc=0
    log "switching to $other"
    restart "$other" || rc=$?
    if ((rc == 0)); then
        log "webhook recovered on $other"
    elif ((rc == STUCK)); then
        restore "$name"
    fi
    return "$rc"
}

notify_owner() {
    log "webhook still stuck on $1 and $2, notifying"
    "$NOTIFY" "invoicebot: Telegram webhook stuck" \
        "Check: tailscale status; journalctl --user -u invoicebot-cftunnel" ||
        log "notify failed"
    telegram_alert stuck
}

main() {
    local name base info registered rc=0 other

    name="$("$TUNNEL" current)"
    if ! base="$("$TUNNEL" url)"; then
        log "tunnel $name down, starting"
        base="$("$TUNNEL" up "$name")"
    fi

    info="$(cli --info)" || rc=$?
    if ((rc != 0)); then
        log "info failed with exit $rc, nothing touched"
        # Exit 1 is Telegram unreachable, quiet here as at --check; others are a death.
        ((rc != 1)) || deliberate=1
        return "$rc"
    fi
    registered="$(sed -n 's/^url: //p' <<<"$info")"
    if [[ "$registered" != "$base$WEBHOOK_PATH" ]]; then
        log "re-pointing webhook to $name"
        point "$base"
    fi

    cli --check || rc=$?
    if ((rc == 0)); then
        log "webhook ok"
        return 0
    elif ((rc != STUCK)); then
        log "check failed with exit $rc, nothing touched"
        deliberate=1
        return "$rc"
    fi

    log "webhook stuck, restarting $name"
    rc=0
    restart "$name" || rc=$?
    if ((rc == 0)); then
        log "webhook recovered"
        return 0
    elif ((rc != STUCK)); then
        log "check failed with exit $rc, nothing touched"
        deliberate=1
        return "$rc"
    fi

    other="$(other_tunnel "$name")"
    rc=0
    switch_to "$name" "$other" || rc=$?
    if ((rc == 0)); then
        return 0
    elif ((rc != STUCK)); then
        log "check failed with exit $rc, nothing touched"
        deliberate=1
        return "$rc"
    fi

    notify_owner "$name" "$other"
    deliberate=1
    return 1
}

# Say that a command failed before main could finish, then sync WhatsApp.
on_exit() {
    local status=$?
    if ((status != 0 && status != NO_CONTAINER && !deliberate)); then
        log "died with exit $status, notifying"
        "$NOTIFY" "invoicebot: webhook watch failed" \
            "Check: journalctl --user -u invoicebot-webhook-watch" ||
            log "notify failed"
        telegram_alert died
    fi
    sync_whatsapp || true
}

trap on_exit EXIT
main "$@"
