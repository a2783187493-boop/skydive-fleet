# 任务规划 / 算力效率 / 子智能体合理性 — 审计（2026-12-21 14:15 CST）

3 个并行审计员（Workflow `skydive-plan-efficiency-audit`）+ main 核验。数据截至 14:12–14:17。

## 一句话
瞬时接近满速（5090 100% / 5070a 90% / 5–6 台 Basalt 在跑 QA / Mac q4_worker），但**今天 00:00–14:12 整体只有 ~50%（71/142 GPU-h）**；规划有 GP-rel 路径依赖；子智能体里 3 个该改（autopilot 预算、rescan 频率、q4_worker 收口），其余合理。

## 1. 算力效率账（00:00–14:12，10 卡 × 14.2h = 142 GPU-h）
- **有效 ≈71 GPU-h（50%）**；可控空转 ≈44 GPU-h（5090 ≈2.9 / 5070a ≈6.2 / Basalt 线上 ≈35）；离线 ≈27 GPU-h（lan5070b+node8+pc12 08:15–13:11 故障 14.8 + pc5 5.9 + node6 4.5；pc9 全天不可达；AutoDL 关机未计）；误差 ±10–15%。
- 00:00–08:15 利用率 ~73%；**08:15–14:12 仅 ~18%**（排除 day_capped 15% 留量后 ~20%）。
- **大空窗 08:15–11:07（近 3h）**：富化线全闭后等方向决策 → 8 台 Basalt 几乎全空、5090 空 40m+、5070a 空 2h。
- 5090 空 ≈2.9h 里最大一块：11:57–12:57 空等 paraphrase 数据（数据 12:55:53 才完，ETA 估 12:36）；其余 09:43–10:25 / 11:42–11:54 / 13:47–13:58 等。
- 5070a 空 ≈6.2h：08:33–10:33（2h）、11:32–11:53、12:52–13:57（65m）等。
- **Basalt 故障**：serve 不持久 + ssh 隧道死 → lan5070b/node8/pc12 08:15–13:11 不可用 ≈14.8 GPU-h（13:11 才由 schtasks+隧道重建恢复）。
- **pc6**：Basalt KV 池 0 余量（1.0GiB/1 slot，349-token prompt 即报超限）→ 完全不可用，QA 已排除 18086。max-context 131072 → 建议改 32768 重启。
- **Mac Splash 降速 −57%**：q4_worker 417/h(02:11)→178/h(14:11)；prefill 287→110 tok/s、decode 71→37；swap 8.5/9.2GB、memory_pressure warning、Splash RSS 22GB。
- **5090 备份 tar 与训练冲突**（已修，见 §4）：13:26 outputs "file changed as we read it" 失败；重试又在训练写 ckpt 时大概率再失败。
- day_capped：5070a ws duty ~89–92%、QA 端 ~85–90% 已贴/略超 85% 线；已无合法提速空间。Win 机 nvidia-smi 单点采样抖动大（看板 0% ≠ 真空闲）。

## 2. 任务规划
- **GP-rel 路径依赖**：v1 pilot SUCCESS → v2 PARTIAL → v3f NULL → anchor 诊断 NO-GAIN → v3 paraphrase STOP-LOSS（clean185 21.62、SSv2 遗忘 −5.09 FAIL）→ 数据线 GPU 实验关闭。现 UIV-2B LoRA 是**第 5 个 GP-rel 假设**（换底座，值得一搏但必须是最后一砖；prereg 选主 ckpt 用 clean185 5 选 1 有 winner's curse，缺 ui_vision 分层门槛/CI 止损）。
- **体验侧 0 在跑**：多步 52%（OSWorld fix3 1/4 后止损）、流式 60、语音 45 —— 今天没有任何非 GP-rel 的任务在跑；MASTER_PLAN 还是 12-20 版。
- **15:00 Vectide 重置**：NEXT_STEPS 还写「续 relational verify 余 ~550 题」——但 GP-rel 线已关，属沉没成本 → 应取消，5,000 units 投向体验侧（OSWorld/多步或 UIV 错例归因）。
- **UIV ws 评测**：clean185 ws 因 KeyError 没跑成（只 v2-val）；无 prereg 成功线。
- **QA 结果**（14:15 完）：2,961 条 / 5,904 改写：anchor_ok 99.97%、relation_ok 99.03%、no_invent 95.16%、all3_ok **94.22%** → 改写质量不是问题，v3 STOP-LOSS 判词成立。
- 看板 task 文案有陈旧：「转 hidden-state probe」「8 端点全满载」「overall 52 ≠ 任务均值 71.4」。

