#!/usr/bin/env python3
"""Qwen4 dashboard brain: collect live facts (agents / machines / queues) -> ask local Qwen4-35B-A3B
to write a one-line overview + per-agent "doing" + per-machine "doing" + 1-24h plan
-> write ~/claude-code/scratch/dashboard_extra.json (rendered by ~/tools/dash_update.py).

Run by launchd com.skydive.qwen-dashboard every 120s.
Facts are deterministic; Qwen4 only phrases "doing"/plan (validated, with deterministic fallback).
"""
import glob, json, os, re, subprocess, time, urllib.request
from datetime import datetime

HOME = os.path.expanduser('~')
ROOT = os.path.join(HOME, 'claude-code', 'scratch')
AP = os.path.join(HOME, 'claude-code', 'autopilot')
NS = os.path.join(HOME, '.claude/projects/-Users-<user>-claude-code-scratch/memory/NEXT_STEPS.md')
STATUS_JSON = os.path.join(ROOT, 'dashboard_status.json')
EXTRA = os.path.join(ROOT, 'dashboard_extra.json')
LOGF = os.path.join(ROOT, 'local_scout', 'qwen_dashboard.log')
EPS = [18082, 18084, 18086, 18088, 18089, 18090, 18083]


def sh(cmd, timeout=8):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ''


def tail_lines(path, n=3, maxlen=260):
    try:
        ls = open(path, errors='replace').read().splitlines()
        return [l[:maxlen] for l in ls[-n:]]
    except Exception:
        return []


def last_start_end(path):
    st = en = None
    for l in tail_lines(path, 800, 200):
        m = re.search(r'==== (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) START', l)
        if m: st = m.group(1)[11:]
        m = re.search(r'==== (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) END rc=(\d+)', l)
        if m: en = m.group(1)[11:] + ' rc=' + m.group(2)
    return st, en


def launchctl_skydive():
    d = {}
    for l in sh('launchctl list | grep com.skydive', 6).splitlines():
        p = l.split('\t')
        if len(p) == 3:
            d[p[2].strip()] = None if p[0].strip() == '-' else p[0].strip()
    return d


def proc_alive(pat):
    return bool(sh(f'pgrep -f "{pat}" | head -1', 5).strip())


PROJ = os.path.join(HOME, '.claude/projects/-Users-<user>-claude-code-scratch')
PROJ2 = os.path.join(HOME, '.claude/projects/-Users-<user>-Documents-deepseek-harness-default-workspace-ai-workspace---')


def _first_user(f):
    try:
        for l in open(f, errors='replace'):
            try: d = json.loads(l)
            except Exception: continue
            m = d.get('message') if isinstance(d.get('message'), dict) else None
            if m and m.get('role') == 'user':
                c = m.get('content')
                if isinstance(c, list):
                    c = ' '.join(str(x.get('text', '')) for x in c if isinstance(x, dict))
                return str(c)[:300]
    except Exception:
        pass
    return ''


def session_stats():
    out = []
    try:
        files = sorted(glob.glob(os.path.join(PROJ, '*.jsonl')), key=os.path.getmtime)[-24:]
        files += sorted(glob.glob(os.path.join(PROJ2, '*.jsonl')), key=os.path.getmtime)[-3:]
    except Exception:
        return out
    for f in files:
        try:
            calls = 0; ott = 0; ts = []
            for l in open(f, errors='replace'):
                try: d = json.loads(l)
                except Exception: continue
                m = d.get('message') if isinstance(d.get('message'), dict) else None
                u = m.get('usage') if isinstance(m, dict) else None
                if u:
                    calls += 1; ott += int(u.get('output_tokens') or 0); ts.append(d.get('timestamp'))
            if len(ts) >= 2:
                a = datetime.fromisoformat(ts[0].replace('Z', '+00:00')); b = datetime.fromisoformat(ts[-1].replace('Z', '+00:00'))
                dur = max((b - a).total_seconds(), 1.0)
            else:
                dur = 0.0
            fu = _first_user(f)
            if PROJ2 in f: kind = 'promo863'
            elif '自动推进代理' in fu: kind = 'autopilot'
            elif '定时推进心跳' in fu: kind = 'heartbeat'
            elif '前沿调研' in fu: kind = 'rescan'
            elif '侦察智能体' in fu: kind = 'scout'
            else: kind = 'other'
            out.append({'f': f, 'mtime': os.path.getmtime(f), 'calls': calls, 'out': ott, 'dur': dur,
                        'tps': round(ott / dur, 1) if dur else 0.0, 'kind': kind})
        except Exception:
            pass
    return out


