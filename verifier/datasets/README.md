# 预置标准评测数据集（本机缓存）

> `.jsonl` 数据集文件由 `.gitignore` 忽略不进 Git，固定存放在本目录；远端机器首次同步到 `../hosts.toml` 登记的 `datasets_root` 后即可全任务零下载复用。

| 文件 | 评测类型 | 题数 | SHA-256 (前12位) | 来源 |
| :--- | :--- | ---: | :--- | :--- |
| `gsm8k.jsonl` | `gsm8k` | 1319 | `bb4617cdf939` | openai/gsm8k test |
| `gpqa_diamond.jsonl` | `choice` | 198 | `75fe4d235c89` | Idavidrein/gpqa diamond |
| `math500.jsonl` | `math` | 500 | `beb558f1a737` | HuggingFaceH4/MATH-500 test |
| `mmlu_pro.jsonl` | `choice` | 1000 | `52a51c3a0081` | TIGER-Lab/MMLU-Pro stratified 1000 (10 cats) |
| `humaneval.jsonl` | `code` | 164 | `ce05ed2974a6` | openai/openai_humaneval test |
