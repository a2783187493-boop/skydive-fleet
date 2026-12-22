# skydive-fleet

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Orchestrator: macOS launchd](https://img.shields.io/badge/Orchestrator-macOS%20launchd-111827.svg)](#how-it-fits-together)
[![Basalt mesh: 9 endpoints · 8 hosts](https://img.shields.io/badge/Basalt%20mesh-9%20endpoints%20%C2%B7%208%20hosts-2563eb.svg)](#basalt-endpoint-mesh-and-watchdog)
[![Router: Vectide ↔ token-plan failover](https://img.shields.io/badge/Router-Vectide%20%E2%86%94%20token--plan%20failover-16a34a.svg)](#vectide-router-same-request-failover)
[![Audit day: 71/142 GPU-h (50%)](https://img.shields.io/badge/Audit%20day-71%2F142%20GPU--h%20%2850%25%29-f59e0b.svg)](#the-audit-what-a-full-day-actually-cost)

**One Mac Studio orchestrating a mixed fleet — local Windows GPU hosts plus a cloud RTX 5090 — with a self-healing SSH tunnel mesh, a request-level Claude API failover router, and a dashboard that a local Qwen4 writes every two minutes.**

The whole control plane is `launchd` jobs, bash, Python stdlib, and one Node script. It probes 11 machines every 60 s, keeps 9 localhost Basalt endpoints configured across 8 Windows hosts, routes every `claude-agent` call through `vectide_router.mjs` (Vectide ↔ Alibaba token-plan with same-request failover and a 20 s recovery probe), runs three scheduled Claude agents (autopilot / heartbeat / rescan), flips the Windows fleet between a weekday **day_capped** profile (≤85% utilisation) and a **night_full** profile, and offloads GitHub / forum / inbox scouting to local Qwen4-35B-A3B.

> **Honest status (2026-12-22):** these orchestration fixes (deterministic feeder, event-driven dispatch, idle audit) are **patches under a 24-hour observation window**, not a proven "root-cause fix" yet; see acceptance criteria in the repo. This is a single-operator setup, not a hardened multi-tenant service — the dashboard/router must bind loopback only, and unattended agents run with broad permissions (see Limitations). Secrets must never be committed.

It also ships its own unflattering audit: on 2026-12-21 the 10-card fleet delivered only **≈71 of 142 GPU-h (50%)** effective work — a ~3 h empty window, a 14.8 GPU-h Basalt outage, and 84% of autopilot rounds ending abnormally.

![skydive-fleet dashboard](demo/dashboard.png)

> Frozen snapshot of the real dashboard (`dashboard/dashboard_snapshot.html`, generated 2026-12-21 16:04:27 CST), rendered to PNG with headless Chrome. Nothing is mocked up: note the idle Basalt endpoints, the two unreachable hosts (pc5 / node6), and the hand-maintained task copy the audit itself flags as stale.

## TL;DR

`skydive-fleet` is the operations layer of the skydive-* family. One Mac Studio (M1 Max 32G) on `launchd` orchestrates a mixed fleet of 9 LAN Windows GPU hosts and a cloud RTX 5090: `basalt_watchdog.sh` checks 7 Basalt Qwen4 endpoints every 300 s and repairs dead ones via remote `schtasks` + SSH tunnel rebuild; `vectide_router.mjs` proxies Anthropic `/v1/messages` on `127.0.0.1:18128` and fails over from Vectide to Alibaba token-plan inside the same request while a 20 s usage probe flips traffic back; `dash_update.py` samples 11 machines every 60 s and `qwen_dashboard.py` asks local Qwen4-35B-A3B every 120 s to phrase "what is everyone doing / next 24 h"; `win_fleet_mode.sh` enforces a weekday `day_capped` (≤85%) vs `night_full` (100%) schedule; autopilot / heartbeat / rescan run headless Claude Code agents under locks and watchdogs. The bundled audit measures **≈71/142 GPU-h (50%)** effective utilisation and the Qwen4-as-sub-agent eval concludes "swap the easy loops, keep the hard ones on token-plan" — cutting token-plan sessions from ~230 to ~102 per day (−56%).

## What's inside

| Piece | Files | Cadence | What it does / numbers from this repo |
|---|---|---|---|
| Fleet collector | `dashboard/dash_update.py` | 60 s (`com.skydive.dashboard`) | Probes **11 machines** (local Mac `:8080`, cloud 5090, 9 LAN Windows hosts); writes `dashboard.html` + `dashboard_status.json` |
| Dashboard narrator | `local_scout/qwen_dashboard.py` | 120 s (`com.skydive.qwen-dashboard`) | Local **Qwen4-35B-A3B** over 7 Basalt endpoints → `overview` / per-agent & per-machine `doing` / `plan_24h` JSON; snapshot run: **97 tok/s** (963 tok / 9.9 s) on Basalt `:18082` |
| Basalt mesh watchdog | `local_scout/basalt_watchdog.sh` | 300 s (`launchd`) | 9 endpoints → 7 Windows hosts (`:18082`–`:18090`); `/health` → `schtasks /run` + SSH tunnel rebuild; 8×5 s retry |
| Claude failover router | `local_scout/vectide_router.mjs` | per request + 20 s probe | `127.0.0.1:18128`, Anthropic `/v1/messages`; Vectide primary, token-plan fallback, `MIN_REM=600` |
| Autopilot agent | `autopilot/run.sh`, `PROMPT.txt` | 40 min (`StartInterval` 2400) | `claude-agent` headless, 160 turns, 45 min watchdog (2700 s), stale-lock-reclaiming `mkdir` lock; primary role = feeder (`orchestrator.py add`) |
| Heartbeat agent | `autopilot/run_heartbeat.sh`, `HEARTBEAT_PROMPT.txt` | 120 min (`StartInterval` 7200) | 80 turns, ~18 min watchdog (1100 s); read-only observer that enqueues via `orchestrator.py add` |
| Rescan agent | `autopilot/run_rescan.sh`, `RESCAN_PROMPT.txt` | 8 h (`StartInterval` 28800) | 150 turns, 40 min watchdog (2400 s), waits for background Workflow scouts |
| Fleet schedule | `autopilot/win_fleet_mode.sh` | 5 min (`com.skydive.winfleetmode`) | Mon–Fri 09–22 `day_capped` (85%), else `night_full` (100%); `powercfg` pushes on mode change |
| Local Qwen4 scouts | `lq_github_round.py`, `lq_forum_round.py`, `lq_inbox_triage.py` | 25 min / 30 min / on demand | Replace claude-ds scout loops; 4 worker threads; audit: github scout saves 81% tokens, ~250 s/round |
| Sub-agent role eval | `eval_qwen_roles.py`, `QWEN_SUBAGENT_EVAL.md` | one-shot (13:35 CST) | 3 production-shaped probes: red-team critic / heartbeat / arXiv scout; mixed verdict |
| Audit + plan | `docs/AUDIT_PLAN_EFFICIENCY_20261221.md`, `docs/MASTER_PLAN_20261221.md` | 2026-12-21 | GPU-hour accounting, sub-agent reliability, stop-loss guardrails, execution plan |

## How it fits together

> 2026-12-22 update: the scheduler is now `local_scout/orchestrator.py` (launchd `com.skydive.jobq`, 60 s tick, 6 lanes, `jobq/` queue with leases/timeouts/alerts/auto-refill); autopilot/heartbeat are observers+feeders that enqueue via `orchestrator.py add`. Basalt mesh = 9 endpoints (18082–18090) on 7 Windows hosts (node5 serves 18082+18083).


```
                 claude-agent (autopilot · heartbeat · rescan · promo863)
                         │  Anthropic /v1/messages
                         ▼
                 vectide_router.mjs :18128 ──primary──▶ Vectide    (glm-5.4 / glm-5.3-flash)
                         │   └────fallback─────▶ Alibaba token-plan (deepseek-v4.1-flash-1214 / -1017)
                         │
                         ▼  writes ~/.cache/vectide_health ──▶ read by qwen_dashboard.py (120 s)
                                                                  asks Qwen4-35B-A3B on 7 Basalt endpoints
                                                                  writes dashboard_extra.json
 dash_update.py (60 s) ──▶ dashboard.html + dashboard_status.json (renders dashboard_extra.json)
        │  ssh + nvidia-smi (11 machines)
        ▼
 LAN Windows GPU hosts + cloud RTX 5090
        ▲                              ▲
        │ win_fleet_mode.sh (5 min)    │ basalt_watchdog.sh (300 s)
        │ day_capped / night_full      │ /health → schtasks /run + tunnel rebuild
```

Everything is pull-based and stateless except for four small state files: `~/.cache/vectide_health` (router → narrator), `fleet_mode.json` (schedule → agents), and `dashboard_status.json` / `dashboard_extra.json` (collector + narrator → HTML).

## Components

### Fleet telemetry and the Qwen4 dashboard

- **`dashboard/dash_update.py`** — the 60 s collector. It checks the local Mac (`:8080/health` plus a process check for Splash M1 / llama.cpp), then SSHes to `cpod5090` for `nvidia-smi` and the latest `/root/logs/run_*.log` line, and to 9 LAN Windows hosts with `cmd /c nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total --format=csv,noheader` (`ConnectTimeout=5`, per-probe timeouts 12–16 s). Output: `dashboard.html` and `dashboard_status.json` in `~/claude-code/scratch/` (served at `http://127.0.0.1:8899/dashboard.html`). A meta refresh reloads the page every 30 s.
- **`local_scout/qwen_dashboard.py`** — the 120 s narrator. Facts are deterministic: `launchctl list | grep com.skydive`, `START`/`END rc=` lines from the agent logs, token throughput from the most recent ≤24 Claude session JSONL files, `fleet_mode.json`, the machine table from `dashboard_status.json`, and the top 3,500 chars of `NEXT_STEPS.md`. Local Qwen4-35B-A3B is asked (`temperature 0.2`, `max_tokens 1800`, `reasoning_effort none`, 240 s timeout, 1 retry) for strict JSON: one-line `overview`, per-agent `doing`, per-machine `doing`, and a 4–8 row `plan_24h`. The JSON is validated, merged over the deterministic facts, and written atomically to `dashboard_extra.json`; if no Basalt endpoint answers, it falls back to the deterministic notes.

The snapshot's machine table (same render, cropped):

![fleet machines](demo/fleet_machines.png)

### Basalt endpoint mesh and watchdog

`basalt_watchdog.sh` is the piece that exists because of the audit. It runs every 300 s, checks each endpoint's `/health` for `"loaded": true`, and on failure restarts the Windows-side serve as a SYSTEM scheduled task and rebuilds the SSH tunnel:

| Local endpoint | SSH host alias | Windows scheduled task |
|---|---|---|
| `127.0.0.1:18082` | `node5` | `BasaltServe` |
| `127.0.0.1:18083` | `node5` | `BasaltServe` |
| `127.0.0.1:18084` | `lan5070b` | `BasaltServeSys` |
| `127.0.0.1:18086` | `pc6` | `BasaltServeSys` |
| `127.0.0.1:18088` | `node8` | `BasaltServeSys` |
| `127.0.0.1:18089` | `winbox` | `BasaltServeSys` |
| `127.0.0.1:18090` | `pc12` | `BasaltServeSys` |

Remediation per dead endpoint: `ssh <host> cmd /c "schtasks /run /tn <task>"`; create `ssh -f -N -L 127.0.0.1:$ep:127.0.0.1:8082 $host` (`ExitOnForwardFailure=yes`, `ServerAliveInterval=30`, `ServerAliveCountMax=3`) if no tunnel process matches; poll `/health` 8 × 5 s; if still down, kill and recreate the tunnel and wait 8 s more. Results go to `basalt_watchdog.log` as `RECOVERED` / `STILL DOWN`. The same 9 endpoints are the Qwen4 pool for the dashboard narrator, the GitHub/forum scouts and the inbox triage (scouts and triage round-robin over them with 4 worker threads; the narrator walks them in order until one reports loaded).

### Vectide router: same-request failover

`local_scout/vectide_router.mjs` is a single-file Node proxy (stdlib `http` + global `fetch`, no npm packages) that speaks the Anthropic Messages API on `127.0.0.1:18128` and fronts two upstreams:

- **Health is quota headroom.** Every `VEC_PROBE_MS` (20 000 ms) it calls `GET /v1/usage` (8 s timeout), takes `rem = min(items[].remaining)`, and marks Vectide up iff `rem >= MIN_REM` (600, env `VEC_MIN_REM`). State is written to `~/.cache/vectide_health` (a line starting with `up` or `down`); `qwen_dashboard.py` reads that line to label each Claude agent's channel.
- **Order follows state.** Up → `[vectide, tokenplan]`; down → `[tokenplan, vectide]`. Vectide receives the body unchanged. Token-plan gets a mapped model name: `flash-1017` / `haiku` / `small` / `*flash` → `deepseek-v4.1-flash-1017`, everything else → `deepseek-v4.1-flash-1214`.
- **Failover inside one request.** On `401 403 404 408 409 429 500 502 503 504 529` or a network error, the router retries the *same* request on the other provider; the client still sees a single response. A Vectide failure also marks Vectide down for subsequent requests until the next probe.
- **Commit, then stream.** The first 2xx response is streamed byte-for-byte with backpressure, copying content-type and rate-limit headers. There is a 180 s wait-for-headers timeout and a 64 MiB body cap; once headers are committed there is no retry.
- **Ops surface.** `GET /health` returns `state`, `vectide_up`, `rem`, `lastProbeAgeMs`, `lastWhy` and counters `nReq / nVectide / nTokenplan / nFallback`; `GET /_force?state=down|up|auto` forces a provider for debugging; `GET /v1/models` advertises `glm-5.4` and `glm-5.3-flash`; `POST /v1/messages/count_tokens` returns `ceil(chars/3)`. Requests are logged as JSONL to `vectide_router.log` (rotated at 4 MB).
- **Secrets stay on disk.** API keys are read per request from files under `~/.dsh/secrets/`; they are never printed, logged, or committed here.

![router failover](demo/router_failover.svg)

> At the 16:04 snapshot the router had just been deployed: the dashboard's "当前一句话" reads *"vectide-router 已上线待下轮切换"* — autopilot's 15:38 round was still running via the claude-ds fallback and the next round (~16:14) would go through the router.

### Scheduled Claude agents: autopilot, heartbeat, rescan

Each entry point is a small bash wrapper around headless `claude-agent` (`~/.local/bin/claude-agent -p "$(cat PROMPT*.txt)" --dangerously-skip-permissions --max-turns N`). They share the same pattern: a `mkdir` lock (overlapping runs log `SKIP locked` and exit 0), a background watchdog that `kill -TERM`s a hung run, and a log trimmed to the last 300 kB (autopilot) or 200 kB (heartbeat / rescan).

| Agent | Script + prompt | Schedule | Turns | Watchdog |
|---|---|---|---:|---:|
| Autopilot | `run.sh` · `PROMPT.txt` | 30 min (2400 s) | 160 | 35 min (2100 s) |
| Heartbeat | `run_heartbeat.sh` · `HEARTBEAT_PROMPT.txt` | 60 min (7200 s) | 80 | ~18 min (1100 s) |
| Rescan | `run_rescan.sh` · `RESCAN_PROMPT.txt` | 4 h at audit time → 8 h (28800 s) in the 14:45 plan | 150 | 40 min (2400 s) |

The prompts carry the operating rules:

- **Utilization roll-call every round.** Check every host's GPU utilisation and queue; if something is idle for > ~10 min, dispatch a 20–60 min job before doing offline analysis; act, don't just analyse. Heartbeat defers to autopilot if `NEXT_STEPS.md` changed within 3 min.
- **Rescan = 6 parallel scouts.** A Workflow with scouts for HF models, GitHub repos, arXiv, leaderboards, Chinese sources and engine tricks; skip if the last rescan was < 90 min ago. `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0` keeps background Workflow subagents alive instead of killing them 10 min after the last turn (an r13 abort on 2026-12-20).
- **Hard rules for unattended runs.** Never print or write secrets; don't touch `~/.dsh` or the user's DSH jobs; Windows remotes use `ssh <alias> cmd /c ...`, not PowerShell encoded commands; never kill a running 5090 eval; edit only project files.
- **Stop-loss and pre-registration.** Two independent falsified hypotheses on one direction → stop GPU experiments and write a verdict; every GPU experiment states its success criterion and stop-loss line before launch.
- **Hygiene.** Mac system disk ≥100 GB free (117 GiB at 14:45), Windows `C:` ≥30 GB; new Windows hosts get persistent key/sshd auth, screen-off power settings, and junk-app cleanup (never touching winbox or AweSun); read `fleet_mode.json` before dispatching.

### Fleet work-rest schedule

`autopilot/win_fleet_mode.sh` runs every 5 min (`com.skydive.winfleetmode`), decides the mode from `date` and writes `~/claude-code/scratch/fleet_mode.json`. On a mode *change* it SSHes to 9 Windows hosts (`lan5070a lan5070b pc5 pc6 winbox pc12 node5 node6 node8`) and applies the profile:

| Mode | When | `max_util` | Screen | Other |
|---|---|---:|---|---|
| `day_capped` | Mon–Fri 09:00–22:00 | 85 | `monitor-timeout-ac 15` | `standby / hibernate = 0`; no process killing; dispatchers keep 1 in-flight per endpoint and pause a host when util > 85% |
| `night_full` | 22:00–09:00 + all weekend | 100 | `monitor-timeout-ac 5` | `standby / hibernate / disk-timeout = 0`; pushes `win_kill_junk.ps1` to clear resource-hogging apps |

Sample state captured in `docs/fleet_mode.json`:

```json
{"mode": "day_capped", "max_util": 85, "updated": "2026-12-21 16:03:35", "dow": 1, "hour": 16}
```

The audit notes the cap is enforced by the dispatcher, not the OS: during `day_capped` the busiest hosts already sat at ~85–92% duty (5070a ws ~89–92%, QA endpoints ~85–90%), "no legal speed-up left in the daytime".

### Local Qwen4 as a sub-agent

The three scout scripts call local **Qwen4-35B-A3B** on the 7 Basalt endpoints with plain `urllib` and 4 worker threads:

| Script | Cadence | One round | Code settings |
|---|---|---|---|
| `lq_github_round.py` | 25 min | sweep new candidates → rank by keyword score → fetch READMEs → Qwen4 one-line Chinese summary + 0–10 relevance → FINDINGS + ≤3 INBOX (score ≥ 7) | `LQ_MAXSEARCH=30`, `LQ_TOPK=15`, README 3,500 chars, `max_tokens 700`, 3 retries, 7 endpoints round-robin |
| `lq_forum_round.py` | 30 min | HN Algolia new stories + arXiv cs.CV + HF daily_papers + Lobsters newest → keyword prefilter → ≤24 items scored → FINDINGS + ≤3 INBOX (score ≥ 6) | 4 workers, `max_tokens 700` |
| `lq_inbox_triage.py` | on demand | score + verdict every INBOX item in batches of 6 → `TRIAGE_LQ.md`, `triage_lq.jsonl` | score 1–10, verdict ∈ `try_now / park / already_tried / not_relevant`, `max_tokens 1800`, skips `[redteam]` items |
| `eval_qwen_roles.py` | one-shot | 3 production-shaped probes (red-team critic, heartbeat, arXiv scout) → `qwen_role_eval/{A_redteam,B_heartbeat,C_scout}.{json,md}` | 3 parallel, `:18086 / :18088 / :18090`, `reasoning_effort none` |

**Can local Qwen4 replace the claude-ds sub-agents?** (`QWEN_SUBAGENT_EVAL.md`, 2026-12-21 13:35 CST)

| Probe (same task, same input as production) | Qwen4-35B-A3B result | Verdict |
|---|---|---|
| **A · red-team critic** — same SYS + 46,748-char (≈27k tok) context as `redteam_critic.py` | 2,200 tok / 32.4 s / 3,671 chars; all 4 sections present (5 methodology holes, 4 scheduling errors, 3 opportunities, 3 recommendations with SUCCESS + STOP-LOSS); most cited numbers verified | **Usable as a free second opinion** — but fabricated 2 nonexistent filenames, misnamed 1, truncated at 2,200 tok |
| **B · heartbeat decision** — prompt excerpt (2.2k) + NEXT_STEPS head (16k) + live 13:30 snapshot | 15.0 s / 1,200 tok; correctly named lan5070a as the only clearly idle host, listed 5090/v3 and 6 Basalt endpoints running | **Good situational read** — fabricated 1 script name; no tool agency (read-only) |
| **C · arXiv scout** — latest 24 cs.CV titles + abstracts | 3.0 s / 97 tok; `picks=[]`, `THREAT=0` | **Declined correctly** (all 24 truly off-topic; the keyword baseline false-positived 11/24); may miss borderline papers at high recall |

Side evidence from the same file:

- README → one-line Chinese summary: **9/12** directly usable.
- `eval_relevance.py` (metadata-only "is this repo worth a deep read?"): **AUC 0.648 vs keyword baseline 0.783** (n=94) → weak, not for solo venue selection.
- INBOX triage on a 272-item batch: only **80** items got a score (~29% parse success); top scores 9 / 8 / 8 / 8 were on target.
- Basalt returns OpenAI `tools` / `tool_calls` correctly, so a custom tool-loop harness is possible — but no claude-code-class harness exists for it.

**Decision: hybrid, not a full swap.**

1. **Already swapped (keep):** GitHub / forum scouts (formerly ~104 claude-ds sessions/day, the biggest token-plan consumer), GP-rel rewrite generation, q4_worker, aether probes.
2. **Can swap:** heartbeat → a "heartbeat-lite" (scripts collect state, Qwen4 writes the brief / NEXT_STEPS section), saving ~24 sessions/day — at the cost of multi-step tool agency (autopilot every 30 min covers the actions).
3. **Don't swap (hardest, stay on token-plan):** autopilot (30 min rounds up to 120 turns at audit time: ssh, launchd edits, job control, VERDICTs, bootstrap) and rescan R19 (6 scouts curl 177 KB live + synthesis + adversarial review; local Qwen4 has no web tools).
4. **Don't touch:** promo863 (the user's own workbench) and redteam (Vectide glm-5.4 free quota; Qwen4 only as a second opinion).

Token-plan load went from **~230 → ~102 sessions/day** — autopilot 48 + heartbeat 24 + rescan 6 + promo863 24, a 56% cut. A Qwen4 heartbeat-lite would take it to ~78/day.

## The audit: what a full day actually cost

`docs/AUDIT_PLAN_EFFICIENCY_20261221.md` (14:15 CST, 3 parallel auditors + main verification, data 14:12–14:17) accounts for 00:00–14:12 on 2026-12-21.

![fleet audit](demo/audit_gpu_hours.svg)

| Metric (00:00–14:12, 10 GPU cards) | Value |
|---|---:|
| Fleet-hours on paper (10 cards × 14.2 h) | **142 GPU-h** |
| Effective work | **≈71 GPU-h (50%)** |
| Controllable idle | ≈44 GPU-h |
| — Basalt endpoints (online) | ≈35 GPU-h |
| — lan5070a | ≈6.2 h |
| — cpod5090 | ≈2.9 h |
| Offline | ≈27 GPU-h |
| — lan5070b + node8 + pc12 outage (08:15–13:11) | 14.8 GPU-h |
| — pc5 / node6 | 5.9 / 4.5 GPU-h |
| Utilisation 00:00–08:15 | ~73% |
| Utilisation 08:15–14:12 | ~18% (~20% excluding the 15% day_capped headroom) |
| Longest empty window | 08:15–11:07 (~3 h) |
| Accounting error | ±10–15% |

> The itemised offline rows sum to 25.2 GPU-h (14.8 + 5.9 + 4.5); the audit rounds the offline bucket to ≈27 within its ±10–15% error bar. pc9 was unreachable all day and AutoDL was powered off — neither is counted.

What happened, in the audit's words:

- **Serve not persistent + dead SSH tunnel.** lan5070b, node8 and pc12 were unusable from 08:15 to 13:11 (14.8 GPU-h) until recovered by `schtasks` + tunnel rebuild — the direct motivation for `basalt_watchdog.sh`.
- **Path dependency and a ~3 h empty window.** After the enrichment line closed, the fleet waited on a direction decision: Basalt hosts nearly all empty, 5090 idle 40 min+, 5070a idle 2 h. Inside the 5090's 2.9 idle hours, the largest block was 11:57–12:57 waiting on paraphrase data (which arrived 12:55:53 against an ETA of 12:36).
- **pc6 KV pool exhausted.** 1.0 GiB / 1 slot meant a 349-token prompt already overflowed; QA excluded `:18086`. Fixed at 14:35 by dropping max-context 131072 → 16384 under `BasaltServeSys` (1-token smoke OK).
- **Mac Splash slowdown −57%.** q4_worker dropped from 417/h (02:11) to 178/h (14:11); prefill 287 → 110 tok/s, decode 71 → 37 tok/s, swap 8.5/9.2 GB, memory_pressure warning, RSS 22 GB. q4_worker was parked at 3,508/4,000 (dashboard at 16:04: done 3508 / pending 4000, ok 1134, err 31, 40.5 tok/s).
- **Rewrite QA (14:15, 2,961 items / 5,904 rewrites).** anchor_ok 99.97%, relation_ok 99.03%, no_invent 95.16%, all3_ok 94.22% → rewrite quality was not the bottleneck; the STOP-LOSS verdict stood.

**Sub-agent reliability that day** (audit §3):

| Sub-agent | Channel / schedule | That day | Audit verdict |
|---|---|---|---|
| autopilot | token-plan · 30 min · 120 turns · 25 min watchdog | 26 rounds: rc=0 **4**, rc=1 (hit 120 turns) 6, rc=143 (watchdog) 16 → **84% abnormal** | Keep, re-budget: 45–60 min interval, 40–45 min watchdog, 160–200 turns |
| heartbeat | token-plan · 60 min · 80 turns | 19 rounds: rc=0 11, rc=143 5; ~2.67M output tokens | Keep (most reliable backup), ~85% overlap with autopilot → 2 h or event-triggered |
| rescan | token-plan · 4 h · Workflow 6 scouts + synthesis + adversarial review | 7 rounds; r14–r19 all THREAT=0; a 13:00 / 13:20 double run wasted ~1.2M tokens | Cut to 8 h, fix the lock, reuse lq scout results |
| promo863 | token-plan · hourly | 14 rounds, all rc=0, low tokens | User's own workbench — untouched |
| redteam_critic | Vectide glm-5.4 · ~45 min | 7 reports (09:45–13:41), ~195k tokens; 2 suggestions landed the same day | Highest ROI, keep |
| lq-scout-github | local Qwen4 · 25 min | 3 rounds, ~250 s/round | Keep; saves 81% tokens |
| lq-scout-forum | local Qwen4 · 30 min | 4 rounds, 11–12 s/round | Keep |
| qwen-dashboard | local Qwen4 · 120 s | 10 calls, 9–10 OK, ~11 s/call | Keep |
| q4_worker | local Qwen4 (Mac Splash) | 13 h+, done 3,358/4,000, ok 1,074 | Throughput −57%, memory warning, no active consumer → pause / close out |
| idlefill | bash · 300 s | kicked autopilot 13 times, offsetting the 13:10 slowdown | Fix guard (read `dashboard_status.json`, ≥20 min gap) |
| fleetcheck | bash · 15 min | duplicate probe nobody read | Merge into `dash_update.py` or delete |

**What the 14:45 plan changed** (`docs/MASTER_PLAN_20261221.md`):

- Re-budgeted the agents: autopilot 2400 s / 160 turns / 35 min watchdog, heartbeat 7200 s, rescan 28800 s; parked q4_worker; fixed pc6.
- Closed the GP-rel data line (UIV-2B LoRA kept as its last brick) and moved the fleet to experience-side work with hard targets: SSv2 desktop 334 single ≥95.51% / gated ≥96.11%; SS-Pro full 1,581 at 67.68%; streaming see→click p50 ≤150 ms (326 ms without AX, 331–389 ms AX-first, capture 4–10 ms); MockOS-Hard 12–16 tasks (MockOS clean 51 sits at 98.25%); voice speech-end→first-audio median 1.05 s → ≤0.65 s.
- Guardrails: stop-loss after ≥2 independent no-gain hypotheses, pre-registration for GPU experiments, 1 in-flight per endpoint during `day_capped`, multi-worker at 22:00 `night_full`, never kill a running 5090 eval, no secret printing, Mac disk ≥100 GB.

## Quickstart

These are the author's fleet scripts, not a packaged installer: paths (`~/claude-code/...`), SSH aliases, ports, and Windows task names are hard-coded. Use the commands below to preview the dashboard as-is, then adapt the constants and paths for your own hosts.

**0) Preview the dashboard snapshot (no dependencies)**

```bash
open dashboard/dashboard_snapshot.html     # frozen 2026-12-21 16:04:27 capture
# re-render the README image with headless Chrome (exact command used):
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless=new --disable-gpu --hide-scrollbars --window-size=1280,1700 \
  --screenshot=demo/dashboard.png "file://$PWD/dashboard/dashboard_snapshot.html"
# demo/fleet_machines.png is a crop (y 1824–2632) of the same page rendered at 1280×3200
```

**1) Prerequisites**

- macOS with `launchd` (the plists are not shipped; set `StartInterval` to the cadences in the tables above).
- Node ≥ 18 for `vectide_router.mjs` (global `fetch`, stdlib only); Python 3 stdlib for the dashboard and scouts; Chrome only for re-rendering the demo PNG.
- Passwordless SSH aliases to your GPU hosts; on Windows hosts a Basalt/llama-server on `:8082` and scheduled tasks named `BasaltServe` (node5) / `BasaltServeSys` (others).
- `claude-agent` at `~/.local/bin/claude-agent`.
- API keys in files (never committed): `~/.dsh/secrets/vectide_ds_api_key.txt`, `~/.dsh/secrets/alibaba_token_plan_api_key.txt`.
- Expected layout: `~/claude-code/{scratch,autopilot}` and a `NEXT_STEPS.md` under `~/.claude/projects/<project>/memory/` (paths are constants at the top of each script).

**2) Failover router**

```bash
VEC_ROUTER_PORT=18128 VEC_MIN_REM=600 VEC_PROBE_MS=20000 \
  node local_scout/vectide_router.mjs
curl -s http://127.0.0.1:18128/health | python3 -m json.tool
# point a Claude Code / Anthropic client at it:
export ANTHROPIC_BASE_URL=http://127.0.0.1:18128
# debug: force the fallback path (down | up | auto)
curl -s 'http://127.0.0.1:18128/_force?state=down'
```

**3) Basalt mesh watchdog**

```bash
bash local_scout/basalt_watchdog.sh            # one pass; schedule every 300 s via launchd
tail -f ~/claude-code/scratch/local_scout/basalt_watchdog.log
```

**4) Dashboard collector + Qwen4 narrator**

```bash
python3 dashboard/dash_update.py               # 60 s: writes ~/claude-code/scratch/dashboard.html + dashboard_status.json
python3 local_scout/qwen_dashboard.py          # 120 s: writes dashboard_extra.json via Basalt :18082–:18090
python3 -m http.server 8899 --directory ~/claude-code/scratch   # http://127.0.0.1:8899/dashboard.html
```

**5) Scheduled Claude agents**