def pick_session(sess, kind):
    cand = [x for x in sess if x.get('kind') == kind]
    if not cand:
        return None
    best = max(cand, key=lambda x: x['mtime'])
    if time.time() - best['mtime'] > 6 * 3600:
        return None
    return best


def fmt_tps(x, note=''):
    if not x or not x.get('tps'):
        return '—'
    return f"{x['tps']:.0f} tok/s" + (f"（{x['calls']} calls{note}）" if x.get('calls') else '')



def vt_chan():
    try:
        st = open(os.path.join(HOME, '.cache', 'vectide_health')).read().strip()
        # 2026-12-22 daily-audit J-1: file line is '<ts> up (start) model=...'; ' up' not startswith('up')
        if ' up' in st:
            return 'Vectide → token-plan 自动路由 · deepseek-v4.1-flash-1214（claude-agent）'
    except Exception:
        pass
    return '阿里 token-plan · deepseek-v4.1-flash-1214（claude-ds 兜底）'


def collect_agents():
    lc = launchctl_skydive()
    ag = []

    def rlabel(st, en, run):
        if run and st and (not en or st >= en.split(' ')[0]):
            return f'本轮 {st} 起' + (f'（上次 END {en}）' if en else '')
        if st and en and en.split(' ')[0] < st:
            return f'上一轮 {st} 起（被终止，无 END；再前一轮 END {en}）'
        return f'上一轮 {st or "?"}→{en or "?"}'

    def add(name, channel, running, last, next_, doing_fallback, tps=''):
        ag.append({'name': name, 'channel': channel, 'state': 'running' if running else 'idle',
                   'last': last or '', 'next': next_ or '', 'doing': doing_fallback, 'tps': tps})
    sess = session_stats()

    st, en = last_start_end(os.path.join(AP, 'autopilot.log'))
    run = bool(lc.get('com.skydive.autopilot'))
    add('autopilot', vt_chan(), run,
        rlabel(st, en, run),
        '' if run else 'launchd 40min 间隔',
        '编排主循环：读状态→决策→派活/写 NEXT_STEPS（运行中）' if run else '空闲，等下一轮 launchd 触发',
        fmt_tps(pick_session(sess, 'autopilot')))
    st, en = last_start_end(os.path.join(AP, 'heartbeat.log'))
    run = bool(lc.get('com.skydive.heartbeat'))
    add('heartbeat', vt_chan(), run,
        rlabel(st, en, run), '' if run else '约 120min 间隔',
        '定时心跳：机队利用率检查 + 补队列' if run else '空闲',
        fmt_tps(pick_session(sess, 'heartbeat')))
    rs = tail_lines(os.path.join(AP, 'rescan.log'), 600, 200)
    rtxt = ''
    for l in reversed(rs):
        if 'Round' in l:
            rtxt = l[:60]; break
    # 2026-12-22 daily-audit E-5: prefer newest rescan_rNN.md for the round label (rescan.log may only mention older rounds)
    try:
        _rfs = sorted(glob.glob(os.path.join(ROOT, 'rescan_r[0-9]*.md')), key=os.path.getmtime)
        if _rfs:
            _m = re.search(r'rescan_r(\d+)', os.path.basename(_rfs[-1]))
            if _m:
                rtxt = f'Round {_m.group(1)} 已落盘（{time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(_rfs[-1])))}）'
    except Exception:
        pass
    st2, en2 = last_start_end(os.path.join(AP, 'rescan.log'))
    run = bool(lc.get('com.skydive.rescan'))
    add('rescan', '阿里 token-plan · deepseek-v4.1-flash-1214 → Workflow 6 scout + 综合 + 对抗审稿', run,
        rtxt or (st or ''), '8h 间隔' if not run else '',
        '前沿调研（6 scout 并行：HF/GitHub/arXiv/榜单/中文源/引擎）' if run else '空闲',
        fmt_tps(pick_session(sess, 'rescan')))
    st, en = last_start_end(os.path.join(HOME, 'claude-code/promo863/promo863.log'))
    run = bool(lc.get('com.skydive.promo863'))
    add('promo863', vt_chan(), run,
        rlabel(st, en, run), '' if run else '每小时',
        '863 工作台巡检（用户自己的任务）' if run else '空闲',
        fmt_tps(pick_session(sess, 'promo863')))
    rt = tail_lines(os.path.join(ROOT, 'redteam/loop.log'), 1, 200)
    rtt = (rt[0] if rt else '')
    m = re.search(r'(\d{8}_\d{4})\.md', rtt)
    rt_tps = '—'
    try:
        rj = sorted(glob.glob(os.path.join(ROOT, 'redteam/redteam_*.json')), key=os.path.getmtime)[-1]
        j = json.load(open(rj))
        ct = (j.get('usage') or {}).get('completion_tokens', 0); sec = j.get('sec') or 0
        if ct and sec: rt_tps = f"{ct / sec:.0f} tok/s（{ct} tok / {sec:.0f}s）"
    except Exception:
        pass
    rt_run = proc_alive('[r]edteam_critic.py')
    add('redteam_critic', 'Vectide · glm-5.4（每 ~45min 一次）', rt_run,
        ('上次 ' + m.group(1)[9:11] + ':' + m.group(1)[11:13]) if m else '', '~45min 循环',
        '红队审查报告已出：' + (rtt.split(' -> ')[0][:60] if rtt else '等待'), rt_tps)
    lq = tail_lines(os.path.join(ROOT, 'local_scout/lq_scout.log'), 3, 200)
    lastlq = next((l for l in reversed(lq) if 'LQ round' in l), '')
    lf = tail_lines(os.path.join(ROOT, 'local_scout/lq_forum_scout.log'), 3, 200)
    lastlf = next((l for l in reversed(lf) if 'LQ forum round' in l), '')
    try:
        qs = json.load(open(os.path.join(ROOT, 'qwen4_load/state.json')))
        qtxt = f"done {qs.get('done')} / pending {qs.get('pending')}（ok {qs.get('ok')} err {qs.get('err')}，decode {qs.get('metrics_decode_tps', 0):.1f} tok/s）"
    except Exception:
        qtxt = ''
    q4_tps = '—'
    try:
        q4_tps = f"{qs.get('metrics_decode_tps', 0):.0f} tok/s decode · prefill {qs.get('metrics_prefill_tps', 0):.0f}"
    except Exception:
        pass
    add('q4_worker', '本地 Qwen4-35B-A3B · Mac Splash :8080（数据队列）', proc_alive('q4_worker.py'), qtxt,
        '', 'SSv2 grounding 评测 + OS-Atlas 蒸馏轨迹生成（2 worker 封顶）' if qtxt else '', q4_tps)
    # paraphrase generation job (v2 variants 3&4)
    prun = proc_alive('gen_gp_rel_extra_paraphrases')
    psum = ''
    try:
        d = json.load(open(os.path.join(ROOT, 'gui_primitives/gp_rel_v2_paraphrases_v34_stats.json')))
        psum = (f"v2 第3/4条改写 {d.get('ok')}/{d.get('unique_total')} ok（full2 {d.get('full2')}，err {d.get('err')}）"
                f"todo {d.get('todo_at_start')} aborted={d.get('aborted')} @{str(d.get('ts',''))[11:16]}")
    except Exception:
        pass
    add('gp-rel-rewrite', '本地 Qwen4-35B-A3B · Basalt 6 端（指令改写任务）', prun, psum, '',
        ('运行中；' if prun else '已停（STOP_LOSS 质量门：only_1_valid 难例太多）；') + psum)
    # qwen-dashboard (self, 120s)
    self_run = ('getpid' in open('/proc/self/status').read()) if False else True  # 2026-12-22 daily-audit: this row is built BY qwen_dashboard itself (it is running now); pgrep never matches own ancestors
    qd_tps = '—'
    try:
        lgl = tail_lines(os.path.join(ROOT, 'local_scout', 'qwen_dashboard.log'), 1, 300)
        mm = re.search(r'sec=([\d.]+) ctok=(\d+)', lgl[0]) if lgl else None
        if mm:
            qd_tps = f"{int(mm.group(2)) / max(float(mm.group(1)), 0.1):.0f} tok/s（{mm.group(2)} tok / {mm.group(1)}s）"
    except Exception:
        pass
    add('qwen-dashboard', '本地 Qwen4-35B-A3B · Basalt :18082（看板摘要，120s）', self_run,
        '每 120s 刷新 dashboard_extra.json', 'launchd 120s', '采集状态 → Qwen4 写看板 overview/doing/plan_24h', qd_tps)
    return ag


