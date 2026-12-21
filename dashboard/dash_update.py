#!/usr/bin/env python3
"""Skydive 任务进度看板：探测全机队状态 + 任务进度 -> 生成 dashboard.html / dashboard_status.json"""
import base64, json, os, subprocess, time, html

HOME = os.path.expanduser("~")
OUT_HTML = os.path.join(HOME, "claude-code", "scratch", "dashboard.html")
OUT_JSON = os.path.join(HOME, "claude-code", "scratch", "dashboard_status.json")
EXTRA_JSON = os.path.join(HOME, "claude-code", "scratch", "dashboard_extra.json")
SSH = "/usr/bin/ssh"
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR"]

def run(cmd, timeout=12):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.stdout.decode("utf-8", "replace").strip(), r.returncode
    except Exception as e:
        return "", -1

def win_ps(alias, ps, timeout=14):
    enc = base64.b64encode(ps.encode("utf-16le")).decode()
    out, rc = run([SSH] + SSH_OPTS + [alias, f"powershell -NoProfile -EncodedCommand {enc}"], timeout=timeout)
    return out.replace("\r", "")

def probe_gpu_ps(alias):
    # 走 ssh + cmd /c（不经 PowerShell 编码命令）
    out, rc = run([SSH] + SSH_OPTS + [alias, "cmd /c nvidia-smi --query-gpu=name,utilization.gpu,memory.used,memory.total --format=csv,noheader"], timeout=14)
    lines = [l.strip() for l in out.replace("\r", "").splitlines() if l.strip()]
    for l in reversed(lines):
        parts = [p.strip() for p in l.split(",")]
        if len(parts) >= 4 and parts[1].strip().rstrip("%").replace(" ", "").isdigit():
            name = parts[0]
            try:
                util = int(parts[1].strip().rstrip("%"))
                used = parts[2].strip().split()[0]
                total = parts[3].strip().split()[0]
            except Exception:
                continue
            return {"gpu": name, "util": util, "mem_used_mb": int(float(used)), "mem_total_mb": int(float(total))}
    return None

def probe_local():
    out, _ = run(["curl", "-s", "-m", "3", "http://127.0.0.1:8080/health"], timeout=5)
    ok = '"ok"' in out or "status" in out
    ps, _ = run(["ps", "axo", "command"], timeout=5)
    engine = "Splash M1" if ("Splash-M1" in ps or "splash serve-native" in ps) else ("llama.cpp" if "llama-server" in ps else "")
    return {"ok": ok, "proc": engine}

def probe_5090():
    cmd = ("nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total --format=csv,noheader; echo @@; "
           "tail -1 $(ls -t /root/logs/run_*.log 2>/dev/null | head -1) 2>/dev/null; echo @@; "
           "ls /root/GP_REL_V3_ALL_DONE /root/GP_REL_V3_BEST.txt 2>/dev/null | tr '\\n' ' '")
    for _ in range(2):
        out, rc = run([SSH] + SSH_OPTS + ["cpod5090", cmd], timeout=16)
        if out:
            lines = [l.strip() for l in out.replace("\r", "").splitlines() if l.strip() and l.strip() != "@@"]
            res = {"ok": True, "raw": lines, "queue": ""}
            rest = []
            for l in lines:
                p = [x.strip() for x in l.split(",")]
                if len(p) == 3 and p[0].replace("%", "").strip().isdigit():
                    res.update(util=int(p[0].replace("%", "").strip()), mem_used_mb=int(float(p[1].split()[0])), mem_total_mb=int(float(p[2].split()[0])))
                else:
                    rest.append(l)
            res["eval"] = " | ".join(rest)[:220]
            return res
        time.sleep(1)
    return {"ok": False}

