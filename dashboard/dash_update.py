#!/usr/bin/env python3
"""Skydive 任务进度看板：探测全机队状态 + 任务进度 -> 生成 dashboard.html / dashboard_status.json"""
import base64, json, os, subprocess, time, html
from concurrent.futures import ThreadPoolExecutor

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

def _probe_gpu_ps_retry(alias, tries=2):
    for i in range(tries):
        g = probe_gpu_ps(alias)
        if g:
            return g
        if i < tries - 1:
            time.sleep(0.4)
    return None

def collect_machines():
    ms = []
    local = probe_local()
    ms.append({"key": "Mac Studio", "name": "Mac Studio (本机)", "addr": "127.0.0.1", "gpu": "M1 Max 32G", "status": "up" if local["ok"] else "down",
               "util": None, "mem": "—", "note": f"Qwen4 35B-A3B ({local['proc'] or '?'}) :8080 health={'ok' if local['ok'] else 'DOWN'} · 1M ctx + 视觉"})
    g5090 = probe_5090()
    if g5090 and g5090.get("ok"):
        ms.append({"key": "cpod5090", "name": "cpod5090 (临时)", "addr": "<cloud-host>:24989", "gpu": "RTX 5090 32G", "status": "up",
                   "util": g5090.get("util"), "mem": f"{g5090.get('mem_used_mb')}/{g5090.get('mem_total_mb')}M",
                   "note": ("临时续开至 12-23 09:30 · " + (g5090.get("eval") or ""))[:140]})
    else:
        ms.append({"key": "cpod5090", "name": "cpod5090 (离线)", "addr": "—", "gpu": "RTX 5090 32G", "status": "down/unknown",
                   "util": None, "mem": "—", "note": "临时续开至 2026-12-23 09:30；当前不可达"})
    targets = [
        ("lan5070a", "lan5070a", "<lan-ip>", "RTX 5070 12G", "lan5070a", "UI-Venus-1.5-2B grounder :8791 待命"),
        ("lan5070b", "lan5070b", "<lan-ip> / .10.65", "RTX 5070 12G", "lan5070b", "Basalt Qwen4 端点 :8082（隧道 18084）"),
        ("pc5", "pc5", "<lan-ip> / .10.81", "RTX 5060 Ti 8G", "pc5", "Basalt Qwen4 端点 :8082（反向隧道 18085）"),
        ("pc6", "pc6", "<lan-ip> / .10.163", "RTX 5060 Ti 8G", "pc6", "Basalt Qwen4 端点 :8082（隧道 18086）"),
        ("winbox", "winbox", "<lan-ip>", "RTX 5060 Ti 8G", "winbox", "Basalt Qwen4 端点 :8082（隧道 18089）"),
        ("pc12", "pc12", "<lan-ip>", "RTX 5060 Ti 8G", "pc12", "Basalt Qwen4 端点 :8082（隧道 18090）"),
        ("node5", "新5060-1 (DESKTOP-7567104)", "<lan-ip>", "RTX 5060 Ti 8G", "node5", "Basalt Qwen4 端点 :8082（隧道 18082/18083）"),
        ("node6", "新5060-2 (DESKTOP-0733030)", "<lan-ip>", "RTX 5060 Ti 8G", "node6", "Basalt Qwen4 端点 :8082（隧道 18087）"),
        ("node8", "node8 (DESKTOP-0996523)", "<lan-ip>", "RTX 5060 Ti 8G", "node8", "Basalt Qwen4 端点 :8082（隧道 18088）"),
    ]
    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            gs = list(ex.map(lambda t: _probe_gpu_ps_retry(t[0]), targets))
    except Exception:
        gs = [None] * len(targets)
    for (alias, name, addr, gpu, key, note), g in zip(targets, gs):
        ms.append({"key": key, "name": name, "addr": addr, "gpu": gpu if not g else g["gpu"],
                   "status": "up" if g else "down/unknown",
                   "util": g["util"] if g else None,
                   "mem": f"{g['mem_used_mb']}/{g['mem_total_mb']}M" if g else "—",
                   "note": note if g else "不可达 / ssh 超时"})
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
        _rs = sorted(glob.glob("~/claude-code/scratch/rescan_r[0-9]*.md"), key=os.path.getmtime)
        info["rescan_mtime"] = time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(_rs[-1]))) if _rs else None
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

