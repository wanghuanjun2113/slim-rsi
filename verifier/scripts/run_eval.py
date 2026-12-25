#!/usr/bin/env python3
"""Unified L2/L3 evaluation runner producing standardized result.json (s4.eval.v1) and report.md."""
from __future__ import annotations

import argparse, datetime, json, sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from bench_http import derive_metrics_url, extract_kv_capacity, fetch_prometheus, run_perf, run_stability
from eval_acc import run_accuracy
from judge_eval import judge_results

EVAL_SCHEMA_VERSION = "s4.eval.v1"

PERF_ANCHORS: list[dict[str, Any]] = [
    {"name": "8k_1k_c4", "input_len": 8192, "output_len": 1024, "concurrency": 4, "requests": 16, "warmup": 2},
    {"name": "32k_1k_c1", "input_len": 32768, "output_len": 1024, "concurrency": 1, "requests": 4, "warmup": 1},
]
PERF_EXT_POOL: dict[str, dict[str, Any]] = {
    "1k_1k_c8": {"name": "1k_1k_c8", "input_len": 1024, "output_len": 1024, "concurrency": 8, "requests": 32, "warmup": 2},
    "1k_4k_c4": {"name": "1k_4k_c4", "input_len": 1024, "output_len": 4096, "concurrency": 4, "requests": 12, "warmup": 1},
}
ACC_ANCHORS: list[dict[str, Any]] = [
    {"name": "gsm8k", "task": "gsm8k", "dataset": "gsm8k.jsonl", "concurrency": 8, "max_tokens": 1024},
    {"name": "mmlu_pro", "task": "choice", "dataset": "mmlu_pro.jsonl", "concurrency": 8, "max_tokens": 1024},
]
ACC_EXT_POOL: dict[str, dict[str, Any]] = {
    "math500": {"name": "math500", "task": "math", "dataset": "math500.jsonl", "concurrency": 8, "max_tokens": 2048},
    "gpqa_diamond": {"name": "gpqa_diamond", "task": "choice", "dataset": "gpqa_diamond.jsonl", "concurrency": 8, "max_tokens": 2048},
    "humaneval": {"name": "humaneval", "task": "code", "dataset": "humaneval.jsonl", "concurrency": 8, "max_tokens": 1024},
}


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")


def _update_status(out_dir: Path, tier: str, candidate: str, device: str, started_at: str, stage: str, message: str) -> None:
    _write_json(out_dir / "status.json", {
        "stage": stage, "tier": tier.upper(), "candidate": candidate,
        "device": device, "started_at": started_at, "updated_at": _now_iso(), "message": message,
    })


def _parse_perf_spec(item: str) -> dict[str, Any]:
    if item in PERF_EXT_POOL:
        return dict(PERF_EXT_POOL[item])
    parts = item.split(":")
    if len(parts) not in (5, 6):
        raise ValueError(f"Invalid perf spec '{item}'. Use preset ({', '.join(PERF_EXT_POOL)}) or name:in:out:conc:req[:warmup]")
    return {
        "name": parts[0], "input_len": int(parts[1]), "output_len": int(parts[2]),
        "concurrency": int(parts[3]), "requests": int(parts[4]),
        "warmup": int(parts[5]) if len(parts) == 6 else 1,
    }


def _parse_acc_spec(item: str, default_conc: int, default_max_tok: int) -> dict[str, Any]:
    if item in ACC_EXT_POOL:
        return dict(ACC_EXT_POOL[item])
    parts = item.split(":", 2)
    if len(parts) != 3:
        raise ValueError(f"Invalid acc spec '{item}'. Use preset ({', '.join(ACC_EXT_POOL)}) or name:task:dataset_path")
    return {"name": parts[0], "task": parts[1], "dataset": parts[2], "concurrency": default_conc, "max_tokens": default_max_tok}


def _resolve_dataset(ds: str, datasets_dir: Path) -> Path:
    p = Path(ds)
    return p if p.is_absolute() or p.exists() else (datasets_dir / ds)


