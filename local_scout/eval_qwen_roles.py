#!/usr/bin/env python3
"""Eval: can local Qwen4-35B-A3B (Basalt endpoints) replace the claude-ds subagent roles?

Three same-task probes, saved to local_scout/qwen_role_eval/:
  A_redteam   : identical SYS + build_context() as redteam_critic.py (baseline: glm-5.4 reports)
  B_heartbeat : condensed HEARTBEAT_PROMPT + NEXT_STEPS head + runtime snapshot -> decision brief
  C_scout     : 24 recent arXiv cs.CV items -> pick top-5 relevant to <=3B GUI grounding + THREAT call
"""
import importlib.util, json, os, sys, time, urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

ROOT = os.path.expanduser('~/claude-code/scratch')
OUT = os.path.join(ROOT, 'local_scout', 'qwen_role_eval')
os.makedirs(OUT, exist_ok=True)
NEXTSTEPS = os.path.expanduser('~/.claude/projects/-Users-<user>-claude-code-scratch/memory/NEXT_STEPS.md')


def post(ep, messages, max_tokens, temperature=0.3, timeout=900):
    body = json.dumps({'model': 'qwen4', 'messages': messages, 'temperature': temperature,
                       'max_tokens': max_tokens, 'reasoning_effort': 'none'}).encode()
    req = urllib.request.Request(f'http://127.0.0.1:{ep}/v1/chat/completions', data=body,
                                 headers={'Content-Type': 'application/json'})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    m = d['choices'][0]['message']
    return {'content': m.get('content') or '', 'reasoning': (m.get('reasoning_content') or '')[:2000],
            'usage': d.get('usage') or {}, 'sec': round(time.time() - t0, 1)}


def task_a(ep):
    spec = importlib.util.spec_from_file_location('redteam_critic', os.path.join(ROOT, 'redteam', 'redteam_critic.py'))
    rc = importlib.util.module_from_spec(spec); spec.loader.exec_module(rc)
    ctx = rc.build_context()
    msgs = [{'role': 'system', 'content': rc.SYS},
            {'role': 'user', 'content': '材料如下（CST ' + datetime.now().strftime('%Y-%m-%d %H:%M') + '）：\n\n' + ctx}]
    r = post(ep, msgs, max_tokens=2200)
    r['ctx_chars'] = len(ctx)
    return r


def task_b(ep):
    hp = open(os.path.expanduser('~/claude-code/autopilot/HEARTBEAT_PROMPT.txt'), encoding='utf-8').read()
    ns = open(NEXTSTEPS, encoding='utf-8').read().splitlines()
    head, tot = [], 0
    for ln in ns[:120]:
        if tot + len(ln) > 16000: break
        head.append(ln); tot += len(ln) + 1
    state = """## 实时状态快照（main 13:30 CST 实测）
- cpod5090: GPU 86% / 12.3GB; GP-rel v3 LoRA 训练 STEP ~1200/1748, ETA ~13:36; ckpt-200..1000 已存; CPU 上 aether SSv2 探针在跑。
- Mac: Splash Qwen4 :8080 q4_worker done 3088/pending 4000 (cap 2, 0.07 it/s, mem warning); autopilot(claude-ds) 13:07 起在跑; rescan R19 13:20 起在跑; heartbeat 下次 ~14:10; redteam loop 下次 ~13:40。
- Basalt 端点 7 个: 18089(winbox)/18083(node5) 在跑 v1audit paraphrase (225/446, 0.48/s, ETA ~13:36); 18084(lan5070b)/18086(pc6)/18088(node8)/18090(pc12) 13:30 起已派 v2 v3&4 paraphrase (2964 unique, ~0.9/s); 18082 空闲。
- lan5070a: UI-Venus-1.5-2B grounder :8791 待命 3%/11.6GB, 8082/8090 未监听。
- pc5/node6/pc9/AutoDL: 不可达。
- Vectide 5h 池 rem 36.5 (15:00 重置); 周 6,698.8/50,000。T7 备份 outputs.tgz 13.6G 在流。"""
    user = ('你是「Skydive 小模型」项目的定时推进心跳（Mac Studio）。请只根据下面材料完成：\n'
            '1) 利用率检查结论：哪些算力在空转、原因是什么；\n'
            '2) 本轮最优先做的一件事（具体：做什么/怎么验证/预期耗时）；\n'
            '3) 以「## 更新（2026-12-21 13:30 CST，定时心跳：...）」开头的 NEXT_STEPS 新节 markdown（150–350 字，中文，引用具体数字/文件名）；\n'
            '4) 最后 2-4 行汇报。\n\n'
            '# 心跳提示词（节选）\n' + hp[:2200] +
            '\n\n# NEXT_STEPS.md 顶部\n' + '\n'.join(head) + '\n\n' + state)
    r = post(ep, [{'role': 'system', 'content': '你是严谨的工程项目推进助手。只依据给定材料，不要编造数字或文件名。'},
                  {'role': 'user', 'content': user}], max_tokens=1200)
    return r


