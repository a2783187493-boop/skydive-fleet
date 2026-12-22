#!/usr/bin/env python3
"""Deterministic queue feeder — keeps repeatable pipelines full without LLM latency.

Invoked at the start of every orchestrator tick (so newly queued jobs can dispatch in
the same tick). Config: local_scout/feeder_config.json; log: local_scout/feeder.log.

Rules implemented:
  basalt_clean : keep >= depth pending+running clean teacher waves (run_clean_wave_8ep.sh)
                 up to max_round; round numbers derived from pending/running/done scripts
                 and results/r5_clean<N>_runner.log.
  mac_dedup    : after a new r5_clean<N>_merged.json lands, enqueue dedup_clean_waves.py
                 --max-round N if no dedup job pending/running and dedup coverage < N.
"""
import glob
import json
import os
import re
import time

SCR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
Q = os.path.join(SCR, 'local_scout', 'jobq')
PENDING, RUNNING, DONE = (os.path.join(Q, d) for d in ('pending', 'running', 'done'))
AE = os.path.join(SCR, 'agent_eval')
RESULTS = os.path.join(AE, 'results')
CONFIG = os.path.join(SCR, 'local_scout', 'feeder_config.json')
LOG = os.path.join(SCR, 'local_scout', 'feeder.log')

# 2026-12-22 ops: fail-closed defaults. Every rule is OFF unless the config file
# explicitly sets "enabled": true; synthetic rules additionally require the top-level
# "allow_synthetic": true switch. A missing/corrupt config therefore enqueues nothing.
DEFAULTS = {
    'allow_synthetic': False,
    'basalt_clean': {'enabled': False, 'depth': 4, 'timeout': 2400, 'max_round': 60},
    'mac_dedup': {'enabled': False, 'timeout': 1800},
    'splash_q4': {'enabled': False, 'timeout': 43200, 'max_seed': 100},
    'lane_backlog': {'enabled': False},
}
SYNTHETIC_RULES = ('basalt_clean', 'mac_dedup', 'splash_q4')
ALL_RULES = ('basalt_clean', 'mac_dedup', 'splash_q4', 'lane_backlog')
DISABLED_NOTICE_INTERVAL = 6 * 3600


def log(msg):
    try:
        with open(LOG, 'a') as f:
            f.write(f"{time.strftime('%F %T')} {msg}\n")
    except Exception:
        pass


def load_cfg():
    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    try:
        with open(CONFIG) as f:
            user = json.load(f)
        if isinstance(user, dict):
            for k, v in user.items():
                if k == 'allow_synthetic':
                    cfg[k] = (v is True)
                elif isinstance(v, dict):
                    cfg.setdefault(k, {}).update(v)
                else:
                    cfg[k] = v
    except Exception:
        # Missing/corrupt config => keep fail-closed defaults (everything disabled).
        pass
    return cfg


def rule_enabled(cfg, name):
    """Return True only when rule `name` is explicitly enabled in config.
    Synthetic rules also require the top-level allow_synthetic opt-in."""
    c = cfg.get(name) if isinstance(cfg, dict) else None
    if not isinstance(c, dict) or c.get('enabled') is not True:
        return False
    if name in SYNTHETIC_RULES and cfg.get('allow_synthetic') is not True:
        return False
    return True


def _note_disabled(cfg, now):
    """Write a single throttled status line showing the feeder is disabled (ops visibility)."""
    if any(rule_enabled(cfg, r) for r in ALL_RULES):
        return
    statep = os.path.join(SCR, 'local_scout', 'feeder_state.json')
    try:
        st = json.load(open(statep))
    except Exception:
        st = {}
    last = float(st.get('last_disabled_notice') or 0)
    if now - last < DISABLED_NOTICE_INTERVAL:
        return
    log('FEEDER_DISABLED all rules off (basalt_clean=false mac_dedup=false splash_q4=false '
        'lane_backlog=false allow_synthetic=false); synthetic autofill stopped; '
        'real work -> pipeline/real_task_queue.py')
    st['last_disabled_notice'] = now
    tmp = statep + '.tmp'
    try:
        with open(tmp, 'w') as f:
            json.dump(st, f, ensure_ascii=False, indent=1)
        os.replace(tmp, statep)
    except Exception:
        pass


