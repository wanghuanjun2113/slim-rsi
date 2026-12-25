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

![slim-rsi Dual-Loop Architecture](docs/architecture.png)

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

### 1. 启动优化任务（仓库根目录新开主会话）

在仓库根目录启动 Agent，按 [AGENTS.md](AGENTS.md) 复制模板建任务目录、建强基线、做 Profiling 并迭代优化。可直接参考下面的结构化提示词：

```text
请按 AGENTS.md 启动一个新的推理性能优化任务：

【配置信息】
- 服务器：使用 hosts.toml 中的 41_20003（Ascend 310P3，取 4 张空闲卡，按 NUMA 绑核）
- 推理框架：vLLM / vllm-ascend（使用该主机默认镜像），并行策略 TP=4

【模型信息】
- 模型：Qwen3.8-27B（路径：/home/models/Qwen3.8-27B，按实际权重路径替换）
- 精度/模式：非思考模式（关闭 thinking），纯文本推理

【优化目标】
- 面向通用推理场景（重点关注 8K+1K 中并发与 32K+1K 低并发），显著降低 TTFT 与 TPOT，提升综合吞吐。

【约束条件】
- 先对原版做合理配置调优并经正式 L2 验收建立强基线，再开始代码级优化；
- 最终交付须保持输出正确性与公开/盲测精度不劣化（探索期可暂挂精度债，终审前必须清零）；
- 补丁与交付物收口在当前任务 candidates/ 下，不修改主机公共目录与题库。
```

### 2. 委派独立正式验收（在 `verifier/` 目录派生测试子 Agent）

优化 Agent 合并多个正交有效改动后，在 `verifier/` 目录派生独立测试子 Agent（遵循 [verifier/AGENTS.md](verifier/AGENTS.md)）。交接提示词示例（对子 Agent 保持客观透明，只传约束与风险面、不干涉选集与盲测）：

```text
请严格按当前目录 AGENTS.md 执行一次独立正式验收任务：

- 验收等级：L2（--tier l2，独占整机）
- 硬件与环境：../hosts.toml 中的 41_20003（空闲 4 卡，TP=4），镜像与启动参数见待测目录配置
- 待测目录：../tasks/20261225_01_qwen38/candidates/03_merged_opt/
- 口径文件：../tasks/20261225_01_qwen38/eval_spec.json（首次自动冻结，后续复用）
- 参照结果：../tasks/20261225_01_qwen38/baseline/result.json（用于客观对比统计；若无参照则省略）
- 原始任务约束：非思考模式纯文本推理，重点覆盖 8K+1K 与 32K+1K 通用场景
- 改动风险面（仅作加测参考，只增不减）：修改了预填充 Host 调度与 KV Cache 内存布局，请关注长上下文与高并发一致性
- 输出目录：../tasks/20261225_01_qwen38/candidates/03_merged_opt/eval_l2/（完成后核实卡与端口释放）
```

> 注：若需做最终上线前的长稳与全量精度复核，只需将验收等级改为 `L3（--tier l3）`。

### 3. 启动 Harness 自改进复盘（仓库根目录新开干净会话）

每完成 2~3 个任务（或单次任务出现明显效率瓶颈），在仓库根目录**新开一个干净会话**触发项目级 `meta-review` Skill（[.agents/skills/meta-review/SKILL.md](.agents/skills/meta-review/SKILL.md)）：

```text
请使用 meta-review skill 对最近已完成的任务做一次元复盘：
1. 先检查上一轮 meta: 提交在近期任务中是否真正起效（无效请提议 git revert）；
2. 结合 tasks/ 下最近 2~3 个任务的 README.md 过程观测与原始会话轨迹，定位主要耗时浪费与流程摩擦；
3. 按四分流归因与减法原则给出 1~3 个最小高杠杆改进提案，先输出报告和改动思路，等我确认后再修改文件。
```
