#!/bin/bash
export HOME=~
export PATH="$HOME/node/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# Wait for background Workflow subagents instead of killing them 10min after the last turn (r13 aborted 2026-12-20 21:17).
export CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0
BASE="$HOME/claude-code"
AP="$BASE/autopilot"
LOG="$AP/rescan.log"
LOCK="$AP/.rescan.lock"
mkdir -p "$AP"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "$(date '+%F %T') SKIP locked" >> "$LOG"
  exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT
cd "$BASE/scratch" || exit 1
echo "==== $(date '+%F %T') START" >> "$LOG"
"$HOME/.local/bin/claude-agent" -p "$(cat "$AP/RESCAN_PROMPT.txt")" --dangerously-skip-permissions --max-turns 150 >> "$LOG" 2>&1 &
CPID=$!
( sleep 2400; kill -TERM $CPID 2>/dev/null ) &
WPID=$!
wait $CPID
rc=$?
kill $WPID 2>/dev/null
echo "==== $(date '+%F %T') END rc=$rc" >> "$LOG"
tail -c 200000 "$LOG" > "$AP/.rstail.tmp" && mv "$AP/.rstail.tmp" "$LOG"
exit 0