```bash
# run*.sh read their prompt (and write logs) from ~/claude-code/autopilot/ — copy autopilot/*.txt there or edit AP
bash autopilot/run.sh            # autopilot — every 30 min, 160 turns, 35 min watchdog
bash autopilot/run_heartbeat.sh  # heartbeat — every 60 min, 80 turns, ~18 min watchdog
bash autopilot/run_rescan.sh     # rescan    — every 4–8 h, 150 turns, 40 min watchdog
```

**6) Fleet work/rest schedule**

```bash
bash autopilot/win_fleet_mode.sh
cat ~/claude-code/scratch/fleet_mode.json
```

**7) Local Qwen4 scouts and role eval**

```bash
python3 local_scout/lq_github_round.py    # needs run_sweep.py + deep_fetch.py under absorption/github/
python3 local_scout/lq_forum_round.py
python3 local_scout/lq_inbox_triage.py    # -> TRIAGE_LQ.md + triage_lq.jsonl
python3 local_scout/eval_qwen_roles.py    # -> local_scout/qwen_role_eval/
```

## Repository layout

```
skydive-fleet/
├── README.md
├── LICENSE                       MIT (our code)
├── demo/
│   ├── dashboard.png             frozen dashboard snapshot → headless-Chrome PNG (1280×1700)
│   ├── fleet_machines.png        crop of the 11-machine table from the same render
│   ├── router_failover.svg       Vectide ↔ token-plan failover state machine
│   └── audit_gpu_hours.svg       142 GPU-h → 71 effective / 44 idle / 27 offline
├── dashboard/
│   ├── dash_update.py            60 s all-fleet probe → dashboard.html + dashboard_status.json
│   └── dashboard_snapshot.html   frozen 2026-12-21 16:04:27 capture used for the demo
├── local_scout/
│   ├── basalt_watchdog.sh        300 s health check + schtasks/tunnel remediation
│   ├── vectide_router.mjs        Anthropic /v1/messages proxy with same-request failover
│   ├── qwen_dashboard.py         120 s local-Qwen4 dashboard narrator
│   ├── lq_github_round.py        GitHub scout round on local Qwen4
│   ├── lq_forum_round.py         HN / arXiv / HF / Lobsters scout round on local Qwen4
│   ├── lq_inbox_triage.py        score + verdict INBOX items on local Qwen4
│   ├── eval_qwen_roles.py        3 same-task probes: red-team / heartbeat / arXiv scout
│   └── QWEN_SUBAGENT_EVAL.md     results + hybrid swap recommendation
├── autopilot/
│   ├── run.sh · run_heartbeat.sh · run_rescan.sh   locked, watchdog-killed claude-agent runs
│   ├── PROMPT.txt · HEARTBEAT_PROMPT.txt · RESCAN_PROMPT.txt
│   └── win_fleet_mode.sh         day_capped / night_full → fleet_mode.json
└── docs/
    ├── AUDIT_PLAN_EFFICIENCY_20261221.md   14:15 audit: GPU-h, sub-agents, plan
    ├── MASTER_PLAN_20261221.md             14:45 → 03:00 execution plan
    └── fleet_mode.json                     sample fleet_mode state
```

