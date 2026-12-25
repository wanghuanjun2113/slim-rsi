#!/usr/bin/env python3
"""Zero-dependency mathematical adjudicator: A/A noise, paired McNemar, KL drift, and perf worst-ratio."""
from __future__ import annotations

import argparse, json, math
from pathlib import Path
from typing import Any

HIGHER_IS_BETTER = frozenset({"throughput_tok_s"})


def _parse_kv(items: list[str] | None) -> dict[str, list[Path]]:
    out: dict[str, list[Path]] = {}
    for item in items or []:
        k, p = item.split("=", 1) if "=" in item else (Path(item).stem, item)
        out.setdefault(k, []).append(Path(p))
    return out


def _mcnemar_p(losses: int, gains: int) -> float:
    k = losses + gains
    if k <= 0:
        return 1.0
    hi = max(losses, gains)
    return min(1.0, 2.0 * sum(math.comb(k, i) for i in range(hi, k + 1)) / (2 ** k))


def _metric_val(data: dict[str, Any], metric: str) -> float | None:
    v = data.get(metric)
    if isinstance(v, dict):
        v = v.get("mean")
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 else None


def _ratio(metric: str, cand: dict[str, Any], base: dict[str, Any]) -> float | None:
    cv, bv = _metric_val(cand, metric), _metric_val(base, metric)
    if cv is None or bv is None:
        return None
    return cv / bv if metric in HIGHER_IS_BETTER else bv / cv


def _judge_perf(base_map: dict[str, list[Path]], cand_map: dict[str, list[Path]],
                metrics: list[str], min_worst: float) -> tuple[dict[str, Any], list[str]]:
    scenarios, reasons, all_ratios, metric_avgs = {}, [], [], []
    for name, bpaths in base_map.items():
        if name not in cand_map:
            reasons.append(f"missing perf scenario: {name}")
            continue
        b, c = json.loads(bpaths[-1].read_text("utf-8")), json.loads(cand_map[name][-1].read_text("utf-8"))
        for dim in ("input_len", "output_len", "concurrency"):
            if (b.get("protocol") or {}).get(dim) != (c.get("protocol") or {}).get(dim):
                reasons.append(f"incomparable perf protocol on {name}: {dim} mismatch")
        sc_ratios = {}
        for m in metrics:
            r = _ratio(m, c, b)
            if r is None:
                reasons.append(f"missing metric {m} on {name}")
            else:
                sc_ratios[m] = round(r, 4)
                all_ratios.append(r)
                if r < min_worst:
                    reasons.append(f"worst scenario regression on {name}.{m}: {r:.4f} < {min_worst}")
        scenarios[name] = {
            "ttft_ms": _metric_val(c, "ttft_ms"), "tpot_ms": _metric_val(c, "tpot_ms"),
            "e2e_ms": _metric_val(c, "e2e_ms"), "throughput_tok_s": _metric_val(c, "throughput_tok_s"),
            "ratios": sc_ratios, "truncations": c.get("truncations", 0), "errors": c.get("errors", 0),
        }
    for m in metrics:
        vals = [s["ratios"][m] for s in scenarios.values() if m in s["ratios"]]
        if vals:
            metric_avgs.append(sum(vals) / len(vals))
    return {
        "weighted_speedup": round(sum(metric_avgs) / len(metric_avgs), 4) if metric_avgs else None,
        "worst_ratio": round(min(all_ratios), 4) if all_ratios else None,
        "scenarios": scenarios,
    }, reasons


