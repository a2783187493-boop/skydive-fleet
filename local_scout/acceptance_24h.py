#!/usr/bin/env python3
"""24h unattended-operation acceptance check from ledger/alerts/wave logs.

Observation starts at OBS_START (after scheduler fixes + manual queue baseline).
Until elapsed >= 24h AND all checks pass, the system must NOT be reported as "fixed/根治".
"""
import glob
import json
import os
import re
import time
from datetime import datetime

SCR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
Q = os.path.join(SCR, 'local_scout', 'jobq')
OUT = os.path.join(SCR, 'local_scout', 'acceptance_24h.json')
OBS_START = '2026-12-22 10:56:00'
REQUIRED_H = 24.0
IDLE_THRESH_PCT = 3.0
WAIT_MEDIAN_MAX = 2.0
WAIT_P90_MAX = 5.0
LANES = ['gpu5090', 'gpu5070a', 'basalt', 'splash', 'mac', 'node6']


def _ts(s):
    return datetime.strptime(s[:19], '%Y-%m-%d %H:%M:%S').timestamp()


def compute(now=None):
    now = now or time.time()
    start = _ts(OBS_START)
    elapsed_h = round(max(0.0, (now - start) / 3600.0), 2)
    checks = []
    # 1) idle/no-work alerts since start
    idle_alerts = []
    degraded = []
    try:
        for ln in open(os.path.join(Q, 'alerts.log'), errors='replace'):
            m = re.match(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[([^\]]+)\]', ln)
            if not m:
                continue
            if _ts(m.group(1)) < start:
                continue
            if m.group(2).startswith('IDLE_NO_WORK'):
                idle_alerts.append(ln.strip()[:200])
            elif m.group(2).startswith('BASALT_DEGRADED'):
                degraded.append(ln.strip()[:200])
    except Exception:
        pass
    checks.append({'name': 'no_idle_no_work_alerts', 'ok': len(idle_alerts) == 0,
                   'detail': f'{len(idle_alerts)} alerts since {OBS_START}' + ((': ' + idle_alerts[-1]) if idle_alerts else '')})

    # 2) avoidable idle % per lane from ledger (idle only; down excluded)
    rows = []
    try:
        for ln in open(os.path.join(Q, 'ledger.jsonl'), errors='replace'):
            try:
                o = json.loads(ln)
            except Exception:
                continue
            if float(o.get('epoch', 0)) >= start:
                rows.append(o)
    except Exception:
        pass
    lane_stats = {}
    idle_ok = True
    for lane in LANES:
        vals = [o['lanes'].get(lane) for o in rows if lane in (o.get('lanes') or {})]
        tot = len(vals)
        if tot == 0:
            lane_stats[lane] = {'ticks': 0}
            continue
        idle = sum(1 for v in vals if v == 'idle')
        down = sum(1 for v in vals if v == 'down')
        act = sum(1 for v in vals if v in ('busy', 'partial', 'external', 'leased'))
        pct = round(100.0 * idle / tot, 2)
        lane_stats[lane] = {'ticks': tot, 'idle_pct': pct, 'down_pct': round(100.0 * down / tot, 1),
                            'active_pct': round(100.0 * act / tot, 1)}
        if lane != 'node6' and pct > IDLE_THRESH_PCT:
            idle_ok = False
    checks.append({'name': f'avoidable_idle_le_{IDLE_THRESH_PCT}pct', 'ok': idle_ok,
                   'detail': {k: v.get('idle_pct') for k, v in lane_stats.items()}})

    # 3) Basalt: every skipped endpoint must be justified by host-unreachable evidence
    down_times = {}
    wd = os.path.join(SCR, 'local_scout', 'basalt_watchdog.log')
    if os.path.exists(wd):
        for ln in open(wd, errors='replace'):
            m = re.match(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ', ln)
            if not m or _ts(m.group(1)) < start:
                continue
            hm = re.search(r'host=(\w+) (?:DOWN \(host unreachable)', ln)
            if hm:
                down_times.setdefault(hm.group(1), []).append(_ts(m.group(1)))
    unexplained = []
    waves = []
    for f in glob.glob(os.path.join(Q, 'logs', 'basalt__*clean_r*.log')):
        txt = open(f, errors='replace').read()
        sm = re.search(r'^=== (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) start', txt, re.M)
        if not sm or _ts(sm.group(1)) < start:
            continue
        wt = _ts(sm.group(1))
        b = len(re.findall(r'^BATCH r5_clean', txt, re.M))
        sk = re.findall(r'^SKIP \S+ endpoint=([^:]+):', txt, re.M)
        waves.append({'round': (re.search(r'clean_r(\d+)', os.path.basename(f)) or [None, '?'])[1],
                      'slots': b, 'active': b - len(sk), 'skipped': sk})
        for h in sk:
            ok = any(abs(wt - t) <= 1800 for t in down_times.get(h, []))
            if not ok:
                unexplained.append((waves[-1]['round'], h))
    checks.append({'name': 'basalt_skips_justified_by_host_down', 'ok': len(unexplained) == 0,
                   'detail': {'waves': waves, 'unexplained_skips': unexplained}})

    # 4) dispatch gap: time from previous job end to next start on same lane (after observation start;
#    pre-queued jobs waiting for their turn are good, what matters is not idling after a slot frees)
    starts = {}
    ends = {}
    try:
        for ln in open(os.path.join(Q, 'history.jsonl'), errors='replace'):
            try:
                o = json.loads(ln)
            except Exception:
                continue
            ep = float(o.get('epoch', 0))
            if o.get('event') == 'start':
                starts.setdefault(o.get('lane'), []).append((ep, o.get('jid')))
            elif 'rc' in o:
                ends[o.get('jid')] = ep
    except Exception:
        pass
    gaps = []
    first_in_window = set()
    for lane, ss in starts.items():
        ss.sort()
        prev_end = None
        for ep, jid in ss:
            if ep < start:
                continue
            if lane in first_in_window:
                if prev_end is not None:
                    gaps.append(max(0.0, (ep - prev_end) / 60.0))
            else:
                first_in_window.add(lane)
            if jid in ends:
                prev_end = ends[jid] if prev_end is None else max(prev_end, ends[jid])
    gaps.sort()

    def _pct(a, p):
        if not a:
            return None
        return round(a[min(len(a) - 1, int(p * len(a)))], 1)

    med, p90 = _pct(gaps, 0.5), _pct(gaps, 0.9)
    qw_ok = bool(gaps) and med is not None and med <= WAIT_MEDIAN_MAX and p90 <= WAIT_P90_MAX
    qw = {'n': len(gaps), 'dispatch_gap_median_min': med, 'dispatch_gap_p90_min': p90,
          'thresholds': {'median_max': WAIT_MEDIAN_MAX, 'p90_max': WAIT_P90_MAX}}
    checks.append({'name': 'dispatch_gap_within_bounds', 'ok': qw_ok, 'detail': qw})

    # 5) elapsed
    elapsed_ok = elapsed_h >= REQUIRED_H
    checks.append({'name': 'observation_24h_elapsed', 'ok': elapsed_ok,
                   'detail': f'{elapsed_h}h / {REQUIRED_H}h since {OBS_START}'})

    overall = elapsed_ok and all(c['ok'] for c in checks)
    return {
        'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'obs_start': OBS_START,
        'elapsed_h': elapsed_h, 'required_h': REQUIRED_H,
        'phase': 'PASS' if overall else ('OBSERVING' if not elapsed_ok else 'FAIL'),
        'overall_ok': overall,
        'statement': '补丁已上，观察期未结束（<24h 不得称已根治）' if not elapsed_ok else ('24h 验收通过' if overall else '24h 验收未通过'),
        'checks': checks, 'lane_stats': lane_stats, 'basalt_degraded_alerts': len(degraded),
    }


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
            open(os.path.join(SCR, 'local_scout', 'acceptance_24h.err.log'), 'a').write(f"{time.strftime('%F %T')} {e!r}\n")
        except Exception:
            pass
        return None


if __name__ == '__main__':
    p = refresh()
    print(json.dumps({k: p.get(k) for k in ('ts', 'phase', 'overall_ok', 'elapsed_h', 'statement')}, ensure_ascii=False, indent=1))
    for c in p.get('checks', []):
        print(('PASS' if c['ok'] else 'PENDING/FAIL'), c['name'], str(c.get('detail'))[:200])
