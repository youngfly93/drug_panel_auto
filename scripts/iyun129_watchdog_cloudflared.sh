#!/usr/bin/env bash
# Monitor either panel HTTP/2 connector without origin-to-public hairpin probes.

set -euo pipefail

RUNTIME_DIR="${RUNTIME_DIR:-/media/desk16/iy12922/apps/reportgen-web-runtime}"
DEPLOYMENT_ENV="${DEPLOYMENT_ENV:-$RUNTIME_DIR/deployment.env}"
if [ -f "$DEPLOYMENT_ENV" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$DEPLOYMENT_ENV"
    set +a
fi

CLOUDFLARED_TOKEN_FILE="${CLOUDFLARED_TOKEN_FILE:-/media/desk16/iy12922/.cloudflared/panel-reportgen.token}"
if [ "${0##*/}" = watchdog_panel_cloudflared_standby.sh ]; then
    name=panel-cloudflared-standby
    METRICS_URL="${STANDBY_METRICS_URL:-http://127.0.0.1:20243/metrics}"
    RESTART_THRESHOLD="${TUNNEL_RESTART_THRESHOLD:-1}"
    START_SCRIPT="$RUNTIME_DIR/start_panel_cloudflared_standby.sh"
else
    name=panel-cloudflared
    METRICS_URL="${TUNNEL_METRICS_URL:-http://127.0.0.1:20242/metrics}"
    RESTART_THRESHOLD="${TUNNEL_RESTART_THRESHOLD:-3}"
    START_SCRIPT="$RUNTIME_DIR/start_panel_cloudflared.sh"
fi
LOG_MAX_BYTES="${LOG_MAX_BYTES:-5242880}"
PID_FILE="$RUNTIME_DIR/$name.pid"
FAIL_FILE="$RUNTIME_DIR/$name-fail-count"
LAST_RECONNECT="$RUNTIME_DIR/$name-last-stall-restart"
LOG_DIR="$RUNTIME_DIR/logs"
LOG_FILE="$LOG_DIR/$name-watchdog.log"

mkdir -p "$LOG_DIR"
# The two cron entries are staggered. Do not recycle both connectors at once.
exec 9>"$RUNTIME_DIR/panel-cloudflared-recovery.lock"
flock -n 9 || exit 0
if [ -f "$LOG_FILE" ] && [ "$(wc -c < "$LOG_FILE")" -gt "$LOG_MAX_BYTES" ]; then
    mv -f "$LOG_FILE" "$LOG_FILE.1"
fi
log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG_FILE"; }

if [ ! -s "$CLOUDFLARED_TOKEN_FILE" ]; then
    log "connector fail token_missing"
    exit 0
fi

connection_count() {
    curl -fsS --max-time 3 "$METRICS_URL" 2>/dev/null |
        awk '$1 == "cloudflared_tunnel_ha_connections" {print int($2)}'
}

# cloudflared may count blackholed HTTP/2 sessions as connected for minutes.
# A quiet, acknowledged socket is fine. If the sample is incomplete or ss
# cannot report TCP_INFO, keep the original metrics-based health decision.
all_edges_stalled() {
    ss -HntiOp '( dport = :7844 )' 2>/dev/null |
        awk -v pid="$1" -v expected="$2" '
        $1 == "ESTAB" && index($0, "\"cloudflared\",pid=" pid ",") {
            seen++
            delete info
            for (i = 6; i <= NF; i++) {
                split($i, pair, ":")
                info[pair[1]] = pair[2] + 0
            }
            if ($3 > 0 && info["unacked"] > 0 && info["backoff"] >= 2 &&
                info["lastack"] >= 60000 && info["lastrcv"] >= 60000)
                stalled++
        }
        END { exit !(expected > 0 && seen >= expected && stalled == seen) }'
}

pid="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -n "$pid" && ! "$pid" =~ ^[1-9][0-9]*$ ]]; then
    log "connector invalid pid file"
    exit 1
fi
connections="$(connection_count || true)"
reason=disconnected
if [ -n "${pid:-}" ] && kill -0 "$pid" 2>/dev/null && \
        [ "${connections:-0}" -ge 1 ]; then
    if ! all_edges_stalled "$pid" "$connections"; then
        rm -f "$FAIL_FILE"
        log "connector ok pid=$pid connections=$connections protocol=http2"
        exit 0
    fi
    sleep 3
    connections="$(connection_count || true)"
    if ! all_edges_stalled "$pid" "${connections:-0}"; then
        rm -f "$FAIL_FILE"
        log "connector stall unconfirmed pid=$pid"
        exit 0
    fi
    reason=tcp_stall
    now="$(date +%s)"
    last="$(cat "$LAST_RECONNECT" 2>/dev/null || echo 0)"
    if [[ "$last" =~ ^[0-9]+$ ]] && (( now >= last && now - last < 180 )); then
        log "connector tcp_stall cooldown pid=$pid"
        exit 0
    fi
fi

failures="$(cat "$FAIL_FILE" 2>/dev/null || echo 0)"
failures=$((failures + 1))
printf '%s\n' "$failures" > "$FAIL_FILE"
if [ -n "${pid:-}" ] && kill -0 "$pid" 2>/dev/null && \
        [ "$failures" -lt "$RESTART_THRESHOLD" ]; then
    log "connector warn pid=$pid connections=${connections:-0} failures=$failures"
    exit 0
fi

# The launcher stops the process named by the PID file. Never stop a new
# connector or an unrelated process that has reused a PID.
if [ "$(cat "$PID_FILE" 2>/dev/null || true)" != "$pid" ]; then
    log "connector changed during check"
    exit 0
fi
if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null &&
        [ "$(cat "/proc/$pid/comm" 2>/dev/null || true)" != cloudflared ]; then
    log "connector pid mismatch pid=$pid"
    exit 1
fi
if [ "$reason" = tcp_stall ]; then
    printf '%s\n' "$now" > "$LAST_RECONNECT"
fi
log "connector restart pid=${pid:-none} connections=${connections:-0} failures=$failures reason=$reason"
# Close the lock descriptor before the launcher starts the long-lived daemon.
if bash "$START_SCRIPT" 9>&- >> "$LOG_FILE" 2>&1; then
    rm -f "$FAIL_FILE"
    log "connector restart_ok"
else
    log "connector restart_failed"
fi