def read_queue():
    try:
        q = json.load(open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "jobq", "state.json")))
        if isinstance(q, dict): return q
    except Exception:
        pass
    return {}

def refresh_progress():
    try:
        import importlib.util
        p = os.path.join(HOME, "claude-code", "scratch", "local_scout", "progress_engine.py")
        spec = importlib.util.spec_from_file_location("progress_engine", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.refresh()
    except Exception:
        pass

def load_progress():
    try:
        d = json.load(open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "progress.json")))
        tasks = [(t["name"], int(t["pct"]), t.get("note", ""), t.get("state", "进行中")) for t in d["tasks"]]
        goal = d["goal"]
        if tasks and isinstance(goal, dict) and "overall" in goal:
            return tasks, goal
    except Exception:
        pass
    return TASKS, GOAL

def refresh_sched():
    try:
        import importlib.util
        p = os.path.join(HOME, "claude-code", "scratch", "local_scout", "scheduler_stats.py")
        spec = importlib.util.spec_from_file_location("scheduler_stats", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.refresh()
    except Exception:
        pass

def read_sched():
    try:
        s = json.load(open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "scheduler_stats.json")))
        if isinstance(s, dict): return s
    except Exception:
        pass
    return {}

def read_product():
    try:
        p = json.load(open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "product_readiness.json")))
        if isinstance(p, dict): return p
    except Exception:
        pass
    return {}

def refresh_acceptance():
    try:
        import importlib.util
        p = os.path.join(HOME, "claude-code", "scratch", "local_scout", "acceptance_24h.py")
        spec = importlib.util.spec_from_file_location("acceptance_24h", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.refresh()
    except Exception:
        pass

def read_acceptance():
    try:
        a = json.load(open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "acceptance_24h.json")))
        if isinstance(a, dict): return a
    except Exception:
        pass
    return {}

def read_idle():
    try:
        a = json.load(open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "idle_notify.json")))
        if isinstance(a, dict): return a
    except Exception:
        pass
    return {}

def refresh_kpi():
    try:
        import importlib.util
        p = os.path.join(HOME, "claude-code", "scratch", "local_scout", "skydive_kpi.py")
        spec = importlib.util.spec_from_file_location("skydive_kpi", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.refresh()
    except Exception:
        pass

def read_kpi():
    try:
        k = json.load(open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "skydive_kpi.json")))
        if isinstance(k, dict): return k
    except Exception:
        pass
    return {}

