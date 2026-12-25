# AGENTS.md — Project S4 入口

总纲见 `PRINCIPLES.md`，策略见 `harness/policy.md`。**只有独立测评 Agent（`inference_verifier`）可以调用评测。**

## 硬边界
1. **禁改不可变目录**：严禁修改 `harness/kernel/`、`bin/`、`tests/`、`harness/state/`；严禁运行 `kernel-seal`（仅人工维护者可用）。
2. **任务解耦**：新任务从 `tasks/_template/` 复制到 `tasks/<task_id>/`，只在 `task.toml` 声明白名单字段，绝不改内核 `config.toml`。共享主机特有的隔离脚本放各自任务的 `verifier/`，不塞入通用模板。
3. **禁自报成绩**：未通过 `./bin/harness-ctl eval` 写入 `harness/state/ledger.jsonl` 的加速比与精度均不作数。
4. **精度红线**：任何导致公开基准精度劣化或数值失真的改动一律无效；统计未决（`inconclusive`）永不自动放行。
5. **先读转向指令**：每轮开始先读 `harness/memory/steering.md`。

## 角色分工与调用边界
- **优化 Agent（主会话）**：
  - 任务开始即委派独立测评 Agent（`inference_verifier`）并复用到结束，交接目标、任务目录、基线配置、硬件/预算与盲测范围，要求其按 `harness/verifier_skill.md` 执行。
  - 提交候选前完成三检：核对 `harness/memory/anti_patterns.md`、本地 AST/单测、冻结交付包并用 `./bin/harness-ctl hash-bundle <dir>` 取摘要；再连同 diff、运行配置、预期收益与风险交给同一测评线程。
  - 验证在途按依赖做 1 项正交预研（最多 1 个预备候选），禁改在测快照、禁占卡、禁直接调用 `harness-ctl eval` 或远端压测；回传后先剪枝失效预研。
- **测评 Agent（`inference_verifier`）**：按 `harness/verifier_skill.md` 独立冻结方案、建双基线、执行 L1/L2/L3、核销设备释放并回传；禁改被测代码或替优化 Agent 选方向。
- **状态查询**：`./bin/harness-ctl status --task <task_id>` ｜ `./bin/harness-ctl guard-check --repo <repo>` ｜ `./bin/harness-ctl slots`