def _judge_acc(base_map: dict[str, list[Path]], cand_map: dict[str, list[Path]], aa_map: dict[str, list[Path]],
               max_drop: float, hard_drop: float) -> tuple[dict[str, Any], list[str], bool, bool, bool]:
    benches, reasons, hard_fail, inconc, minor_debt = {}, [], False, False, False
    for name, bpaths in base_map.items():
        if name not in cand_map:
            reasons.append(f"missing accuracy benchmark: {name}"); hard_fail = True; continue
        b, c = json.loads(bpaths[-1].read_text("utf-8")), json.loads(cand_map[name][-1].read_text("utf-8"))
        bs, cs, n = float(b["score"]), float(c["score"]), int(c["n"])
        delta = cs - bs
        aa_scores = [bs] + [float(json.loads(p.read_text("utf-8"))["score"]) for p in aa_map.get(name, [])]
        aa_spread = round(max(aa_scores) - min(aa_scores), 5) if len(aa_scores) >= 2 else 0.0

        b_items = {str(x["id"]): bool(x["correct"]) for x in (b.get("items") or [])}
        c_items = {str(x["id"]): bool(x["correct"]) for x in (c.get("items") or [])}
        shared = set(b_items) & set(c_items)
        pl = sum(1 for i in shared if b_items[i] and not c_items[i]) if shared else None
        pg = sum(1 for i in shared if not b_items[i] and c_items[i]) if shared else None
        p_val = round(_mcnemar_p(pl, pg), 4) if pl is not None and pg is not None else None

        eff_hard = min(0.08, max(hard_drop, 2.0 / n)) if n > 0 else hard_drop
        if delta >= -max_drop - 1e-9:
            status = "pass"
        elif delta < -eff_hard - 1e-9 or (p_val is not None and p_val < 0.05):
            status = "fail"; hard_fail = True
            if delta >= -0.05 and c.get("errors", 0) == 0:
                minor_debt = True
            reasons.append(f"acc fail on {name}: delta={delta*100:+.2f}pp (p={p_val})")
        else:
            band = max(aa_spread, (1.96 * math.sqrt(2 * max(0.01, min(0.99, (bs + cs) / 2)) * (1 - max(0.01, min(0.99, (bs + cs) / 2))) / max(1, n))) if n else 0.0)
            if p_val is not None or abs(delta) <= min(band, eff_hard) + 1e-9:
                status = "inconclusive"; inconc = True; minor_debt = True
                reasons.append(f"acc inconclusive on {name}: delta={delta*100:+.2f}pp (aa={aa_spread*100:.2f}pp, p={p_val})")
            else:
                status = "fail"; hard_fail = True
                reasons.append(f"acc fail on {name}: delta={delta*100:+.2f}pp")
        benches[name] = {
            "score": cs, "ref_score": bs, "delta_pp": round(delta * 100, 3), "n": n,
            "paired_loss": pl, "paired_gain": pg, "mcnemar_p": p_val, "aa_spread_pp": round(aa_spread * 100, 3),
            "truncated": c.get("truncated", 0), "unfinished_thinking": c.get("unfinished_thinking", 0), "status": status,
        }
    return benches, reasons, hard_fail, inconc, minor_debt


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic perf + paired accuracy adjudicator")
    ap.add_argument("--candidate", required=True); ap.add_argument("--tier", default="l2")
    ap.add_argument("--mode", default="release", choices=["explore", "release"])
    ap.add_argument("--base-perf", action="append"); ap.add_argument("--cand-perf", action="append")
    ap.add_argument("--base-acc", action="append"); ap.add_argument("--cand-acc", action="append")
    ap.add_argument("--aa-acc", action="append"); ap.add_argument("--logprobs")
    ap.add_argument("--primary-metrics", default="ttft_ms,tpot_ms")
    ap.add_argument("--max-drop", type=float, default=0.005); ap.add_argument("--hard-fail-drop", type=float, default=0.03)
    ap.add_argument("--min-worst-ratio", type=float, default=0.98); ap.add_argument("--kl-warn", type=float, default=0.05)
    ap.add_argument("--out")
    args = ap.parse_args()

    metrics = [m.strip() for m in args.primary_metrics.split(",") if m.strip()]
    perf, perf_reasons = _judge_perf(_parse_kv(args.base_perf), _parse_kv(args.cand_perf), metrics, args.min_worst_ratio)
    benches, acc_reasons, acc_fail, acc_inconc, minor_debt = _judge_acc(
        _parse_kv(args.base_acc), _parse_kv(args.cand_acc), _parse_kv(args.aa_acc), args.max_drop, args.hard_fail_drop
    )
    lp_comp = json.loads(Path(args.logprobs).read_text("utf-8")).get("comparison") if args.logprobs else None
    kl_reasons = [f"kl_max {lp_comp['kl_max']} > {args.kl_warn}"] if lp_comp and lp_comp.get("kl_max", 0.0) > args.kl_warn else []

    reasons = perf_reasons + acc_reasons + kl_reasons
    if perf_reasons:
        verdict = "FAIL"
    elif not acc_fail and not acc_inconc and not kl_reasons:
        verdict = "PASS"
    elif args.mode == "explore" and (acc_inconc or (acc_fail and minor_debt)):
        verdict = "PRECISION_DEBT"
    elif acc_fail or kl_reasons:
        verdict = "FAIL"
    else:
        verdict = "INCONCLUSIVE"

    res = {
        "candidate": args.candidate, "tier": args.tier, "mode": args.mode, "verdict": verdict,
        "perf": perf, "accuracy": {"logprobs": lp_comp, "benchmarks": benches}, "reasons": reasons,
    }
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", "utf-8")
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if verdict in ("PASS", "PRECISION_DEBT") else 1


if __name__ == "__main__":
    raise SystemExit(main())
