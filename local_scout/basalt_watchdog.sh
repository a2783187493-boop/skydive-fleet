#!/bin/bash
# basalt_watchdog (launchd 300s): check 9 Basalt endpoints /health; if down -> restart remote serve + rebuild ssh tunnel.
# 2026-12-22 daily-audit: listener detection via lsof (works for ControlMaster mux tunnels and pc5's reverse tunnel);
# single-instance lock (no duplicate runs with orchestrator auto-heal); heartbeat line each run; pc5 uses revtunnel bat.
export HOME=~
export PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:$HOME/node/bin
LOG=$HOME/claude-code/scratch/local_scout/basalt_watchdog.log
LOCK=$HOME/claude-code/scratch/local_scout/.basalt_watchdog.lock
SSH="ssh -o BatchMode=yes -o ConnectTimeout=6 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
mkdir "$LOCK" 2>/dev/null || exit 0
trap 'rmdir "$LOCK" 2>/dev/null' EXIT
say(){ echo "$(date '+%F %T') $*" >> "$LOG"; }
healthy(){ curl -s -m 5 http://127.0.0.1:$1/health 2>/dev/null | grep -q '"loaded": true'; }
listening(){ lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }
mktunnel(){
  nohup ssh -f -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
    -L 127.0.0.1:$1:127.0.0.1:8082 $2 >/dev/null 2>&1
}
nup=0; ndown=0
for pair in "18082:node5" "18083:node5" "18084:lan5070b" "18085:pc5" "18086:pc6" "18087:node6" "18088:node8" "18089:winbox" "18090:pc12"; do
  ep=${pair%%:*}; host=${pair##*:}
  healthy $ep && { nup=$((nup+1)); continue; }
  ndown=$((ndown+1))
  if ! $SSH $host "cmd /c echo ok" >/dev/null 2>&1; then
    say "ep=$ep host=$host DOWN (host unreachable; no remediation)"
    continue
  fi
  say "ep=$ep host=$host DOWN -> remediate"
  if [ "$host" = "pc5" ]; then
    # pc5 sshd is WorkBuddy lan-ssh (no -L): hidden VBS task for Basalt + reverse-tunnel bat
    $SSH pc5 "cmd /c \"schtasks /run /tn BasaltHidden >nul 2>&1\"" >/dev/null 2>&1
    if ! listening 18085; then
      $SSH pc5 "cmd /c \"start \\\"\\\" /b D:\\engines\\dl\\basalt_revtunnel.bat\"" >/dev/null 2>&1
    fi
  else
    if [ "$host" = "node5" ] || [ "$host" = "node6" ]; then tn="BasaltServe"; else tn="BasaltServeSys"; fi
    $SSH $host "cmd /c \"schtasks /run /tn $tn >nul 2>&1\"" >/dev/null 2>&1
    if ! listening $ep; then mktunnel $ep $host; say "  tunnel created for $ep"; fi
  fi
  ok=0
  for i in 1 2 3 4 5 6 7 8; do sleep 5; if healthy $ep; then ok=1; break; fi; done
  if [ $ok -ne 1 ] && [ "$host" != "pc5" ]; then
    listening $ep && { for p in $(lsof -nP -tiTCP:$ep -sTCP:LISTEN 2>/dev/null); do kill "$p" 2>/dev/null; done; sleep 1; }
    mktunnel $ep $host; sleep 8
    healthy $ep && ok=1
  fi
  if [ $ok -eq 1 ]; then say "  RECOVERED ep=$ep"; else say "  STILL DOWN ep=$ep"; fi
done
say "watchdog run done up=$nup/9 down=$ndown"
