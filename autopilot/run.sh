#!/bin/bash
export HOME=~
export PATH="$HOME/node/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
BASE="$HOME/claude-code"
AP="$BASE/autopilot"
LOG="$AP/autopilot.log"
LOCK="$AP/.lock"
mkdir -p "$AP"
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "$(date '+%F %T') SKIP locked" >> "$LOG"
  exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT
cd "$BASE/scratch" || exit 1
ALLOW="Read,Edit,Write,WebSearch,WebFetch,TodoWrite,Bash(ssh:*),Bash(date:*),Bash(cat:*),Bash(ls:*),Bash(head:*),Bash(tail:*),Bash(grep:*),Bash(find:*),Bash(wc:*),Bash(python3:*),Bash(scp:*),Bash(diff:*),Bash(sed:*)"
echo "==== $(date '+%F %T') START" >> "$LOG"
"$HOME/.local/bin/claude-agent" -p "$(cat "$AP/PROMPT.txt")" --dangerously-skip-permissions --max-turns 160 >> "$LOG" 2>&1 &
CPID=$!
( sleep 2100; kill -TERM $CPID 2>/dev/null ) &
WPID=$!
wait $CPID
rc=$?
kill $WPID 2>/dev/null
echo "==== $(date '+%F %T') END rc=$rc" >> "$LOG"
tail -c 300000 "$LOG" > "$AP/.tail.tmp" && mv "$AP/.tail.tmp" "$LOG"
exit 0