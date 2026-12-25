# AGENTS.md — Project S4 入口

总纲见 `PRINCIPLES.md`，策略见 `harness/policy.md`，可用机器见本机 `harness/hosts.toml`（模板见 `harness/hosts.example.toml`）。**只有独立测评 Agent（`inference_verifier`）可以调用 `eval`。**

## 硬边界
1. **禁改不可变目录**：严禁改 `harness/kernel/`、`bin/`、`tests/`、`harness/state/`；禁运行 `kernel-seal`。
2. **禁自报成绩 & 精度红线**：仅通过 `./bin/harness-ctl eval` 写入账本的结果作数；公开精度劣化无效，`inconclusive` 永不自动放行。
3. **先读转向指令**：每轮开始先读 `harness/memory/steering.md`。

## 目录镜像规范（用 `./bin/harness-ctl init-task <model>_<host>_<goal> --host <name>` 创建）
- **本地 `tasks/<id>/`（<10 MB）**：`task.toml`（引用 `host`）｜ `LESSONS.md`（顶行索引 + 经验 + Profiling 摘要）｜ `candidates/<c>/`（冻结 diff/配置/note）｜ `verifier/`（独占方案与本机专用适配器）
- **远端 `<remote_tasks_root>/<id>/`（大数据留远端）**：`runtime/`（隔离容器与编译缓存）｜ `runs/<run_id>/`（全量日志/明细）｜ `profiles/`（原始大文件，关任务前抽 `<20 KB` 摘要回本地）

## 角色与调用边界
- **优化 Agent（主会话）**：开局委派独立 `inference_verifier`；用第一性原理剖析瓶颈，日常以 L0-/L0 轻验快跑并合并多项有效优化后冻结交付包（`hash-bundle`）派测；测试在途立刻并行推进下一条正交路线，严禁干等或自跑 `eval`。
- **测评 Agent（`inference_verifier`）**：按 `harness/verifier_skill.md` 独立冻结方案（可补充防过拟合盲测项）、执行 `eval`、核验远端释放并回传；禁改被测代码。
- **常用命令**：`./bin/harness-ctl status --task <id>` ｜ `guard-check` ｜ `slots` ｜ `hash-bundle <dir>` ｜ `grep '^<!-- INDEX:' tasks/*/LESSONS.md`