## Companion repos

The skydive-* family, all under [github.com/a2783187493-boop](https://github.com/a2783187493-boop):

- **[skydive-lite](https://github.com/a2783187493-boop/skydive-lite)** — umbrella / main entry point (the full stack).
- **[skydive-peek](https://github.com/a2783187493-boop/skydive-peek)** — streaming perception and latency layer (macOS ScreenCaptureKit, AX-first, voice bridge).
- **[skydive-grounder](https://github.com/a2783187493-boop/skydive-grounder)** — 2B GUI grounder recipe (67.68% ScreenSpot-Pro full, 93.95% ScreenSpot-v2 full).
- **[skydive-agent](https://github.com/a2783187493-boop/skydive-agent)** — multi-step agent loop + MockOS / MockOS-Hard / OSWorld harness.
- **[skydive-voice](https://github.com/a2783187493-boop/skydive-voice)** — voice cascade (VAD + ASR + LLM + TTS), speculative-prefill bench.
- **[skydive-inference](https://github.com/a2783187493-boop/skydive-inference)** — inference engines & local Qwen4 serving (Basalt, Splash, engine bench).
- **[skydive-fleet](https://github.com/a2783187493-boop/skydive-fleet)** — *this repo*: fleet orchestration, failover router, dashboard, audit.
- **[skydive-train](https://github.com/a2783187493-boop/skydive-train)** — GP-rel relational grounding training pipeline & negative results.
- **[gui-style-drift](https://github.com/a2783187493-boop/gui-style-drift)** — dataset on instruction paraphrase drift.

## Honest limitations

- **Not a turnkey installer.** SSH aliases, `~/claude-code/...` paths, ports, Windows task names (`BasaltServe` / `BasaltServeSys`) and model names are baked into the scripts. The `launchd` plists are not in this repo, nor are `autopilot/win_kill_junk.ps1` or the `absorption/github/{run_sweep,deep_fetch}.py` helpers that `lq_github_round.py` calls. `dashboard/dashboard_snapshot.html` contains the author's LAN addresses, a cloud IP and hostnames — sanitize before reusing.
- **Single-operator scale.** One Mac Studio, ≤11 machines, one operator. No auth in front of the dashboard or the router — both are meant to bind `127.0.0.1` only; do not expose them. The router reads API keys from `~/.dsh/secrets/` at request time; no keys are stored here.
- **Unattended agents run `--dangerously-skip-permissions`.** That is the point of autopilot / heartbeat / rescan, but the prompts' hard rules (never print secrets, don't kill running evals, only edit project files) are policy, not sandboxing. Run them under a dedicated account or VM if that matters.
- **The audit is a snapshot, not a benchmark.** One day (00:00–14:12), 3 auditors + main verification, ±10–15% accounting error; card-level utilisation comes from single-point `nvidia-smi` samples, and `0%` on the dashboard can be sampling jitter. It measures one operator's workflow, not a general fleet-efficiency claim.
- **Dashboard copy goes stale, and two "percent" numbers are unrelated.** `TASKS` and `GOAL["overall"] = 56` are hand-maintained constants in `dash_update.py`; the audit itself flags stale labels ("8 endpoints full", "overall 52 ≠ mean task progress 71.4"), and the docs sometimes say "8 Basalt endpoints" while `basalt_watchdog.sh` checks 7 tunnels on 6 hosts. The **52%** dashboard readiness bar has nothing to do with the **50%** GPU-hour utilisation in the audit. `dashboard_snapshot.html` is frozen — live values move.
- **Qwen4 narration is validated, not infallible.** `qwen_dashboard.py` feeds deterministic facts, validates JSON and falls back to deterministic notes; even so, the role eval saw fabricated filenames (2 in the red-team probe, 1 script in heartbeat) and only ~29% parse success on 272 inbox items. It is a narrator and second opinion, not an autonomous decision-maker.
- **The router is stateful and single-process.** One process; state survives restarts only via `~/.cache/vectide_health`; `/v1/models` is a fixed two-model list (`glm-5.4`, `glm-5.3-flash`); the token-plan model map is a hard-coded name heuristic; `count_tokens` is `ceil(chars/3)`. Failover happens only before headers are committed — a mid-stream disconnect is not retried. `/_force` is unauthenticated debug surface.
- **Windows quirks.** `nvidia-smi` over SSH has timing jitter; pc5 and node6 were simply unreachable all day and counted as offline; the `day_capped` 85% cap is a dispatcher rule, and busy hosts still reached ~85–92% duty during the day.
- **License boundary.** Our code is MIT. The models and services it talks to (local Qwen4-35B-A3B weights, Basalt / Splash servers, Vectide, Alibaba token-plan / DeepSeek models, and the scouted sources) keep their own licenses and terms; this repo redistributes no weights, datasets, or secrets.

## Citation

```bibtex
@misc{skydive_fleet_2026,
  title  = {skydive-fleet: fleet orchestration for the skydive small-model stack},
  author = {a2783187493-boop},
  year   = {2026},
  howpublished = {\url{https://github.com/a2783187493-boop/skydive-fleet}}
}
```

## License

Our code: **MIT** (see [LICENSE](LICENSE)).
Third-party models, services and data (Qwen4-35B-A3B, Basalt, Splash, Vectide, Alibaba token-plan / DeepSeek, and any scouted sources) remain under their original licenses and terms; no third-party weights or data are redistributed here, and Anthropic `/v1/messages` is only the wire protocol the router speaks.