def collect_machines():
    try:
        d = json.load(open(STATUS_JSON))
        ms = d.get('machines') or []
    except Exception:
        ms = []
    out = []
    for m in ms:
        out.append({'key': m.get('key', m.get('name')), 'name': m.get('name'), 'status': m.get('status'),
                    'util': m.get('util'), 'mem': m.get('mem'), 'note': (m.get('note') or '')[:160]})
    return out


def build_prompt(agents, machines, idle_info=None):
    try:
        fm = json.load(open(os.path.join(ROOT, 'fleet_mode.json'))).get('mode', '?')
    except Exception:
        fm = '?'
    now = time.strftime('%F %T')
    lines = [f'当前时间 {now} CST；fleet_mode={fm}（day_capped=工作日 9–22 点本地 Win 机 ≤85% 利用率）', '', '## 子智能体（实测）']
    for a in agents:
        lines.append(f"- {a['name']} [{a['channel']}] state={a['state']} | 最近: {a['last']} | 下次: {a['next']} | 程序摘要: {a['doing']}")
    lines.append('')
    lines.append('## 机器（≤60s 前 dash_update 实测；工具=GPU利用率/显存）')
    for m in machines:
        lines.append(f"- {m['key']} ({m['status']}): util={m['util']}% mem={m['mem']} note={m['note']}")
    lines.append('')
    try:
        import json as _j
        _st = _j.load(open(os.path.join(ROOT, 'local_scout/jobq/state.json')))
        _ls = []
        for _k, _v in _st.get('lanes', {}).items():
            _ls.append(f"{_k}={_v.get('status')} job={_v.get('job') or '-'} q={_v.get('queue_depth')} ({_v.get('detail')})")
        lines.append('## 调度队列（jobq/state.json ' + str(_st.get('ts', '')) + '）')
        lines.append('; '.join(_ls))
        lines.append('')
    except Exception:
        pass
    if idle_info:
        lines.append('')
        lines.append('## 空闲 lane 通知（idle_notify.py → 调度子智能体 inbox）')
        for lane, v in sorted((idle_info.get('lanes') or {}).items()):
            if v.get('status') == 'idle':
                tag = 'URGENT' if v.get('urgent') else ('FROZEN' if v.get('frozen') else 'INFO')
                lines.append(f"- {lane} [{tag}] idle_s={v.get('idle_s')} — {v.get('idle_reason')}")
        lines.append(f"通知动作={idle_info.get('action')} autopilot_running={idle_info.get('autopilot_running')} inbox={idle_info.get('inbox_written')}")
    lines.append('## NEXT_STEPS 顶部（最近一轮状态 + 下一轮计划）')
    try:
        ns = open(NS, encoding='utf-8').read()
        lines.append(ns[:3500])
    except Exception:
        pass
    lines.append('')
    names = [a['name'] for a in agents]
    mkeys = [m['key'] for m in machines]
    sys = ('你是「Skydive 小模型」项目看板的实时维护员（Qwen4-35B-A3B）。只依据给你的实测事实，不编造数字/文件名；'
           '不确定就写得笼统一点。输出严格 JSON（不要代码块外的解释）。')
    user = ('根据下面事实，生成看板 JSON：\n'
            '{\n "overview": "一句话当前全局状态（≤70字）",\n'
            ' "agents": {每个子智能体名: "≤45字现在在干什么/下一步"},\n'
            ' "machines": {每台机器 key: "≤45字这台电脑在干什么（或空闲原因）"},\n'
            ' "plan_24h": [{"time":"HH:MM","what":"≤50字计划/预期事件"}, ...]  // 从当前到未来 24h，按时间排序，4–8 条，每条 what ≤40 字\n}\n'
            '要求：\n'
            f'- agents 的键必须恰好是这些（一个不能少）：{json.dumps(names, ensure_ascii=False)}\n'
            f'- machines 的键必须恰好是这些（一个不能少）：{json.dumps(mkeys, ensure_ascii=False)}\n'
            '- plan_24h 来源：NEXT_STEPS 的下一步/ETA + 已知定时任务（autopilot 每40min、heartbeat 每2h、rescan 8h、'
            'redteam 45min）+ 事实里的 ETA（如任务完成时刻、Vectide 15:00 重置、备份完成等）。'
            '若某时段没有明确计划，写「持续监控/自动循环」即可。估算的时间在 what 里注明「约」。\n\n'
            + '\n'.join(lines))
    return [{'role': 'system', 'content': sys}, {'role': 'user', 'content': user}]


