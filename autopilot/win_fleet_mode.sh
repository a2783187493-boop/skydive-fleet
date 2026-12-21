#!/bin/bash
# win_fleet_mode.sh — 本地 Windows 机队作息模式（用户 2026-12-20 18:30 规则）：
#   周一–五 09:00–22:00 → day_capped：不杀无用程序、不熄屏（monitor-timeout 15）、利用率 ≤85%（由调度端限流）
#   其余时间（22:00–09:00）与周六周日全天 → night_full：利用率拉满、熄屏（monitor-timeout 5）、清无用抢资源程序
# 每 5 分钟由 launchd com.skydive.winfleetmode 触发；状态写 ~/claude-code/scratch/fleet_mode.json（调度端/autopilot 读它）。
export HOME=~
export PATH="$HOME/node/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
AP="$HOME/claude-code/autopilot"
STATE="$HOME/claude-code/scratch/fleet_mode.json"
LOG="$AP/win_fleet_mode.log"
KILLPS1="$AP/win_kill_junk.ps1"
MACHINES="lan5070a lan5070b pc5 pc6 winbox pc12 node5 node6 node8"
DOW=$(date +%u); H=$((10#$(date +%H)))
if [ "$DOW" -le 5 ] && [ "$H" -ge 9 ] && [ "$H" -lt 22 ]; then MODE=day_capped; MAXUTIL=85; else MODE=night_full; MAXUTIL=100; fi
PREV=$(python3 -I -c "import json;print(json.load(open('$STATE')).get('mode',''))" 2>/dev/null || echo "")
printf '{"mode": "%s", "max_util": %s, "updated": "%s", "dow": %s, "hour": %s}\n' "$MODE" "$MAXUTIL" "$(date '+%F %T')" "$DOW" "$H" > "$STATE"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }
if [ "$MODE" != "$PREV" ]; then
  log "MODE_CHANGE ${PREV:-none} -> $MODE (dow=$DOW hour=$H)"
  for m in $MACHINES; do
    if ! ssh -o BatchMode=yes -o ConnectTimeout=6 $m "echo OK" >/dev/null 2>&1; then log "$m unreachable"; continue; fi
    if [ "$MODE" = "night_full" ]; then
      ssh -o BatchMode=yes -o ConnectTimeout=8 $m "powercfg /change monitor-timeout-ac 5 & powercfg /change standby-timeout-ac 0 & powercfg /change hibernate-timeout-ac 0 & powercfg /change disk-timeout-ac 0" >/dev/null 2>&1
      B64=$(iconv -f UTF-8 -t UTF-16LE "$KILLPS1" | base64)
      ssh -o BatchMode=yes -o ConnectTimeout=10 $m "powershell -NoProfile -ExecutionPolicy Bypass -EncodedCommand $B64" >/dev/null 2>&1
      log "$m night_full applied (monitor 5 + kill junk)"
    else
      ssh -o BatchMode=yes -o ConnectTimeout=8 $m "powercfg /change monitor-timeout-ac 15 & powercfg /change standby-timeout-ac 0 & powercfg /change hibernate-timeout-ac 0" >/dev/null 2>&1
      log "$m day_capped applied (monitor 15, no kill)"
    fi
  done
else
  log "no change ($MODE)"
fi