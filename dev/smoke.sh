#!/usr/bin/env bash
# End-to-end smoke test of the image under Render free-plan memory limits.
#
#   dev/smoke.sh [image]        # default image: hermes-render-box:smoke
#   DOCKER=podman dev/smoke.sh  # podman works too
#
# Builds nothing: build the image first (`docker build -t hermes-render-box:smoke .`).
# Starts a throwaway S3 server (SeaweedFS) and a mock LLM, then checks that:
#   1. the container boots under a 512 MB cap and /api/status turns healthy
#   2. the Webapp sits behind sign-in (GET / redirects to /login)
#   3. the gateway answers an agent turn with a tool call (via the mock LLM)
#   4. the sidecar uploads a backup, and a final one on SIGTERM
#   5. a fresh container with no volume restores that conversation from S3
#   6. nothing was OOM-killed
#
# SMOKE_CPUS caps CPU (e.g. 0.1 to mimic the free plan; much slower).
set -euo pipefail

DOCKER="${DOCKER:-docker}"
IMAGE="${1:-hermes-render-box:smoke}"
CPUS="${SMOKE_CPUS:-}"
BOOT_TIMEOUT="${SMOKE_BOOT_TIMEOUT:-1200}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ID="hrb-smoke-$$"
NET="$ID-net"
S3_IMAGE="docker.io/chrislusf/seaweedfs:4.55"
PY_IMAGE="docker.io/library/python:3.12-slim"
S3_KEY="smokeaccess"
S3_SECRET="smoke/secret+chars"   # exercises escaping in the curl config
API_KEY="smoke-api-key-0123456789abcdef"