def _load_or_freeze_spec(args: argparse.Namespace) -> tuple[dict[str, Any], bool]:
    spec_extended = False
    if args.spec and Path(args.spec).exists():
        spec = json.loads(Path(args.spec).read_text("utf-8"))
        existing_perf = {x["name"] for x in spec.get("perf_scenarios", [])}
        existing_acc = {x["name"] for x in spec.get("acc_benchmarks", [])}
        for item in args.extra_perf or []:
            ps = _parse_perf_spec(item)
            if ps["name"] not in existing_perf:
                spec.setdefault("perf_scenarios", []).append(ps)
                existing_perf.add(ps["name"])
                spec_extended = True
        for item in args.extra_acc or []:
            ac = _parse_acc_spec(item, args.acc_concurrency, args.acc_max_tokens)
            if ac["name"] not in existing_acc:
                spec.setdefault("acc_benchmarks", []).append(ac)
                existing_acc.add(ac["name"])
                spec_extended = True
        if spec_extended and args.spec:
            spec["updated_at"] = _now_iso()
            _write_json(Path(args.spec), spec)
        return spec, spec_extended

    perf_list = [dict(x) for x in PERF_ANCHORS]
    for item in args.extra_perf or []:
        ps = _parse_perf_spec(item)
        if ps["name"] not in {x["name"] for x in perf_list}:
            perf_list.append(ps)

    acc_list = []
    for x in ACC_ANCHORS:
        row = dict(x)
        if args.acc_concurrency is not None:
            row["concurrency"] = args.acc_concurrency
        if args.acc_max_tokens is not None:
            row["max_tokens"] = args.acc_max_tokens
        acc_list.append(row)
    for item in args.extra_acc or []:
        ac = _parse_acc_spec(item, args.acc_concurrency or 8, args.acc_max_tokens or 1024)
        if ac["name"] not in {x["name"] for x in acc_list}:
            acc_list.append(ac)

    spec = {
        "schema_version": "s4.spec.v1",
        "created_at": _now_iso(),
        "chat": bool(args.chat),
        "disable_thinking": bool(args.disable_thinking),
        "acc_limit": args.acc_limit,
        "perf_scenarios": perf_list,
        "acc_benchmarks": acc_list,
        "l3_stability": {
            "name": f"l3_stability_{args.stability_input_len}_{args.stability_output_len}_c{args.stability_concurrency}",
            "input_len": args.stability_input_len,
            "output_len": args.stability_output_len,
            "concurrency": args.stability_concurrency,
            "duration_s": args.stability_duration_s,
            "window_s": args.stability_window_s,
            "warmup": 2,
        },
    }
    if args.spec:
        _write_json(Path(args.spec), spec)
    return spec, False


def _fmt(v: Any, nd: int = 2, suffix: str = "") -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.{nd}f}{suffix}"
    return f"{v}{suffix}"


def _fmt_pct(ratio: float | None) -> str:
    return f"{ratio * 100:.1f}%" if ratio is not None else "-"


