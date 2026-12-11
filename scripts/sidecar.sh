#!/bin/sh
# Render free-plan sidecar, run by s6 as the `render-sidecar` longrun.
#
# Loop:
#   - every STATE_BACKUP_INTERVAL seconds (default 600): state-sync.py backup
#   - every KEEPALIVE_INTERVAL seconds (default 600): GET $RENDER_EXTERNAL_URL/api/status
# On SIGTERM (deploy, restart, spin-down): one final backup, then exit.
#
# Both halves are no-ops unless configured: backups need STATE_S3_* vars,
# keep-alive needs KEEPALIVE=1 (and Render's RENDER_EXTERNAL_URL).

set -u

SYNC="/opt/hermes/.venv/bin/python -I /opt/render-tools/state-sync.py"
BACKUP_INTERVAL="${STATE_BACKUP_INTERVAL:-600}"
KEEPALIVE_INTERVAL="${KEEPALIVE_INTERVAL:-600}"
FIRST_BACKUP_DELAY="${STATE_FIRST_BACKUP_DELAY:-300}"

log() { echo "[render-tools] sidecar: $*" >&2; }

backup_enabled=0
if [ -n "${STATE_S3_BUCKET:-}" ]; then backup_enabled=1; fi
keepalive_enabled=0
case "${KEEPALIVE:-0}" in 1|true|yes) [ -n "${RENDER_EXTERNAL_URL:-}" ] && keepalive_enabled=1 ;; esac

log "backups=$backup_enabled (every ${BACKUP_INTERVAL}s) keepalive=$keepalive_enabled (every ${KEEPALIVE_INTERVAL}s)"

if [ "$backup_enabled" = 0 ] && [ "$keepalive_enabled" = 0 ]; then
  exec sleep infinity
fi

final_backup() {
  if [ "$backup_enabled" = 1 ]; then
    log "SIGTERM: final backup"
    $SYNC backup || log "final backup failed"
  fi
  exit 0
}
trap final_backup TERM INT

now() { date +%s; }
start=$(now)
next_backup=$((start + FIRST_BACKUP_DELAY))
next_ping=$((start + KEEPALIVE_INTERVAL))

while :; do
  # Sleep in short slices so SIGTERM is handled promptly (sh runs traps
  # only between commands; `wait` on a background sleep is interruptible).
  sleep 15 &
  wait $!
  t=$(now)
  if [ "$backup_enabled" = 1 ] && [ "$t" -ge "$next_backup" ]; then
    $SYNC backup || log "backup failed (will retry next interval)"
    next_backup=$((t + BACKUP_INTERVAL))
  fi
  if [ "$keepalive_enabled" = 1 ] && [ "$t" -ge "$next_ping" ]; then
    # Goes out through Render's edge and back in, which counts as inbound
    # traffic for the free plan's 15-minute idle timer.
    curl -fsS -o /dev/null --max-time 30 "${RENDER_EXTERNAL_URL%/}/api/status" \
      || log "keep-alive ping failed"
    next_ping=$((t + KEEPALIVE_INTERVAL))
  fi
done
