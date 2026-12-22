#!/usr/bin/env python3
"""Scheduler efficiency audit from ledger/history/wave logs -> scheduler_stats.json.

Gives the dashboard short-window utilization, idle/down gap segments with cause,
queue wait, goodput, and Basalt endpoint availability (instead of only rolling 24h%).
"""
import glob
import json
import os
import re
import statistics
import time
from datetime import datetime, timedelta

SCR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
Q = os.path.join(SCR, 'local_scout', 'jobq')
OUT = os.path.join(SCR, 'local_scout', 'scheduler_stats.json')
LEDGER = os.path.join(Q, 'ledger.jsonl')
HISTORY = os.path.join(Q, 'history.jsonl')
STATE = os.path.join(Q, 'state.json')
LOGS = os.path.join(Q, 'logs')
DONE = os.path.join(Q, 'done')

ACTIVE = ('busy', 'partial', 'external', 'leased')
LANES = ['gpu5090', 'gpu5070a', 'basalt', 'splash', 'mac', 'node6']


def _ts(s):
    return datetime.strptime(s[:19], '%Y-%m-%d %H:%M:%S').timestamp()


def _pct(vals):
    if not vals:
        return None
    return round(100.0 * sum(1 for v in vals if v in ACTIVE) / len(vals), 1)


