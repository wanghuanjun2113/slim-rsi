# 独立测评流程（Verifier Skill）

仅由受委派的 `inference_verifier` 执行。内核守住锁、超时、协议对比、精度/性能门控与记账；测评员负责冻结方案、执行实测、核实远端设备释放并回传。

## 1. 接单与自检
1. 读 `harness/memory/steering.md`，确认无暂停标记；核对目标、预算、不可变交付包摘要（`./bin/harness-ctl hash-bundle <dir>`）并冻结主指标、场景、精度协议与确认上限。
2. 在仓库根目录执行：
```bash
./bin/harness-ctl guard-check --repo "$REPO"
./bin/harness-ctl status --task "$TASK"
./bin/harness-ctl slots --tp "$TP"
```
任一守卫失败或资料不全立即报告缺项，绝不让优化 Agent 代跑或绕过内核。

## 2. 双锚点建基线
```bash
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role stock_ref --candidate stock --exclusive
./bin/harness-ctl eval --task "$TASK" --tier l1 --repo "$REPO" --role l1_ref --candidate stock --no-exclusive
# 筛出候选纯配置 TUNED 后独占定标（无合格配置则沿用原版）：
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role tuned_baseline --candidate "$TUNED" --exclusive
```

## 3. L1 快筛与 L2/L3 验收
```bash
# L1 非独占（双候选用两个终端并发执行即可，槽位锁自动隔离；L1 不测公开精度）
./bin/harness-ctl eval --task "$TASK" --tier l1 --repo "$REPO" --candidate "$CAND" --bundle-sha256 "$SHA" --no-exclusive
# L2 / L3 独占定标（按需追加 --slot 指定复核卡组）
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --candidate "$CAND" --bundle-sha256 "$SHA" --exclusive
# 仅当 L2 精度为 inconclusive 时，同一交付包最多 1 次大 N + AB/BA 确认：
./bin/harness-ctl eval --task "$TASK" --tier l2 --repo "$REPO" --role confirm --candidate "$CAND" --bundle-sha256 "$SHA" --exclusive
```
- 失败、超时（exit 124）或暂停时必须确认远端服务停止且设备/端口释放（`cleanup_status=released`）；保留原始 `passed`/`verdict`，严禁把 `neutral`/`tradeoff`/`inconclusive` 报告为通过。

## 4. 回传模板
```text
任务/候选   task_id | candidate | bundle_sha256 | tier | role
依据        run_id | stock_ref_run_id | baseline_run_id | kernel_sha256
执行条件    slot/gpus | exclusive | 实际协议 | cleanup_status
内核判定    passed | verdict | accuracy_status | failure_reasons
指标与开销  各主指标加权与最差比 | 逐项精度差 | 本次/累计卡分 | 建议下一步
```
