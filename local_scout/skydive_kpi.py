#!/usr/bin/env python3
"""Real-time Skydive-parity progress: measured capability KPIs / targets, auto-read from artifacts.

- Only measured real benchmark/harness artifacts count; missing metric = 0.
- No credit for file existence/reports/synthetic training milestones.
- Recomputes on every dashboard refresh (60s); writes skydive_kpi.json.
"""
import glob
import json
import os
import re
import time

SCR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(SCR, 'local_scout', 'skydive_kpi_targets.json')
OUT = os.path.join(SCR, 'local_scout', 'skydive_kpi.json')


def _mtime(path):
    try:
        return time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(path)))
    except Exception:
        return None


def _read_json(path):
    try:
        return json.load(open(path))
    except Exception:
        return None


def _pct_metric(files, choose='best_valid'):
    """files: list of (path, [field candidates]) ; returns (value, source, when) or (None,None,None)."""
    best = None
    for p, fields in files:
        d = _read_json(p)
        if not isinstance(d, dict):
            continue
        # validity gate if fields present
        n = d.get('n')
        err = d.get('err', 0) or 0
        tech = d.get('technical_unparse', d.get('unparse', 0)) or 0
        if n and (err > 0.01 * n or tech > 0.02 * n):
            continue  # invalid run excluded from KPI (still shown elsewhere)
        for f in fields:
            v = d.get(f)
            if isinstance(v, (int, float)) and 0 <= v <= 100:
                if best is None or v > best[0]:
                    best = (float(v), os.path.relpath(p, SCR), _mtime(p))
                break
    return best if best else (None, None, None)


def _osworld_metric():
    p = os.path.join(SCR, 'osworld_eval', 'OSWORLD_SMALL39_FIX1_VERDICT.md')
    try:
        txt = open(p, errors='replace').read()
        m = re.search(r'→\s*\*\*(\d+)/39', txt)
        if m:
            ok = int(m.group(1))
            return (round(100.0 * ok / 39.0, 2), os.path.relpath(p, SCR), _mtime(p))
        m = re.search(r'(\d+)/39\s*\(\s*([0-9.]+)%', txt)
        if m:
            return (float(m.group(2)), os.path.relpath(p, SCR), _mtime(p))
    except Exception:
        pass
    return (None, None, None)


def _mac_e2e_metric():
    p = os.path.join(SCR, 'pipeline', 'results', 'e2e_autonomous', 'real_mac_e2e_autonomous.json')
    d = _read_json(p)
    if isinstance(d, dict) and d.get('n_tasks'):
        return (round(float(d.get('success_pct') or 0), 2), d.get('n_tasks'),
                'pipeline/results/e2e_autonomous/real_mac_e2e_autonomous.json', _mtime(p))
    p = os.path.join(SCR, 'local_scout', 'real_mac_e2e_results.json')
    d = _read_json(p)
    if isinstance(d, dict):
        n = d.get('n_tasks', d.get('n'))
        for k in ('success_pct', 'success_rate'):
            if isinstance(d.get(k), (int, float)):
                v = float(d[k])
                if k == 'success_rate' and v <= 1.0:
                    v *= 100.0
                return (round(v, 2), n if isinstance(n, (int, float)) else None,
                        'local_scout/real_mac_e2e_results.json', _mtime(p))
    return (None, None, None, None)


def _real_window_metric():
    pa = os.path.join(SCR, 'pipeline', 'results', 'e2e_autonomous', 'real_mac_e2e_autonomous.json')
    da = _read_json(pa)
    if isinstance(da, dict) and da.get('step_see_to_click_p50_ms'):
        return (da.get('step_see_to_click_p50_ms'), da.get('step_see_to_click_p95_ms'),
                da.get('success_pct'), 'pipeline/results/e2e_autonomous/real_mac_e2e_autonomous.json', _mtime(pa))
    p2 = os.path.join(SCR, 'pipeline', 'results', 'real_mac_e2e_bench.json')
    d2 = _read_json(p2)
    if isinstance(d2, dict) and d2.get('step_see_to_click_p50_ms'):
        return (d2.get('step_see_to_click_p50_ms'), d2.get('step_see_to_click_p95_ms'),
                d2.get('success_pct'), 'pipeline/results/real_mac_e2e_bench.json', _mtime(p2))
    p = os.path.join(SCR, 'pipeline', 'results', 'bench_results.json')
    d = _read_json(p)
    if isinstance(d, dict):
        r = (d.get('real') or {}).get('summary') or {}
        lat = r.get('latency_ms') or {}
        sc = lat.get('see_to_click_ms') or {}
        return (sc.get('p50'), sc.get('p95'), r.get('accuracy'), 'pipeline/results/bench_results.json', _mtime(p))
    return (None, None, None, None, None)