def _read(p):
    try:
        with open(p, errors='replace') as f:
            return f.read()
    except Exception:
        return ''


def _lane_jobs(lane):
    out = []
    for d in (PENDING, RUNNING, DONE):
        try:
            names = os.listdir(d)
        except Exception:
            continue
        for fn in names:
            if fn.startswith(lane + '__') and fn.endswith('.sh'):
                out.append((d, fn, os.path.join(d, fn)))
    return out


def _clean_wave_rules(now, enqueue, cfg):
    if not rule_enabled(cfg, 'basalt_clean'):
        return
    c = cfg.get('basalt_clean') or {}
    depth = int(c.get('depth', 4))
    max_round = c.get('max_round')
    tmo = int(c.get('timeout', 2400))
    script = c.get('script', 'run_clean_wave_9ep.sh')
    pat = re.compile(r'run_clean_wave_(?:8|9)ep\.sh\s+(\d+)')
    rounds = set()
    qn = 0
    for d, fn, p in _lane_jobs('basalt'):
        m = pat.search(_read(p))
        if not m:
            continue
        n = int(m.group(1))
        rounds.add(n)
        if d in (PENDING, RUNNING):
            qn += 1
    for p in glob.glob(os.path.join(RESULTS, 'r5_clean*_runner.log')):
        m = re.search(r'r5_clean(\d+)_runner\.log$', os.path.basename(p))
        if m and int(m.group(1)) >= 8:
            rounds.add(int(m.group(1)))
    nxt = (max(rounds) + 1) if rounds else 52
    while qn < depth:
        if max_round is not None and nxt > int(max_round):
            break
        cmd = ("cd %s && W=$([ \"${SKYDIVE_MODE:-day_capped}\" = \"night_full\" ] && echo 2 || echo 1) "
               "&& WAVE_WORKERS=$W bash %s %d" % (AE, script, nxt))
        jid = enqueue('basalt', f'clean_r{nxt}', cmd, tmo)
        log(f"AUTO_ENQUEUE basalt {jid} (clean wave r{nxt}; pending+running {qn}->{qn + 1}, depth={depth})")
        qn += 1
        nxt += 1


def _mac_dedup_rules(now, enqueue, cfg):
    if not rule_enabled(cfg, 'mac_dedup'):
        return
    c = cfg.get('mac_dedup') or {}
    # coverage from dedup JSON; invalid if any round/file reported replay or worker errors
    cov = 0
    try:
        d = json.load(open(os.path.join(RESULTS, 'clean_waves_dedup_incremental.json')))
        bad = False
        good = 0
        for x in d.get('rounds', []):
            if x.get('err_files'):
                bad = True
                break
            rv = str(x.get('round') or '')
            if rv.isdigit():
                good = max(good, int(rv))
        files = d.get('files') or {}
        if isinstance(files, dict):
            for v in files.values():
                if isinstance(v, dict):
                    e = str(v.get('error') or '')
                    if 'worker:' in e or 'BrokenProcessPool' in e or 'Traceback' in e:
                        bad = True
                        break
        cov = 0 if bad else max(good, int(d.get('max_round') or 0)) if good else 0
    except Exception:
        cov = 0
    latest = 0
    for p in glob.glob(os.path.join(RESULTS, 'r5_clean*_merged.json')):
        m = re.search(r'r5_clean(\d+)_merged\.json$', os.path.basename(p))
        if m:
            latest = max(latest, int(m.group(1)))
    if latest <= cov:
        return
    for d, fn, p in _lane_jobs('mac'):
        if d in (PENDING, RUNNING) and 'dedup_clean_waves.py' in _read(p):
            return  # one dedup at a time (workers=5)
    tmo = int(c.get('timeout', 1800))
    workers = int(c.get('workers', 3))
    cmd = (f"cd {AE} && .venv/bin/python dedup_clean_waves.py --workers {workers} --max-round {latest} --hard")
    jid = enqueue('mac', f'dedup_clean_waves_r{latest}', cmd, tmo)
    log(f"AUTO_ENQUEUE mac {jid} (dedup max_round={latest}, covered={cov})")


