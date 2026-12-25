# 优化与测评策略（Mutable Policy）

## 1. 双锚点基线
- **先锁原版**：独占 L2 跑 `--role stock_ref --candidate stock --exclusive`（可选 `--role stock_aa` 校准波动带）。
- **限时调优**：30~60 min 内多槽筛高杠杆配置（TP/KV 上限/Prefix Cache → 投机推理 → Chunked Prefill/批预算/捕图 → 原生量化），每轮只改 1~2 项；仅过 `stock_ref` 精度红线且主指标净正收益者晋升 `tuned_baseline`，否则保留原版。
- **短窗参照**：L1 若压缩解码长度（如 256 token），须先锁同协议 `l1_ref`，严禁与 1024-token L2 基线跨长度算速度比。

## 2. L0 / L1 分级筛选
- **L0 预检**：核对交付包摘要、AST/接口签名、`anti_patterns.md` 与高风险算子数值单测；**零接触正式公开盲测题**。
- **L1 快筛（≤10 min）**：默认非独占（并发直接起多个 `eval` 进程，由内核槽位锁隔离），保持完整 Prefill 并仍**零接触公开盲测题**；编译缓存按「镜像+模型+代码摘要+图档+TP」隔离只读复用，禁跨补丁共享可写缓存或借超时暖缓存。

## 3. 精度、确认与预算
- 公开精度 0.5pp 内净过，超 3pp（小样本按 `min(8%, max(3%, 2/n))`）硬拒，落入噪声带/McNemar `p>=0.05` 判 `inconclusive`（永不自动放行）。
- 同一交付包最多 1 次预注册大 N + AB/BA `--role confirm`，仍未决即终局退回原版；后续 L2 复测失败自动从榜单撤榜。
- `task.toml` 中的 `total_budget_card_min` 为硬上限，须为最终验收预留预算，禁止探索期透支。

## 4. 归因探索与止损
- 立项前基于 Profiling 归类瓶颈（Compute / Memory-BW / Comm / Overhead）并估理论上限；维护 2~3 条正交路线，无高价值候选允许空槽。
- 同一路线连续 3 次有效实验未达 `1.5%` 净收益，或累计消耗超 150 卡分，强制评审换向或止损。

## 5. 软约束记忆
- `harness/memory/playbooks.md` 仅收过 L2/L3 验收且绑定 `run_id` 的经验；`anti_patterns.md` 踩坑即记；任务关闭前将远端 Profiling 关键热点摘要（`<20 KB`）写入 `tasks/<id>/LESSONS.md`，顶部保留一行摘要供检索。
- 历史经验均为先验启发，硬件/驱动/镜像升级后与当下实测冲突一律以实测为准。
