#!/bin/bash
# basalt_watchdog (launchd 300s): check 8 Basalt endpoints /health; if down -> restart remote serve (SYSTEM task) + rebuild ssh tunnel.
export HOME=~
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:$HOME/node/bin
LOG=$HOME/claude-code/scratch/local_scout/basalt_watchdog.log
SSH="ssh -o BatchMode=yes -o ConnectTimeout=6 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
say(){ echo "$(date '+%F %T') $*" >> "$LOG"; }
healthy(){ curl -s -m 5 http://127.0.0.1:$1/health 2>/dev/null | grep -q '"loaded": true'; }
mktunnel(){
  nohup ssh -f -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
    -L 127.0.0.1:$1:127.0.0.1:8082 $2 >/dev/null 2>&1
}
: > "$LOG.tmp"
for pair in "18082:node5" "18083:node5" "18084:lan5070b" "18085:pc5" "18086:pc6" "18087:node6" "18088:node8" "18089:winbox" "18090:pc12"; do
  ep=${pair%%:*}; host=${pair##*:}
  healthy $ep && continue
  say "ep=$ep host=$host DOWN -> remediate"
  if [ "$host" = "node5" ] || [ "$host" = "node6" ]; then tn="BasaltServe"; else tn="BasaltServeSys"; fi
  $SSH $host "cmd /c \"schtasks /run /tn $tn >nul 2>&1\"" >/dev/null 2>&1
  if ! pgrep -f "ssh.*-L (127\.0\.0\.1:)?$ep:" >/dev/null 2>&1; then mktunnel $ep $host; say "  tunnel created for $ep"; fi
  ok=0
  for i in 1 2 3 4 5 6 7 8; do sleep 5; if healthy $ep; then ok=1; break; fi; done
  if [ $ok -ne 1 ]; then
    pkill -f "ssh.*-L (127\.0\.0\.1:)?$ep:" 2>/dev/null; sleep 1
    mktunnel $ep $host; sleep 8
    healthy $ep && ok=1
  fi
  if [ $ok -eq 1 ]; then say "  RECOVERED ep=$ep"; else say "  STILL DOWN ep=$ep"; fi
done
