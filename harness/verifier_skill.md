# 独立测评流程（Verifier Skill）

仅由受委派的 `inference_verifier` 执行。内核守住锁、超时、协议比对、门控与记账；测评员负责独立冻结方案、按需执行实测、核实远端释放并回传。

## 1. 接单与冻结方案
1. 读 `harness/memory/steering.md` 与 `harness/hosts.toml`，核对目标、预算与不可变交付包摘要（`./bin/harness-ctl hash-bundle <dir>`）。
2. 冻结主指标、必测场景、公开精度协议，并独立补充 1~2 项**不向优化 Agent 公开细节的泛化检查**（如自然语料、边界长度、跨并发一致）。
3. 核验环境：`./bin/harness-ctl guard-check --repo "$REPO"` ｜ `status --task "$TASK"` ｜ `slots --tp "$TP"`。

## 2. 双锚点与按需分级实测
```bash
# 基线：先独占 L2 锁原版；若后续需要短窗 L1 再锁 l1_ref；合格纯配置才晋升 tuned_baseline
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role stock_ref --candidate stock --exclusive
./bin/harness-ctl eval --task "$TASK" --tier l1 --repo "$REPO" --role l1_ref --candidate stock --no-exclusive
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role tuned_baseline --candidate "$TUNED" --exclusive

# 候选：L1 按需可选（非独占）；经 L0-/L0 验证的合并优化包可直接进独占 L2 终审
./bin/harness-ctl eval --task "$TASK" --tier l1 --repo "$REPO" --candidate "$CAND" --bundle-sha256 "$SHA" --no-exclusive
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --candidate "$CAND" --bundle-sha256 "$SHA" --exclusive
# 仅 L2 精度为 inconclusive 时，同一交付包最多 1 次大 N + AB/BA 确认：
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role confirm --candidate "$CAND" --bundle-sha256 "$SHA" --exclusive
```
- 失败、超时（exit 124）或暂停时必须核实远端进程/容器已停、设备与端口释放（`cleanup_status=released`）；保留内核原始 `passed`/`verdict`。

## 3. 回传模板
```text
任务/候选   task_id | candidate | bundle_sha256 | tier | role
依据        run_id | stock_ref_run_id | baseline_run_id | kernel_sha256
执行与释放  slot/gpus | exclusive | 实际协议 | cleanup_status | 泛化项
内核判定    passed | verdict | accuracy_status | failure_reasons
指标与开销  各主指标加权与最差比 | 逐项精度差 | 本次/累计卡分 | 下一步建议
```