def collect_machines():
    ms = []
    local = probe_local()
    ms.append({"key": "Mac Studio", "name": "Mac Studio (本机)", "addr": "127.0.0.1", "gpu": "M1 Max 32G", "status": "up" if local["ok"] else "down",
               "util": None, "mem": "—", "note": f"Qwen4 35B-A3B ({local['proc'] or '?'}) :8080 health={'ok' if local['ok'] else 'DOWN'} · 384K ctx + 视觉"})
    c = probe_5090()
    if c.get("ok"):
        ms.append({"key": "cpod5090", "name": "cpod5090 (云)", "addr": "<cloud-host>", "gpu": "RTX 5090 32G", "status": "up",
                   "util": c.get("util"), "mem": f"{c.get('mem_used_mb',0)//1024}/{c.get('mem_total_mb',0)//1024}G",
                   "note": c.get("eval","")[:130] or c.get("queue","")[:130]})
    else:
        ms.append({"key": "cpod5090", "name": "cpod5090 (云)", "addr": "<cloud-host>", "gpu": "RTX 5090 32G", "status": "down", "util": None, "mem": "—", "note": "ssh 超时(可偶发)"})
    for alias, name, addr, gpu, key, note in [
        ("lan5070a", "lan5070a", "<lan-ip>", "RTX 5070 12G", "lan5070a", "UI-Venus-1.5-2B grounder :8791 待命"),
        ("lan5070b", "lan5070b", "<lan-ip> / .10.65", "RTX 5070 12G", "lan5070b", "Basalt Qwen4 端点 :8082（隧道 18084）"),
        ("pc5", "pc5", "<lan-ip> / .10.81", "RTX 5060 Ti 8G", "pc5", "不可达"),
        ("pc6", "pc6", "<lan-ip> / .10.163", "RTX 5060 Ti 8G", "pc6", "Basalt Qwen4 端点 :8082（隧道 18086）"),
        ("winbox", "winbox", "<lan-ip>", "RTX 5060 Ti 8G", "winbox", "Basalt Qwen4 端点 :8082（隧道 18089）"),
        ("pc12", "pc12", "<lan-ip>", "RTX 5060 Ti 8G", "pc12", "Basalt Qwen4 端点 :8082（隧道 18090）"),
    ]:
        g = probe_gpu_ps(alias)
        ms.append({"key": key, "name": name, "addr": addr, "gpu": gpu if not g else g["gpu"],
                   "status": "up" if g else "down/unknown",
                   "util": g["util"] if g else None,
                   "mem": f"{g['mem_used_mb']}/{g['mem_total_mb']}M" if g else "—",
                   "note": note if g else "不可达 / ssh 超时"})
    # node5 (5060Ti, ssh alias node5)
    g5 = probe_gpu_ps("node5")
    ms.append({"key": "node5", "name": "新5060-1 (DESKTOP-7567104)", "addr": "<lan-ip>", "gpu": g5["gpu"] if g5 else "RTX 5060 Ti 8G",
               "status": "up" if g5 else "down/unknown",
               "util": g5["util"] if g5 else None,
               "mem": f"{g5['mem_used_mb']}/{g5['mem_total_mb']}M" if g5 else "—",
               "note": "Basalt Qwen4 端点 :8082（隧道 18082/18083）" if g5 else "不可达 / ssh 超时"})
    g6 = probe_gpu_ps("node6")
    ms.append({"key": "node6", "name": "新5060-2 (DESKTOP-0733030)", "addr": "<lan-ip>", "gpu": g6["gpu"] if g6 else "RTX 5060 Ti 8G",
               "status": "up" if g6 else "down/unknown",
               "util": g6["util"] if g6 else None,
               "mem": f"{g6['mem_used_mb']}/{g6['mem_total_mb']}M" if g6 else "—",
               "note": "在线" if g6 else "不可达 / ssh 超时"})
    g8 = probe_gpu_ps("node8")
    ms.append({"key": "node8", "name": "node8 (DESKTOP-0996523)", "addr": "<lan-ip>", "gpu": g8["gpu"] if g8 else "RTX 5060 Ti 8G",
               "status": "up" if g8 else "down/unknown",
               "util": g8["util"] if g8 else None,
               "mem": f"{g8['mem_used_mb']}/{g8['mem_total_mb']}M" if g8 else "—",
               "note": "Basalt Qwen4 端点 :8082（隧道 18088）" if g8 else "不可达 / ssh 超时"})
    return ms

