#!/usr/bin/env python3
"""Local Qwen4-35B-A3B forum/paper scout round — replaces the claude-ds scout-forum loop.

Sources per round: HN (Algolia new stories), arXiv (cs.CV/cs.AI lastUpdated), HF daily_papers, Lobsters newest.
Keyword prefilter -> qwen4 summarises + relevance 0-10 -> FINDINGS / INBOX (lq state separate from Claude scout's).
"""
import json, os, re, time, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET

ROOT = '~/claude-code/scratch/absorption'
F = os.path.join(ROOT, 'forum')
INBOX = os.path.join(ROOT, 'INBOX.md')
LS = os.path.join(F, 'lq_forum_state.json')
EPS = [18082, 18083, 18084, 18086, 18088, 18089, 18090]
UA = {"User-Agent": "skydive-lq-scout"}

KW = ['gui', 'grounding', 'computer use', 'computer-use', 'screen', 'agent', 'vlm', 'vision-language', 'vision language',
      'small model', 'distill', 'quantiz', 'kv cache', 'speculative', 'test-time', 'osworld', 'screenspot', 'ui ', 'browser',
      'desktop', 'ocr', 'grpo', 'rlvr', 'reward', 'multimodal', 'mobile', 'android', 'automation', 'streaming', 'prefill', 'inference']
NEG = ['llm leaderboard', 'chatbot', 'gpt-5 prompt', 'finance', 'crypto']

