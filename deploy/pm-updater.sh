#!/usr/bin/env bash
# CI-gated deploy for pm. Run every 2 minutes by pm-updater.timer as the ubuntu user.
#
# Only a commit on origin/main whose GitHub check run "pm-tests" finished with "success" is built
# and started. If the new container fails its smoke check, the previous version is restarted.
# One line per outcome is appended to ~/pm-deploy/deploy.log. Nothing here prints secrets.
set -euo pipefail

DIR="${PM_DEPLOY_DIR:-/home/ubuntu/pm-deploy}"
REPO="saad-designs/PORTFOLIO-AGENT"
LOG="$DIR/deploy.log"
DEPLOYED_FILE="$DIR/.deployed_sha"
FAILED_FILE="$DIR/.failed_shas"
LAST_MSG_FILE="$DIR/.last_msg"
PM_ENV_FILE="${PM_ENV:-$DIR/pm.env}"

log() {
  printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOG"
  printf '%s' "$*" > "$LAST_MSG_FILE"
}

# Same message as last time (for example "waiting for CI" on every tick): do not repeat it.
log_once() {
  if [ -f "$LAST_MSG_FILE" ] && [ "$(cat "$LAST_MSG_FILE")" = "$*" ]; then
    return 0
  fi
  log "$*"
}

dc() {
  docker compose --env-file "$PM_ENV_FILE" -p pm -f "$DIR/deploy/compose.pm.yml" "$@"
}

# Prints one of: success, failure, pending, none, unknown
ci_state() {
  local body
  if ! body="$(curl -fsS --max-time 20 -H 'Accept: application/vnd.github+json' \
      "https://api.github.com/repos/$REPO/commits/$1/check-runs?check_name=pm-tests" 2>/dev/null)"; then
    echo unknown
    return 0
  fi
  printf '%s' "$body" | python3 -c '
import json, sys
try:
    runs = json.load(sys.stdin).get("check_runs") or []
except Exception:
    print("unknown")
    sys.exit(0)
runs = [r for r in runs if r.get("name") == "pm-tests"]
if not runs:
    print("none")
elif any(r.get("status") == "completed" and r.get("conclusion") == "success" for r in runs):
    print("success")
elif any(r.get("status") != "completed" for r in runs):
    print("pending")
elif any(r.get("conclusion") in ("failure", "timed_out", "startup_failure") for r in runs):
    print("failure")
else:
    print("pending")
' || echo unknown
}

remember_failed() {
  printf '%s\n' "$1" >> "$FAILED_FILE"
}

prune_images() {
  local tag
  docker images pm-api --format '{{.Tag}}' | tail -n +4 | while read -r tag; do
    [ -n "$tag" ] && docker rmi "pm-api:$tag" >/dev/null 2>&1 || true
  done
  docker image prune -f >/dev/null 2>&1 || true
}

# Apply a changed Caddy config when deploy/caddy differs between two commits (the bind mount is a
# directory, so the checkout is visible inside the container, but Caddy only reads it on start or
# reload). The new file is validated first in a standalone throwaway container (plain `docker run`,
# not `compose run`, which would try to take the running Caddy's fixed IP and always fail): an
# invalid Caddyfile is never loaded, the running Caddy keeps serving its current config, and the
# pm-api deploy still counts. A graceful reload is preferred; a recreate is the fallback.
caddy_refresh() {
  if git diff --quiet "$1" "$2" -- deploy/caddy 2>/dev/null; then
    return 0
  fi
  if ! docker run --rm -v "$DIR/deploy/caddy:/etc/caddy:ro" caddy:2.8.4 \
      caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile \
      >> "$DIR/build.log" 2>&1; then
    log "Caddyfile invalid, keeping current Caddy (see build.log)"
    return 0
  fi
  if dc exec -T caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile \
      >> "$DIR/build.log" 2>&1; then
    return 0
  fi
  dc up -d --force-recreate caddy >> "$DIR/build.log" 2>&1 || true
}