def read_logs():
    info = {}
    ap = os.path.join(HOME, "claude-code", "autopilot", "autopilot.log")
    if os.path.exists(ap):
        info["autopilot_tail"] = open(ap, errors="replace").read()[-300:].replace("\n", " ")[:220]
        info["autopilot_mtime"] = time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(ap)))
    ns = "~/.claude/projects/-Users-<user>-claude-code-scratch/memory/NEXT_STEPS.md"
    if os.path.exists(ns):
        info["next_steps_mtime"] = time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(ns)))
    try:
        info["rescan_mtime"] = time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime("~/claude-code/scratch/rescan_r6.md")))
    except Exception:
        pass
    return info

def read_extra():
    try:
        e = json.load(open(EXTRA_JSON))
        if isinstance(e, dict): return e
    except Exception:
        pass
    return {}

TASKS = [
    ("单步 Grounder 选型（阶段 1）", 95, "Solfan v1 95.51/96.11 · UI-Venus 67.68% SS-Pro / 93.95 SSv2 · 拒答 gate 线 STOP-LOSS（v7 RefAct 35.9%；v6p 仍 gate Overall 51.2；v3 部署 93.41/93.71；v6f deploy 93.71/94.31、SS-Pro 48.0/52.8）→ 转 hidden-state probe", "已完成"),
    ("数据 & 训练（阶段 2）", 62, "SFT 封档（用户 16:15）：sft_unified 135k / v2 343k / intent 713k 留档；Basalt 8 端 39× 改写；refusal 32,208 strict missing dedup + present 改写 5,488 指令→36,014 正例（00:50）；新方向 probe 冻结特征", "进行中"),
    ("推理引擎 & 本机 Qwen4", 96, "Splash-M1 1.8.2-m1→1.8.2-m1.1（prefill 291→394 tok/s、decode 79–93；1.9.0 仅 M3+）；Basalt 5060Ti 161 / 5070 370–473 / 5090 1088–1119 tok/s；OXIL/mote/Strata 不如 → 不换", "进行中"),
    ("Skydive 式流式管线（阶段 3）", 60, "freefall 3 阶段完成；AX 文本优先省 80–90% grounder；增量 OCR+wait_change 进 session（see→click 207→59–125ms）；voice→pipeline 565ms；感知 daemon ~230ms/步", "进行中"),
    ("多步 Agent & 端到端评测", 52, "OSWorld 跑通：修 planner（thinking off/JSON 抽取）后 pilot 1/1=1.00、4 步 36s；MockOS 51 题 N=9~98.5% + ROUND4 消融（verify-done +3.9pt）", "进行中"),
    ("全模态 / 语音（阶段 4）", 45, "语音级联完成：Silero VAD + SenseVoice-Small + Qwen4 + MeloTTS，话毕→首音 ≈1.05s 中位；麦克风输入待测", "进行中"),
    ("机队接入 / 算力利用", 90, "可控 12 台 + 8 台 Basalt 端点全满载；5090 转 probe 推理实验；5070a v6f/v6p 部署回归；Mac q4_worker 4,000 队列持续；Vectide pack4 等 10:00 配额", "进行中"),
]
GOAL = {
    "overall": 52,
    "v01": "全速并行几天到 1 周",
    "p90": "乐观 4–8 周",
    "skydive": "≤2B 不可能；12–24 个月研究级",
}

