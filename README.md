# slim-rsi

面向大模型推理开发与性能优化的**极简自改进 Agent Harness（Recursive Self-Improvement）**。

设计目标：**少规则、强隔离、快迭代、可进化**——把大部分算力与时间留给真正的模型优化，避免 Harness 自身膨胀反噬迭代效率。

---

## 核心理念

1. **极简优先**：每一份复杂度都必须用可验证收益买单，否则做减法。
2. **裁判独立**：优化 Agent 与正式验收测试 Agent 彻底隔离；优化者无权改评测标准、碰盲测集或自报正式成绩。
3. **实证底线**：同条件可复现的实测是唯一标准，任何性能提升不得以劣化精度为代价（探索期允许显式挂“精度债”探上限，终审期必须清零）。
4. **第一性原理**：先建强基线、先做 Profiling 拆清真实暴露瓶颈，敢于破除既有代码与历史经验束缚、树式探索跳出局部最优。
5. **内外双循环自改进**：内循环优化推理代码，外循环通过原始轨迹复盘持续精简并演进 Harness 本身。

---

## 工作机制

```text
内循环（模型推理优化）
  优化 Agent (AGENTS.md) ──▶ Profiling / 结构改造 / 快速自验 / 异步并行探索
         │                                                      ▲
         ▼ 合并正交有效改动，委派 L2/L3 正式验收                  │ result.json + report.md
  测试子 Agent (verifier/AGENTS.md) ──▶ 独占整机 · 标准化评测 · 冻结口径 · 私有盲测

外循环（Harness 自改进 RSI）
  tasks/*/README.md（过程观测 + 原始轨迹指针）
         │ 每 2~3 个任务，根目录新开干净会话触发 meta-review
         ▼
  .agents/skills/meta-review/SKILL.md ──▶ 回验上轮改动 → 查原始轨迹 → 四分流归因 → 减法演进 (meta: commit / git revert)
```

- **两层测试分工**：优化 Agent 自主做日常快速自验（可只读 `datasets/` 与 `verifier/scripts/`）；独立测试子 Agent 在 `verifier/` 目录执行 `L2`（短时全面）/ `L3`（长时全量）正式验收，统一通过 `verifier/scripts/run_eval.py` 输出标准化 `result.json` 与 `report.md`，首次 `L2` 自动冻结同任务口径 `eval_spec.json`，并独立执行私有盲测。
- **两级知识记忆**：
  - **一级精简记忆（`memory/MEMORY.md`）**：只记实测中**出乎意料且带来重大收益或重大失误**的高价值抽象洞察，一句话一条、带前提、宁缺毋滥。
  - **二级任务档案（`tasks/`）**：详细过程、对比数据与 Profiling 摘要留在各任务 `README.md`，平时不加载，按需搜索。

---

## 目录结构

```text
slim-rsi/
├── AGENTS.md                        # 优化 Agent 主入口（5 章核心规则与协作策略）
├── hosts.toml                       # 远端服务器与 NPU 硬件资源清单
├── memory/
│   └── MEMORY.md                    # 一级精简记忆（高意外、高影响洞察）
├── datasets/                        # 公开标准题库（本机缓存，.jsonl 忽略不入库）
├── tasks/
│   └── _template/README.md          # 任务主文档模板（需求、基线、优化记录、过程观测）
├── verifier/
│   ├── AGENTS.md                    # 独立测试子 Agent 指令（自包含、对基线/候选无偏）
│   ├── datasets/                    # 私有盲测题库（优化 Agent 禁入）
│   └── scripts/                     # 零依赖评测工具链（run_eval / bench_http / eval_acc / judge_eval）
└── .agents/skills/
    └── meta-review/SKILL.md         # 项目级元复盘 Skill（驱动 Harness 自改进）
```

---

## 快速使用

1. **启动优化任务**：在仓库根目录开启 Agent 会话，给出模型、硬件与优化目标。Agent 会按 [AGENTS.md](AGENTS.md) 复制 [tasks/_template/README.md](tasks/_template/README.md) 建立 `tasks/YYYYMMDD_NN_<简名>/`，建强基线、做 Profiling 归因并迭代优化。
2. **正式验收**：合并多个正交有效改动后，由优化 Agent 在 `verifier/` 目录派生独立测试子 Agent 执行 `L2`/`L3` 验收（遵循 [verifier/AGENTS.md](verifier/AGENTS.md)）。
3. **Harness 自改进复盘**：每完成 2~3 个任务（或遇到严重卡顿），在仓库根目录**新开一个干净会话**，触发项目级 `meta-review` Skill（如直接说“做一次元复盘”），基于任务记录与原始会话轨迹产出最小改动提案，人工确认后以 `meta:` 提交并在后续任务中回验淘汰。
