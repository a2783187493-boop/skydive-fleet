# SKYDIVE 小模型 · 总任务表 2026-12-21（14:45 → 次日 03:00）

> 依据 14:15 全量审计（`AUDIT_PLAN_EFFICIENCY_20261221.md`）：GP-rel 数据线已按止损关闭；**UIV-2B LoRA 是 GP-rel 最后一砖**；今天下半场回到**体验侧**（多步 / 流式 / 语音）+ 15:00 Vectide 转向。
> 自动推进：launchd `com.skydive.autopilot`（2400s / 160 turns / 35min 看门狗）、`heartbeat`（7200s）、`rescan`（28800s）；dashboard 每 60s（`http://127.0.0.1:8899/dashboard.html`）。
> 状态以 `NEXT_STEPS.md` 顶部为准。

## 0. 当前盘面（14:45 实测）

| 资源 | 状态 | 在干什么 |
|---|---|---|
| cpod5090 | 100% / 27GB | UIV-2B LoRA on GP-rel v2（STEP ~900/1000，ETA ~14:45）→ 自动 eval chain（clean185 base+5ckpt → main → v2val → focused → ssv2，~15:10–15:25） |
| lan5070a | ~90% / 11.6GB | UIV-2B `ws` 两遍 zoom 在 GP-rel v2-val 1,566（550/1566 @14:37，rate 0.21/s，ETA ~16:00）；UIV grounder :8791 up；Solfan :8790 down |
| Basalt ×7 | 6 端在跑 + pc6 已修复 | MockOS clean 7-endpoint 复测（`agent_eval/r5_clean7ep_e*`，1 in-flight/端，ETA ~14:55–15:05）；pc6 max-context 131072→16384 已修（14:35，kv ceiling 16384，n1 smoke OK），走 `BasaltServeSys`（SYSTEM） |
| pc5 / node6 | offline | 仍不可达（IP 可能变化） |
| Mac Studio | 19% free | q4_worker **已收口**（done 3,508/4,000，可续跑；释放 Splash）；Splash :8080 空闲；备份 `outputs.tgz` 5.0G↑（ETA ~15:00，随后 root_files→Tier2） |
| Vectide | 5h rem 35（15:00 重置 5,000） | **relational verify 余 ~550 题已取消**（waiter 已不在跑，GP-rel 已关）；15:00 转向 UIV 错例归因 |
| 机队作息 | day_capped（周一 09–22，≤85%，1 in-flight/端） | 22:00 → night_full 满速 |

## 1. 体验侧终点指标（验收口径）

- **Grounder 回归**：SSv2 desktop 334 single ≥ 95.51%（Solfan v1+sys）/ gated ≥ 96.11%；SS-Pro full 1,581 UIV 67.68% / Solfan（任何部署候选不得掉 >2pp；遗忘线硬门）。
- **流式 see→click**：AX-first + SCK 常驻流，p50 目标 ≤ 150ms（当前 326ms 无 AX 命中 / 331–389ms AX-first；capture 4–10ms）。
- **多步**：MockOS clean 51 题已在 98.25% 天花板 → 新 **MockOS-Hard** 套件（12–16 题，跨 3 App/长链/恢复/克制）建立新基线（期望 50–80%，留出增益空间）；OSWorld small39 9/39 baseline（fix1–3 均 1/26，harness 线已止损，除非新假设）。
- **语音**：话停→首音 median 1.05s → 目标 ≤0.65s（投机 prefill 省 ~0.4–0.5s + VAD 语义端点）。

## 2. 时间表

### 14:45–15:00（收口 + 补位）
- 5090：UIV LoRA 训练收尾（STEP 1000，`/root/GP_REL_UIV_LORA_TRAIN_DONE`）→ 自动 eval chain；把 `clean185 ckpt*` 结果拉回 `gui_primitives/gp_rel_uiv_lora/` 并用 `analyze_gp_rel_uiv_lora.py` 出分析。
- Basalt：MockOS 7 端复测跑完（`results/r5_clean7ep_merged.json`）；pc6 已恢复为第 8 端点。
- 备份：outputs.tgz 约 15:00 完 → root_files（小）→ Tier2（按 `backup_5090_tar2.sh`，训练完另 tar `uiv-gp-rel-v2-lora`）。
- 子智能体（并行）：① Vectide UIV 错例归因脚本（`vectide_verify/attrib_uiv_lora_errors.py`，dry-run 验证）；② MockOS-Hard 套件（`agent_eval/HARD_TASKS_20261221.py` + selftest）。