def get(url, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def relevant(text):
    t = (text or '').lower()
    if any(n in t for n in NEG): return False
    return sum(1 for k in KW if k in t) >= 1

SYS = ("你是「Skydive 小模型」项目的技术侦察员。项目：本地小模型（0.8–2B）做 GUI grounding / computer-use agent（快、准、流式）。"
       "阅读给定的一条论文/帖子标题+摘要，用一句中文写【是什么】+【能否/如何为我们所用】（≤60字），并给相关度 score 0–10。"
       '只输出 JSON：{"score": 0-10, "summary": "..."}')

def qwen4(ep, text, retries=3):
    payload = {"model": "qwen4", "messages": [{"role": "system", "content": SYS}, {"role": "user", "content": text[:4000]}],
               "max_tokens": 700, "temperature": 0.2}
    err = None
    for att in range(retries):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{ep}/v1/chat/completions", data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=180) as r:
                d = json.loads(r.read().decode())
            c = d['choices'][0]['message'].get('content') or ''
            sm = re.search(r'"score"\s*:\s*(\d+)', c)
            mm = re.search(r'"summary"\s*:\s*"(.*?)"\s*[,}]', c, re.S)
            return int(sm.group(1)) if sm else None, (mm.group(1) if mm else c.strip()[:180]).replace('\\"', '"')[:260], None
        except Exception as e:
            err = repr(e)[:80]; time.sleep(2)
    return None, '', err

def fetch_hn(wm):
    url = f"https://hn.algolia.com/api/v1/search_by_date?tags=story&numericFilters=created_at_i%3E{wm}&hitsPerPage=100"
    d = json.loads(get(url))
    out = []
    for h in d.get('hits', []):
        t = h.get('title') or ''
        if relevant(t + ' ' + (h.get('story_text') or '')):
            out.append({'src': 'hn', 'title': t, 'text': (h.get('story_text') or '')[:400], 'url': h.get('url') or f"https://news.ycombinator.com/item?id={h.get('objectID')}", 'ts': h.get('created_at_i') or wm, 'points': h.get('points')})
    newwm = max([h.get('created_at_i') or wm for h in d.get('hits', [])] + [wm])
    return out, newwm

def fetch_arxiv(day):
    # lastUpdatedDate range for today (UTC) 
    import datetime
    now = datetime.datetime.utcnow()
    d0 = now.strftime('%Y%m%d')
    q = urllib.parse.quote(f'cat:cs.CV OR cat:cs.AI OR cat:cs.CL AND lastUpdatedDate:[{d0}0000 TO {d0}2359]')
    url = f"https://export.arxiv.org/api/query?search_query={urllib.parse.quote('cat:cs.CV')}&sortBy=submittedDate&sortOrder=descending&max_results=80"
    try: raw = get(url, timeout=60)
    except Exception: return [], day
    ns = {'a': 'http://www.w3.org/2005/Atom'}
    root = ET.fromstring(raw)
    out = []
    for e in root.findall('a:entry', ns):
        title = ' '.join((e.findtext('a:title', '', ns)).split())
        summ = ' '.join((e.findtext('a:summary', '', ns)).split())
        link = e.findtext('a:id', '', ns)
        upd = e.findtext('a:updated', '', ns)[:10]
        if upd < day: continue
        if relevant(title + ' ' + summ):
            out.append({'src': 'arxiv', 'title': title, 'text': summ[:600], 'url': link, 'ts': upd})
    newday = max([o['ts'] for o in out] + [day])
    return out, newday

def fetch_hf(seen):
    out = []
    try:
        d = json.loads(get('https://huggingface.co/api/daily_papers?limit=40', timeout=40))
    except Exception:
        return out, seen
    for p in d:
        pid = p.get('id') or (p.get('paper') or {}).get('id') or ''
        if not pid or pid in seen: continue
        seen.append(pid)
        title = p.get('title') or (p.get('paper') or {}).get('title') or ''
        summ = p.get('summary') or (p.get('paper') or {}).get('summary') or ''
        if relevant(title + ' ' + summ):
            out.append({'src': 'hf_daily', 'title': title, 'text': summ[:600],
                        'url': p.get('url') or f"https://huggingface.co/papers/{pid}", 'ts': p.get('publishedAt') or ''})
    return out, seen[-400:]

def fetch_lobsters(seen):
    out = []
    try:
        d = json.loads(get('https://lobste.rs/newest.json', timeout=30))
    except Exception:
        return out, seen
    for s in d[:60]:
        u = s.get('url') or s.get('short_id_url')
        if not u or u in seen: continue
        if relevant((s.get('title') or '') + ' ' + ' '.join(s.get('tags') or [])):
            out.append({'src': 'lobsters', 'title': s.get('title') or '', 'text': ' '.join(s.get('tags') or []), 'url': u, 'ts': s.get('created_at')})
        seen.append(u)
    return out, seen

def main():
    t0 = time.time()
    st = {"hn_ts": int(time.time()) - 3600, "arxiv_day": time.strftime('%Y-%m-%d'), "hf_seen": [], "lob_seen": [], "round": 0}
    if os.path.exists(LS):
        try: st = json.load(open(LS))
        except Exception: pass
    items = []
    try:
        hn, st['hn_ts'] = fetch_hn(st.get('hn_ts', 0)); items += hn
    except Exception as e: print('hn err', e)
    try:
        ax, st['arxiv_day'] = fetch_arxiv(st.get('arxiv_day', '0000')); items += ax
    except Exception as e: print('arxiv err', e)
    try:
        hf, st['hf_seen'] = fetch_hf(st.get('hf_seen', [])); items += hf
    except Exception as e: print('hf err', e)
    try:
        lb, st['lob_seen'] = fetch_lobsters(st.get('lob_seen', [])[-400:]); items += lb
    except Exception as e: print('lob err', e)
    # dedupe by url
    seen, uniq = set(), []
    for it in items:
        if it['url'] in seen: continue
        seen.add(it['url']); uniq.append(it)
    print(f"fetched relevant items: hn={len(hn)} arxiv={len(ax)} hf={len(hf)} lob={len(lb)} -> uniq {len(uniq)}", flush=True)
    job = uniq[:24]
    def w(i):
        it = job[i]
        text = f"[{it['src']}] {it['title']}\n{it['text']}"
        sc, summ, err = qwen4(EPS[i % len(EPS)], text)
        return {**it, 'score': sc, 'summary': summ, 'err': err}
    with ThreadPoolExecutor(max_workers=4) as ex:
        out = list(ex.map(w, range(len(job)))) if job else []
    st['round'] = int(st.get('round', 0)) + 1
    today = time.strftime('%Y-%m-%d'); ts = time.strftime('%F %T')
    os.makedirs(os.path.join(F, 'lq_rounds'), exist_ok=True)
    with open(os.path.join(F, 'lq_rounds', f'lq_forum_{st["round"]:03d}.md'), 'w') as f:
        f.write(f"# LQ forum round {st['round']} — {ts}\n\n")
        for d in out:
            f.write(f"- [{d['src']}] q4={d.get('score')} | {d.get('summary')} | {d['title'][:120]} | {d['url']}\n")
    with open(os.path.join(F, 'FINDINGS.md'), 'a') as f:
        f.write(f"\n## {today} LQ forum round {st['round']} (local qwen4 35B-A3B)\n\n")
        for d in out:
            f.write(f"- [{today}] [{d['src']}] {d.get('summary')} | {d['title'][:120]} | {d['url']}\n")
    inbox = sorted([d for d in out if (d.get('score') or 0) >= 6], key=lambda x: -(x['score'] or 0))[:3]
    if inbox:
        with open(INBOX, 'a') as f:
            for d in inbox:
                f.write(f"- [{today}] [forum-lq] **{d['title'][:120]}** — {d.get('summary')} | {d['url']}\n")
    st['last'] = ts; json.dump(st, open(LS, 'w'))
    print(f"LQ forum round {st['round']} done: items={len(out)} inbox={len(inbox)} elapsed={time.time()-t0:.0f}s")
    for d in out[:10]: print(f"  q4={d.get('score')} [{d['src']}] {d.get('summary','')[:110]}")

if __name__ == '__main__':
    main()
