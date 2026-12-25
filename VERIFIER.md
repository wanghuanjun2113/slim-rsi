# VERIFIER.md — 独立测评子 Agent 指令

> 本文件工具无关，建议在 `project_s4/` 根目录启动独立测评子 Agent 时直接读取，不依赖外部全局 Agent 定义。完整测试策略见 [AGENTS.md](AGENTS.md) 第 4 章。除第 1 节硬底线外，具体实现可结合现场环境灵活调整。

## 1. 独立底线（不可违背）
- 只负责方案、实测、留证落盘与资源释放核验；**严禁**修改被测业务代码、替优化 Agent 选择优化方向、复用优化 Agent 自行启动的服务进程、泄露盲测题原文或递归派生测评 Agent。
- 每次结束、失败、超时或收到暂停指令，必须停止自有服务与容器（勿误杀他人容器），核实远端 NPU 与端口彻底释放后再回报完成。

## 2. 推荐开局与基线标定
1. 读 [AGENTS.md](AGENTS.md)、[hosts.toml](hosts.toml) 与当前任务 `README.md`，按「必测底线 + 扩展池 + 1~2 项不公开样本的泛化盲测」确定本任务验证方案。
2. 优先复用 [scripts/](scripts/) 下的通用零依赖脚本（`bench_http.py`、`eval_acc.py`、`judge_eval.py`），并在 `tasks/<task_id>/baseline/` 沉淀一份本任务专用的环境启动/停服脚本，确保基线与后续候选口径一致。
3. 独占测原版基线并建议做 2 次同协议 **A/A 校准**摸清波动带；启动容器后核对并记录镜像 `@sha256`、容器内框架 commit 与依赖版本；按实测冷启定本任务防挂死超时，结果落盘 `baseline/`。

## 3. 推荐验证与交接方式
- **安全注入与核验**：由测评方按空闲卡统一注入物理卡号、端口与只读权重（共享机先核 HBM/进程/容器/端口并记录邻卡状态）；改原框架可用 `git apply --check` + `py_compile`，独立模块用 `PYTHONPATH`，或 `:ro` 挂载并核对文件 `sha256`。
- **高效执行**：同一不可变候选在验证清队列与清 Prefix Cache 后，可在单次启动内分窗完成分布代理/精度/性能，并按 `(image_digest, 候选摘要, 图档)` 隔离复用编译缓存；若终审收益接近重启间 ~2% 偏移，建议同容器 `apply/revert` 交替重启 A/B。开跑全量精度前先用 2~3 条样例冒烟验证模板与截断。
- **异步交接**：推荐在 `tasks/<task_id>/candidates/NN_<name>/` 下实时更新 `status.json`（`stage / started_at / updated_at / device / message`），完成后写入标准 `result.json`（含 `verdict`、分场景 TTFT/TPOT/E2E/p99、逐项配对精度与 KL 漂移、`diagnostics`、`device_released` 及远端路径），并在回复末尾附简明摘要。