def call_qwen(msgs, max_tokens=1800, timeout=240):
    for ep in EPS:
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{ep}/health', timeout=3) as r:
                h = json.loads(r.read().decode())
            if not (h.get('status') == 'ok' and h.get('loaded')):
                continue
        except Exception:
            continue
        try:
            body = json.dumps({'model': 'qwen4', 'messages': msgs, 'temperature': 0.2,
                               'max_tokens': max_tokens, 'reasoning_effort': 'none'}).encode()
            req = urllib.request.Request(f'http://127.0.0.1:{ep}/v1/chat/completions', data=body,
                                         headers={'Content-Type': 'application/json'})
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            c = d['choices'][0]['message'].get('content') or ''
            ctok = int((d.get('usage') or {}).get('completion_tokens') or 0)
            return c, ep, round(time.time() - t0, 1), ctok
        except Exception:
            continue
    return None, None, None, 0


def parse_json(t):
    if not t:
        return None
    t = t.strip()
    t = re.sub(r'^```(?:json)?\s*|\s*```$', '', t, flags=re.S).strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    m = re.search(r'\{.*\}', t, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    return None


def main():
    t0 = time.time()
    agents = collect_agents()
    machines = collect_machines()
    idle_info = None
    try:
        import idle_notify
        idle_info = idle_notify.observe()
    except Exception as _e:
        idle_info = {'error': repr(_e)}
    msgs = build_prompt(agents, machines, idle_info)
    content, ep, sec, ctok = call_qwen(msgs)
    parsed = parse_json(content)
    if not isinstance(parsed, dict):
        c2, ep2, sec2, ctok2 = call_qwen(msgs)
        p2 = parse_json(c2)
        if isinstance(p2, dict):
            content, ep, sec, parsed, ctok = c2, ep2, sec2, p2, ctok2
    ok = isinstance(parsed, dict)
    try:
        open(os.path.join(ROOT, 'local_scout', 'qwen_dashboard_last_raw.txt'), 'w', encoding='utf-8').write((content or '')[:8000])
    except Exception:
        pass
    if ok:
        pa = parsed.get('agents') if isinstance(parsed.get('agents'), dict) else {}
        for a in agents:
            v = pa.get(a['name'])
            if isinstance(v, str) and v.strip():
                a['doing'] = v.strip()[:90]
        pm = parsed.get('machines') if isinstance(parsed.get('machines'), dict) else {}
        md = {}
        for m in machines:
            v = pm.get(m['key']) or pm.get(m['name'])
            md[m['key']] = (v.strip()[:90] if isinstance(v, str) and v.strip() else (m['note'] or ''))
        plan = []
        for p in (parsed.get('plan_24h') or [])[:12]:
            if isinstance(p, dict) and p.get('what'):
                plan.append({'time': str(p.get('time', ''))[:12], 'what': str(p.get('what'))[:120]})
            elif isinstance(p, str):
                plan.append({'time': '', 'what': p[:120]})
        overview = str(parsed.get('overview', ''))[:200]
    else:
        md = {m['key']: (m['note'] or '') for m in machines}
        plan = []
        overview = ''
    out = {'brain_ts': time.strftime('%Y-%m-%d %H:%M:%S'),
           'brain_model': f'Qwen4-35B-A3B · Basalt :{ep}' if ep else 'Qwen4（不可用，使用确定性回退）',
           'brain_ok': ok, 'overview': overview, 'agents': agents, 'machines_doing': md, 'plan_24h': plan,
           'idle_notify': idle_info}
    tmp = EXTRA + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, EXTRA)
    with open(LOGF, 'a', encoding='utf-8') as f:
        f.write(f"[{out['brain_ts']}] ok={ok} ep={ep} sec={sec} ctok={ctok} total={time.time()-t0:.1f}s agents={len(agents)} plan={len(plan)} chars={len(content or '')}\n")
    print(f"[{out['brain_ts']}] ok={ok} ep={ep} sec={sec} ctok={ctok} total={time.time()-t0:.1f}s plan={len(plan)}")


if __name__ == '__main__':
    main()