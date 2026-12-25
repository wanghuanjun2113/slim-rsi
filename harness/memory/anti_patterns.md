# 已证伪假设与死路库（Anti-Patterns — Advisory Only）

> 候选提交前必查；底层镜像、驱动或硬件升级后可重新验证。

- **[310P3 TP4 / Qwen3.6-27B]** `FULL_DECODE_ONLY` 同捕 4 档图（如 `[1,2,4,8]`）易耗尽硬件事件（`no event resource`）；缩至两档（如 `[1,8]`）可恢复。
- **[310P3 / vllm-ascend v0.34.0-310p / Qwen3.6-27B-W8A8]** 纯文本任务漏加 `--language-model-only` 会在视觉模块 FP16 bias 预热失败。
- **[通用]** 256-token 短窗 L1 严禁直接与 1024-token `stock_ref` 算速度比（会误报原版退化 `0.65×`），必须先锁同协议 `l1_ref`。
- **[310P3 / Qwen3.6-27B-W8A8]** 提高 `--max-num-batched-tokens`（2048→4096）在 GDN 与 `splitfuse_v2` 上均劣化延迟；`block16_mtp1`/`maskviews` 等未修数值根因的改动虽提速但突破 L2 精度红线。
- **[310P3 / W8A8]** 算子数值精度、同版本跨并发一致与对原版的公开精度不可互代；不得凭合成一致、小样本单次或 `McNemar p>=0.05` 放行，亦勿强限选择题 `max_tokens=32` 引发截断噪声。
- **[310P3 / MTP K>1]** 默认对 `draft-decode` 捕 11 张图易触发 `0x7020019: no event resource`，`--max-num-seqs 16` 会过度分配 KV 致 HBM OOM；保持 `draft-decode` 为 eager 与默认 `max_num_seqs` 可解。
- **[310P3 / MTP K>1]** `AscendKVBlockZeroer310` 对 `FRACTAL_NZ` 逐块 `zero_()` 慢约 `450ms/block`，用 `set_(untyped_storage())` 触发 `TransDataDSLTiling` 崩溃；合并区间 `acl.rt.memset_async` 可规避。
- **[310P3 / L0 算子]** 2D `torch.addmm(zeros_fp32, a16, b16)` 严重失真（须用 3D `baddbmm`）；`fwd_o_grouped`、ACLGraph 内融合 decode QK `l2norm` 均变慢；310P GDN 算子传入 `qlen < accepted` 会静默损坏状态（须保持均匀 `qlen=K+1`）。
- **[910B4 / vllm-ascend v0.30.0]** `aclnnChunkGatedDeltaRuleFwd` 硬编码 `state_v_first=False`，且传入非零 `storage_offset` 或非规范 `stride(0)` 的切片 `v` 会触发 `161002`（需线性 `clone`）；开启 `enable_flashcomm1=true` 在 TP4 8K/32K 上 TTFT/TPOT 双向劣化（`0.894×`/`0.867×`）。
- **[Qwen3.6-27B / completions]** 非思考模式所有 `/v1/completions` 题（含短选择题）须按官方模板关闭 thinking，否则易触发大面积 `unfinished_thinking` 截断。