def render_report(res: dict[str, Any]) -> str:
    lines: list[str] = []
    srv = res["server"]
    cap = res["kv_cache_capacity"]
    comp = res.get("comparison")
    verdict = comp["verdict"] if comp else "BASELINE/UNCOMPARED"

    lines.append(f"# {res['tier']} 验收报告 — `{res['candidate']}`")
    lines.append("")
    lines.append(f"- **时间 (UTC)**：{res['timestamp_utc']} | **判定**：`{verdict}`")
    lines.append(
        f"- **环境**：模型 `{srv['model']}` | 设备 `{srv['device'] or '-'}` | NUMA/CPU `{srv.get('numa_cpus') or '-'}` "
        f"| 邻卡 `{srv.get('neighbor_status') or '-'}` | 镜像 `{srv['image'] or '-'}` | Commit `{srv['framework_commit'] or '-'}`"
    )
    cap_tok = f"{cap['capacity_tokens']:,} tokens" if cap.get("capacity_tokens") is not None else "-"
    cap_parts = [f"容量 `{cap_tok}`"]
    if cap.get("num_blocks") is not None:
        cap_parts.append(f"blocks `{cap['num_blocks']}` (block_size={cap.get('block_size')})")
    if cap.get("memory_gib") is not None:
        cap_parts.append(f"KV显存 `{cap['memory_gib']} GiB`")
    if cap.get("max_concurrency_x") is not None:
        cap_parts.append(f"最大并发 `{cap['max_concurrency_x']}x` (@{cap.get('max_concurrency_ref_tokens')} tok)")
    if cap.get("enable_prefix_caching") is not None:
        cap_parts.append(f"PrefixCache `{'ON' if cap['enable_prefix_caching'] else 'OFF'}`")
    lines.append(f"- **启动 KV Cache**：" + " | ".join(cap_parts))
    if comp and comp.get("perf", {}).get("weighted_speedup") is not None:
        lines.append(
            f"- **性能综合对比**：加权加速比 `{comp['perf']['weighted_speedup']:.4f}x` | 最差场景比 `{comp['perf']['worst_ratio']:.4f}x`"
        )
    lines.append("")

    if res.get("perf"):
        lines.append("## 性能汇总")
        lines.append("| 场景 | 并发 | TTFT mean/p95 (ms) | TPOT mean/p95 (ms) | E2E mean/p95 (ms) | 输出吞吐 (tok/s) | KV使用 mean/max (%) | Prefix命中率 | 投机接收长度 | 抢占 | 截断/错 | 较基线 (TTFT/TPOT) |")
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        comp_sc = (comp or {}).get("perf", {}).get("scenarios") or {}
        for name, p in res["perf"].items():
            lat, thr, kv, sp, req = p["latency"], p["throughput"], p["kv_cache"], p["spec_decode"], p["requests"]
            u = kv.get("usage_pct") or {}
            ratios = (comp_sc.get(name) or {}).get("ratios") or {}
            r_str = f"{ratios['ttft_ms']:.3f}x / {ratios['tpot_ms']:.3f}x" if "ttft_ms" in ratios and "tpot_ms" in ratios else "-"
            lines.append(
                f"| `{name}` | {p['protocol']['concurrency']} "
                f"| {_fmt(lat['ttft_ms']['mean'], 1)} / {_fmt(lat['ttft_ms']['p95'], 1)} "
                f"| {_fmt(lat['tpot_ms']['mean'], 2)} / {_fmt(lat['tpot_ms']['p95'], 2)} "
                f"| {_fmt(lat['e2e_ms']['mean'], 1)} / {_fmt(lat['e2e_ms']['p95'], 1)} "
                f"| {_fmt(thr['output_tok_s'], 1)} "
                f"| {_fmt(u.get('mean'), 1)} / {_fmt(u.get('max'), 1)} "
                f"| {_fmt_pct(kv.get('prefix_cache_hit_rate'))} "
                f"| {_fmt(sp.get('mean_acceptance_length'), 3)} "
                f"| {_fmt(kv.get('num_preemptions'), 0)} "
                f"| {req['truncations']}/{req['errors']} "
                f"| {r_str} |"
            )
        lines.append("")

    if res.get("stability"):
        st_full = res["stability"]
        st = st_full["stability"]
        kv, sp, req = st_full["kv_cache"], st_full["spec_decode"], st_full["requests"]
        lines.append("## L3 长稳压测汇总")
        lines.append("| 时长 (s) | 完成/错误 | 错误率 | TTFT p99漂移 | TPOT p99漂移 | KV使用 前/后/排空 (%) | Prefix命中率 | 投机接收长度 | 总抢占 |")
        lines.append("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        lines.append(
            f"| {_fmt(st['actual_wall_s'], 1)} | {req['ok']}/{req['errors']} | {_fmt_pct(st['error_rate'])} "
            f"| {_fmt(st['ttft_p99_drift_ratio'], 3, 'x')} | {_fmt(st['tpot_p99_drift_ratio'], 3, 'x')} "
            f"| {_fmt(st['kv_usage_early_mean_pct'], 1)} / {_fmt(st['kv_usage_late_mean_pct'], 1)} / {_fmt(st['kv_usage_end_after_drain_pct'], 1)} "
            f"| {_fmt_pct(kv.get('prefix_cache_hit_rate'))} | {_fmt(sp.get('mean_acceptance_length'), 3)} | {_fmt(kv.get('num_preemptions'), 0)} |"
        )
        lines.append("")

    if res.get("accuracy"):
        lines.append("## 精度汇总")
        lines.append("| 基准 | 题数 | 得分 (%) | 较基线 (pp) | McNemar p | 截断 | 未闭合Think | 异常 | 均输出tok | 投机接收长度 | 状态 |")
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |")
        comp_b = (comp or {}).get("accuracy", {}).get("benchmarks") or {}
        for name, a in res["accuracy"].items():
            m, sp = a["metrics"], a["spec_decode"]
            cb = comp_b.get(name) or {}
            d_str = f"{cb['delta_pp']:+.2f}" if "delta_pp" in cb else "-"
            p_str = f"{cb['mcnemar_p']:.4f}" if cb.get("mcnemar_p") is not None else "-"
            st_str = cb.get("status", "recorded")
            lines.append(
                f"| `{name}` | {m['n']} | {_fmt(m['score_pct'], 2)} | {d_str} | {p_str} "
                f"| {m['truncated']} | {m['unfinished_thinking']} | {m['errors']} "
                f"| {_fmt(m.get('avg_output_tokens'), 1)} | {_fmt(sp.get('mean_acceptance_length'), 3)} | `{st_str}` |"
            )
        lines.append("")

    if res.get("blind"):
        lines.append("## 泛化盲测汇总（样本不公开）")
        lines.append("| 盲测项 | 类型 | 样本/请求 | 关键结果 | 异常/截断 | 状态 |")
        lines.append("| :--- | :--- | ---: | :--- | ---: | :--- |")
        for name, b in res["blind"].items():
            lines.append(f"| `{name}` | {b['kind']} | {b['n']} | {b['summary']} | {b['issues']} | `{b['status']}` |")
        lines.append("")

    lines.append("## 诊断与判定说明")
    diags = res.get("diagnostics") or []
    reasons = (comp or {}).get("reasons") or []
    if not diags and not reasons:
        lines.append("- 无异常诊断项。")
    else:
        for d in diags:
            lines.append(f"- [诊断] {d}")
        for r in reasons:
            lines.append(f"- [判定] {r}")
    lines.append("")
    return "\n".join(lines)