log() { printf '\n==> %s\n' "$*"; }
fail() {
  printf '\nFAIL: %s\n' "$*" >&2
  for c in "$ID-hermes" "$ID-hermes2"; do
    if "$DOCKER" container inspect "$c" >/dev/null 2>&1; then
      echo "--- last logs of $c ---" >&2
      "$DOCKER" logs --tail 80 "$c" >&2 2>&1 || true
    fi
  done
  exit 1
}
cleanup() {
  "$DOCKER" rm -f "$ID-hermes" "$ID-hermes2" "$ID-s3" "$ID-mock" >/dev/null 2>&1 || true
  "$DOCKER" network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Wait until "$@" succeeds, up to $1 seconds.
wait_for() {
  local timeout=$1; shift
  local start=$SECONDS
  until "$@" >/dev/null 2>&1; do
    (( SECONDS - start > timeout )) && return 1
    sleep 5
  done
}

log "network + S3 (SeaweedFS) + mock LLM"
"$DOCKER" network create "$NET" >/dev/null
s3cfg="$(mktemp -d)"
printf '{"identities":[{"name":"smoke","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}' \
  "$S3_KEY" "$S3_SECRET" > "$s3cfg/s3.json"
chmod -R a+rX "$s3cfg"
"$DOCKER" run -d --name "$ID-s3" --network "$NET" --network-alias s3 \
  -v "$s3cfg:/cfg:ro,Z" "$S3_IMAGE" server -ip.bind=0.0.0.0 -s3 -s3.config=/cfg/s3.json >/dev/null
"$DOCKER" run -d --name "$ID-mock" --network "$NET" --network-alias mock \
  -v "$ROOT/dev/mock_llm.py:/mock_llm.py:ro,Z" "$PY_IMAGE" python3 /mock_llm.py 18080 >/dev/null

# The bucket is created from inside the network with the Hermes image's curl.
s3_curl() {
  "$DOCKER" run --rm --network "$NET" --entrypoint curl "$IMAGE" -sS -o /dev/null -w '%{http_code}' \
    --aws-sigv4 "aws:amz:us-east-1:s3" --user "$S3_KEY:$S3_SECRET" "$@"
}
create_bucket() { [ "$(s3_curl -X PUT http://s3:8333/hermes-state)" = 200 ]; }
wait_for 120 create_bucket || fail "S3 server did not come up"

env_args=(
  -e PORT=10000
  -e RENDER_EXTERNAL_URL=http://127.0.0.1:10000
  -e HERMES_DASHBOARD_BASIC_AUTH_USERNAME=admin
  -e HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=smoke-password
  -e HERMES_DASHBOARD_BASIC_AUTH_SECRET=0123456789abcdef0123456789abcdef
  -e API_SERVER_KEY="$API_KEY"
  -e OPENAI_API_KEY=sk-mock
  -e HERMES_RENDER_PROVIDER=custom
  -e HERMES_RENDER_MODEL=mock-model
  -e HERMES_RENDER_BASE_URL=http://mock:18080/v1
  -e STATE_S3_ENDPOINT=http://s3:8333
  -e STATE_S3_BUCKET=hermes-state
  -e STATE_S3_REGION=us-east-1
  -e STATE_S3_ACCESS_KEY_ID="$S3_KEY"
  -e STATE_S3_SECRET_ACCESS_KEY="$S3_SECRET"
  -e STATE_FIRST_BACKUP_DELAY=30
  -e STATE_BACKUP_INTERVAL=60
  -e KEEPALIVE=1
  -e KEEPALIVE_INTERVAL=60
)
limits=(--memory=512m --memory-swap=512m)
[ -n "$CPUS" ] && limits+=(--cpus="$CPUS")

run_hermes() {
  "$DOCKER" run -d --name "$1" --network "$NET" "${limits[@]}" "${env_args[@]}" "$IMAGE" >/dev/null
}
in_c() { local c=$1; shift; "$DOCKER" exec "$c" "$@"; }
healthy() { in_c "$1" curl -sf -m 10 -o /dev/null http://127.0.0.1:10000/api/status; }
logs_have() { "$DOCKER" logs "$1" 2>&1 | grep -- "$2" >/dev/null; }  # no -q: SIGPIPE under pipefail
oom_kills() { in_c "$1" sh -c 'grep "^oom_kill " /sys/fs/cgroup/memory.events | cut -d" " -f2'; }
# Anonymous (non-reclaimable) memory; memory.peak would include page cache.
anon_mb() { in_c "$1" sh -c 'grep "^anon " /sys/fs/cgroup/memory.stat' | awk '{printf "%d", $2/1048576}'; }
pineapples() {
  in_c "$1" /opt/hermes/.venv/bin/python -I -c "
import sqlite3
c = sqlite3.connect('file:/opt/data/state.db?mode=ro', uri=True)
print(c.execute(\"select count(*) from messages where content like '%PINEAPPLE%'\").fetchone()[0])"
}

log "boot 1 (fresh S3, 512 MB cap${CPUS:+, $CPUS CPU})"
C1="$ID-hermes"
run_hermes "$C1"
SECONDS=0
wait_for "$BOOT_TIMEOUT" healthy "$C1" || fail "webapp not healthy after ${BOOT_TIMEOUT}s"
echo "healthy after ${SECONDS}s"
logs_have "$C1" "state-sync: no backup at" || fail "restore step did not report a fresh start"
logs_have "$C1" "patched /opt/data/config.yaml" || fail "config patch did not run"

redirect="$(in_c "$C1" curl -s -o /dev/null -w '%{http_code} %{redirect_url}' http://127.0.0.1:10000/)"
echo "GET / -> $redirect"
[[ "$redirect" == 302*"/login"* ]] || fail "Webapp is not behind sign-in"

log "agent turn with a tool call"
reply="$(in_c "$C1" curl -sS -m 900 http://127.0.0.1:8642/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"hermes-agent","messages":[{"role":"user","content":"TOOL please remember PINEAPPLE"}]}')"
echo "$reply" | head -c 300; echo
[[ "$reply" == *"Mock reply"* ]] || fail "unexpected chat completion response"
[ "$(pineapples "$C1")" -ge 1 ] || fail "turn was not stored in state.db"

log "periodic backup"
wait_for 300 logs_have "$C1" "state-sync: backed up" || fail "no periodic backup within 300s"

log "SIGTERM -> final backup"
anon1="$(anon_mb "$C1")"; oom1="$(oom_kills "$C1")"
"$DOCKER" stop -t 30 "$C1" >/dev/null
logs_have "$C1" "SIGTERM: final backup" || fail "sidecar did not run a final backup"
[ "$("$DOCKER" logs "$C1" 2>&1 | grep -c 'state-sync: backed up')" -ge 2 ] || fail "final backup did not upload"

log "boot 2 (restore from S3, no volume)"
C2="$ID-hermes2"
run_hermes "$C2"
wait_for "$BOOT_TIMEOUT" healthy "$C2" || fail "second boot not healthy"
logs_have "$C2" "state-sync: restored" || fail "second boot did not restore from S3"
[ "$(pineapples "$C2")" -ge 1 ] || fail "restored state.db is missing the earlier turn"
anon2="$(anon_mb "$C2")"; oom2="$(oom_kills "$C2")"

log "memory"
echo "boot 1: anon ${anon1} MB after a turn, oom_kill ${oom1}"
echo "boot 2: anon ${anon2} MB after restore, oom_kill ${oom2}"
if [ "$oom1" != 0 ] || [ "$oom2" != 0 ]; then fail "OOM kill inside the 512 MB cap"; fi

log "PASS"