def compute(now=None):
    now = now or time.time()
    rows = []
    try:
        with open(LEDGER) as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if now - float(o.get('epoch', 0)) <= 86400 + 300:
                    rows.append(o)
    except Exception:
        pass
    rows.sort(key=lambda o: float(o.get('epoch', 0)))

    lanes_out = {}
    state = {}
    try:
        state = json.load(open(STATE))
    except Exception:
        pass
    st_lanes = state.get('lanes') or {}

    windows = {'1h': 3600, '6h': 21600, '24h': 86400}
    gap_cut = now - 6 * 3600
    for lane in LANES:
        w = {}
        for name, span in windows.items():
            vals = [o['lanes'].get(lane) for o in rows if float(o.get('epoch', 0)) >= now - span]
            w[name] = _pct(vals)
        cur = st_lanes.get(lane) or {}
        # gaps in last 6h (idle or down)
        segs = []
        cur_seg = None
        for o in rows:
            ep = float(o.get('epoch', 0))
            v = o['lanes'].get(lane)
            bad = v in ('idle', 'down') or v is None
            if ep < gap_cut:
                continue
            if bad:
                if cur_seg is None:
                    cur_seg = [ep, ep, v or 'idle']
                else:
                    cur_seg[1] = ep
                    cur_seg[2] = v or cur_seg[2]
            else:
                if cur_seg is not None:
                    segs.append(cur_seg)
                    cur_seg = None
        if cur_seg is not None:
            cur_seg[1] = now
            segs.append(cur_seg)
        gaps = []
        for a, b, st in segs:
            mins = (b - a) / 60.0
            if mins >= 3:
                gaps.append({'start': time.strftime('%H:%M', time.localtime(a)),
                             'end': 'now' if b >= now - 30 else time.strftime('%H:%M', time.localtime(b)),
                             'min': round(mins), 'status': st})
        gaps.sort(key=lambda g: -g['min'])
        lanes_out[lane] = {
            'active_1h': w['1h'], 'active_6h': w['6h'], 'active_24h': w['24h'],
            'status': cur.get('status'), 'job': cur.get('job'), 'detail': cur.get('detail', ''),
            'idle_s': cur.get('idle_s'), 'queue_depth': cur.get('queue_depth', 0),
            'gaps_6h': gaps[:5], 'gap_min_6h': sum(g['min'] for g in gaps),
        }

    # idle classification (audit-freeze vs actionable) — shared with qwen_dashboard/idle_notify
    idle_summary = {}
    try:
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import idle_policy
        _info = idle_policy.classify_lanes(state, now=now)
        for _lane in lanes_out:
            _d = _info.get(_lane) or {}
            for _k in ('idle_reason', 'frozen', 'urgent'):
                if _k in _d:
                    lanes_out[_lane][_k] = _d[_k]
        _idle = {k: v for k, v in _info.items() if v.get('status') == 'idle'}
        idle_summary = {
            'idle_lanes': sorted(_idle),
            'urgent_lanes': [k for k, v in _idle.items() if v.get('urgent')],
            'frozen_lanes': [k for k, v in _idle.items() if v.get('frozen')],
            'reasons': {k: v.get('idle_reason') for k, v in _info.items() if v.get('status') == 'idle'},
        }
    except Exception as e:
        idle_summary = {'error': repr(e)}

    # queue wait + goodput from history / done scripts
    starts = {}
    fins = []
    try:
        with open(HISTORY) as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get('event') == 'start':
                    starts[o['jid']] = o
                elif 'rc' in o:
                    fins.append(o)
    except Exception:
        pass
    waits = []
    for p in glob.glob(os.path.join(DONE, '*.sh')):
        jid = os.path.basename(p)[:-3]
        st = starts.get(jid)
        if not st:
            continue
        if now - _ts(st['ts']) > 86400:
            continue
        try:
            created = os.path.getmtime(p)
        except Exception:
            continue
        wmin = max(0.0, (_ts(st['ts']) - created) / 60.0)
        if wmin <= 30:
            waits.append(wmin)
    waits_sorted = sorted(waits)

    def pctl(a, p):
        if not a:
            return None
        return round(a[min(len(a) - 1, int(p * len(a)))], 1)

    fin24 = [o for o in fins if now - float(o.get('epoch', 0)) <= 86400]
    ok24 = sum(1 for o in fin24 if o.get('rc') == 0)
    by_lane = {}
    for o in fin24:
        b = by_lane.setdefault(o.get('lane', '?'), {'n': 0, 'ok': 0, 'elapsed_h': 0.0})
        b['n'] += 1
        b['ok'] += int(o.get('rc') == 0)
        b['elapsed_h'] = round(b['elapsed_h'] + float(o.get('elapsed_s') or 0) / 3600.0, 2)

    # Basalt endpoint availability from wave logs (last 12 waves; active = BATCH - SKIP)
    wave_logs = glob.glob(os.path.join(LOGS, 'basalt__*clean_r*.log'))
    parsed = []
    for f in wave_logs:
        m = re.search(r'clean_r(\d+)', os.path.basename(f))
        if not m:
            continue
        txt = open(f, errors='replace').read()
        b = len(re.findall(r'^BATCH r5_clean', txt, re.M))
        s = len(re.findall(r'^SKIP r5_clean', txt, re.M))
        sk = re.findall(r'^SKIP \S+ endpoint=([^:]+):', txt, re.M)
        if b:
            parsed.append((int(m.group(1)), b, s, sk))
    parsed.sort()
    recent = parsed[-8:]
    ep_summary = {
        'waves_considered': len(recent),
        'recent': [{'round': r, 'slots': b, 'active': b - s, 'skipped': sk} for r, b, s, sk in recent],
        'avg_active': round(statistics.mean([b - s for _, b, s, _ in recent]), 2) if recent else None,
        'avg_slots': round(statistics.mean([b for _, b, _, _ in recent]), 2) if recent else None,
    }
    skip_counter = {}
    for _, _, _, sk in parsed:
        for h in sk:
            skip_counter[h] = skip_counter.get(h, 0) + 1
    ep_summary['skips_by_host_all_waves'] = skip_counter

    payload = {
        'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
        'lanes': lanes_out,
        'queue': {
            'pending': state.get('pending_total'), 'running': state.get('running_total'),
            'needs_refill': state.get('needs_refill'),
            'refill_lanes': state.get('refill_lanes') or [],
            'wait_median_min': pctl(waits_sorted, 0.5), 'wait_p90_min': pctl(waits_sorted, 0.9),
            'wait_n_under30m': len(waits_sorted),
        },
        'goodput_24h': {'finished': len(fin24), 'ok': ok24, 'ok_pct': round(100.0 * ok24 / max(1, len(fin24)), 1),
                        'by_lane': by_lane},
        'basalt_endpoints': ep_summary,
        'idle_summary': idle_summary,
    }
    return payload


def refresh():
    try:
        p = compute()
        tmp = OUT + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
        os.replace(tmp, OUT)
        return p
    except Exception as e:
        try:
            with open(os.path.join(SCR, 'local_scout', 'scheduler_stats.err.log'), 'a') as f:
                f.write(f"{time.strftime('%F %T')} {e!r}\n")
        except Exception:
            pass
        return None


if __name__ == '__main__':
    p = refresh()
    if not p:
        raise SystemExit(1)
    print(json.dumps({'ts': p['ts'], 'lanes': {k: (v['active_1h'], v['active_6h'], v['active_24h'], v['gap_min_6h']) for k, v in p['lanes'].items()},
                      'queue': p['queue'], 'goodput_24h': p['goodput_24h'], 'basalt_endpoints': p['basalt_endpoints']}, ensure_ascii=False, indent=1))