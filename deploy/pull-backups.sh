#!/bin/sh
# Pull database dumps from the VPS to this machine (the backup host).
# The VPS never connects out: this host fetches over SSH, so a compromised VPS
# cannot reach or delete the copies. See docs/runbook.md ("Off-host backups").
#
#   pull-backups.sh            fetch new dumps, verify them, apply retention
#   pull-backups.sh --status   exit 1 if the last successful pull is too old
#
# Settings (environment variables):
#   BACKUP_SSH_TARGET     required, e.g. backup-reader@vps.example.com
#   BACKUP_REMOTE_PATH    path on the VPS, default "." (the root of a restricted rrsync key)
#   BACKUP_LOCAL_DIR      default ~/metalarchive-backups
#   BACKUP_SSH_KEY        private key file (optional)
#   BACKUP_SSH_PORT       default 22
#   BACKUP_SSH_OPTS       extra ssh options (word-split), e.g. "-o UserKnownHostsFile=/path"
#   BACKUP_MAX_AGE_HOURS  --status threshold, default 36
#   BACKUP_PRUNE_ARGS     extra args for prune_backups.py (default keeps 14 daily/8 weekly/12 monthly)
#   BACKUP_NOTIFY         set to 1 to show a macOS notification on failure
set -eu

here=$(cd "$(dirname "$0")" && pwd)
LOCAL="${BACKUP_LOCAL_DIR:-$HOME/metalarchive-backups}"
REMOTE_PATH="${BACKUP_REMOTE_PATH:-.}"
MAX_AGE_HOURS="${BACKUP_MAX_AGE_HOURS:-36}"
PG_RESTORE="${BACKUP_PG_RESTORE:-pg_restore}"

log() { printf '%s [pull-backups] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

if [ "${1:-}" = "--status" ]; then
  [ -f "$LOCAL/last_success" ] || { log "no successful pull recorded in $LOCAL"; exit 1; }
  last=$(cat "$LOCAL/last_success")
  age_h=$(( ( $(date +%s) - last ) / 3600 ))
  newest=$(ls -1 "$LOCAL" 2>/dev/null | grep -E '^metrics_[0-9]{8}_[0-9]{6}\.dump$' | sort | tail -1 || true)
  log "last successful pull ${age_h}h ago; newest dump: ${newest:-none}"
  [ "$age_h" -le "$MAX_AGE_HOURS" ] || { log "STALE: older than ${MAX_AGE_HOURS}h"; exit 1; }
  exit 0
fi

: "${BACKUP_SSH_TARGET:?set BACKUP_SSH_TARGET, e.g. backup-reader@vps.example.com}"

fail() {
  log "FAILED: $*" >&2
  if [ "${BACKUP_NOTIFY:-0}" = "1" ] && command -v osascript >/dev/null 2>&1; then
    osascript -e 'display notification "Backup pull failed, see the log" with title "metalarchive"' >/dev/null 2>&1 || true
  fi
  exit 1
}

mkdir -p "$LOCAL/.incoming" "$LOCAL/quarantine"
# one run at a time (launchd can overlap a slow run with the next)
if ! mkdir "$LOCAL/.lock" 2>/dev/null; then
  fail "another pull is running (remove $LOCAL/.lock if it is stale)"
fi
trap 'rmdir "$LOCAL/.lock" 2>/dev/null || true' EXIT INT TERM

ssh_cmd="ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 -p ${BACKUP_SSH_PORT:-22}"
[ -n "${BACKUP_SSH_KEY:-}" ] && ssh_cmd="$ssh_cmd -i $BACKUP_SSH_KEY -o IdentitiesOnly=yes"
[ -n "${BACKUP_SSH_OPTS:-}" ] && ssh_cmd="$ssh_cmd $BACKUP_SSH_OPTS"

touch "$LOCAL/seen.txt"

# 1. what does the VPS have? (completed dumps only: the backup job writes *.tmp and renames when done)
listing=$(rsync -e "$ssh_cmd" --list-only "$BACKUP_SSH_TARGET:$REMOTE_PATH/" 2>&1) \
  || fail "could not list $BACKUP_SSH_TARGET:$REMOTE_PATH ($listing)"
remote=$(printf '%s\n' "$listing" | awk '{print $NF}' | grep -E '^metrics_[0-9]{8}_[0-9]{6}\.dump$' | sort || true)

# 2. fetch what we have never seen (names pruned here stay in seen.txt, so they are not re-fetched)
fetched=0
failures=""
for name in $remote; do
  grep -qxF "$name" "$LOCAL/seen.txt" && continue
  log "fetching $name"
  if ! rsync -e "$ssh_cmd" -t "$BACKUP_SSH_TARGET:$REMOTE_PATH/$name" "$LOCAL/.incoming/$name"; then
    log "download of $name failed" >&2; failures="$failures $name"; continue
  fi

  # 3. verify before it counts as a backup
  f="$LOCAL/.incoming/$name"
  problem=""
  [ -s "$f" ] || problem="empty file"
  [ -z "$problem" ] && [ "$(head -c 5 "$f")" = "PGDMP" ] || problem="${problem:-not a pg_dump custom-format file}"
  if [ -z "$problem" ] && command -v "$PG_RESTORE" >/dev/null 2>&1; then
    "$PG_RESTORE" --list "$f" >/dev/null 2>&1 || problem="pg_restore --list cannot read it"
  fi
  if [ -n "$problem" ]; then
    # keep going: one bad dump must not block newer good ones. It is retried (and
    # reported) on every run until it is gone from the VPS or you deal with it.
    mv "$f" "$LOCAL/quarantine/$name"
    log "$name failed verification ($problem); moved to quarantine/" >&2
    failures="$failures $name"
    continue
  fi
  mv "$f" "$LOCAL/$name"
  echo "$name" >> "$LOCAL/seen.txt"
  fetched=$((fetched + 1))
done
log "fetched $fetched new dump(s); the VPS has $(printf '%s\n' "$remote" | grep -c . || true)"

# 4. retention (runs even after failures: it only removes dumps already kept and verified)
# shellcheck disable=SC2086
python3 "$here/prune_backups.py" "$LOCAL" ${BACKUP_PRUNE_ARGS:-} || fail "retention step failed"

[ -z "$failures" ] || fail "not stored:$failures"
date +%s > "$LOCAL/last_success"
log "ok"
