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
    ps, _ = run(["ps", "axo", "%cpu,command"], timeout=5)
    engine = "Splash M1" if ("Splash-M1" in ps or "splash serve-native" in ps) else ("llama.cpp" if "llama-server" in ps else "")
    cpu = None
    try:
        vals = []
        for line in ps.splitlines():
            if "splash serve-native" in line or ("server.server" in line and "Splash" in line):
                parts = line.strip().split(None, 1)
                if parts and parts[0].replace(".", "", 1).isdigit():
                    vals.append(float(parts[0]))
        if vals:
            cpu = min(100, int(round(max(vals))))
    except Exception:
        pass
    return {"ok": ok, "proc": engine, "cpu": cpu}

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
               "util": local.get("cpu"), "util_kind": "CPU", "mem": "32G 统一内存",
               "note": f"Qwen4 35B-A3B ({local['proc'] or '?'}) :8080 health={'ok' if local['ok'] else 'DOWN'} · 1M ctx + 视觉"})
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
        if g:
            ms.append({"key": key, "name": name, "addr": addr, "gpu": g["gpu"],
                       "status": "up", "util": g["util"],
                       "mem": f"{g['mem_used_mb']}/{g['mem_total_mb']}M", "note": note})
        elif key == "pc5":
            out, _ = run(["curl", "-s", "-m", "3", "http://127.0.0.1:18085/health"], timeout=5)
            alive = '"loaded": true' in out or '"loaded":true' in out
            ms.append({"key": key, "name": name, "addr": addr, "gpu": gpu,
                       "status": "up" if alive else "down/unknown", "util": None, "mem": "—",
                       "note": "SSH 管理通道超时，但 Basalt :18085 在线（反向隧道）" if alive else "不可达 / ssh 超时"})
        else:
            ms.append({"key": key, "name": name, "addr": addr, "gpu": gpu,
                       "status": "down/unknown", "util": None, "mem": "—", "note": "不可达 / ssh 超时"})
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
    def esc(x): return html.escape(str(x or ""))
    def bar(pct, color="var(--accent)", w=92):
        return f'<span class="bar" style="width:{w}px"><span class="fill" style="width:{max(0,min(100,float(pct or 0)))}%;background:{color}"></span></span>'
    def fmt_dur(sec):
        try: sec = int(sec or 0)
        except Exception: return "—"
        return f"{sec//60}m{sec%60:02d}s" if sec >= 60 else f"{sec}s"
    def job_desc(jid):
        j = str(jid or "")
        if "real_mac_autonomous" in j: return "真实 macOS 目标级自主 e2e"
        if "pointerbench_qwen4" in j: return "PointerBench Qwen4 基线（真实基准）"
        if "osworld_g_qwen4" in j: return "OSWorld-G Qwen4 基线（真实基准）"
        if "osworld_g_candidates" in j: return "OSWorld-G 候选模型（5090 真实基准）"
        if "osworld_g_uiv" in j: return "OSWorld-G UIV（5070a 真实基准）"
        if "armE2_rep2" in j: return "ArmE2 复现 #2（训练）"
        if "armE2_rep" in j: return "ArmE2 复现训练"
        if "armE_scale2" in j: return "ArmE2 训练"
        if "solfan_pb_orig_gated" in j: return "PointerBench-orig gated 评测"
        if "solfan_atypical_gated" in j: return "Atypical-GUI gated 评测"
        if "osworld" in j: return "OSWorld 评测"
        if "solfan_sspro_side1920_gated" in j: return "SS-Pro side1920 gated 评测"
        if "q4_osatlas_seed" in j:
            seed = j.rsplit("seed", 1)[-1][:4]
            return f"OS-Atlas 蒸馏（seed {seed}）"
        if "clean_r" in j:
            r = j.split("clean_r", 1)[-1][:4]
            return f"Basalt clean wave r{r}"
        if "dedup" in j:
            r = j.rsplit("r", 1)[-1][:4]
            return f"clean wave 去重（r{r}）"
        return j.split("__", 2)[-1][:36]
    def task_token(jid):
        j = str(jid or "")
        if "real_mac_autonomous" in j: return "自主 mac e2e"
        if "pointerbench_qwen4" in j: return "Qwen4 PointerBench"
        if "osworld_g_qwen4" in j: return "Qwen4 OSWorld-G"
        if "osworld_g_candidates" in j: return "OSWorld 候选"
        if "osworld_g_uiv" in j: return "UIV OSWorld-G"
        if "clean_r" in j: return "r" + j.split("clean_r", 1)[-1][:4]
        if "q4_osatlas_seed" in j: return "seed" + j.rsplit("seed", 1)[-1][:3]
        if "armE2_rep2" in j: return "ArmE2 复现#2"
        if "armE2_rep" in j: return "ArmE2 复现"
        if "atypical" in j: return "Atypical gated"
        if "osworld" in j: return "OSWorld"
        if "dedup" in j: return "dedup r" + j.rsplit("r", 1)[-1][:4]
        return job_desc(j)
    extra = extra or {}; queue = queue or {}; sched = sched or {}; idle = idle or {}
    kpi = read_kpi(); prod = read_product()
    qlanes = queue.get("lanes") or {}
    sl = sched.get("lanes") or {}
    idle_v = idle.get("lanes") or {}
    LANE_ORDER = ["gpu5090", "gpu5070a", "basalt", "splash", "mac", "node6"]
    busy = [k for k in LANE_ORDER if (qlanes.get(k) or {}).get("status") in ("busy", "partial", "external", "leased")]
    runnable = [k for k in LANE_ORDER if (qlanes.get(k) or {}).get("status") != "down"]
    idle_now = [k for k in LANE_ORDER if (qlanes.get(k) or {}).get("status") == "idle"]
    down_now = [k for k in LANE_ORDER if (qlanes.get(k) or {}).get("status") == "down"]
    online_m = [m for m in ms if m.get("status") == "up"]
    offline_machines = [m.get("key") for m in ms if m.get("status") != "up"]

    # top alert
    alert = ""
    if idle_now:
        parts = []
        for k in idle_now:
            r = (idle_v.get(k) or {}).get("idle_reason") or (sl.get(k) or {}).get("idle_reason") or ""
            parts.append(f"{k}: {r}")
        alert = '<div class="alert">空闲：' + "；".join(esc(x) for x in parts) + '</div>'

    # ---------- per-device scheduling table (all 11 machines)
    key2lane = {"Mac Studio": "splash", "cpod5090": "gpu5090", "lan5070a": "gpu5070a",
                "lan5070b": "basalt", "pc5": "basalt", "pc6": "basalt", "winbox": "basalt", "pc12": "basalt",
                "node5": "basalt", "node6": "node6", "node8": "basalt"}
    host_port = {"lan5070b": ":18084", "pc5": ":18085", "pc6": ":18086", "winbox": ":18089", "pc12": ":18090",
                 "node8": ":18088", "node5": ":18082/83", "node6": ":18087"}
    # build pending tokens per lane
    q_tokens = {}
    for lk, ld in qlanes.items():
        names = [x.replace(".sh", "") for x in (ld.get("queue") or [])]
        if names:
            q_tokens[lk] = [task_token(n) for n in names]
    # basalt queue tokens shared by all online basalt hosts
    basalt_tokens = q_tokens.get("basalt") or []
    dev_rows = ""
    for m in ms:
        k = m.get("key") or m.get("name")
        lk = key2lane.get(k) or "—"
        ld = qlanes.get(lk) or {}
        st = ld.get("status") if ld else None
        is_up = m.get("status") == "up"
        jid = ld.get("job") if ld else None
        if not is_up:
            sdot = "r"; stxt = "离线"; task = "—"; qtxt = "—"; sub = ""
        elif st == "down":
            sdot = "r"; stxt = "down"; task = "—"; qtxt = "—"; sub = ""
        elif jid:
            sdot = "g"; stxt = "运行中" if st == "busy" else str(st)
            task = job_desc(jid)
            if lk == "splash": task = f"Qwen4 :8080 · {task}"
            if lk == "basalt": task += f" · {host_port.get(k, '')}"
            sub = f"{jid} · {fmt_dur(ld.get('elapsed_s'))}"
            if lk == "basalt":
                qtxt = " ".join(basalt_tokens) if basalt_tokens else "—"
            elif q_tokens.get(lk):
                qtxt = " ".join(q_tokens[lk])
            else:
                qtxt = "feeder 自动续"
        elif st == "external":
            sdot = "g"; stxt = "外部任务"; task = "Qwen4 :8080 请求" if lk == "splash" else "外部请求"; qtxt = "—"; sub = ""
        elif st == "idle":
            sdot = "y"; stxt = "空闲"
            task = (idle_v.get(lk) or {}).get("idle_reason") or "—"; qtxt = "—"; sub = ""
        else:
            sdot = "y"; stxt = str(st or "—"); task = "—"; qtxt = "—"; sub = ""
        # queue token for non-basalt when no jid but feeder auto
        if lk in ("splash", "mac") and is_up and jid and not q_tokens.get(lk):
            qtxt = "feeder 自动续"
        util = m.get("util")
        if not is_up:
            ucell = '<span class="sub">离线</span>'
        elif util is not None:
            uk = "CPU " if m.get("util_kind") == "CPU" else ""
            ucell = f'{bar(util, "var(--accent)", 56)}<span class="num">{uk}{util}%</span>'
        else:
            ucell = '<span class="sub">—</span>'
        mem = m.get("mem") if is_up else "—"
        lane_txt = lk + (f" · {host_port[k]}" if k in host_port else "")
        dev_rows += (f'<tr><td><span class="dot {sdot}"></span><b>{esc(m.get("name"))}</b>'
                     f'<div class="sub">{esc(m.get("addr"))} · {esc(lane_txt)}</div></td>'
                     f'<td>{esc(stxt)}</td>'
                     f'<td>{esc(task)}<div class="sub mono">{esc(sub)}</div></td>'
                     f'<td class="sub">{esc(qtxt)}</td>'
                     f'<td class="nowrap">{ucell}</td><td class="num">{esc(mem)}</td></tr>')
    if not dev_rows:
        dev_rows = '<tr><td colspan="6" class="sub">—</td></tr>'

    # ---------- KPI compact
    SHORT = {"sspro_side1920": "SS-Pro", "ssv2_desktop": "SSv2", "atypical": "Atypical", "pointerbench": "PointerBench",
             "osworld_small39": "OSWorld", "mac_real_e2e": "mac e2e", "real_see_to_click_p50": "p50", "real_see_to_click_p95": "p95",
             "voice_cascade_median": "cascade", "voice_real_mic": "mic", "fleet_24h_acceptance": "24h验收",
             "third_party_repro": "三方复现", "real_e2e_published": "公开推送"}
    kp = kpi.get("overall_pct", 0); krows = ""
    for pl in (kpi.get("pillars") or []):
        col = "var(--green)" if pl.get("pct", 0) >= 60 else ("var(--orange)" if pl.get("pct", 0) >= 25 else "var(--red)")
        vals = []
        for r in (pl.get("rows") or []):
            v = r.get("value"); unit = "%" if r.get("unit") == "pct" else ("ms" if r.get("unit") == "ms" else "")
            tgt = r.get("target")
            en = f" (n={r.get('n')}×{r.get('sample_factor')})" if r.get("min_n") is not None else ""
            vals.append(f"{SHORT.get(r.get('id'), r.get('label','')[:10])} {v if v is not None else '—'}{unit}/{tgt}{unit}{en}")
        krows += (f'<tr><td>{esc(pl.get("name"))}</td><td>{bar(pl.get("pct", 0), col, 92)}</td>'
                  f'<td class="num"><b>{esc(pl.get("pct"))}%</b></td><td class="sub">{esc(" · ".join(vals))}</td></tr>')
    if not krows: krows = '<tr><td colspan="4" class="sub">—</td></tr>'

    # ---------- product readiness
    prow_s = ""; prow_full = ""
    for x in (prod.get("rows") or []):
        area = x.get("area"); status = x.get("status"); val = str(x.get("value") or "").replace("**", "")
        prow_s += f'<tr><td>{esc(area)}</td><td class="sub">{esc(status)}</td></tr>'
        prow_full += f'<tr><td>{esc(area)}</td><td class="sub">{esc(val)}</td><td class="sub">{esc(status)}</td></tr>'

    # ---------- agents & plan
    arow = ""
    for a in (extra.get("agents") or []):
        st = str(a.get("state") or ""); dot = "g" if st == "running" else "y"
        running = "运行中" if st == "running" else "空闲"
        arow += (f'<tr><td><span class="dot {dot}"></span><b>{esc(a.get("name"))}</b>'
                 f'<div class="sub">{esc(a.get("last") or "")}{(" · 下次 " + str(a.get("next"))) if a.get("next") else ""}</div></td>'
                 f'<td class="nowrap">{running}</td><td>{esc(a.get("doing"))}</td></tr>')
    if not arow: arow = '<tr><td colspan="3" class="sub">—</td></tr>'
    plan_rows = ""
    for p in (extra.get("plan_24h") or []):
        if isinstance(p, dict):
            plan_rows += f'<tr><td class="num mono">{esc(p.get("time",""))}</td><td>{esc(p.get("what",""))}</td></tr>'
        elif isinstance(p, str):
            plan_rows += f'<tr><td></td><td>{esc(p)}</td></tr>'
    if not plan_rows: plan_rows = '<tr><td colspan="2" class="sub">—</td></tr>'

    # ---------- collapsed audit / ledger
    srow = ""
    for lane in LANE_ORDER:
        d = sl.get(lane) or {}; st = d.get("status", "?"); dot = {"busy": "g", "partial": "g", "external": "g", "leased": "y", "idle": "r", "down": "r"}.get(st, "y")
        gaps = ", ".join(f"{g.get('start')}-{g.get('end')} {g.get('min')}m" for g in (d.get("gaps_6h") or [])[:3]) or "—"
        reason = d.get("idle_reason") if st == "idle" else ""
        srow += (f'<tr><td><span class="dot {dot}"></span>{esc(lane)}</td><td>{esc(st)}</td>'
                 f'<td class="num">{esc(d.get("active_1h"))}%</td><td class="num">{esc(d.get("active_6h"))}%</td>'
                 f'<td class="num">{esc(d.get("active_24h"))}%</td><td>{esc(gaps)}</td><td class="sub">{esc(reason or "")}</td></tr>')
    qs = sched.get("queue") or {}; gp = sched.get("goodput_24h") or {}; be = sched.get("basalt_endpoints") or {}
    rec = " / ".join(f"r{x.get('round')}:{x.get('active')}/{x.get('slots')}" for x in (be.get("recent") or [])[-3:]) or "—"
    acc = read_acceptance() or {}; acc_line = ""
    if acc:
        fails = [c["name"] for c in (acc.get("checks") or []) if not c.get("ok")]
        acc_line = f'<div class="sub">24h 验收：{esc(acc.get("phase"))} · {esc(acc.get("elapsed_h"))}/{esc(acc.get("required_h"))}h' + (f' · 未过: {esc(", ".join(fails))}' if fails else '') + '</div>'
    idle_parts = [f"{lane}: {(idle_v.get(lane) or {}).get('idle_reason')}" for lane in LANE_ORDER if (idle_v.get(lane) or {}).get("status") == "idle"]
    idle_line = "空闲→调度通知：" + ("；".join(idle_parts) if idle_parts else "当前无空闲")
    sched_html = (f'<details><summary>调度与空档审计 <span class="sub">活跃率 · 队列 · 端点</span></summary><div class="card">'
                  f'<table class="compact"><tr><th>lane</th><th>状态</th><th>1h</th><th>6h</th><th>24h</th><th>6h 空档</th><th>空闲原因</th></tr>{srow}</table>'
                  f'<div class="sub" style="margin-top:6px">pending={esc(qs.get("pending"))} running={esc(qs.get("running"))} · 等待 median={esc(qs.get("wait_median_min"))}m p90={esc(qs.get("wait_p90_min"))}m · 24h 完成 {esc(gp.get("finished"))}（rc0 {esc(gp.get("ok_pct"))}%） · Basalt {esc(rec)}</div>'
                  f'<div class="sub">{esc(idle_line)}</div>{acc_line}</div></details>')
    lrow2 = "".join(f'<tr><td>{esc(n)}</td><td class="num">{esc(p)}%</td><td class="sub">{esc(d)}</td></tr>' for n, p, d, st in tasks)
    ledger_html = (f'<details><summary>内部研究活动台账 <span class="sub">旧里程碑记账</span></summary><div class="card">'
                   f'<table class="compact"><tr><th>事项</th><th>活动权重</th><th>说明</th></tr>{lrow2}</table></div></details>')

    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="color-scheme" content="light dark"><title>Skydive 运行看板</title>