def _voice_metric():
    p = os.path.join(SCR, 'voice', 'VOICE_REPORT.md')
    try:
        txt = open(p, errors='replace').read()
        m = re.search(r'speech end→play_start median\s+([0-9.]+)\s*ms', txt)
        if m:
            return (float(m.group(1)), 'voice/VOICE_REPORT.md', _mtime(p))
    except Exception:
        pass
    return (None, None, None)


def _exists_flag(relpath):
    p = os.path.join(SCR, relpath)
    if os.path.exists(p) and os.path.getsize(p) > 0:
        return 1.0
    return 0.0


def compute(now=None):
    cfg = json.load(open(CFG))
    # gather raw metrics once
    sspro = _pct_metric([
        (os.path.join(SCR, 'strelka_probe', 'solfan_sspro_side1920_gated_summary.json'), ['acc_pct', 'gated_acc_pct', 'overall_acc_pct']),
        (os.path.join(SCR, 'strelka_probe', 'sspro_full1581_side1920_uiv_http_summary.json'), ['acc_pct']),
        (os.path.join(SCR, 'strelka_probe', 'solfan_sspro_side1920_summary.json'), ['acc_pct']),
    ])
    ssv2 = _pct_metric([(os.path.join(SCR, 'strelka_probe', 'ssv2_desktop334_uiv_http.json'), ['acc_pct'])])
    atyp = _pct_metric([(os.path.join(SCR, 'strelka_probe', 'solfan_atypical_summary.json'), ['acc_pct'])])
    pb = _pct_metric([(os.path.join(SCR, 'strelka_probe', 'solfan_pb_orig_gated_sameproto.json'), ['acc_pct']),
                      (os.path.join(SCR, 'strelka_probe', 'solfan_pb_orig_sameproto.json'), ['acc_pct'])])
    osval = _osworld_metric()
    mace2e = _mac_e2e_metric()
    rw_p50, rw_p95, rw_acc, rw_src, rw_when = _real_window_metric()
    vo_val, vo_src, vo_when = _voice_metric()
    acc = _read_json(os.path.join(SCR, 'local_scout', 'acceptance_24h.json')) or {}
    mbench = _read_json(os.path.join(SCR, 'pipeline', 'results', 'real_mac_e2e_bench.json')) or {}

    meas = {
        'sspro_side1920': (sspro[0], sspro[1], sspro[2]),
        'ssv2_desktop': (ssv2[0], ssv2[1], ssv2[2]),
        'atypical': (atyp[0], atyp[1], atyp[2]),
        'pointerbench': (pb[0], pb[1], pb[2]),
        'osworld_small39': (osval[0], osval[1], osval[2]),
        'mac_real_e2e': (mace2e[0], mace2e[2], mace2e[3]),
        'real_see_to_click_p50': (rw_p50, rw_src, rw_when),
        'real_see_to_click_p95': (rw_p95, rw_src, rw_when),
        'voice_cascade_median': (vo_val, vo_src, vo_when),
        'voice_real_mic': (None, None, None),  # self-built flag is not accepted as evidence
        'fleet_24h_acceptance': (1.0 if acc.get('overall_ok') else 0.0,
                                 'local_scout/acceptance_24h.json' if acc else None,
                                 acc.get('ts') if acc else None),
        'third_party_repro': (None, None, None),  # no independent reproduction yet; not a flag-file claim
        'real_e2e_published': (None, None, None),  # publication is informational, does not earn delivery credit
    }

    meas_n = {'mac_real_e2e': mace2e[1]}
    pillars = []
    for pl in cfg.get('pillars', []):
        rows = []
        ratios = []
        for t in pl.get('targets', []):
            tid = t['id']
            val, src, when = meas.get(tid, (None, None, None))
            raw_ratio = 0.0
            if val is None:
                ratio = 0.0
                status = 'no_data'
            elif 'target_ms' in t:
                tgt = float(t['target_ms'])
                ratio = min(1.0, tgt / max(val, 1e-9)) if val > 0 else 0.0
                raw_ratio = ratio
                status = 'target_met' if ratio >= 1.0 else 'below_target'
            elif 'target_bin' in t:
                ratio = min(1.0, float(val) / float(t['target_bin'])) if float(t['target_bin']) > 0 else 0.0
                raw_ratio = ratio
                status = 'met' if ratio >= 1.0 else 'not_met'
            else:
                tgt = float(t['target_pct'])
                ratio = min(1.0, float(val) / tgt) if tgt > 0 else 0.0
                raw_ratio = ratio
                status = 'target_met' if ratio >= 1.0 else 'below_target'
            n_val = meas_n.get(tid)
            sample_factor = 1.0
            if 'min_n' in t and isinstance(n_val, (int, float)) and n_val >= 0:
                sample_factor = min(1.0, float(n_val) / float(t['min_n']))
                if sample_factor < 1.0:
                    ratio = raw_ratio * sample_factor
                    status = 'small_n_discounted'
            ratios.append(ratio)
            rows.append({'id': tid, 'label': t['label'], 'value': val, 'target': t.get('target_pct', t.get('target_ms', t.get('target_bin'))),
                         'unit': 'pct' if 'target_pct' in t else ('ms' if 'target_ms' in t else 'bin'),
                         'ratio': round(ratio, 3), 'raw_ratio': round(raw_ratio, 3), 'n': n_val,
                         'min_n': t.get('min_n'), 'sample_factor': round(sample_factor, 3),
                         'status': status, 'source': src, 'source_time': when})
        pct = round(100.0 * sum(ratios) / max(1, len(ratios)), 1) if ratios else 0.0
        pillars.append({'key': pl['key'], 'name': pl['name'], 'weight': pl['weight'], 'pct': pct, 'rows': rows})

    overall = round(sum(p['pct'] * float(p['weight']) for p in pillars), 1)
    payload = {
        'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
        'overall_pct': overall,
        'title': '内部工程记分卡（自定义目标/权重，非 Skydive 官方达成度）',
        'is_internal_scorecard': True,
        'definition': cfg.get('principle'),
        'pillars': pillars,
        'notes': {
            'real_window_bench_accuracy': rw_acc,
            'real_window_bench_note': 'real 20 题 TextEdit/Safari（2026-12-21 15:22）：accuracy 是预测点击点落在目标 OCR 框内（单步选中率，未验证真实应用结果；旧版窗口坐标/点击后端 bug 已于 12-22 修复）；仅作历史延迟参考。真实多步 pilot 见 real_mac_e2e（n=2, 2026-12-22）',
            'acceptance_phase': acc.get('phase'),
            'acceptance_elapsed_h': acc.get('elapsed_h'),
            'mac_e2e_autonomous': {'n': mace2e[1], 'success_pct': mace2e[0], 'controller': 'Qwen4-35B-A3B (not small model)', 'used_in_kpi': True},
            'mac_e2e_bench': {'n': mbench.get('n_tasks'), 'success_pct': mbench.get('success_pct'),
                              'by_app': mbench.get('by_app'), 'by_route': mbench.get('by_route'),
                              'p50_ms': mbench.get('step_see_to_click_p50_ms'), 'p95_ms': mbench.get('step_see_to_click_p95_ms'),
                              'note': '20 scripted per-step tasks; not autonomous; kept for reference only.'},
        },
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
            open(os.path.join(SCR, 'local_scout', 'skydive_kpi.err.log'), 'a').write(f"{time.strftime('%F %T')} {e!r}\n")
        except Exception:
            pass
        return None


if __name__ == '__main__':
    p = refresh()
    print(f"内部工程指数: {p['overall_pct']}%  ({p['ts']}) [非 Skydive 官方达成度]")
    for pl in p['pillars']:
        print(f"  {pl['pct']:5.1f}% (w={pl['weight']}) {pl['name']}")
        for r in pl['rows']:
            print(f"      {r['id']:24s} value={r['value']} target={r['target']} ratio={r['ratio']} {r['status']} src={r['source']} @{r['source_time']}")