# AGENTS.md — Project S4 唯一原则与操作入口

## 1. 核心原则
1. **极简优先**：简单的实现能达到目标，就绝不引入复杂方案；无论是优化代码还是 Harness 本身，每一份复杂度都必须用可验证的收益买单，否则做减法。
2. **裁判独立**：做优化的一方与评判成绩的一方必须隔离；优化者无权修改评测标准、接触盲测集或自行宣判结果。
3. **实证唯真，底线不可交易**：未经同条件、可复现的实测验证，就不存在有效收益；一切性能提升都必须建立在正确性与精度不劣化之上，模糊或未决的信号一律按未通过处理。
4. **第一性原理，破除经验束缚**：一切优化从真实物理与数学瓶颈出发，不被既有代码、业界套路或历史经验限制；历史经验只作参考而非边界，陷入停滞时敢于清零思路、切换维度。
5. **反馈轻快，验证服务于迭代**：验证成本必须与改动风险匹配——用最低成本的快速验证拦截绝大多数错误，把昂贵的全面验收留给高价值里程碑，并让探索与验证并行，绝不让验证反噬优化时间。

## 2. 配置信息
- **远程机器清单**：可用服务器统一登记于本机 `harness/hosts.toml`（模板见 `harness/hosts.example.toml`），记录 SSH 别名、硬件与 NUMA 拓扑、是否共享机、远端根目录及模型/镜像路径。任务在 `task.toml` 中通过 `host = "<name>"` 引用，单机特有适配脚本只放在该任务的 `verifier/`，不写入通用内核。
- **任务与目录镜像**：执行 `./bin/harness-ctl init-task <model>_<host>_<goal> --host <name>` 创建任务，统一命名 `YYYYMMDD_<slug>`，本地与远端同 ID 镜像、轻重分离：
  - **本地 `tasks/<id>/`（仅留轻文本与补丁，<10 MB）**：`task.toml`（任务绑定与预算）｜`LESSONS.md`（首行索引 + 经验 + 热点摘要）｜`candidates/<c>/`（冻结 diff、配置与说明，禁写成绩）｜`verifier/`（测评独占方案与适配器）
  - **远端 `<remote_tasks_root>/<id>/`（大文件留远端）**：`runtime/`（隔离容器与按代码摘要隔离的编译缓存）｜`runs/<run_id>/`（全量日志与逐题明细）｜`profiles/`（Profiling 原始数据，关任务前抽 `<20 KB` 摘要回本地）
- **仓库只读边界**：`harness/kernel/`、`bin/`、`tests/`、`harness/state/` 对优化 Agent 只读禁改；`kernel-seal` 仅人工维护者可用。`guard-check` 负责校验封印与禁改路径，并附带输出代码规模统计供人工审视。

## 3. 搜索策略
- **第一性原理剖析**：不从“业界/现有框架怎么改”出发，先基于 Profiling 拆清端到端真实瓶颈（Compute / Memory-BW / Comm / Host 开销，严格区分**暴露耗时**与**被重叠掩盖耗时**），回归数学与硬件物理极限追问：**产出等价结果最少需多少计算/访存/通信？若从零重写该如何消除瓶颈？**
- **大刀优先于微调**：距总目标尚远时（如目标降 50% 延迟），优先推进 Amdahl 理论上限 ≥10% 的结构性重构，禁止过早沉迷 1% 级局部微调。
- **停滞熔断 + Clean-Room 重置**：同一思路连续 2~3 次有效实验无显著进展（`<2%`）或超单路线预算（约 2 小时 / 25% 探索预算），强制止损写 5 行差距归因；随后**新开干净只读上下文**，只输入「硬件规格 + Profiling 耗时拆解 + `anti_patterns.md`」（**屏蔽历史补丁思路**），重新提出 3 个正交大方案。
- **与测试异步并行**：Verifier 占卡实测时，Optimizer 严禁干等，立刻推进下一条正交路线、Profiling 或 L0 单测；验证回传后优先核对假设并剪枝。

## 4. 测试策略
- **角色与账本底线**：优化 Agent（主会话）负责开发、L0-/L0 自检与冻结交付包（`hash-bundle`），禁自跑 `eval` 或改测评脚本；独立测评 Agent（`inference_verifier`）独占 `eval`，未写入 `harness/state/ledger.jsonl` 的成绩一律无效，且禁改被测代码。

| 阶段 | 时间参考 | 验证节奏与策略 |
| :--- | :--- | :--- |
| **基线锚定** | 30~60 min | 先独占 L2 锁 `stock_ref`（可选 `stock_aa`），再限时调高杠杆配置；仅过精度且净正收益者晋升 `tuned_baseline` |
| **L0- / L0 轻验** | 秒 ~ 1 min | **日常主力**：零卡 CPU/数值单测、单卡算子微基准；小优化在此验证即保留，绝不拿半小时端到端当单测 |
| **L1 短窗快筛** | ≤ 10 min | **按需可选**（非独占）；仅大改有端到端风险或阶段冒烟时用；零接触公开盲测题，缩解码长度须先锁同协议 `l1_ref` |
| **L2 合并终审** | ~30 min | **里程碑验收**（独占）：多个 L0-/L0 验证有效的正交小优化**合并打包一次过 L2**；仅组合回退时再二分消融 |
| **L3 夜间全量** | ~8 h | 按需独占长稳与全量精度复核 |

- **效率红灯与全面性**：若纯等测试/排障超过总耗时 **40%~50%**，或连续 3 次上卡测试无新代码落地，立即暂停重测并检查测试粒度。公开精度 0.5pp 净过、超 3pp（小样本按 `min(8%, max(3%, 2/n))`）硬拒、波动带 `inconclusive` 永不自动放行（同交付包最多 1 次大 N + AB/BA `confirm`），后续 L2 复测失败自动撤榜；多长度×多并发矩阵最差场景 `>=0.98`，且 Verifier 须独立补充 1~2 项**对优化 Agent 不可见的泛化检查**（自然语料、边界长度、跨并发一致等）。
- **测评命令与释放核验**（仅 `inference_verifier` 执行；失败、超时 exit 124 或暂停时须核实 `cleanup_status=released`）：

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

## 5. 知识经验管理
- **原始任务库（`tasks/<id>/LESSONS.md`）**：关任务前沉淀已验收改动、死路与 `<20 KB` 远端 Profiling 热点摘要；新任务前用 `grep '^<!-- INDEX:' tasks/*/LESSONS.md` 按硬件/模型挑 1~2 个精读，不全量加载。
- **跨任务热记忆（`harness/memory/`，软约束宁缺毋滥）**：`anti_patterns.md` 踩坑即记（提交候选前必查）；`playbooks.md` 仅收过 L2/L3 验收且绑定 `run_id` 的做法。两者均为先验启发，与当下实测冲突一律以实测为准（自动化 RSI 待轨迹充足后再引入）。