### 15:00–16:00（Vectide 转向 + UIV LoRA 判词）
- **Vectide 15:00 重置**：启动 `vectide_verify/run_uiv_attrib_1500.sh`（等 rem≥300 → glm-5.4 workers 4 → 对 clean185/v2val 错例做视觉归因，quota stop rem 150）。**不再跑 relational verify 550 题**。redteam_critic 自动恢复（45min）。
- **UIV LoRA VERDICT**（按 `GP_REL_UIV_LORA_PREREG.md`）：主 ckpt = clean185 single 最高；SUCCESS = clean185 ≥28.5% ∧ 配对 bootstrap CI 下界 >0 vs 零样本 24.32% ∧ v2-val ≥20%；STOP-LOSS = clean185 ≤24.32%（或 <18% 安全线）。
  - SUCCESS/PARTIAL → 部署回归：clean185 gated / 分位 gate 重标定、SSv2 desktop 334、focused；判是否进部署候选。
  - STOP-LOSS → GP-rel 全线彻底封线（数据线 + UIV 底座）；5090 转体验侧/新方向。
- 5070a：ws eval 继续（ETA ~16:00）；结束后写 `uiv_gp_v2val_ws` 对比（single 12.71% / Solfan v2 30.84%）。

### 16:00–18:00（体验侧三线各起 1 项 + 证据）
1. **多步**：MockOS-Hard 套件上 7–8 Basalt 端点（1 in-flight/端，`--grounder solfan --guards v2 --workers 1`）→ 新基线 + 失败分类；若 calculator max_steps 仍主导 → 试 step-efficiency prompt/预算 1 臂（先写判据）。
2. **流式**：q4_worker 已停，Splash 空出 → `pipeline` 端到端 bench：`SKYDIVE_PEEK=1 SKYDIVE_PEEK_FROM_STREAM=1 ./bin/skydive bench --only synthetic,real`（Mac 本地 Qwen4 :8080 + grounder），对比 326ms 基线，记录 capture / see→click p50/p95。
3. **语音**：文件喂入 wav（不需麦克风）测「投机 prefill / early commit」：用 partial 提前发 Qwen4 请求，量话停→首音降幅（目标 −0.4s）；顺手做英文回复路由 `say -v Samantha`。
4. （可选，需 GPU 空闲）**ClickWise 2-call judge**（training-free 拒答，triage 9 分）在 UIV-1.5-2B 上对 sealed absent/present 子集做 pilot（先 prereg；5070a/5090 谁空谁跑）。

### 18:00 里程碑
- 汇报：UIV LoRA 判词、ws 判词、MockOS-Hard 基线、流式 p50、语音「投机 prefill」p50、Vectide 归因 top 类别。
- 决定夜间（22:00 night_full）大任务清单，写入 NEXT_STEPS。

### 18:00–22:00（为夜间满速备料）
- MockOS-Hard 多 seed（N=5–10）排队；新模型/新基准候选（WeVisOne-VL-2B、PointerBench Text/Pro、Strelka-Corpus 零样本）做 prereg 与数据准备。
- Basalt 开机自启/健康看门狗核验（`BasaltServeSys` 已在 lan5070b/node8/winbox/pc12/pc6；node5 待补）；断线自动重建隧道。
- 备份 Tier2 跑完（data 32G / guirefusal 9.6G 等）；T7 校验。

### 22:00–03:00（night_full 满速）
- Win 机队拉满（多 worker、清垃圾 app、熄屏）；Splash/5090 按 18:00 决定跑大任务。
- rescan r20/r21；redteam 持续；MockOS-Hard N=10；若 UIV 部署候选成立 → SSv2 full 1,272 / SS-Pro 子集部署回归。
- 03:00 收尾快照写入 NEXT_STEPS。

## 3. 护栏
- 止损：同一方向 ≥2 独立假设无增益 → 停 GPU 实验写 VERDICT；GP-rel 已到「最后一砖」。
- 预注册：每个 GPU 实验开跑前写成功判据 + 止损线 + 主指标/主 ckpt 规则（防 cherry-pick）。
- day_capped（≤22:00）：每端 1 in-flight；22:00 后 night_full 可多 worker；不 kill 5090 正在跑的评测/训练。
- 不打印密钥（Vectide key 只在脚本内读 `~/.dsh/secrets/vectide_ds_api_key.txt`）；不动 ~/.dsh、不动 winbox/AweSun、不动用户 DSH 任务。
- 磁盘：Mac 系统盘现 117GiB 空闲 ✓（<100GiB 预警）。

## 4. 关键文件
- `AUDIT_PLAN_EFFICIENCY_20261221.md`｜`MASTER_PLAN_20261220.md`（旧）｜`NEXT_STEPS.md`（状态）
- `gui_primitives/GP_REL_UIV_LORA_PREREG.md`、`analyze_gp_rel_uiv_lora.py`、`eval_uiv_lora_gp_rel_5090.py`
- `agent_eval/run_clean_7ep_20261221.sh`、`HARD_TASKS_20261221.py`（待出）、`ROUND4_ABLATION_FINAL.md`
- `vectide_verify/attrib_uiv_lora_errors.py`（待出）、`run_uiv_attrib_1500.sh`（待出）
- `pipeline/`（流式 bench）、`voice/voice_loop.py`、`backup_5090_tar2.sh`、`fleet_mode.json`