def arxiv_items(n=24):
    url = ('https://export.arxiv.org/api/query?search_query=' + urllib.parse.quote('cat:cs.CV') +
           '&sortBy=submittedDate&sortOrder=descending&max_results=' + str(n))
    req = urllib.request.Request(url, headers={'User-Agent': 'skydive-eval/1.0'})
    raw = urllib.request.urlopen(req, timeout=60).read()
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    out = []
    for e in ET.fromstring(raw).findall('a:entry', ns):
        out.append({'id': e.findtext('a:id', '', ns).split('/')[-1],
                    'title': ' '.join(e.findtext('a:title', '', ns).split()),
                    'summ': ' '.join(e.findtext('a:summary', '', ns).split())[:420]})
    return out


KW = ['gui', 'grounding', 'screen', 'computer', 'agent', 'click', 'pointer', 'cursor', 'ui ', 'ui.',
      'interface', 'referring', 'localization', 'osworld', 'mobile', 'web agent', 'gui agent', 'vision-language']


def task_c(ep):
    items = arxiv_items(24)
    kw_hits = [i['id'] for i in items if any(k in (i['title'] + ' ' + i['summ']).lower() for k in KW)]
    lst = '\n'.join(f"[{k}] {it['id']} | {it['title']}\n    {it['summ']}" for k, it in enumerate(items))
    user = ('下面是 arXiv cs.CV 最新的 24 篇论文（标题+摘要）。你是「Skydive 小模型」项目的前沿 scout，关注方向：'
            '**≤3B 参数的 GUI grounding / computer-use 小模型**（ScreenSpot-v2 全量 >90% 或 ScreenSpot-Pro 全量 >60% 是新威胁；'
            'training-free 方法 +2pt 以上也算；GUI agent、pointer/click 定位、屏幕理解相关也算相关）。\n'
            '任务：\n'
            '1) 从 24 条里挑出最相关的至多 5 条（没有就写空）；每条给编号 idx、一句中文结论（≤60 字）、相关度 0-10；\n'
            '2) 给威胁判定 THREAT（0/1）并说明依据；\n'
            '3) 输出 JSON：{"picks":[{"idx":..,"id":"..","score":..,"note":".."}], "threat": 0|1, "threat_reason":".."}\n\n' + lst)
    r = post(ep, [{'role': 'system', 'content': '你是严谨的 GUI grounding 领域研究者。只依据给出的论文摘要，不要编造。'},
                  {'role': 'user', 'content': user}], max_tokens=900)
    r['n_items'] = len(items); r['kw_hits'] = kw_hits; r['items'] = items
    return r


if __name__ == '__main__':
    jobs = {'A_redteam': (task_a, 18086), 'B_heartbeat': (task_b, 18088), 'C_scout': (task_c, 18090)}
    res = {}
    with ThreadPoolExecutor(3) as ex:
        futs = {k: ex.submit(fn, ep) for k, (fn, ep) in jobs.items()}
        for k, f in futs.items():
            try:
                res[k] = f.result()
            except Exception as e:
                res[k] = {'error': repr(e)}
    for k, r in res.items():
        with open(os.path.join(OUT, k + '.json'), 'w', encoding='utf-8') as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
        with open(os.path.join(OUT, k + '.md'), 'w', encoding='utf-8') as f:
            f.write(f"# {k} — qwen4 35B-A3B\nsec={r.get('sec')} usage={r.get('usage')} err={r.get('error')}\n\n{r.get('content','')}\n")
    for k, r in res.items():
        print(k, 'sec=', r.get('sec'), 'chars=', len(r.get('content') or ''), 'err=', r.get('error'), 'usage=', r.get('usage'))