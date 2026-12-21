#!/bin/bash
export HOME=~
export PATH="$HOME/node/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
BASE="$HOME/claude-code"
AP="$BASE/autopilot"
LOG="$AP/heartbeat.log"
LOCK="$AP/.heartbeat.lock"
mkdir -p "$AP"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "$(date '+%F %T') SKIP locked" >> "$LOG"
  exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT
cd "$BASE/scratch" || exit 1
echo "==== $(date '+%F %T') START" >> "$LOG"
"$HOME/.local/bin/claude-agent" -p "$(cat "$AP/HEARTBEAT_PROMPT.txt")" --dangerously-skip-permissions --max-turns 80 >> "$LOG" 2>&1 &
CPID=$!
( sleep 1100; kill -TERM $CPID 2>/dev/null ) &
WPID=$!
wait $CPID
rc=$?
kill $WPID 2>/dev/null
echo "==== $(date '+%F %T') END rc=$rc" >> "$LOG"
tail -c 200000 "$LOG" > "$AP/.hbtail.tmp" && mv "$AP/.hbtail.tmp" "$LOG"
exit 0