rollback() {
  local prev="$1" sha="$2"
  if [ -z "$prev" ]; then
    dc stop pm-api >/dev/null 2>&1 || true
    log "deploy failed for $sha, no previous version"
    return 0
  fi
  export PM_TAG="$prev"
  git checkout --quiet --force --detach "$prev" || true
  if ! docker image inspect "pm-api:$prev" >/dev/null 2>&1; then
    dc stop pm-api >/dev/null 2>&1 || true
    log "deploy failed for $sha, previous image $prev is gone, cannot roll back"
    return 0
  fi
  if dc up -d >/dev/null 2>&1; then
    caddy_refresh "$sha" "$prev"
    if dc exec -T pm-api python -m pm.smoke --url http://127.0.0.1:8001 --timeout 60 \
        >> "$DIR/build.log" 2>&1; then
      log "deploy failed for $sha, rolled back to $prev"
    else
      log "deploy failed for $sha, rolled back to $prev but it is not healthy either (see build.log)"
    fi
  else
    log "deploy failed for $sha, rollback to $prev also failed (run: docker compose -p pm ps)"
  fi
}

main() {
  mkdir -p "$DIR"
  touch "$LOG" "$FAILED_FILE"

  # Two timer runs must never overlap.
  exec 9>"$DIR/.lock"
  if ! flock -n 9; then
    exit 0
  fi

  cd "$DIR"

  if [ ! -f "$PM_ENV_FILE" ]; then
    log_once "pm.env not found at $PM_ENV_FILE, not deploying (see RUNBOOK)"
    exit 0
  fi

  if ! git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 fetch --quiet origin main; then
    log_once "git fetch failed, will retry"
    exit 0
  fi
  SHA="$(git rev-parse origin/main)"
  if ! [[ "$SHA" =~ ^[0-9a-f]{40}$ ]]; then
    log_once "unexpected commit id from git, not deploying"
    exit 0
  fi

  PREV=""
  if [ -f "$DEPLOYED_FILE" ]; then
    PREV="$(tr -d '[:space:]' < "$DEPLOYED_FILE")"
  fi
  if [ "$SHA" = "$PREV" ]; then
    exit 0
  fi
  if grep -qx "$SHA" "$FAILED_FILE"; then
    exit 0
  fi

  STATE="$(ci_state "$SHA")"
  case "$STATE" in
    success) ;;
    failure)
      remember_failed "$SHA"
      log "CI failed for $SHA, not deploying"
      exit 0
      ;;
    *)
      log_once "waiting for CI on $SHA"
      exit 0
      ;;
  esac

  log "CI passed for $SHA, deploying"

  if ! git checkout --quiet --force --detach "$SHA"; then
    log_once "git checkout failed for $SHA, will retry"
    exit 0
  fi

  if ! docker build --build-arg "PM_GIT_SHA=$SHA" -t "pm-api:$SHA" -f pm/Dockerfile pm \
      > "$DIR/build.log" 2>&1; then
    remember_failed "$SHA"
    log "docker build failed for $SHA, running version untouched (see build.log; to retry: empty .failed_shas)"
    exit 0
  fi

  export PM_TAG="$SHA"
  if dc up -d >> "$DIR/build.log" 2>&1 \
      && dc exec -T pm-api python -m pm.smoke --url http://127.0.0.1:8001 --timeout 90 \
         >> "$DIR/build.log" 2>&1; then
    printf '%s\n' "$SHA" > "$DEPLOYED_FILE"
    if [ -n "$PREV" ]; then caddy_refresh "$PREV" "$SHA"; fi
    prune_images || true
    log "deployed $SHA"
  else
    remember_failed "$SHA"
    rollback "$PREV" "$SHA"
  fi
}

# Everything is inside main so bash has parsed the whole script before the checkout below can
# replace this file on disk.
main "$@"
exit 0