def render(ms, logs, ts, extra=None):
    def esc(s): return html.escape(str(s or ""))
    def bar(pct, color="#4ade80"):
        return f'<div class="bar"><div class="fill" style="width:{pct}%;background:{color}"></div></div>'
    rows = "".join(
        f'<tr><td>{esc(n)}</td><td>{bar(p)}<span class="pct">{p}%</span></td><td class="note">{esc(d)}</td><td>{esc(st)}</td></tr>'
        for n, p, d, st in TASKS)
    extra = extra or {}
    brain_ts = extra.get("brain_ts", "")
    overview = extra.get("overview", "")
    agents = extra.get("agents") or []
    md = extra.get("machines_doing") or {}
    plan = extra.get("plan_24h") or []
    arow = ""
    for a in agents:
        if not isinstance(a, dict): continue
        ast = str(a.get("state") or a.get("status") or "")
        adot = "g" if ast in ("running", "运行中", "active") else ("y" if ast in ("idle", "空闲", "scheduled", "waiting", "waiting_next") else "r")
        nxt = (" · 下次 " + str(a.get("next"))) if a.get("next") else ""
        arow += (f'<tr><td><span class="dot {adot}"></span>{esc(a.get("name",""))}</td>'
                 f'<td class="note">{esc(a.get("channel","") or a.get("model",""))}</td>'
                 f'<td>{esc(ast)}</td><td class="doing">{esc(a.get("doing",""))}</td>'
                 f'<td class="tps" style="white-space:nowrap">{esc(a.get("tps","") or "—")}</td>'
                 f'<td class="note">{esc(a.get("last",""))}{esc(nxt)}</td></tr>')
    if not arow:
        arow = '<tr><td colspan="5" class="note">（Qwen 看板维护尚未产出 — dashboard_extra.json 缺失）</td></tr>'
    prow = ""
    for p in plan:
        if isinstance(p, dict):
            prow += f'<tr><td style="white-space:nowrap">{esc(p.get("time",""))}</td><td>{esc(p.get("what",""))}</td></tr>'
        else:
            prow += f'<tr><td></td><td>{esc(p)}</td></tr>'
    if not prow:
        prow = '<tr><td colspan="2" class="note">（暂无）</td></tr>'
    ov = ""
    if overview:
        ov = (f'<div class="card" style="border-color:#1d4ed8"><b>当前一句话</b> '
              f'<span class="sub">Qwen4 看板维护 · {esc(brain_ts)} · {esc(extra.get("brain_model",""))}</span>'
              f'<div style="margin-top:4px">{esc(overview)}</div></div>')
    mrow = ""
    for m in ms:
        st = m["status"]; dot = "g" if st == "up" else ("y" if st in ("ssh未解", "down/unknown") else "r")
        util = m.get("util")
        u = (f'<span class="util u{min(100, int(util or 0)) // 25}">{util}%</span>' if util is not None else "—")
        doing = md.get(m.get("key", ""), "") or md.get(m["name"], "")
        mrow += f'<tr><td><span class="dot {dot}"></span>{esc(m["name"])}<br><small>{esc(m["addr"])}</small></td><td>{esc(m["gpu"])}</td><td>{u}</td><td>{esc(m["mem"])}</td><td class="doing">{esc(doing)}</td><td class="note">{esc(m["note"])}</td></tr>'
    goalbar = bar(GOAL["overall"], "#60a5fa")
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8"><meta http-equiv="refresh" content="30">
<title>Skydive 任务看板</title>
<style>
body{{margin:0;background:#0b1220;color:#e5e7eb;font:14px/1.5 -apple-system,"PingFang SC",sans-serif}}
.wrap{{max-width:1180px;margin:0 auto;padding:18px}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:15px;margin:22px 0 8px;color:#93c5fd}}
.sub{{color:#9ca3af;font-size:12px}}
.card{{background:#111827;border:1px solid #1f2937;border-radius:10px;padding:12px 14px;margin-top:10px}}
.bar{{display:inline-block;width:180px;height:10px;background:#1f2937;border-radius:6px;overflow:hidden;vertical-align:middle}}
.fill{{height:100%;border-radius:6px}} .pct{{margin-left:6px;font-variant-numeric:tabular-nums;font-size:12px}}
table{{width:100%;border-collapse:collapse}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #1f2937;vertical-align:middle}}
th{{color:#9ca3af;font-weight:500;font-size:12px}} .note{{color:#9ca3af;font-size:12px}}
.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}} .g{{background:#22c55e}} .y{{background:#eab308}} .r{{background:#ef4444}}
.util{{font-weight:600}} .u0{{color:#9ca3af}} .u1{{color:#38bdf8}} .u2{{color:#4ade80}} .u3{{color:#f59e0b}} .u4{{color:#ef4444}}
.big{{font-size:26px;font-weight:700;color:#60a5fa}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:10px}}
.mile{{display:flex;gap:14px;flex-wrap:wrap}} .m{{background:#0f172a;border:1px solid #1f2937;border-radius:8px;padding:8px 12px;flex:1;min-width:200px}}
small{{color:#6b7280}}
</style></head><body><div class="wrap">
<h1>Skydive 小模型 · 任务进度看板 <span class="sub">— 自动刷新 30s · 生成于 {ts}</span></h1>
<div class="card"><div style="display:flex;align-items:center;gap:14px">
<div class="big">{GOAL['overall']}%</div><div style="flex:1">{goalbar}<div class="sub">到「真 Skydive 90% 体验」的综合到位度（粗估）</div></div></div>
<div class="mile" style="margin-top:10px">
<div class="m"><b>可用 v0.1</b><br><small>60–75% 体验 · p50 0.5–1s · 多步 50–70%</small><br>{esc(GOAL['v01'])}</div>
<div class="m"><b>接近 90% 体验</b><br><small>2–4B 快模型 + 35B-A3B 云规划器 + 流式管线</small><br>{esc(GOAL['p90'])}</div>
<div class="m"><b>真·Skydive 同级</b><br><small>Terra 级 + 276ms + 全模态</small><br>{esc(GOAL['skydive'])}</div>
</div></div>
{ov}
<h2>任务进度表</h2>
<div class="card"><table><tr><th>任务</th><th>进度</th><th>说明</th><th>状态</th></tr>{rows}</table></div>
<h2>子智能体在干什么 <span class="sub">（本地 Qwen4 实时维护）</span></h2>
<div class="card"><table><tr><th>子智能体</th><th>模型 / 通道</th><th>状态</th><th>在干什么</th><th>tok/s（最近一轮）</th><th>最近 / 下次</th></tr>{arow}</table></div>
<h2>未来 1–24h 规划</h2>
<div class="card"><table><tr><th>时间</th><th>计划</th></tr>{prow}</table></div>
<h2>算力设备状态（每台电脑在干什么）</h2>
<div class="card"><table><tr><th>机器</th><th>GPU</th><th>利用率</th><th>显存</th><th>在干什么</th><th>固定备注</th></tr>{mrow}</table></div>
<h2>自动推进 / 定时任务</h2>
<div class="card"><div class="grid">
<div><b>launchd 定时任务</b><br><small>autopilot 30min（claude-ds/token-plan）· heartbeat 60min · rescan 4h · lq-scout-github 25min + lq-scout-forum 30min（本地 Qwen4）· qwen 看板维护 120s · 本看板 60s<br>qwen 看板维护: {esc(brain_ts or '未就绪')} · NEXT_STEPS 更新: {esc(logs.get('next_steps_mtime','?'))}</small></div>
<div><b>autopilot 最近日志</b><br><small>{esc(logs.get('autopilot_tail','')[:200])}</small></div>
</div></div>
<p class="sub">数据源: ssh 探测 + nvidia-smi + 本地 health + NEXT_STEPS / autopilot.log。脚本: ~/tools/dash_update.py（launchd com.skydive.dashboard）。</p>
</div></body></html>"""

def main():
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    ms = collect_machines()
    logs = read_logs()
    extra = read_extra()
    status = {"ts": ts, "goal": GOAL, "tasks": [{"name": n, "pct": p, "note": d, "state": st} for n, p, d, st in TASKS], "machines": ms, "logs": logs, "brain": extra}
    try:
        json.dump(status, open(OUT_JSON, "w"), ensure_ascii=False, indent=1)
        open(OUT_HTML, "w").write(render(ms, logs, ts, extra))
    except Exception as e:
        print("write err", e)

if __name__ == "__main__":
    main()