TASKS = [
    ("单步 Grounder 选型（阶段 1）", 97, "Solfan v1 SSv2 95.51/96.11 · UI-Venus 67.68% SS-Pro / 93.95 SSv2（开源 skydive-grounder）；新增 SS-Pro 1080p-side 46.81% (UIV) / SSv2-variants 93–95% report-only；拒答/验证/仲裁多条线封线", "已完成"),
    ("数据 & 训练（阶段 2）", 70, "GP-rel 线封线（v1→…→UIV-LoRA 边界 NULL）；**Planner SFT（Qwen3.5-0.8B）成功**：clean51 98%（50/51）· Hard16 100%（16/16 in-domain），held-out clean_val20 77.8%（7/9）· 未见 Hard16 50%（8/16，zero-shot 0/16）；Hard 4-fold CV 11/16；clean 教师波次 r8–r49（r32+ 357/轮，去重唯一 4715）", "进行中"),
    ("推理引擎 & 本机 Qwen4", 96, "Splash-M1 1.8.2-m1.1（Qwen4-35B abliterated，1M ctx + vision）；Basalt 9 端 vision=dynamic（node6 停→8 健康；clean 波次 7 端在跑）；5060Ti 161 / 5070 370–473 tok/s；OXIL/mote/Strata 不如 → 不换", "进行中"),
    ("Skydive 式流式管线（阶段 3）", 63, "freefall 3 阶段；AX-first 258–351ms vs OCR 467–580ms；增量 OCR + wait_change（see→click 59–125ms）；stream pick 分析 + clean bench（rule 163.8 / qwen 400.6 / cascade 286.6 ms）；stream_opt 复测 NEGATIVE（cascade p50 363.5ms）", "进行中"),
    ("多步 Agent & 端到端评测", 64, "MockOS 51 题 98%；MockOS-Hard 16 题：r7_hard_n10 160/160=100%（N=10），累计 N=24 383/384=99.7%；**小模型 planner 蒸馏成立**：Qwen3.5-0.8B SFT in-domain 98%/100%、held-out 77.8%/50%（zero-shot 2/51、0/16）；OSWorld harness 止损", "进行中"),
    ("全模态 / 语音（阶段 4）", 55, "语音级联 1.05s；early-commit 投机 prefill 1076.8→470.7ms（2.29×，达标 ≤0.65s；14/14 commit）；Qwen4 偶发英文 CoT 泄漏待修；麦克风未测", "进行中"),
    ("机队接入 / 算力利用", 96, "orchestrator 常驻调度（6 lane：gpu5090 临时至 12-23 09:30 / gpu5070a / basalt / splash / mac / node6）；Basalt 9 端全 vision（node6 停→8 健康/7 在波次）；每日 01:00 全面自检 + 9 个开源仓 nightly + 看板队列/利用率自检；vectide_router 实时切换", "进行中"),
]
GOAL = {
    "overall": 59,
    "asof": "手动校准 2026-12-22 09:25",
    "v01": "全速并行几天到 1 周",
    "p90": "乐观 4–8 周",
    "skydive": "≤2B 不可能；12–24 个月研究级",
}

