#!/usr/bin/env python3
"""Local Qwen4-35B-A3B GitHub scout round — replaces the claude-ds scout-github loop.

One round:
  1) run_sweep.py --max-search N      (advance keyword-sliced sweep; appends new candidates)
  2) take new candidates since last offset; rank by keyword score; take top K
  3) deep_fetch.py <names>            (README cache in absorption/github/readmes/)
  4) qwen4 (Basalt endpoints) summarises each README -> one-line Chinese + 0-10 relevance
  5) append FINDINGS section + up to 3 INBOX entries; update lq_state.json
"""
import json, os, re, subprocess, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

G = '~/claude-code/scratch/absorption/github'
INBOX = '~/claude-code/scratch/absorption/INBOX.md'
LS = os.path.join(G, 'lq_state.json')
EPS = [18082, 18083, 18084, 18086, 18088, 18089, 18090]
MAXSEARCH = int(os.environ.get('LQ_MAXSEARCH', '30'))
TOPK = int(os.environ.get('LQ_TOPK', '15'))

SYS = ("你是「Skydive 小模型」项目的技术侦察员。项目：本地小模型（0.8–2B）做 GUI grounding / computer-use agent（快、准、流式）。"
       "阅读给定 GitHub 仓库的 README 截断：用一句话中文写【是什么】+【能否/如何为我们所用】（≤60字），并给相关度 score 0–10。"
       '只输出 JSON：{"score": 0-10, "summary": "..."}')


def qwen4(ep, name, txt, retries=3):
    payload = {"model": "qwen4", "messages": [{"role": "system", "content": SYS},
               {"role": "user", "content": f"repo: {name}\n\nREADME (截断):\n{txt}"}],
               "max_tokens": 700, "temperature": 0.2}
    err = None
    for att in range(retries):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{ep}/v1/chat/completions",
                                         data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as r:
                d = json.loads(r.read().decode())
            c = d['choices'][0]['message'].get('content') or ''
            sm = re.search(r'"score"\s*:\s*(\d+)', c)
            mm = re.search(r'"summary"\s*:\s*"(.*?)"\s*[,}]', c, re.S)
            summary = mm.group(1) if mm else (c.strip().replace('\n', ' ')[:200] or '(empty)')
            return {"name": name, "score": int(sm.group(1)) if sm else None,
                    "summary": summary.replace('\\"', '"')[:260], "err": None}
        except Exception as e:
            err = repr(e)[:100]; time.sleep(2)
    return {"name": name, "score": None, "summary": "", "err": err}


def main():
    t0 = time.time()
    os.makedirs(os.path.join(G, 'lq_rounds'), exist_ok=True)
    st = {"offset": 0, "round": 0}
    if os.path.exists(LS):
        try: st = json.load(open(LS))
        except Exception: pass
    cand_path = os.path.join(G, 'candidates.jsonl')
    n0 = sum(1 for _ in open(cand_path)) if os.path.exists(cand_path) else 0
    # 1) sweep
    r = subprocess.run([sys.executable, 'run_sweep.py', '--max-search', str(MAXSEARCH)],
                       cwd=G, capture_output=True, text=True, timeout=900)
    tail = (r.stdout or '').strip().splitlines()[-2:] if r.stdout else []
    n1 = sum(1 for _ in open(cand_path)) if os.path.exists(cand_path) else 0
    new = []
    if n1 > n0:
        with open(cand_path) as f:
            for i, l in enumerate(f):
                if i >= n0: new.append(json.loads(l))
    print(f"sweep rc={r.returncode} new_candidates={len(new)} (total {n1}) {tail[-1][:120] if tail else ''}", flush=True)
    if not new:
        st.update({"offset": n1, "last": time.strftime('%F %T')}); json.dump(st, open(LS, 'w'))
        print("no new candidates — done"); return
    new.sort(key=lambda x: -(x.get('score') or 0))
    picks = new[:TOPK]
    # 2) fetch READMEs
    names = [p['full_name'] for p in picks]
    subprocess.run([sys.executable, 'deep_fetch.py'] + names, cwd=G, capture_output=True, text=True, timeout=600)
    # 3) qwen4 summaries
    def w(i):
        p = picks[i]; nm = p['full_name']
        fn = os.path.join(G, 'readmes', nm.replace('/', '__') + '.md')
        txt = ''
        if os.path.exists(fn):
            try: txt = open(fn, errors='ignore').read()[:3500]
            except Exception: pass
        d = {'full_name': nm, 'stars': p.get('stars'), 'desc': p.get('desc'), 'kwscore': p.get('score'),
             'url': p.get('url') or f'https://github.com/{nm}', 'pushed_at': p.get('pushed_at')}
        if txt:
            res = qwen4(EPS[i % len(EPS)], nm, txt); d.update(res)
        else:
            d.update({"score": None, "summary": (p.get('desc') or '')[:200] + ' [no readme]', "err": "no_readme"})
        return d
    with ThreadPoolExecutor(max_workers=4) as ex:
        out = list(ex.map(w, range(len(picks))))
    # 4) write
    st['round'] = int(st.get('round', 0)) + 1
    today = time.strftime('%Y-%m-%d')
    ts = time.strftime('%F %T')
    rpath = os.path.join(G, 'lq_rounds', f'lq_round_{st["round"]:03d}.md')
    with open(rpath, 'w') as f:
        f.write(f"# LQ (local qwen4) GitHub round {st['round']} — {ts}\n\n")
        f.write(f"sweep new={len(new)} picks={len(picks)} (by keyword score), time={time.time()-t0:.0f}s\n\n")
        for d in out:
            f.write(f"- `{d['full_name']}` ⭐{d.get('stars')} kw={d.get('kwscore')} q4={d.get('score')} | {d.get('summary')} | {d['url']}\n")
    with open(os.path.join(G, 'FINDINGS.md'), 'a') as f:
        f.write(f"\n## {today} LQ round {st['round']} (local qwen4 35B-A3B)\n\n")
        for d in out:
            f.write(f"- [{today}] `{d['full_name']}` ⭐{d.get('stars')} | {d.get('summary')} | {d['url']}\n")
    inbox = [d for d in out if (d.get('score') or 0) >= 7][:3]
    if inbox:
        with open(INBOX, 'a') as f:
            for d in inbox:
                f.write(f"- [{today}] [github-lq] **{d['full_name']}** ⭐{d.get('stars')} — {d.get('summary')} | {d['url']}\n")
    st.update({"offset": n1, "last": ts}); json.dump(st, open(LS, 'w'))
    print(f"LQ round {st['round']} done: picks={len(picks)} inbox={len(inbox)} elapsed={time.time()-t0:.0f}s -> {rpath}")
    for d in out[:8]: print(f"  q4={d.get('score')} {d['full_name']}: {d.get('summary','')[:120]}")


if __name__ == '__main__':
    main()
