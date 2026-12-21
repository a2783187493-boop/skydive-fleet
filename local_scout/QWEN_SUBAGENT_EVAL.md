# Qwen4-35B-A3B 替子智能体 — 评测（2026-12-21 13:35 CST, main）

**问题**：claude-ds（阿里 token-plan, deepseek-v4.1-flash-1214）上的子智能体能不能都换成本地 Qwen4-35B-A3B（Basalt 端点 / Mac Splash）？或「最难的不给」？

**方法**：3 个同题单轮探针（脚本 `local_scout/eval_qwen_roles.py`，产物 `local_scout/qwen_role_eval/A_redteam.md|B_heartbeat.md|C_scout.md`）+ 已有评测数字。

| 探针 | 给 Qwen4 的输入（= 原角色真实输入） | Qwen4 结果 | 判定 |
|---|---|---|---|
| **A 红队审查**（同 redteam_critic.py 的 SYS + build_context 46,748 字符 ≈ 27,000 tok） | 跟 glm-5.4 完全同材料 | 2200 tok / 32.4 s / 3,671 字符；4 节结构齐全（方法论漏洞 5 条 / 调度错误 4 条 / 机会 3 条 / 建议 3 条带 SUCCESS+STOP-LOSS）；引用数字大多真实（clean185 n=185、UIV 11.75%、AUC 0.648/0.783、80/272 triage 等，抽查属实） | **可用作免费第二意见**；但编了 2 个不存在的文件名（`fix3 用 qwen4 恢复 1.00`、`gp_rel_v2_val_uiv_single.jsonl`），写错 `GP_REL_V3_PAREREG.md`，2200 tok 截断 |
| **B 心跳决策**（HEARTBEAT_PROMPT 节选 2.2k + NEXT_STEPS 头 16k + 实时状态快照） | 13:30 状态 | 15.0 s / 1,200 tok；**准确指出唯一明显空转的是 lan5070a**（grounder 待命无 eval），列出 5090/v3、Basalt 6 端在跑；给出 NEXT_STEPS 风格新节+建议 | **态势阅读理解合格**；但编了不存在的脚本 `run_gp_rel_clean185.bat`，建议的「UIV base 跑 clean185」可疑；没有工具行动力（只读材料） |
| **C scout 选址**（arXiv cs.CV 最新 24 篇标题+摘要） | 同 lq_forum scout 素材 | 3.0 s / 97 tok；picks=[]，THREAT=0，理由「24 篇均不涉 GUI grounding/computer-use/屏幕定位」（人工核对：确实都是 3D 重建/CT/超分/视频生成等，仅 VistaQA zero-shot grounding 沾边） | **无相关时不瞎选**（关键词基线同批误报 11/24）；但召回要求高时会漏边缘篇 |

**已有旁证**
- README→一句话中文摘要：9/12 直接可用（可用）。
- `eval_relevance.py`（看元数据判「哪个 repo 值得深读」）：**AUC 0.648 vs 关键词基线 0.783**（n=94）→ 弱，不能单独选址。
- INBOX triage（272 条批次）：**仅 80 条有分**（解析成功率 ~29%），top 分 9/8/8/8 内容对路。
- Basalt 支持 OpenAI `tools`/`tool_calls`（已实测返回 tool_calls）→ 理论上可自己搭 tool-loop harness，但无现成 claude-code 级 harness。

**结论 / 建议（混合，不是全换）**
1. **已换（继续）**：github/forum scout（原 ~104 session/天，token-plan 最大头）✅；GP-rel 改写生成、q4_worker、aether 探针等本地 Qwen4 任务。
2. **可换**：heartbeat → 可做「heartbeat-lite」= 脚本自动收集状态（fleet sweep / 日志 / launchctl）+ Qwen4 写快报/NEXT_STEPS 节，省 ~24 session/天；代价是失去多步 tool 行动力（autopilot 30 min 一轮已覆盖动作）。
3. **不换（最难，留 token-plan）**：**autopilot**（30 min 一轮最长 120 turns，要 ssh/改 launchd/起停任务/写 VERDICT/算 bootstrap，Qwen4 长链路可靠性不够，错了代价大）；**rescan R19**（6 scout 一手 curl 实时抓取 177KB + 综合 + 对抗审稿，本地 Qwen4 无 web 工具、lq scout 覆盖不了榜单/中文源/ModelScope 的广度）。可考虑降频。
4. **不动**：promo863（用户自己的搞钱工作台）；redteam（Vectide glm-5.4 免费额度，Qwen4 可当第二意见）。
- token-plan 现约 102 session/天（autopilot 48 + heartbeat 24 + rescan 6 + promo863 24；已从 ~230 砍 56%）。若 heartbeat→Qwen4-lite：~78/天。