def render(ms, logs, ts, extra=None, queue=None, sched=None, idle=None):
    tasks, goal = load_progress()
    def esc(s): return html.escape(str(s or ""))
    def bar(pct, color="#4ade80"):
        return f'<div class="bar"><div class="fill" style="width:{pct}%;background:{color}"></div></div>'
    rows = "".join(
        f'<tr><td>{esc(n)}</td><td>{bar(p)}<span class="pct">{p}%</span></td><td class="note">{esc(d)}</td><td>{esc(st)}</td></tr>'
        for n, p, d, st in tasks)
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
    q0 = queue or {}
    qlanes = q0.get("lanes") or {}
    key2lane = {"Mac Studio": "splash", "cpod5090": "gpu5090", "lan5070a": "gpu5070a",
                "lan5070b": "basalt", "pc5": "basalt", "pc6": "basalt", "winbox": "basalt", "pc12": "basalt",
                "node5": "basalt", "node6": "node6", "node8": "basalt"}
    for m in ms:
        st = m["status"]; dot = "g" if st == "up" else ("y" if st in ("ssh未解", "down/unknown", "retired") else "r")
        util = m.get("util")
        u = (f'<span class="util u{min(100, int(util or 0)) // 25}">{util}%</span>' if util is not None else "—")
        doing = md.get(m.get("key", ""), "") or md.get(m["name"], "")
        note_txt = m["note"]
        lk = key2lane.get(m.get("key"))
        ld = qlanes.get(lk) if lk else None
        if ld:
            if ld.get("job"):
                doing = f"运行 job: {ld.get('job')} ({int(ld.get('elapsed_s') or 0)}s)"
                if lk == "gpu5070a":
                    note_txt = f"gpu5070a busy · {ld.get('job')} · PT util 瞬时 {util if util is not None else '—'}%（Solfan 0.8B gated 单请求低占空，非空闲）"
                elif lk == "basalt":
                    note_txt = f"Basalt wave: {ld.get('job')} · {ld.get('detail','')}"
                elif lk in ("splash", "gpu5090"):
                    note_txt = f"{lk} busy · {ld.get('job')}"
            elif ld.get("status") == "external":
                doing = "外部客户端在用"
            elif ld.get("status") == "idle":
                doing = "空闲（无任务）"
            elif ld.get("status") == "down":
                doing = "离线/不可达"
        mrow += f'<tr><td><span class="dot {dot}"></span>{esc(m["name"])}<br><small>{esc(m["addr"])}</small></td><td>{esc(m["gpu"])}</td><td>{u}</td><td>{esc(m["mem"])}</td><td class="doing">{esc(doing)}</td><td class="note">{esc(note_txt)}</td></tr>'
    q = queue or {}
    qrow = ""
    for lane, l in (q.get("lanes") or {}).items():
        lst = l.get("status", "")
        ldot = {"busy": "g", "external": "g", "partial": "g", "leased": "y", "idle": "r", "down": "r"}.get(lst, "y")
        if lst == "idle" and l.get("idle_s"):
            lst = f"{lst} ({int(l['idle_s'])//60}m)" 
        cur = l.get("job") or "—"
        if l.get("job") and l.get("elapsed_s") is not None:
            cur += f" ({int(l['elapsed_s'])//60}m{l['elapsed_s']%60:02d}s)"
        qq = ", ".join(l.get("queue") or []) or "—"
        qrow += (f'<tr><td><span class="dot {ldot}"></span>{esc(lane)}</td><td>{esc(lst)}</td>'
                 f'<td class="doing">{esc(cur)}</td><td class="note">{esc(qq)}</td>'
                 f'<td>{l.get("queue_ready", l.get("queue_depth", 0))}/{l.get("queue_depth", 0)}</td><td class="note">{esc(("%.1f" % l["active_24h_pct"]) if isinstance(l.get("active_24h_pct"), (int, float)) else "—")}%</td>'
                 f'<td class="note">{esc(l.get("detail", ""))}</td></tr>')
    if not qrow:
        qrow = '<tr><td colspan="7" class="note">（orchestrator state.json 缺失）</td></tr>'
    qal = "".join(f'<div class="note">· {esc(a)}</div>' for a in (q.get("alerts") or [])[-3:])
    qhtml = (f'<h2>资源调度队列 <span class="sub">orchestrator · 每 60s · mode={esc(q.get("mode", "?"))} · '
             f'pending={q.get("pending_total", 0)} · running={q.get("running_total", 0)} · needs_refill={esc(q.get("needs_refill"))} {esc(",".join(q.get("refill_lanes") or []))} · {esc(q.get("ts", ""))}</span></h2>'
             f'<div class="card"><table><tr><th>lane</th><th>状态</th><th>当前任务</th><th>排队</th><th>可跑/深度</th><th>24h活跃</th><th>探测</th></tr>{qrow}</table>{qal}</div>')
    sched = sched or {}
    sl = sched.get("lanes") or {}
    srow = ""
    for lane in ["gpu5090", "gpu5070a", "basalt", "splash", "mac", "node6"]:
        d = sl.get(lane) or {}
        st = d.get("status", "?")
        ldot = {"busy": "g", "partial": "g", "external": "g", "leased": "y", "idle": "r", "down": "r"}.get(st, "y")
        gaps = "; ".join(f"{g.get('start')}-{g.get('end')} {g.get('min')}m({g.get('status')})" for g in (d.get("gaps_6h") or [])[:3]) or "—"
        st_txt = esc(st)
        if st == 'idle' and d.get('idle_reason'):
            st_txt += f'<div class="note">{esc(d.get("idle_reason"))}</div>'
        srow += (f'<tr><td><span class="dot {ldot}"></span>{esc(lane)}</td><td>{st_txt}</td>'
                 f'<td>{esc(d.get("active_1h"))}%</td><td>{esc(d.get("active_6h"))}%</td><td>{esc(d.get("active_24h"))}%</td>'
                 f'<td>{esc(d.get("gap_min_6h"))}m</td><td class="note">{esc(gaps)}</td></tr>')
    if not srow:
        srow = '<tr><td colspan="7" class="note">（scheduler_stats.json 缺失）</td></tr>'
    qs = sched.get("queue") or {}
    gp = sched.get("goodput_24h") or {}
    be = sched.get("basalt_endpoints") or {}
    rec = " / ".join(f"r{x.get('round')}:{x.get('active')}/{x.get('slots')}" for x in (be.get("recent") or [])[-4:]) or "—"
    skipped = ", ".join(f"{k}×{v}" for k, v in sorted((be.get("skips_by_host_all_waves") or {}).items(), key=lambda kv: -kv[1])) or "—"
    acc = read_acceptance()
    acc_txt = ""
    if acc:
        fails = [c["name"] for c in (acc.get("checks") or []) if not c.get("ok")]
        acc_txt = (f'<div class="note" style="margin-top:6px;color:#f59e0b"><b>24h 无人值守验收：{esc(acc.get("phase"))}</b> · '
                   f'观察 {esc(acc.get("elapsed_h"))}/{esc(acc.get("required_h"))}h · {esc(acc.get("statement",""))}'
                   + (f' · 未过项: {esc(", ".join(fails))}' if fails else '') + '</div>')
    idle = idle or {}
    inote = ""
    if idle:
        iparts = []
        for lane in ["gpu5090", "gpu5070a", "basalt", "splash", "mac", "node6"]:
            v = (idle.get("lanes") or {}).get(lane)
            if v and v.get("status") == "idle":
                tag = "URGENT" if v.get("urgent") else ("FROZEN" if v.get("frozen") else "INFO")
                iparts.append(f"{lane}[{tag}]: {v.get('idle_reason')}")
        if iparts:
            inote = (f'<div class="note" style="margin-top:6px"><b style="color:#f59e0b">空闲→调度通知</b>'
                     f'（Qwen看板/120s → autopilot inbox）：' + "；".join(esc(x) for x in iparts)
                     + f' · action={esc(idle.get("action"))} · autopilot_running={esc(idle.get("autopilot_running"))}'
                     + f' · inbox={esc(idle.get("last_inbox_ts") or "未写")}</div>')
    schtml = (f'<h2>调度效率 / 空档审计 <span class="sub">自动 · {esc(sched.get("ts", ""))} · 看 1h/6h 短窗口，别只看 24h 均值</span></h2>'
              f'<div class="card"><table><tr><th>lane</th><th>当前 / 空闲原因</th><th>近 1h</th><th>近 6h</th><th>24h</th><th>6h 空档</th><th>6h 内空档区间（idle=没活 / down=机器不可达）</th></tr>{srow}</table>'
              f'<div class="note" style="margin-top:6px">队列: pending={esc(qs.get("pending"))} running={esc(qs.get("running"))} needs_refill={esc(qs.get("needs_refill"))} {esc(",".join(qs.get("refill_lanes") or []))} · 非延迟 job 等待 median={esc(qs.get("wait_median_min"))}m p90={esc(qs.get("wait_p90_min"))}m (n={esc(qs.get("wait_n_under30m"))}) · '
              f'24h 完成 {esc(gp.get("finished"))} 个 / rc0 {esc(gp.get("ok_pct"))}% · '
              f'Basalt 端点最近波次活跃: {esc(rec)}（均 {esc(be.get("avg_active"))}/{esc(be.get("avg_slots"))}；历史缺勤 {esc(skipped)}）</div>'
              f'{inote}{acc_txt}</div>')
    prod = read_product()
    prow = ""
    for x in (prod.get("rows") or []):
        prow += (f'<tr><td>{esc(x.get("area"))}</td><td class="note">{esc(x.get("value"))}</td>'
                 f'<td><b>{esc(x.get("status"))}</b></td></tr>')
    if not prow:
        prow = '<tr><td colspan="3" class="note">（product_readiness.json 缺失）</td></tr>'
    prohtml = (f'<h2>产品就绪度 <span class="sub">只看真实场景 / 独立复现 / 端到端 p50-p95 / 可运行交付 · {esc(prod.get("updated", ""))}</span></h2>'
               f'<div class="card"><div class="big" style="font-size:18px;color:#f59e0b">{esc(prod.get("status", "未评估"))}</div>'
               f'<div class="note" style="margin:4px 0 8px">{esc(prod.get("note", ""))}</div>'
               f'<table><tr><th>领域</th><th>真实读数（含口径）</th><th>状态</th></tr>{prow}</table></div>')
    kpi = read_kpi()
    kp = kpi.get("overall_pct", 0)
    krows = ""
    for pl in (kpi.get("pillars") or []):
        det = "；".join(
            f"{r.get('label')}: {r.get('value') if r.get('value') is not None else '无数据'}"
            + (f" [n={r.get('n')}, 样本折扣={r.get('sample_factor')}]" if r.get('min_n') is not None else "")
            + f" → 目标 {r.get('target')}（{round(100 * float(r.get('ratio') or 0))}%）"
            for r in pl.get("rows", []))
        col = "#4ade80" if pl.get("pct", 0) >= 60 else ("#f59e0b" if pl.get("pct", 0) >= 25 else "#ef4444")
        krows += (f'<tr><td>{esc(pl.get("name"))}</td><td>{round(100 * float(pl.get("weight") or 0))}%</td>'
                  f'<td><b>{pl.get("pct")}%</b></td><td>{bar(pl.get("pct", 0), col)}</td><td class="note">{esc(det)}</td></tr>')
    if not krows:
        krows = '<tr><td colspan="5" class="note">（skydive_kpi.json 缺失）</td></tr>'
    kpihtml = (f'<h2>Skydive 达成度 <span class="sub">实时 · 只认真实测量 KPI / 目标（缺数据=0；文件存在/报告数量/合成刷分不计分） · 自动重算于 {esc(kpi.get("ts", ""))}</span></h2>'
               f'<div class="card"><div class="big" style="font-size:32px">{kp}%</div>{bar(kp, "#60a5fa")}'
               f'<div class="note" style="margin:6px 0 8px">{esc(kpi.get("definition", ""))}</div>'
               f'<table><tr><th>支柱</th><th>权重</th><th>达成</th><th></th><th>实测值 → 目标（出处与时间见 skydive_kpi.json）</th></tr>{krows}</table></div>')
    goalbar = bar(goal["overall"], "#60a5fa")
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
{kpihtml}
{prohtml}
{ov}
<details><summary class="sub">内部研究活动台账（项目内部记账；<b>不是</b> Skydive 达成度，不参与上方进度条）</summary><div class="card" style="margin-top:6px"><table><tr><th>内部事项</th><th>活动权重</th><th>说明</th><th>状态</th></tr>{rows}</table></div></details>
{qhtml}
{schtml}
<h2>子智能体在干什么 <span class="sub">（本地 Qwen4 实时维护）</span></h2>
<div class="card"><table><tr><th>子智能体</th><th>模型 / 通道</th><th>状态</th><th>在干什么</th><th>tok/s（最近一轮）</th><th>最近 / 下次</th></tr>{arow}</table></div>
<h2>未来 1–24h 规划</h2>
<div class="card"><table><tr><th>时间</th><th>计划</th></tr>{prow}</table></div>
<h2>算力设备状态（每台电脑在干什么）</h2>
<div class="card"><table><tr><th>机器</th><th>GPU</th><th>利用率</th><th>显存</th><th>在干什么</th><th>固定备注</th></tr>{mrow}</table></div>
<h2>自动推进 / 定时任务</h2>
<div class="card"><div class="grid">
<div><b>launchd 定时任务</b><br><small>autopilot 40min · heartbeat 120min · rescan 8h · basalt watchdog 5min · winfleetmode 5min · qwen 看板维护 120s · 本看板 60s（实测 ~65s）<br>qwen 看板维护: {esc(brain_ts or '未就绪')} · NEXT_STEPS 更新: {esc(logs.get('next_steps_mtime','?'))}</small></div>
<div><b>autopilot 最近日志</b><br><small>{esc(logs.get('autopilot_tail','')[:200])}</small></div>
</div></div>
<p class="sub">数据源: ssh 探测 + nvidia-smi + 本地 health + NEXT_STEPS / autopilot.log。脚本: ~/tools/dash_update.py（launchd com.skydive.dashboard）。</p>
</div></body></html>"""

def main():
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    refresh_progress()
    refresh_sched()
    refresh_acceptance()
    refresh_kpi()
    kpi = read_kpi()
    tasks, goal = load_progress()
    sched = read_sched()
    ms = collect_machines()
    logs = read_logs()
    extra = read_extra()
    queue = read_queue()
    qlanes = (queue or {}).get("lanes") or {}
    key2lane = {"Mac Studio": "splash", "cpod5090": "gpu5090", "lan5070a": "gpu5070a",
                "lan5070b": "basalt", "pc5": "basalt", "pc6": "basalt", "winbox": "basalt", "pc12": "basalt",
                "node5": "basalt", "node6": "node6", "node8": "basalt"}
    for m in ms:
        lk = key2lane.get(m.get("key"))
        ld = qlanes.get(lk) if lk else None
        if ld and ld.get("job"):
            if lk == "gpu5070a":
                m["note"] = f"gpu5070a busy · {ld.get('job')} · util 瞬时 {m.get('util')}%（Solfan gated 单请求低占空，非空闲）"
            elif lk == "basalt":
                m["note"] = f"Basalt wave: {ld.get('job')} · {ld.get('detail','')}"
            elif lk in ("splash", "gpu5090"):
                m["note"] = f"{lk} busy · {ld.get('job')}"
        elif ld and ld.get("status") == "idle":
            m["note"] = m.get("note", "") + " · lane idle"
    prod = read_product()
    idle = read_idle()
    status = {"ts": ts, "goal": goal, "tasks": [{"name": n, "pct": p, "note": d, "state": st} for n, p, d, st in tasks], "machines": ms, "logs": logs, "brain": extra, "queue": queue, "sched": sched, "product": prod, "skydive_kpi": kpi, "idle_notify": idle}
    try:
        html_txt = render(ms, logs, ts, extra, queue, sched, idle)
        tmp = OUT_JSON + ".tmp"
        json.dump(status, open(tmp, "w"), ensure_ascii=False, indent=1)
        os.replace(tmp, OUT_JSON)
        tmp2 = OUT_HTML + ".tmp"
        open(tmp2, "w").write(html_txt)
        os.replace(tmp2, OUT_HTML)
        # self-check: alert (logged) if most machines' util missing
        remote = [m for m in ms if m.get("key") != "Mac Studio"]
        have = [m for m in remote if m.get("util") is not None]
        chk = f"{ts} machines={len(remote)} util_ok={len(have)}"
        if len(have) < max(1, len(remote) // 2):
            chk += " ALERT util_missing_majority"
        _down = [m.get("key") for m in remote if m.get("util") is None and m.get("status") != "up"]
        if _down:
            chk += " down=" + ",".join(str(x) for x in _down)
        try:
            open(os.path.join(HOME, "claude-code", "scratch", "local_scout", "dashboard_health.log"), "a").write(chk + "\n")
        except Exception:
            pass
    except Exception as e:
        print("write err", e)

if __name__ == "__main__":
    main()