def _splash_rules(now, enqueue, cfg):
    if not rule_enabled(cfg, 'splash_q4'):
        return
    c = cfg.get('splash_q4') or {}
    sp = [(d, fn, p) for d, fn, p in _lane_jobs('splash') if d in (PENDING, RUNNING)]
    if sp:
        return
    seeds = set()
    for d, fn, p in _lane_jobs('splash'):
        txt = _read(p)
        if 'q4_worker.py' in txt:
            m = re.search(r'--osatlas-seed\s+(\d+)', txt)
            if m:
                seeds.add(int(m.group(1)))
    nxt = (max(seeds) + 1) if seeds else 12
    max_seed = c.get('max_seed')
    if max_seed is not None and nxt > int(max_seed):
        return
    tmo = int(c.get('timeout', 43200))
    cmd = (f"cd {SCR}/qwen4_load && python3 -u q4_worker.py --workers 2 --cap-total 2 --others-pause 2 "
           f"--no-eval --osatlas-limit 4000 --osatlas-seed {nxt} --ssv2-distill 0 --exit-when-done >> worker.out 2>&1")
    jid = enqueue('splash', f'q4_osatlas_seed{nxt}', cmd, tmo)
    log(f"AUTO_ENQUEUE splash {jid} (q4 osatlas seed {nxt})")


def _backlog_rules(now, enqueue, cfg):
    """Pre-approved ready-job backlog (local_scout/lane_backlog.json): fill gpu/mac lanes to
    min_depth when no experiment is queued; skip until prereg exists; skip once done_check passes."""
    c = cfg.get('lane_backlog') or {}
    if not rule_enabled(cfg, 'lane_backlog'):
        return
    path = os.path.join(SCR, 'local_scout', 'lane_backlog.json')
    try:
        items = json.load(open(path))
    except Exception:
        return
    if not isinstance(items, list):
        return
    statep = os.path.join(SCR, 'local_scout', 'feeder_state.json')
    try:
        st = json.load(open(statep))
    except Exception:
        st = {}
    enq = st.get('backlog_enqueued') or {}
    changed = False
    try:
        from progress_engine import check as pcheck
    except Exception:
        pcheck = None

    def qdepth(lane):
        return sum(1 for d, fn, p in _lane_jobs(lane) if d in (PENDING, RUNNING))

    for it in items:
        # fail-closed: backlog entries must opt in explicitly with "enabled": true
        if not isinstance(it, dict) or it.get('enabled') is not True:
            continue
        bid, lane, cmd = it.get('id'), it.get('lane'), it.get('cmd')
        slug = it.get('slug') or bid
        if not bid or not cmd or lane not in ('gpu5090', 'gpu5070a', 'mac', 'basalt', 'splash'):
            continue
        done = False
        if pcheck and it.get('done_check'):
            try:
                done = bool(pcheck(it['done_check']))
            except Exception:
                done = False
        if done:
            if bid in enq:
                enq.pop(bid, None)
                changed = True
            continue
        if bid in enq:
            continue
        target = int(it.get('min_depth', 2))
        if qdepth(lane) >= target:
            continue
        pr = it.get('prereg')
        if pr and not os.path.exists(os.path.join(SCR, pr)):
            log(f"BACKLOG_SKIP {bid}: prereg missing {pr}")
            continue
        jid = enqueue(lane, slug, cmd, it.get('timeout'))
        enq[bid] = now or time.time()
        changed = True
        log(f"BACKLOG_ENQUEUE {bid} -> {jid} (lane={lane}, target_depth={target})")
    if changed:
        st['backlog_enqueued'] = enq
        tmp = statep + '.tmp'
        try:
            with open(tmp, 'w') as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
            os.replace(tmp, statep)
        except Exception:
            pass


def run(now=None, enqueue=None, say=None):
    if enqueue is None:
        return
    cfg = load_cfg()
    _note_disabled(cfg, now or time.time())
    for fn in (_clean_wave_rules, _mac_dedup_rules, _splash_rules, _backlog_rules):
        try:
            fn(now or time.time(), enqueue, cfg)
        except Exception as e:
            log(f'ERROR {fn.__name__}: {e!r}')


if __name__ == '__main__':
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import orchestrator as o
    run(now=time.time(), enqueue=o.enqueue_job)
    print('feeder done')