## 3. 子智能体（launchd / nohup）
| 子智能体 | 通道/模型 | 今日 | 判定 |
|---|---|---|---|
| **autopilot** | token-plan, 30min, 120 turns, 25min 看门狗 | 26 轮：**rc=0 仅 4**；rc=1（撞 120 turns）6；rc=143（看门狗）16 → **84% 非正常结束** | 保留，但**预算要改**：45–60min 间隔 + 40–45min 看门狗 + 160–200 turns；并给一份 state_snapshot 脚本（每轮少 ssh/少 turns） |
| **heartbeat** | token-plan, 60min, 80 turns | 19 轮：rc=0 11（61%，最高）、rc=143 5；~2.67M out tokens | 保留（最可靠补位），但与 autopilot ~85% 重叠 → 降频到 2h 或事件触发（上轮非 rc=0 / 超 40min 没更新才跑）；写 NEXT_STEPS 需与 autopilot 串行/加锁 |
| **rescan** | token-plan, 4h, Workflow 6 scout+综合+对抗 | 7 轮；r14–r19 全 THREAT=0；13:00/13:20 双跑浪费 ~1.2M tokens | **降频到 8h**（或 3/天，周一 arXiv 批窗口加密）+ 修锁；分片复用 lq scout 结果 |
| **promo863** | token-plan, 每小时 | 14 轮全 rc=0，低 token | 用户自己的搞钱工作台，不动 |
| **redteam_critic** | Vectide glm-5.4, 45min | 7 份报告（09:45–13:41），~19.5 万 tokens；2 个建议当天落地（UIV LoRA 等） | **ROI 最高，保留**；迁 launchd + 「NEXT_STEPS 未变则跳过」+ 60–90min |
| **lq-scout-github** | 本地 Qwen4, 25min | 3 轮，~250s/轮 | 保留（省 81% token）；频率可略降 |
| **lq-scout-forum** | 本地 Qwen4, 30min | 4 轮，11–12s/轮 | 保留 |
| **q4_worker** | 本地 Qwen4 (Mac Splash) | 13h+，done 3,358/4000，ok 1,074；**吞吐 −57%**、内存 warning；产物（OS-Atlas 蒸馏 traces）无活跃消费方 | **暂停/收口**：写完或停掉，给 Mac 减压；Splash ctx 384K→64–128K |
| **qwen-dashboard** | 本地 Qwen4, 120s | 10 次调用 9–10 ok，~11s/次 | 保留（用户点名） |
| idlefill (300s) | bash | 今天 13 次 kickstart autopilot，抵消 13:10 降频；guard 会误判 | 改读 dashboard_status.json + ≥20min 最小间隔 |
| fleetcheck (15min) | bash | 没人读的重复探测 | 并入 dash_update 或删 |
| 旧 scout-github/forum plist | — | 已 bootout 但 plist 仍在磁盘 | 删除防误启 |

## 4. 已执行
- 备份 tar 修复：杀旧重试 → `backup_5090_tar2.sh`（14:16:52 起）：outputs 用 `--warning=no-file-changed` + `gzip -t` 校验；训练完（~14:45）后再单独 tar `outputs/uiv-gp-rel-v2-lora`；随后 Tier2。
- （待执行，见建议）UIV LoRA 进度 14:17 STEP 420/1000，0.35s/sample，ETA ~14:45。

## 5. 建议优先级（立即）
1. 15:00 Vectide：取消 relational verify 余 550 题 → 5,000 units 投体验侧 / UIV 错例归因。
2. 写 `MASTER_PLAN_20261221`：以体验终点指标（SS-Pro/SSv2 回归、see→click、多步成功率）设 15:00/18:00/22:00 里程碑；多步/流式/语音各起 1 项。
3. 基建：Basalt 开机自启（schtasks /ru SYSTEM onstart）+ Mac 侧 5min /health 看门狗（重建隧道/重启 serve）；pc6 max-context 131072→32768 重启；删 18087/18091 空挂隧道；ARP 找 pc5/node6。
4. 即取即跑填充队列（任一卡空 ≥3min 自动取：clean185 gate 重标定、SSv2 gate 重扫、QA 续跑、评测脚本）→ 回收 ~5–8 GPU-h/天；修 idlefill guard。
5. autopilot 预算 45–60min + 40–45min 看门狗 + 160–200 turns + state_snapshot；heartbeat 2h/事件化；rescan 8h+修锁；redteam 迁 launchd；删旧 scout plist；q4_worker 收口 + Mac Splash ctx 降。
6. UIV LoRA 定为 GP-rel 最后一砖：主 ckpt 按 v2-val 选 + ui_vision 分层门槛 + CI 止损；STOP 即彻底封线。