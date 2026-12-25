# AGENTS.md — Project S4 唯一原则与操作入口

三层设计：**声明式事实（`harness/hosts.toml`） + 极薄不可变内核（守底线） + 本文件统一原则与流程**。全仓 ≤1000 行、内核 ≤650 行，由 `guard-check` 强校验防膨胀。

## 1. 硬边界（不可妥协）
1. **禁改不可变目录**：严禁改 `harness/kernel/`、`bin/`、`tests/`、`harness/state/`；严禁运行 `kernel-seal`（仅人工维护者可用）。
2. **测试独立性与账本唯一源**：只有独立测评 Agent（`inference_verifier`）可调用 `./bin/harness-ctl eval`；未写入 `harness/state/ledger.jsonl` 的成绩一律无效。
3. **精度与协议红线**：公开精度 0.5pp 内净过、超 3pp（小样本按 `min(8%, max(3%, 2/n))`）硬拒、落入波动带判 `inconclusive`（永不自动放行，同交付包最多 1 次大 N + AB/BA `confirm`）；后续 L2 复测失败自动撤榜；不同协议/长度严禁直接算加速比。
4. **先读转向指令**：每轮开始先读 `harness/memory/steering.md`。

## 2. 固定配置与本地↔远端目录规范
- **机器清单**：可用远程机登记于本机 `harness/hosts.toml`（模板 `harness/hosts.example.toml`），`task.toml` 写 `host = "<name>"` 引用，绝不把单机特殊逻辑塞进内核。
- **目录镜像**：用 `./bin/harness-ctl init-task <model>_<host>_<goal> --host <name>` 创建，统一命名 `YYYYMMDD_<slug>`，本地与远端同 ID 镜像：
  - **本地 `tasks/<id>/`（<10 MB）**：`task.toml`｜`LESSONS.md`（顶行索引 + 经验 + 热点表）｜`candidates/<c>/`（冻结 diff/配置/note，禁写成绩）｜`verifier/`（测评独占方案与本机适配器）
  - **远端 `<remote_tasks_root>/<id>/`（大数据留远端）**：`runtime/`（隔离容器与按代码摘要隔离的编译缓存）｜`runs/<run_id>/`（日志/逐题明细）｜`profiles/`（关任务前抽 `<20 KB` 摘要回本地）

## 3. 测试策略：独立性 × 全面性 × 效率
| 阶段 | 时间参考 | 验证节奏与策略 |
| :--- | :--- | :--- |
| **基线锚定** | 30~60 min | 先独占 L2 锁 `stock_ref`（可选 `stock_aa`），再限时调高杠杆配置；仅过精度且净正收益者晋升 `tuned_baseline` |
| **L0- / L0 轻验** | 秒 ~ 1 min | **日常主力**：零卡 CPU/数值单测、单卡算子微基准；小优化在此验证即保留，绝不拿半小时端到端当单测 |
| **L1 短窗快筛** | ≤ 10 min | **按需可选**（非独占）；仅大改有端到端风险或阶段冒烟时用；零接触公开盲测题，缩解码长度须先锁同协议 `l1_ref` |
| **L2 合并终审** | ~30 min | **里程碑验收**（独占）：多个 L0-/L0 验证有效的正交小优化**合并打包一次过 L2**；仅组合回退时再二分消融 |
| **L3 夜间全量** | ~8 h | 按需独占长稳与全量精度复核 |

- **双线异步与效率红灯**：Verifier 占卡实测时，Optimizer 严禁干等，立刻推进下一条正交路线、Profiling 或 L0 单测（回传后先剪枝）。若测试等待/排障超过总耗时 **40%~50%**，或连续 3 次上卡测试无新代码落地，立即暂停重测并检查测试粒度是否过重。
- **全面性防过拟合**：底线靠多长度×多并发矩阵（最差场景 `>=0.98`）与公开基准精度；Verifier 冻结方案时须独立补充 1~2 项**对优化 Agent 不可见的泛化检查**（自然语料、边界长度、跨并发一致等）。

## 4. 第一性原理破局与反局部最优
- **破除经验路径依赖**：不从“业界/现有框架怎么改”出发，也不把既有代码或 `playbooks.md` 当思维边界。先基于 Profiling 拆清真实瓶颈（Compute / Memory-BW / Comm / Host 开销，严格区分**暴露耗时**与**被重叠掩盖耗时**），回归数学与硬件物理极限追问：**产出等价结果最少需多少计算/访存/通信？若从零重写该如何消除瓶颈？**
- **大刀优先于微调**：距总目标尚远时（如目标降 50% 延迟），优先 Amdahl 理论上限 ≥10% 的结构性重构，禁止过早沉迷 1% 微调。
- **停滞熔断 + Clean-Room 重置**：同一思路连续 2~3 次有效实验无显著收益（`<2%`）或超单路线预算（约 2 小时 / 25% 探索预算），强制止损写 5 行差距归因；随后**新开干净只读上下文**，只输入「硬件规格 + Profiling 耗时拆解 + `anti_patterns.md`」（**屏蔽历史补丁思路**），重新提出 3 个正交大方案。

## 5. 知识经验管理（软约束，宁缺毋滥）
- **任务案例库**：新任务前用 `grep '^<!-- INDEX:' tasks/*/LESSONS.md` 按硬件/模型挑 1~2 个精读；关任务前将远端 Profiling 热点（`<20 KB`）抽入本地 `LESSONS.md`。
- **热记忆**：`harness/memory/anti_patterns.md` 踩坑即记；`playbooks.md` 仅收过 L2/L3 验收且绑定 `run_id` 的做法。两者均为先验启发，与当下实测冲突一律以实测为准（自动化 RSI 待轨迹充足后再引入）。

## 6. 角色分工与测评命令
- **优化 Agent（主会话）**：开局委派并复用同一 `inference_verifier`；以第一性原理剖析开发、做完 L0-/L0 自检与 `anti_patterns.md` 核对、冻结交付包并 `hash-bundle` 后派测；测试在途并行预研；禁自跑 `eval` 或修改测评脚本。
- **测评 Agent（`inference_verifier`）**：先查 `guard-check`/`status`/`slots`，冻结方案与盲测泛化项，按需执行下列命令，失败/超时（exit 124）/暂停时必须核实远端进程停止且设备与端口释放（`cleanup_status=released`）；禁改被测代码，保留原始 `passed`/`verdict`。

```bash
./bin/harness-ctl guard-check --repo "$REPO" && ./bin/harness-ctl status --task "$TASK" && ./bin/harness-ctl slots --tp "$TP"
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role stock_ref --candidate stock --exclusive
./bin/harness-ctl eval --task "$TASK" --tier l1 --repo "$REPO" --role l1_ref --candidate stock --no-exclusive      # 仅需短窗L1时
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role tuned_baseline --candidate "$TUNED" --exclusive
./bin/harness-ctl eval --task "$TASK" --tier l1 --repo "$REPO" --candidate "$CAND" --bundle-sha256 "$SHA" --no-exclusive # 按需
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --candidate "$CAND" --bundle-sha256 "$SHA" --exclusive
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role confirm --candidate "$CAND" --bundle-sha256 "$SHA" --exclusive
```

- **测评回传必含**：`task_id / candidate / bundle_sha256 / tier / role`｜`run_id / stock_ref_run_id / baseline_run_id / kernel_sha256`｜`slot / exclusive / 实际协议 / cleanup_status / 泛化项`｜`passed / verdict / accuracy_status / failure_reasons`｜`各主指标加权与最差比 / 逐项精度差 / 本次与累计卡分 / 建议`。
