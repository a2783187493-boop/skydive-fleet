#!/usr/bin/env python3
"""Local Qwen4 inbox triage: score every INBOX.md item (0-10 + verdict) via local qwen4 endpoints (free)."""
import json, os, re, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = '~/claude-code/scratch/absorption'
INBOX = os.path.join(ROOT, 'INBOX.md')
OUT = os.path.join(ROOT, 'TRIAGE_LQ.md')
OUTJ = os.path.join(ROOT, 'triage_lq.jsonl')
EPS = [18082, 18083, 18084, 18086, 18088, 18089, 18090]

STATE = """项目：Skydive 小模型（本地 0.8–2B GUI grounding / computer-use agent）。已封/已证伪：refusal SFT adapter、hidden-state 弃答 probe、GSVPO、sspro_roll、PACE 自仲裁、VLR/GUI-Actor verifier、多采样几何共识、文本改写救援（expand/keep/wrapper/action/label_action）、screenshot-aware 富化三臂、OSWorld prompt-level loop warning、planner 换 glm-5.4。当前有效方向：GP 关系型 LoRA 训练（v1 pilot val +19pp 成功；v2 全量 clean185 迁移不如 v1）、style-drift 短复述 −9~−11pp 缺口、zoom 分端策略。"""

SYS = ("你是「Skydive 小模型」项目的技术评审裁判。下面一批 INBOX 想法条目（来自 scout）。结合项目现状给每条打分："
       "score 1-10（值得马上做的程度）、verdict ∈ try_now/park/already_tried/not_relevant、why ≤40字、next_step ≤40字。"
       "输出 JSON 数组：[{idx, score, verdict, why, next_step}]。")


def call(ep, batch):
    txt = "\n\n".join(f"[{it['idx']}] {it['text'][:900]}" for it in batch)
    payload = {"model": "qwen4", "messages": [{"role": "system", "content": SYS + "\n\n" + STATE},
               {"role": "user", "content": "INBOX 条目：\n\n" + txt + "\n\n输出 JSON 数组。"}],
               "max_tokens": 1800, "temperature": 0.2}
    req = urllib.request.Request(f"http://127.0.0.1:{ep}/v1/chat/completions", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        d = json.loads(r.read().decode())
    c = d['choices'][0]['message'].get('content') or ''
    m = re.search(r'\[.*\]', c, re.S)
    if m:
        try: return json.loads(m.group(0))
        except Exception: pass
    return None


def main():
    lines = [l.strip() for l in open(INBOX, encoding='utf-8') if l.strip().startswith('- ')]
    items = [{'idx': i, 'text': l} for i, l in enumerate(lines) if '[redteam]' not in l]
    B = 6
    batches = [items[i:i + B] for i in range(0, len(items), B)]
    print(f"items {len(items)} batches {len(batches)}", flush=True)
    t0 = time.time(); rows = []

    def work(i):
        try: r = call(EPS[i % len(EPS)], batches[i])
        except Exception as e: r = None
        return i, r

    with ThreadPoolExecutor(max_workers=4) as ex:
        for k, (i, r) in enumerate(ex.map(work, range(len(batches)))):
            if r: rows.extend(r)
            if (k + 1) % 10 == 0: print(f"  {k+1}/{len(batches)} {time.time()-t0:.0f}s rows={len(rows)}", flush=True)
    with open(OUTJ, 'w') as f:
        for r in rows: f.write(json.dumps(r, ensure_ascii=False) + '\n')
    good = [r for r in rows if isinstance(r, dict) and isinstance(r.get('score'), (int, float))]
    good.sort(key=lambda x: -x['score'])
    with open(OUT, 'w', encoding='utf-8') as f:
        f.write(f"# INBOX triage (local qwen4 35B-A3B) — {time.strftime('%F %T')}, n={len(good)}\n\n")
        for r in good:
            idx = r.get('idx'); txt = lines[idx][:230] if isinstance(idx, int) and 0 <= idx < len(lines) else ''
            f.write(f"- **{r.get('score')}** [{r.get('verdict')}] {r.get('why','')} → {r.get('next_step','')}\n  {txt}\n")
    print(f"triage rows={len(good)} -> {OUT}")
    for r in good[:12]:
        idx = r.get('idx'); print(f"  {r.get('score')} [{r.get('verdict')}] {lines[idx][:110] if isinstance(idx,int) else ''}")


if __name__ == '__main__':
    main()
