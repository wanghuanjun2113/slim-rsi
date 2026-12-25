---
name: meta-review
description: >-
  Review completed optimization tasks in this project, inspect task records and
  raw session transcripts to diagnose process or harness bottlenecks, verify
  previous meta-changes, and propose minimal self-improvements to AGENTS.md,
  verifier/, or memory/MEMORY.md. Use when the user asks to run a retrospective,
  meta-review, or optimize the harness itself.
---

# 元复盘与 Harness 自改进（Meta-Review）

> 当前为**只读诊断与提案模式**（应在项目根目录新开的干净会话中执行）：不启动具体模型优化或占卡评测，**未经用户确认不直接改文件或提交**；复盘全程**严禁读取 `verifier/datasets/` 盲测样本原文**。

## 执行步骤

1. **回验上轮元改动**
   - 运行 `git log --grep='^meta:' -n 5 --stat`，检查上一轮 Harness 改动在后续任务中是否真正消除了目标痛点。
   - 若无明显收益或增加了流程负担，优先提议 `git revert`。

2. **核查原始现场（Meta-Harness 范式）**
   - 读取最近 2~3 个任务的 `tasks/<task_id>/README.md`（重点看耗时拆解、最大摩擦与优化记录）。
   - 顺着其中的**轨迹指针**（或对应原始 `.jsonl` 会话日志）用 `grep`/抽读核实真实卡点：时间浪费在哪、是否陷入单链死磕/局部最优、主测交接与环境返工、规则被无视或引起僵化。

3. **四分流归因（只改对的地方）**
   - **重复工具/环境摩擦** → 优先改 `verifier/scripts/`（确定性问题交给脚本，不塞文档）。
   - **共性流程/策略缺陷**（≥2 个任务反复出现，或单次严重阻断）→ 精炼改 `AGENTS.md` 或 `verifier/AGENTS.md`。
   - **高意外领域认知**（出乎意料且带来重大收益/失误）→ 增量更新 1 句到 `memory/MEMORY.md`。
   - **单次偶发噪音** → 明确标注“不改 Harness”（防过拟合）。

4. **按铁律输出精简提案**
   - 每次复盘最多提 **1~3 个最高杠杆改动**。
   - **减法审查**：每提议新增一条文档条款，必须检查能否删除或合并旧条款，防止文档单调膨胀。
   - **红线锁死**：严禁放宽“裁判独立 / 盲测边界 / 精度底线”。
   - 输出简明提案：**① 上轮元改动回验 → ② 本轮核心痛点与实证位置 → ③ 最小改动建议与预期改善**。获用户确认后再落地，并以 `meta: <简述>` 单独提交（commit 说明痛点与预期效果，供下次复盘回验）。