def _collect_diagnostics(res: dict[str, Any], spec_extended: bool) -> list[str]:
    diags: list[str] = []
    if spec_extended:
        diags.append("eval_spec.json 新增了扩展项，若基线缺少对应项需补齐参照")
    nb = str((res.get("server") or {}).get("neighbor_status") or "")
    if any(k in nb.lower() for k in ("busy", "active", "high")) or any(k in nb for k in ("活跃", "繁忙", "占用")):
        diags.append(f"共享机邻卡活跃（{nb}），边缘性能差异建议同槽位背靠背 A/B 复核")
    if res["kv_cache_capacity"].get("capacity_tokens") is None:
        diags.append("未能自动采集启动 KV Cache token 容量（建议传入 --server-log 或确保 /metrics 可访问）")
    for name, p in (res.get("perf") or {}).items():
        if p["requests"]["errors"] > 0:
            diags.append(f"性能场景 {name} 存在 {p['requests']['errors']} 个请求错误")
        if (pr := p["kv_cache"].get("num_preemptions")) and pr > 0:
            diags.append(f"性能场景 {name} 发生 {pr} 次 KV 抢占")
    if res.get("stability"):
        st = res["stability"]["stability"]
        if st["error_rate"] > 0:
            diags.append(f"L3 长稳存在请求错误 (error_rate={st['error_rate']:.4f})")
        for k in ("ttft_p99_drift_ratio", "tpot_p99_drift_ratio"):
            if (dr := st.get(k)) is not None and dr > 1.25:
                diags.append(f"L3 长稳延迟漂移 {k}={dr:.3f}x > 1.25x")
        if (dk := st.get("kv_usage_end_after_drain_pct")) is not None and dk > 5.0:
            diags.append(f"L3 排空后 KV 使用率仍为 {dk:.2f}%，疑似 KV 泄漏")
    for name, b in (res.get("blind") or {}).items():
        if b.get("status") != "pass":
            diags.append(f"泛化盲测 {name} 未通过 ({b.get('summary')})")
    for name, a in (res.get("accuracy") or {}).items():
        m = a["metrics"]
        if m["errors"] > 0:
            diags.append(f"精度基准 {name} 存在 {m['errors']} 题请求错误")
        if m["truncation_rate"] > 0.05:
            diags.append(f"精度基准 {name} 截断率偏高 ({m['truncation_rate']*100:.1f}%)")
        if m["unfinished_thinking_rate"] > 0.05:
            diags.append(f"精度基准 {name} 未闭合 thinking 偏高 ({m['unfinished_thinking_rate']*100:.1f}%)")
    return diags


