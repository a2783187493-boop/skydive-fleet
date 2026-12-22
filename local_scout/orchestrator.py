#!/usr/bin/env python3
"""Skydive orchestrator — persistent lane scheduler (launchd com.skydive.jobq, every 60s).

Queue layout (~/claude-code/scratch/local_scout/jobq):
  pending/<lane>__<NN>_<slug>.sh   job script (bash); optional <jid>.timeout = seconds
  running/<jid>.{sh,pid,rc,start,timeout}
  done/
  logs/<jid>.log
  leases/<lane>.lease              external lease: epoch | "pid=<pid>;until=<epoch>"
  state.json                       snapshot for dashboard / agents
  ledger.jsonl                     per-tick lane status (utilization accounting)
  history.jsonl                    job completion records
  alerts.log
  jobq.log

Lanes: gpu5070a | basalt | splash | mac | node6   (gpu5090 retired 2026-12-21: cpod5090 rental expired)
Tick:
  1) reap finished/timed-out jobs -> done/ + history.jsonl
  2) per lane: own job running -> busy; lease -> leased; else probe resource
  3) dispatch: pending sorted, lane with free capacity & idle & no lease -> start
  4) ledger + alerts + auto-heal + auto-refill (kickstart autopilot feeder if lane idle w/o work)
  5) write state.json

CLI:
  orchestrator.py                one tick (default)
  orchestrator.py status         print state.json summary
  orchestrator.py add <lane> <slug> "<bash command>"   enqueue a job
"""
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

HOME = os.path.expanduser('~')
SCR = os.path.join(HOME, 'claude-code', 'scratch')
Q = os.path.join(SCR, 'local_scout', 'jobq')
PENDING, RUNNING, DONE, LOGS, LEASES = (os.path.join(Q, d) for d in ('pending', 'running', 'done', 'logs', 'leases'))
LOG = os.path.join(Q, 'jobq.log')
STATE = os.path.join(Q, 'state.json')
LEDGER = os.path.join(Q, 'ledger.jsonl')
HISTORY = os.path.join(Q, 'history.jsonl')
ALERTS = os.path.join(Q, 'alerts.log')
NEEDS_REFILL = os.path.join(Q, 'NEEDS_REFILL')
TICK_LOCK = os.path.join(Q, '.tick.lock')
BASALT_WATCHDOG = os.path.join(SCR, 'local_scout', 'basalt_watchdog.sh')
FLEET_MODE = os.path.join(SCR, 'fleet_mode.json')
FEEDER_CONFIG = os.path.join(SCR, 'local_scout', 'feeder_config.json')
UID = os.getuid()

# 2026-12-22 ops: low-ROI synthetic autofill is permanently stopped. Synthetic commands are
# refused by enqueue_job() and never dispatched from pending/ unless config opts in with
# "allow_synthetic": true (or SKYDIVE_ALLOW_SYNTHETIC=1). Real work -> pipeline/real_task_queue.py.
SYNTHETIC_CMD_PATTERNS = (
    'q4_worker.py', 'dedup_clean_waves.py', 'run_clean_wave_', 'run_clean_7ep', 'run_clean_ep',
)
AUTOPILOT_LABEL = 'com.skydive.autopilot'


def is_synthetic_cmd(cmd):
    c = str(cmd or '')
    return any(p in c for p in SYNTHETIC_CMD_PATTERNS)


def synthetic_allowed():
    if os.environ.get('SKYDIVE_ALLOW_SYNTHETIC') == '1':
        return True
    try:
        cfg = json.load(open(FEEDER_CONFIG))
        return cfg.get('allow_synthetic') is True
    except Exception:
        return False