<style>
:root{{--bg:#f5f5f7;--panel:#ffffff;--panel2:#fafafa;--ink:#1d1d1f;--sub:#6e6e73;--line:rgba(0,0,0,.1);--track:#e5e5ea;--accent:#007aff;--green:#248a3d;--orange:#c93400;--red:#d70015;--badge:#e8f0fe;--shadow:0 1px 2px rgba(0,0,0,.05)}}
@media (prefers-color-scheme: dark){{:root{{--bg:#000000;--panel:#1c1c1e;--panel2:#2c2c2e;--ink:#f5f5f7;--sub:#98989d;--line:rgba(255,255,255,.12);--track:#3a3a3c;--accent:#0a84ff;--green:#30d158;--orange:#ff9f0a;--red:#ff453a;--badge:#0b2a4a;--shadow:none}}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:13px/1.45 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Helvetica Neue",sans-serif;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:1280px;margin:0 auto;padding:22px 22px 32px}}
h1{{font-size:22px;font-weight:650;letter-spacing:-.02em;margin:0}}
.top{{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin-bottom:12px}}
.sub{{color:var(--sub);font-size:11.5px}} .mono{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px}}
.pill{{display:inline-flex;align-items:center;gap:6px;background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:4px 11px;font-size:12px;color:var(--ink)}}
.card{{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin:0 0 14px;box-shadow:var(--shadow)}}
.card h2{{font-size:15px;font-weight:650;margin:0 0 10px;letter-spacing:-.01em}}
.card h2 .sub{{font-weight:400;margin-left:6px}}
.grid2{{display:grid;grid-template-columns:1.1fr .9fr;gap:14px;align-items:start}}
@media(max-width:900px){{.grid2{{grid-template-columns:1fr}}}}
table{{width:100%;border-collapse:collapse}} th,td{{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:middle}}
th{{color:var(--sub);font-weight:500;font-size:11px}} tr:last-child td{{border-bottom:none}}
.compact td,.compact th{{padding:6px 7px}}
.num{{font-variant-numeric:tabular-nums;white-space:nowrap;text-align:right}} .nowrap{{white-space:nowrap}}
.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:1px}} .g{{background:var(--green)}} .y{{background:var(--orange)}} .r{{background:var(--red)}}
.bar{{display:inline-block;height:6px;background:var(--track);border-radius:4px;overflow:hidden;vertical-align:middle;margin-right:5px}}
.fill{{display:block;height:100%;border-radius:4px}}
.big{{font-size:34px;font-weight:700;letter-spacing:-.03em;color:var(--accent);line-height:1.1}}
.kpi-head{{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin-bottom:8px}}
.plan td{{vertical-align:top}} .plan .t{{width:58px;color:var(--accent);font-weight:600}}
.alert{{background:var(--badge);border:1px solid var(--line);border-radius:12px;padding:8px 12px;margin:0 0 12px;font-size:12.5px}}
details{{margin:10px 0}} summary{{cursor:pointer;color:var(--accent);font-size:13px;padding:4px 0;font-weight:550}}
.foot{{color:var(--sub);font-size:11px;margin-top:14px}}
</style></head><body><div class="wrap">
<div class="top"><h1>Skydive 小模型 · 运行看板</h1><span class="sub">更新 {esc(ts)} · 自动刷新 30s</span></div>
<div class="top">
<span class="pill"><span class="dot g"></span>运行 {len(busy)}/{len(runnable)} 条 lane</span>
<span class="pill">在线设备 {len(online_m)}/{len(ms)}</span>
<span class="pill">排队 {esc(queue.get("pending_total", 0))}</span>
<span class="pill">mode {esc(queue.get("mode", "?"))}</span>
<span class="pill">离线：{esc(", ".join(offline_machines) if offline_machines else "无")}</span>
</div>
{alert}
<div class="card"><h2>任务调度 <span class="sub">{len(ms)} 台设备 · 每台当前任务 · 排队/下一项 · 利用率</span></h2>
<table class="compact"><tr><th>设备 / lane</th><th>状态</th><th>当前运行任务</th><th>排队 / 下一项</th><th>利用率</th><th class="num">显存</th></tr>{dev_rows}</table></div>
<div class="grid2">
<div class="card"><h2>内部工程记分卡 <span class="sub">实测原始值 / 自定义工程目标 · 非 Skydive 官方达成度、无行业可比性 · {esc(kpi.get("ts", ""))}</span></h2>
<div class="sub" style="margin-bottom:6px">不显示单一“达成度”；仅列各支柱原始测量与自定义参考目标（目标由我们自定，换目标会变，不可对外比较）。</div>
<table class="compact"><tr><th>支柱</th><th></th><th class="num">内部比</th><th>实测 / 自定义目标</th></tr>{krows}</table></div>
<div class="card"><h2>产品就绪度 <span class="sub">{esc(prod.get("updated", ""))}</span></h2>
<div style="font-weight:600;color:var(--orange);margin-bottom:6px">{esc(prod.get("status", "—"))}</div>
<table class="compact"><tr><th>领域</th><th>状态</th></tr>{prow_s or '<tr><td colspan="2" class="sub">—</td></tr>'}</table>
<details><summary>完整读数与口径</summary><table class="compact"><tr><th>领域</th><th>读数</th><th>状态</th></tr>{prow_full}</table></details></div>
</div>
<div class="grid2">
<div class="card"><h2>子智能体 <span class="sub">现在在做什么</span></h2>
<table class="compact"><tr><th>子智能体</th><th>状态</th><th>在做什么</th></tr>{arow}</table></div>
<div class="card"><h2>未来 1–24h 规划 <span class="sub">Qwen4 · {esc(extra.get("brain_ts", ""))}</span></h2>
<table class="compact plan">{plan_rows}</table>
<div class="sub" style="margin-top:8px">Qwen 概览：{esc(extra.get("overview", "—"))}</div></div>
</div>
{sched_html}
<div class="foot">数据：orchestrator / jobq · scheduler_stats · skydive_kpi · Qwen4 · 自动更新</div>
</div>
<script>setTimeout(function(){{ location.replace(location.pathname + '?t=' + Date.now()); }}, 30000);</script>
</body></html>"""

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
    status = {"ts": ts, "goal": None, "tasks": [{"name": n, "pct": p, "note": d, "state": st} for n, p, d, st in tasks], "machines": ms, "logs": logs, "brain": extra, "queue": queue, "sched": sched, "product": prod, "skydive_kpi": kpi, "idle_notify": idle}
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