def main() -> int:
    ap = argparse.ArgumentParser(description="Unified L2/L3 evaluation runner (s4.eval.v1 JSON + Markdown report)")
    ap.add_argument("--tier", required=True, choices=["l2", "l3"])
    ap.add_argument("--url", required=True); ap.add_argument("--model", required=True)
    ap.add_argument("--candidate", required=True); ap.add_argument("--out-dir", required=True)
    ap.add_argument("--spec", help="Path to per-task eval_spec.json (auto-frozen on first L2, reused thereafter)")
    ap.add_argument("--datasets-dir", default=str(SCRIPT_DIR.parent.parent / "datasets"))
    ap.add_argument("--extra-perf", action="append", help="Extra perf preset (1k_1k_c8, 1k_4k_c4) or name:in:out:c:req[:warmup]")
    ap.add_argument("--extra-acc", action="append", help="Extra acc preset (math500, gpqa_diamond, humaneval) or name:task:path")
    ap.add_argument("--blind-perf", action="append", help="Private blind perf spec name:in:out:c:req[:warmup] (excluded from eval_spec)")
    ap.add_argument("--blind-acc", action="append", help="Private blind acc spec name:task:path (sample path excluded from report/eval_spec)")
    ap.add_argument("--chat", action="store_true"); ap.add_argument("--disable-thinking", action="store_true")
    ap.add_argument("--acc-limit", type=int, help="Optional fixed sample cap for L2 (ignored on L3 full accuracy)")
    ap.add_argument("--acc-concurrency", type=int); ap.add_argument("--acc-max-tokens", type=int)
    ap.add_argument("--skip-smoke", action="store_true")
    ap.add_argument("--stability-input-len", type=int, default=8192); ap.add_argument("--stability-output-len", type=int, default=1024)
    ap.add_argument("--stability-concurrency", type=int, default=4); ap.add_argument("--stability-duration-s", type=float, default=1800.0)
    ap.add_argument("--stability-window-s", type=float, default=60.0); ap.add_argument("--drain-wait-s", type=float, default=2.0)
    ap.add_argument("--metrics-url"); ap.add_argument("--no-metrics", action="store_true")
    ap.add_argument("--metrics-interval", type=float, default=1.0)
    ap.add_argument("--server-log"); ap.add_argument("--kv-cache-tokens", type=int)
    ap.add_argument("--image", default=""); ap.add_argument("--framework-commit", default="")
    ap.add_argument("--device", default=""); ap.add_argument("--numa-cpus", default="")
    ap.add_argument("--neighbor-status", default=""); ap.add_argument("--launch-cmd", default="")
    ap.add_argument("--ref-result", help="Baseline s4.eval.v1 result.json for automatic judgment")
    ap.add_argument("--aa-result", action="append", help="Additional baseline A/A result.json")
    ap.add_argument("--mode", default="release", choices=["explore", "release"])
    ap.add_argument("--timeout", type=float, default=300.0)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    ds_dir = Path(args.datasets_dir)
    started_at = _now_iso()
    _update_status(out_dir, args.tier, args.candidate, args.device, started_at, "init", "Loading spec and startup KV cache info")

    spec, spec_extended = _load_or_freeze_spec(args)
    use_chat = bool(spec.get("chat", args.chat))
    disable_thinking = bool(spec.get("disable_thinking", args.disable_thinking))
    m_url = None if args.no_metrics else (args.metrics_url or derive_metrics_url(args.url))
    kv_cap = extract_kv_capacity(fetch_prometheus(m_url), args.server_log, args.kv_cache_tokens)

    perf_results: dict[str, Any] = {}
    stability_result: dict[str, Any] | None = None
    acc_summaries: dict[str, Any] = {}
    acc_full_for_judge: dict[str, Any] = {}
    blind_summaries: dict[str, Any] = {}

    if args.tier == "l2":
        for sc in spec.get("perf_scenarios", []):
            _update_status(out_dir, args.tier, args.candidate, args.device, started_at, f"perf:{sc['name']}", f"Running perf {sc['name']}")
            p_args = argparse.Namespace(
                url=args.url, model=args.model, concurrency=sc["concurrency"],
                input_len=sc["input_len"], output_len=sc["output_len"], requests=sc["requests"],
                warmup=sc.get("warmup", 1), prompts=None, scenario=sc["name"],
                chat=use_chat, disable_thinking=disable_thinking, ignore_eos=True,
                metrics_url=args.metrics_url, no_metrics=args.no_metrics, metrics_interval=args.metrics_interval,
                server_log=args.server_log, kv_cache_tokens=args.kv_cache_tokens, timeout=args.timeout,
            )
            p_res = run_perf(p_args)
            _write_json(raw_dir / f"perf_{sc['name']}.json", p_res)
            perf_results[sc["name"]] = p_res
    else:
        st_cfg = spec.get("l3_stability") or {}
        dur_s = args.stability_duration_s if args.stability_duration_s != 1800.0 else st_cfg.get("duration_s", 1800.0)
        _update_status(out_dir, args.tier, args.candidate, args.device, started_at, "stability", f"Running L3 stability ({dur_s}s)")
        s_args = argparse.Namespace(
            url=args.url, model=args.model,
            concurrency=st_cfg.get("concurrency", args.stability_concurrency),
            input_len=st_cfg.get("input_len", args.stability_input_len),
            output_len=st_cfg.get("output_len", args.stability_output_len),
            warmup=st_cfg.get("warmup", 2), prompts=None,
            scenario=st_cfg.get("name", "l3_stability"),
            duration_s=dur_s, window_s=st_cfg.get("window_s", args.stability_window_s),
            drain_wait_s=args.drain_wait_s,
            chat=use_chat, disable_thinking=disable_thinking, ignore_eos=True,
            metrics_url=args.metrics_url, no_metrics=args.no_metrics,
            metrics_interval=min(args.metrics_interval, max(0.2, dur_s / 6.0)),
            server_log=args.server_log, kv_cache_tokens=args.kv_cache_tokens, timeout=args.timeout,
        )
        stability_result = run_stability(s_args)
        _write_json(raw_dir / "stability.json", stability_result)

    acc_benches = spec.get("acc_benchmarks", [])
    if acc_benches and not args.skip_smoke:
        first = acc_benches[0]
        _update_status(out_dir, args.tier, args.candidate, args.device, started_at, "acc_smoke", f"Smoke checking {first['name']}")
        sm_args = argparse.Namespace(
            url=args.url, model=args.model, dataset=str(_resolve_dataset(first["dataset"], ds_dir)),
            task=first["task"], benchmark=first["name"], concurrency=min(3, first.get("concurrency", 4)),
            max_tokens=first.get("max_tokens", 1024), chat=use_chat, disable_thinking=disable_thinking,
            template=None, stop=None, limit=None, smoke=3,
            metrics_url=args.metrics_url, no_metrics=True, metrics_interval=2.0,
            server_log=None, kv_cache_tokens=None, timeout=args.timeout,
        )
        _write_json(raw_dir / f"smoke_{first['name']}.json", run_accuracy(sm_args))

    eff_limit = None if args.tier == "l3" else spec.get("acc_limit")
    for ab in acc_benches:
        _update_status(out_dir, args.tier, args.candidate, args.device, started_at, f"acc:{ab['name']}", f"Running accuracy {ab['name']}")
        a_args = argparse.Namespace(
            url=args.url, model=args.model, dataset=str(_resolve_dataset(ab["dataset"], ds_dir)),
            task=ab["task"], benchmark=ab["name"], concurrency=ab.get("concurrency", 8),
            max_tokens=ab.get("max_tokens", 1024), chat=use_chat, disable_thinking=disable_thinking,
            template=None, stop=None, limit=eff_limit, smoke=None,
            metrics_url=args.metrics_url, no_metrics=args.no_metrics, metrics_interval=max(2.0, args.metrics_interval),
            server_log=args.server_log, kv_cache_tokens=args.kv_cache_tokens, timeout=args.timeout,
        )
        a_res = run_accuracy(a_args)
        raw_acc_path = raw_dir / f"acc_{ab['name']}.json"
        _write_json(raw_acc_path, a_res)
        acc_full_for_judge[ab["name"]] = a_res
        acc_summaries[ab["name"]] = {
            **{k: v for k, v in a_res.items() if k != "items"},
            "items_path": str(raw_acc_path),
        }

    for idx, item in enumerate(args.blind_perf or []):
        ps = _parse_perf_spec(item)
        b_name = f"blind_perf_{idx + 1}"
        _update_status(out_dir, args.tier, args.candidate, args.device, started_at, f"blind:{b_name}", "Running private blind perf")
        p_args = argparse.Namespace(
            url=args.url, model=args.model, concurrency=ps["concurrency"],
            input_len=ps["input_len"], output_len=ps["output_len"], requests=ps["requests"],
            warmup=ps.get("warmup", 1), prompts=None, scenario=b_name,
            chat=use_chat, disable_thinking=disable_thinking, ignore_eos=True,
            metrics_url=args.metrics_url, no_metrics=args.no_metrics, metrics_interval=args.metrics_interval,
            server_log=args.server_log, kv_cache_tokens=args.kv_cache_tokens, timeout=args.timeout,
        )
        bp = run_perf(p_args)
        ok_status = "pass" if bp["requests"]["errors"] == 0 else "fail"
        blind_summaries[b_name] = {
            "kind": "perf", "n": bp["requests"]["ok"],
            "summary": f"TTFT={bp['latency']['ttft_ms']['mean']:.1f}ms, TPOT={bp['latency']['tpot_ms']['mean']:.2f}ms, out={bp['throughput']['output_tok_s']:.1f}tok/s",
            "issues": bp["requests"]["errors"], "status": ok_status,
        }

    for idx, item in enumerate(args.blind_acc or []):
        ac = _parse_acc_spec(item, args.acc_concurrency or 4, args.acc_max_tokens or 1024)
        b_name = f"blind_acc_{idx + 1}"
        _update_status(out_dir, args.tier, args.candidate, args.device, started_at, f"blind:{b_name}", "Running private blind acc")
        a_args = argparse.Namespace(
            url=args.url, model=args.model, dataset=str(_resolve_dataset(ac["dataset"], ds_dir)),
            task=ac["task"], benchmark=b_name, concurrency=ac["concurrency"], max_tokens=ac["max_tokens"],
            chat=use_chat, disable_thinking=disable_thinking, template=None, stop=None, limit=None, smoke=None,
            metrics_url=args.metrics_url, no_metrics=True, metrics_interval=2.0,
            server_log=None, kv_cache_tokens=None, timeout=args.timeout,
        )
        ba = run_accuracy(a_args)
        m = ba["metrics"]
        blind_summaries[b_name] = {
            "kind": "accuracy", "n": m["n"],
            "summary": f"score={m['score_pct']:.2f}%, trunc={m['truncated']}, unfin_think={m['unfinished_thinking']}",
            "issues": m["errors"] + m["truncated"], "status": "pass" if m["errors"] == 0 else "fail",
        }

    comparison: dict[str, Any] | None = None
    if args.ref_result:
        _update_status(out_dir, args.tier, args.candidate, args.device, started_at, "judge", "Comparing against reference result")
        ref = json.loads(Path(args.ref_result).read_text("utf-8"))
        aa_acc: dict[str, list[dict[str, Any]]] = {}
        for p in args.aa_result or []:
            aa = json.loads(Path(p).read_text("utf-8"))
            for k, v in (aa.get("accuracy") or {}).items():
                aa_acc.setdefault(k, []).append(v)
        comparison = judge_results(
            candidate=args.candidate, tier=args.tier, mode=args.mode,
            base_perf=ref.get("perf") if args.tier == "l2" else {},
            cand_perf=perf_results if args.tier == "l2" else {},
            base_acc=ref.get("accuracy") or {}, cand_acc=acc_full_for_judge, aa_acc=aa_acc,
            stability=stability_result,
        )

    result: dict[str, Any] = {
        "schema_version": EVAL_SCHEMA_VERSION,
        "tier": args.tier.upper(),
        "candidate": args.candidate,
        "timestamp_utc": _now_iso(),
        "server": {
            "url": args.url, "model": args.model, "image": args.image,
            "framework_commit": args.framework_commit, "device": args.device,
            "numa_cpus": args.numa_cpus, "neighbor_status": args.neighbor_status, "launch_cmd": args.launch_cmd,
        },
        "kv_cache_capacity": kv_cap,
        "spec_path": str(args.spec) if args.spec else None,
        "perf": perf_results,
        "stability": stability_result,
        "accuracy": acc_summaries,
        "blind": blind_summaries,
        "comparison": comparison,
        "diagnostics": [],
    }
    result["diagnostics"] = _collect_diagnostics(result, spec_extended)
    _write_json(out_dir / "result.json", result)
    report_md = render_report(result)
    (out_dir / "report.md").write_text(report_md, "utf-8")
    _update_status(out_dir, args.tier, args.candidate, args.device, started_at, "done", f"Completed {args.tier.upper()} evaluation")
    print(report_md)
    if comparison and comparison["verdict"] not in ("PASS", "PRECISION_DEBT"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