def autopilot_state():
    """Read-only launchd query: 'running' | 'disabled' | 'not_loaded' | 'available'."""
    if sh("pgrep -f 'autopilot/[r]un.sh' | head -1"):
        return 'running'
    try:
        dis = subprocess.run(f"launchctl print-disabled gui/{UID}", shell=True,
                             capture_output=True, text=True, timeout=10).stdout or ''
        if f'"{AUTOPILOT_LABEL}" => disabled' in dis:
            return 'disabled'
    except Exception:
        pass
    try:
        r = subprocess.run(f"launchctl print gui/{UID}/{AUTOPILOT_LABEL}", shell=True,
                           capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return 'not_loaded'
    except Exception:
        return 'not_loaded'
    return 'available'

BASALT_PORTS = (18082, 18083, 18084, 18085, 18086, 18087, 18088, 18089, 18090)
BASALT_HOSTS = {18082: 'node5', 18083: 'node5', 18084: 'lan5070b', 18085: 'pc5', 18086: 'pc6',
                18087: 'node6', 18088: 'node8', 18089: 'winbox', 18090: 'pc12'}

LANES = {
    'gpu5090':  {'cap': 1, 'timeout': 4 * 3600, 'probe': ('gpu', 'cpod5090'), 'thresh': 10},
    'gpu5070a': {'cap': 1, 'timeout': 4 * 3600, 'probe': ('gpu', 'lan5070a'), 'thresh': 25},
    'basalt':   {'cap': 1, 'timeout': 4 * 3600, 'probe': ('basalt', None)},
    'splash':   {'cap': 1, 'timeout': 6 * 3600, 'probe': ('splash', None)},
    'mac':      {'cap': 1, 'timeout': 12 * 3600, 'probe': ('always', None)},
    'node6':    {'cap': 1, 'timeout': 4 * 3600, 'probe': ('gpu', 'node6'), 'thresh': 25},
}

BASALT_PROC_MARKERS = (
    'run_hard_ep.sh', 'run_hard5_g26.sh', 'run_hard6_g26.sh', 'run_hard7_g26.sh', 'run_hard8_g26.sh',
    'run_hard_n10_20261222.sh', 'run_hard_7ep_20261221.sh', 'run_clean_7ep_20261221.sh',
    'run_clean_ep.sh', 'run_clean_single', 'run_hard3_6ep.sh', 'run_hard4_6ep.sh',
    'run_smlplan_hard.sh', 'run_atspi', 'strelka_eval/',
    'lq_github_round.py', 'lq_forum_round.py', 'lq_inbox_triage.py', 'qa_gp_rel', 'gen_gp_rel')
SPLASH_PROC_MARKERS = ('q4_worker.py', 'voice_loop', 'voice_spec_bench', 'probe_partials',
                       'cot_leak_test', 'bench_stream', 'skydive bench')

for d in (PENDING, RUNNING, DONE, LOGS, LEASES):
    os.makedirs(d, exist_ok=True)


def sh(cmd, timeout=14):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ''


def say(msg):
    try:
        with open(LOG, 'a') as f:
            f.write(f"{time.strftime('%F %T')} {msg}\n")
    except Exception:
        pass


def alert(key, msg, alerts, throttle=600):
    """Record an alert (throttled). Returns True when it was emitted."""
    prev = alerts.get('last', {})
    now = time.time()
    if now - float(prev.get(key, 0)) < throttle:
        return False
    prev[key] = now
    alerts['last'] = prev
    line = f"{time.strftime('%F %T')} [{key}] {msg}"
    alerts['recent'].append(line)
    alerts['recent'] = alerts['recent'][-30:]
    try:
        with open(ALERTS, 'a') as f:
            f.write(line + '\n')
    except Exception:
        pass
    return True


def mode_now():
    try:
        return json.load(open(FLEET_MODE)).get('mode', 'day_capped')
    except Exception:
        return 'day_capped'


def lsof_est(port):
    return local_est_ports({port})


_FWD_OWNERS = ('ssh', 'sshd', 'ssh-session', 'sshd-session', 'ssh.exe')


def local_est_ports(ports, only_owners=None):
    """Count ESTABLISHED sockets whose LOCAL endpoint port is in ports; if only_owners is given,
    count only sockets owned by those process command names.
    2026-12-22 daily-audit (A-1): for Basalt tunnel ports pass only_owners=_FWD_OWNERS so that local
    loopback clients (e.g. qwen_dashboard's Python call to :18082 every 120s) are not counted as
    'external' traffic; the tunnel-side socket owned by ssh is the real signal."""
    out = sh("lsof -nP -iTCP -sTCP:ESTABLISHED -F pcn 2>/dev/null", timeout=10)
    n = 0
    cmd = ''
    for line in out.splitlines():
        if line.startswith('c'):
            cmd = line[1:].strip().lower()
        elif line.startswith('n'):
            if only_owners is not None and cmd not in only_owners:
                continue
            local = line[1:].split('->')[0]
            try:
                p = int(local.rsplit(':', 1)[1])
            except Exception:
                continue
            if p in ports:
                n += 1
    return n


def tcp_up(port, timeout=1.0):
    try:
        with socket.create_connection(('127.0.0.1', int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def basalt_health(port, timeout=1.5):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=timeout) as r:
            data = r.read(1000)
            return b'"loaded": true' in data or b'"loaded":true' in data
    except Exception:
        return False


def basalt_conns():
    return local_est_ports(set(BASALT_PORTS), only_owners=_FWD_OWNERS)


_VIEW_CMD_PREFIX = ('ssh ', 'scp ', 'grep ', 'egrep ', 'rg ', 'tail ', 'cat ', 'head ', 'less ',
                    'more ', 'type ', 'ps ', 'lsof ', 'find ')


def proc_busy(markers):
    """True if any live process looks like one of our batch scripts.
    Skips persistent snapshot shells and read-only viewer commands (ssh/cat/tail/grep ...)."""
    out = sh("ps -axo command= 2>/dev/null", timeout=8)
    for line in out.splitlines():
        if 'shell-snapshots' in line or 'snapshot-zsh' in line:
            continue
        ls = line.lstrip()
        if ls.startswith(_VIEW_CMD_PREFIX):
            continue
        for m in markers:
            if m in line:
                return True
    return False


def gpu_util(host, thresh=10):
    """Return float util average (or None when unreachable). Windows desktops have GPU spikes
    (browser/WDM redraw), so quiet hosts are sampled twice and averaged; clearly-busy skips the 2nd."""
    cmd = ("ssh -o ConnectTimeout=6 -o BatchMode=yes -o LogLevel=ERROR %s "
           "'nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits' 2>/dev/null" % host)
    out = sh(cmd, timeout=12)
    if not out:
        return None
    try:
        u = float(out.strip().splitlines()[-1].strip().split()[0])
    except Exception:
        return None
    if u >= thresh * 2:
        return u
    time.sleep(1.0)
    out2 = sh(cmd, timeout=12)
    try:
        u2 = float(out2.strip().splitlines()[-1].strip().split()[0])
        return (u + u2) / 2.0
    except Exception:
        return u


def probe(lane):
    kind, host = LANES[lane]['probe']
    if kind == 'always':
        return 'idle', ''
    if kind == 'gpu':
        th = LANES[lane].get('thresh', 10)
        u = gpu_util(host, th)
        if u is None:
            return 'down', f'{host} unreachable'
        return ('idle' if u < th else 'busy'), f'{host} util={u:.0f}%'
    if kind == 'basalt':
        conns = basalt_conns()
        busy_proc = proc_busy(BASALT_PROC_MARKERS)
        up = [p for p in BASALT_PORTS if basalt_health(p)]
        detail = f'up={len(up)}/{len(BASALT_PORTS)} conns={conns} proc={int(bool(busy_proc))}'
        if not up:
            return 'down', detail
        if conns > 0 or busy_proc:
            return 'busy', detail
        return 'idle', detail
    if kind == 'splash':
        if not tcp_up(8080):
            # splash server may still be booting; treat as down only if no listening socket
            return 'down', ':8080 not listening'
        conns = lsof_est(8080)
        proc = proc_busy(SPLASH_PROC_MARKERS)
        detail = f'conns={conns} proc={int(proc)}'
        if conns > 0 or proc:
            return 'busy', detail
        return 'idle', detail
    return 'idle', ''


def lease_state(lane):
    p = os.path.join(LEASES, lane + '.lease')
    if not os.path.exists(p):
        return False, ''
    try:
        txt = open(p).read().strip()
        now = time.time()
        until = None
        pid = None
        if txt.startswith('pid='):
            parts = {k.strip(): v.strip() for kv in txt.split(';') if '=' in kv for k, v in [kv.split('=', 1)]}
            pid = int(parts.get('pid', '0') or 0)
            _u = parts.get('until', '')
            until = float(_u) if _u else 0.0
            if until == 0.0 and parts.get('until', '') != 'indefinite':
                # 2026-12-22 daily-audit A-3: pid-form requires an explicit until (or literal 'indefinite')
                say(f'LEASE MALFORMED lane={lane} (pid-form without until): treated as expired')
                os.remove(p)
                return False, 'lease malformed'
            alive = False
            if pid > 0:
                try:
                    os.kill(pid, 0)
                    alive = True
                except Exception:
                    alive = False
            active = alive and (until == 0 or until > now)
        else:
            until = float(txt or 0)
            active = until > now
        if active:
            remain = int((until or 0) - now) if until else -1
            return True, f'lease remain={remain}s'
        os.remove(p)
        say(f'LEASE EXPIRED lane={lane}')
        return False, ''
    except Exception as e:
        # 2026-12-22 daily-audit A-3: fail closed on garbled lease (don't dispatch on top of unknown external work)
        say(f'LEASE PARSE_ERR lane={lane} {e!r} -> treated as leased (fail-closed)')
        return True, f'lease unreadable ({e!r})'


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def kill_tree(pid):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(os.getpgid(pid), sig)
        except Exception:
            try:
                os.kill(pid, sig)
            except Exception:
                pass
        time.sleep(2 if sig == signal.SIGTERM else 0.2)
        if not pid_alive(pid):
            return


def append_jsonl(path, obj):
    try:
        with open(path, 'a') as f:
            f.write(json.dumps(obj, ensure_ascii=False) + '\n')
    except Exception:
        pass


def reap(now):
    reaped = []
    for fn in sorted(os.listdir(RUNNING)):
        if not fn.endswith('.sh'):
            continue
        jid = fn[:-3]
        pidf = os.path.join(RUNNING, jid + '.pid')
        rcf = os.path.join(RUNNING, jid + '.rc')
        startf = os.path.join(RUNNING, jid + '.start')
        tof = os.path.join(RUNNING, jid + '.timeout')
        pid = 0
        try:
            pid = int(open(pidf).read().strip())
        except Exception:
            pass
        rc = None
        finished = False
        elapsed = None
        if os.path.exists(rcf):
            try:
                rc = int(open(rcf).read().strip())
            except Exception:
                rc = 'rc?'
            finished = True
        elif not pid or not pid_alive(pid):
            finished = True
            rc = 'lost'
        else:
            try:
                started = float(open(startf).read().strip())
            except Exception:
                started = os.path.getmtime(os.path.join(RUNNING, fn))
            elapsed = now - started
            try:
                tmo = int(open(tof).read().strip())
            except Exception:
                tmo = None
            if tmo is None:
                lane = jid.split('__', 1)[0]
                tmo = LANES.get(lane, {}).get('timeout', 4 * 3600)
            if elapsed > tmo:
                say(f'TIMEOUT {jid} elapsed={int(elapsed)}s > {tmo}s -> killpg')
                kill_tree(pid)
                rc = 'timeout'
                finished = True
        if not finished:
            continue
        # 2026-12-22 ops: if a job's wrapper died without cleaning up its process group
        # (e.g. killed externally), stray children (run_eval workers etc.) keep occupying
        # GPUs/Basalt. Clean the group when the leader pid is dead; if the leader is still
        # alive a wrapper-triggered tick is running inside that group, so do not killpg.
        nonzero = (rc == 'timeout' or rc == 'lost' or rc == 'rc?' or (isinstance(rc, int) and rc != 0))
        if nonzero and pid and not pid_alive(pid):
            try:
                os.killpg(pid, 0)  # raises if no members remain
                os.killpg(pid, signal.SIGTERM)
                time.sleep(1.0)
                try:
                    os.killpg(pid, signal.SIGKILL)
                except Exception:
                    pass
                say(f'ORPHAN_CLEANUP {jid} pgid={pid} (rc={rc})')
            except Exception:
                pass
        try:
            elapsed = now - float(open(startf).read().strip())
        except Exception:
            pass
        for suf in ('.sh', '.pid', '.rc', '.start', '.timeout', '.not_before'):
            src = os.path.join(RUNNING, jid + suf)
            if os.path.exists(src):
                try:
                    os.replace(src, os.path.join(DONE, os.path.basename(src)))
                except Exception:
                    pass
        rec = {'ts': time.strftime('%F %T'), 'epoch': now, 'jid': jid, 'lane': jid.split('__', 1)[0],
               'rc': rc, 'elapsed_s': round(elapsed, 1) if elapsed is not None else None}
        append_jsonl(HISTORY, rec)
        _el = f"{rec['elapsed_s']}s" if rec['elapsed_s'] is not None else 'n/a'
        say(f"REAP {jid} rc={rc} elapsed={_el} -> done")
        reaped.append(jid)
    return reaped


def start_job(fn, lane, mode, now):
    jid = fn[:-3]
    src = os.path.join(PENDING, fn)
    dst = os.path.join(RUNNING, fn)
    try:
        os.replace(src, dst)
    except Exception as e:
        say(f'STARTFAIL {jid} {e!r}')
        return None
    tosrc = os.path.join(PENDING, jid + '.timeout')
    if os.path.exists(tosrc):
        try:
            os.replace(tosrc, os.path.join(RUNNING, jid + '.timeout'))
        except Exception:
            pass
    nbsrc = os.path.join(PENDING, jid + '.not_before')
    if os.path.exists(nbsrc):
        try:
            os.remove(nbsrc)
        except Exception:
            pass
    logpath = os.path.join(LOGS, jid + '.log')
    rcpath = os.path.join(RUNNING, jid + '.rc')
    try:
        with open(logpath, 'a') as lf:
            lf.write(f"=== {time.strftime('%F %T')} start {jid} (orchestrator lane={lane} mode={mode})\n")
        env = dict(os.environ)
        env.update({'SKYDIVE_LANE': lane, 'SKYDIVE_MODE': mode, 'SKYDIVE_JOB': jid, 'SKYDIVE_ORCH': '1'})
        orch_py = os.path.abspath(__file__)
        wrapper = f'bash "$1" >> "$2" 2>&1; echo $? > "$3"; "{sys.executable}" "{orch_py}" >>/dev/null 2>&1'
        p = subprocess.Popen(
            ['/bin/bash', '-c', wrapper, '_', dst, logpath, rcpath],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, cwd=SCR, env=env)
        open(os.path.join(RUNNING, jid + '.pid'), 'w').write(str(p.pid))
        open(os.path.join(RUNNING, jid + '.start'), 'w').write(str(now))
        say(f'START {jid} lane={lane} pid={p.pid}')
        append_jsonl(HISTORY, {'ts': time.strftime('%F %T'), 'epoch': now, 'event': 'start', 'jid': jid,
                               'lane': lane, 'pid': p.pid})
        return p.pid
    except Exception as e:
        say(f'STARTFAIL {jid} {e!r}')
        for a, b in ((dst, os.path.join(PENDING, jid + '.sh')),
                     (os.path.join(RUNNING, jid + '.timeout'), os.path.join(PENDING, jid + '.timeout'))):
            try:
                if os.path.exists(a):
                    os.replace(a, b)
            except Exception:
                pass
        return None


def not_before_ts(fn):
    """Return epoch before which pending job fn must not start (0 = ready)."""
    p = os.path.join(PENDING, fn[:-3] + '.not_before')
    if not os.path.exists(p):
        return 0
    try:
        return float(open(p).read().strip())
    except Exception:
        return 0


def load_prev():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def ledger_stats(now):
    """24h active fraction per lane from ledger.jsonl (busy/leased/external count as active)."""
    lo = now - 86400
    tot = {}
    act = {}
    try:
        with open(LEDGER) as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get('epoch', 0) < lo:
                    continue
                for lane, st in (o.get('lanes') or {}).items():
                    tot[lane] = tot.get(lane, 0) + 1
                    if st in ('busy', 'leased', 'external', 'partial'):
                        act[lane] = act.get(lane, 0) + 1
    except Exception:
        pass
    out = {}
    for lane in LANES:
        n = tot.get(lane, 0)
        out[lane] = round(100.0 * act.get(lane, 0) / n, 1) if n else None
    return out


def trim_ledger():
    try:
        if os.path.getsize(LEDGER) < 8 * 1024 * 1024:
            return
        lo = time.time() - 7 * 86400
        keep = []
        with open(LEDGER) as f:
            for line in f:
                try:
                    if json.loads(line).get('epoch', 0) >= lo:
                        keep.append(line)
                except Exception:
                    pass
        with open(LEDGER, 'w') as f:
            f.writelines(keep)
    except Exception:
        pass


def tick():
    now = time.time()
    lockf = open(TICK_LOCK, 'w')
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except Exception:
        return  # previous tick still running

    mode = mode_now()
    prev = load_prev()
    alerts = {'last': dict(prev.get('alert_last') or {}), 'recent': list(prev.get('alerts') or [])}

    reaped = reap(now)

    # deterministic feeder (keeps repeatable pipelines full without waiting for LLM rounds)
    try:
        import feeder
        feeder.run(now=now, enqueue=enqueue_job)
    except Exception as e:
        say(f'FEEDER_ERR {e!r}')

    # own running jobs per lane
    own = {}
    for fn in sorted(os.listdir(RUNNING)):
        if fn.endswith('.sh'):
            lane = fn.split('__', 1)[0]
            own.setdefault(lane, []).append(fn[:-3])

    pending = sorted(f for f in os.listdir(PENDING) if f.endswith('.sh'))
    pending_by_lane = {}
    for fn in pending:
        pending_by_lane.setdefault(fn.split('__', 1)[0], []).append(fn)

    lane_state = {}
    probe_cache = {}
    details = {}
    for lane in LANES:
        cap = LANES[lane]['cap']
        running_jids = own.get(lane, [])
        if running_jids:
            if len(running_jids) >= cap:
                st, detail = 'busy', 'own:' + '+'.join(running_jids)
            else:
                st, detail = 'partial', 'own:' + '+'.join(running_jids)
        else:
            leased, ldetail = lease_state(lane)
            if leased:
                st, detail = 'leased', ldetail
            else:
                key = (LANES[lane]['probe'][0], LANES[lane]['probe'][1])
                if key not in probe_cache:
                    try:
                        probe_cache[key] = probe(lane)
                    except Exception as e:
                        probe_cache[key] = ('down', f'probe err {e!r}')
                pst, detail = probe_cache[key]
                st = {'idle': 'idle', 'busy': 'external', 'down': 'down'}.get(pst, pst)
        lane_state[lane] = st
        details[lane] = detail

    # dispatch pending jobs on idle lanes
    started = []
    for fn in pending:
        if now < not_before_ts(fn):
            continue
        try:
            _ptxt = open(os.path.join(PENDING, fn), errors='replace').read()
        except Exception:
            _ptxt = ''
        if is_synthetic_cmd(_ptxt) and not synthetic_allowed():
            if alert(f'SYNTHETIC_BLOCKED:{fn}',
                     f'pending synthetic job {fn} blocked by ops policy (not dispatched; archive it)', alerts, 3600):
                say(f'BLOCKED_SYNTHETIC_PENDING {fn} (allow_synthetic=false)')
            continue
        lane = fn.split('__', 1)[0]
        if lane not in LANES:
            if alert(f'UNKNOWN_LANE:{lane}', f'pending {fn} has unknown lane', alerts, 3600):
                pass
            continue
        cap = LANES[lane]['cap']
        if len(own.get(lane, [])) >= cap:
            continue
        if lane_state[lane] not in ('idle', 'partial'):
            # Splash Qwen4 keeps a long-lived external client connection; don't let it block queued q4 work.
            if not (lane == 'splash' and lane_state[lane] == 'external'):
                continue
        pid = start_job(fn, lane, mode, now)
        if pid:
            own.setdefault(lane, []).append(fn[:-3])
            started.append(fn[:-3])
            pending_by_lane.get(lane, []).remove(fn)
            details[lane] = 'own:' + '+'.join(own[lane])
            lane_state[lane] = 'busy' if len(own[lane]) >= cap else 'partial'
        else:
            continue

    # ledger
    append_jsonl(LEDGER, {'ts': time.strftime('%F %T'), 'epoch': round(now), 'mode': mode, 'lanes': lane_state})
    stats = ledger_stats(now)

    # idle_since bookkeeping
    prev_lanes = prev.get('lanes') or {}
    lanes_out = {}
    needs_refill = False
    refill_why = []
    for lane in LANES:
        st = lane_state[lane]
        q = pending_by_lane.get(lane, [])
        ready = [f for f in q if not_before_ts(f) <= now]
        q_disp = [f + ('(deferred)' if not_before_ts(f) > now else '') for f in q]
        if st == 'idle':
            idle_since = (prev_lanes.get(lane) or {}).get('idle_since') or now
        else:
            idle_since = None
        if st == 'idle' and not ready:
            next_nb = min((not_before_ts(f) for f in q), default=0)
            wait = int(next_nb - now) if next_nb > now else 0
            if (not q) or wait > 1800:
                needs_refill = True
                refill_why.append(lane)
                alert(f'IDLE_NO_WORK:{lane}',
                      f'lane={lane} {st}, ready queue empty (pending={len(q)}, next_ready_in={wait}s, {details[lane]})',
                      alerts, 600)
        running_jid = own.get(lane, [None])[0]
        elapsed = None
        if running_jid:
            try:
                elapsed = round(now - float(open(os.path.join(RUNNING, running_jid + '.start')).read().strip()))
            except Exception:
                try:
                    elapsed = round(now - os.path.getmtime(os.path.join(RUNNING, running_jid + '.sh')))
                except Exception:
                    elapsed = None
        lanes_out[lane] = {
            'status': st, 'detail': details[lane], 'job': running_jid, 'elapsed_s': elapsed,
            'queue': q_disp, 'queue_depth': len(q), 'queue_ready': len(ready), 'idle_since': idle_since,
            'idle_s': round(now - idle_since) if idle_since else None,
            'active_24h_pct': stats.get(lane), 'cap': LANES[lane]['cap'],
        }
        if st == 'down':
            alert(f'LANE_DOWN:{lane}', f'lane={lane} resource down: {details[lane]}', alerts, 900)

    # basalt auto-heal: any endpoint down -> run watchdog (throttled)
    bd = details.get('basalt', '')
    if bd.startswith('up=') and not bd.startswith(f'up={len(BASALT_PORTS)}/'):
        if alert('BASALT_DEGRADED', f'basalt {bd} -> run watchdog', alerts, 300):
            if not sh("pgrep -f '[b]asalt_watchdog.sh' | head -1"):
                try:
                    subprocess.Popen(['/bin/bash', BASALT_WATCHDOG], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                except Exception:
                    pass

    # auto-refill: previously kickstarted full-permission autopilot on every idle lane.
    # 2026-12-22 ops: detect disabled/nonexistent autopilot and log a clear skipped status;
    # never auto-kickstart unless SKYDIVE_ALLOW_AUTOPILOT_KICKSTART=1. Real work is scheduled
    # by pipeline/real_task_queue.py (launchd com.skydive.realqueue).
    last_kick = float(prev.get('last_kick') or 0)
    kick_status = str(prev.get('kick_status') or 'none')
    kick_detail = str(prev.get('kick_detail') or '')
    kick_skip_log = float(prev.get('kick_skip_log') or 0)
    if needs_refill:
        try:
            with open(NEEDS_REFILL, 'w') as f:
                f.write(f"{time.strftime('%F %T')} lanes={','.join(refill_why)} "
                        f"real_queue=pipeline/real_task_queue.py\n")
        except Exception:
            pass
        aps = autopilot_state()
        if aps in ('disabled', 'not_loaded'):
            kick_status = 'skipped_' + aps
            kick_detail = f'{AUTOPILOT_LABEL} {aps.replace("_", " ")}; kickstart not attempted'
        elif now - last_kick <= 120:
            pass  # keep previous status while throttled
        elif os.environ.get('SKYDIVE_ALLOW_AUTOPILOT_KICKSTART') != '1':
            kick_status = 'skipped_policy'
            kick_detail = 'auto-kickstart disabled (SKYDIVE_ALLOW_AUTOPILOT_KICKSTART != 1)'
        else:
            try:
                r = subprocess.run(f"launchctl kickstart gui/{UID}/{AUTOPILOT_LABEL}",
                                   shell=True, capture_output=True, text=True, timeout=15)
                kr, kerr = r.returncode, (r.stderr or '').strip()[:120]
            except Exception as e:
                kr, kerr = -1, repr(e)
            if kr == 0:
                last_kick = now
                kick_status = 'kicked'
                kick_detail = 'kickstarted autopilot'
                say(f'KICKSTART autopilot feeder (idle lanes without work: {",".join(refill_why)})')
            else:
                kick_status = 'failed'
                kick_detail = f'rc={kr} {kerr}'
                alert('KICKSTART_FAILED', f'rc={kr} {kerr}', alerts, 600)
        if kick_status.startswith('skipped_') and now - kick_skip_log > 1800:
            kick_skip_log = now
            say(f'KICKSTART_SKIPPED {kick_detail} (idle lanes: {",".join(refill_why)}; '
                f'real work -> pipeline/real_task_queue.py)')
    elif os.path.exists(NEEDS_REFILL):
        try:
            os.remove(NEEDS_REFILL)
        except Exception:
            pass

    state = {
        'ts': time.strftime('%F %T'), 'epoch': round(now), 'mode': mode,
        'lanes': lanes_out, 'pending_total': sum(len(v) for v in pending_by_lane.values()),
        'running_total': sum(len(v) for v in own.values()),
        'needs_refill': needs_refill, 'refill_lanes': refill_why,
        'last_kick': last_kick, 'kick_status': kick_status, 'kick_detail': kick_detail,
        'kick_skip_log': kick_skip_log,
        'alerts': alerts['recent'][-20:], 'alert_last': alerts['last'],
    }
    tmp = STATE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)
    trim_ledger()
    # close flock file
    lockf.close()


def cmd_status():
    try:
        s = json.load(open(STATE))
    except Exception:
        print('no state.json'); return
    print(f"{s['ts']}  mode={s['mode']}  pending={s['pending_total']} running={s['running_total']} needs_refill={s['needs_refill']}"
          f"  kick_status={s.get('kick_status', '?')} ({s.get('kick_detail', '')})")
    for lane, l in s['lanes'].items():
        q = ' '.join(l['queue']) if l['queue'] else '-'
        print(f"  {lane:9s} {l['status']:9s} job={l['job'] or '-':34s} elapsed={l['elapsed_s'] or 0:6}s "
              f"24h={l['active_24h_pct']}%  q=[{q}]  ({l['detail']})")


def enqueue_job(lane, slug, cmd, tmo=None):
    import re as _re
    if lane not in LANES:
        raise ValueError(f'unknown lane: {lane}')
    if is_synthetic_cmd(cmd) and not synthetic_allowed():
        say(f'BLOCKED synthetic enqueue lane={lane} slug={slug}')
        raise ValueError('synthetic job blocked by ops policy (allow_synthetic is false in feeder_config.json)')
    slug = _re.sub(r'[^A-Za-z0-9_.-]+', '_', slug)
    lockf = open(os.path.join(Q, '.add.lock'), 'w')
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        nums = []
        for f in os.listdir(PENDING) + os.listdir(RUNNING) + os.listdir(DONE):
            m = _re.match(r'^' + _re.escape(lane) + r'__(\d+)_', f)
            if m:
                nums.append(int(m.group(1)))
        n = max(nums) + 1 if nums else 1
        jid = f'{lane}__{n:02d}_{slug}'
        p = os.path.join(PENDING, jid + '.sh')
        pt = p + '.tmp'
        with open(pt, 'w') as f:
            f.write('#!/bin/bash\nset -o pipefail\n' + cmd + '\n')
        os.chmod(pt, 0o755)
        if tmo:
            with open(p[:-3] + '.timeout.tmp', 'w') as f:
                f.write(str(tmo))
            os.replace(p[:-3] + '.timeout.tmp', p[:-3] + '.timeout')
        os.replace(pt, p)
    finally:
        lockf.close()
    return jid


def cmd_add(argv):
    if len(argv) < 3:
        print('usage: orchestrator.py add <lane> <slug> "<bash command>" [timeout_s]'); return 2
    lane, slug, cmd = argv[0], argv[1], argv[2]
    if lane not in LANES:
        print('unknown lane:', lane, 'valid:', ','.join(LANES)); return 2
    tmo = None
    if len(argv) > 3:
        try:
            tmo = int(argv[3])
        except ValueError:
            print('invalid timeout:', argv[3]); return 2
        if tmo < 0:
            print('invalid timeout (negative):', argv[3]); return 2
        if tmo == 0:
            tmo = None
    jid = enqueue_job(lane, slug, cmd, tmo)
    print(os.path.join(PENDING, jid + '.sh'))
    return 0


def main():
    a = sys.argv[1:]
    if a and a[0] == 'status':
        cmd_status(); return 0
    if a and a[0] == 'add':
        return cmd_add(a[1:])
    tick(); return 0


if __name__ == '__main__':
    sys.exit(main() or 0)