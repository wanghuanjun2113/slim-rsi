#!/usr/bin/env python3
"""Zero-dependency mathematical adjudicator: perf ratios, A/A noise, paired McNemar, KL drift & L3 stability checks."""
from __future__ import annotations

import argparse, json, math
from pathlib import Path
from typing import Any

HIGHER_IS_BETTER = frozenset({"throughput_tok_s", "output_tok_s", "total_tok_s", "req_s"})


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
    lat = data.get("latency") or {}
    thr = data.get("throughput") or {}
    if metric in lat:
        v = lat[metric]
    elif metric in thr:
        v = thr[metric]
    elif metric == "throughput_tok_s" and "output_tok_s" in thr:
        v = thr["output_tok_s"]
    else:
        v = data.get(metric)
    if isinstance(v, dict):
        v = v.get("mean")
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 else None


def _ratio(metric: str, cand: dict[str, Any], base: dict[str, Any]) -> float | None:
    cv, bv = _metric_val(cand, metric), _metric_val(base, metric)
    if cv is None or bv is None:
        return None
    return cv / bv if metric in HIGHER_IS_BETTER else bv / cv


def _acc_fields(obj: dict[str, Any]) -> tuple[float, int, int, int, int, list[dict[str, Any]]]:
    m = obj.get("metrics") or obj
    items = obj.get("items")
    if items is None and obj.get("items_path"):
        p = Path(obj["items_path"])
        if p.exists():
            items = json.loads(p.read_text("utf-8")).get("items") or []
    return (
        float(m["score"]), int(m["n"]), int(m.get("truncated", 0)),
        int(m.get("unfinished_thinking", 0)), int(m.get("errors", 0)), items or [],
    )


def _judge_perf_objs(
    base_objs: dict[str, dict[str, Any]],
    cand_objs: dict[str, dict[str, Any]],
    metrics: list[str],
    min_worst: float,
) -> tuple[dict[str, Any], list[str]]:
    scenarios, reasons, all_ratios, metric_avgs = {}, [], [], []
    for name, b in base_objs.items():
        if name not in cand_objs:
            reasons.append(f"missing perf scenario: {name}")
            continue
        c = cand_objs[name]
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
        req = c.get("requests") or c
        kv = c.get("kv_cache") or {}
        sp = c.get("spec_decode") or {}
        scenarios[name] = {
            "ttft_ms": _metric_val(c, "ttft_ms"), "tpot_ms": _metric_val(c, "tpot_ms"),
            "e2e_ms": _metric_val(c, "e2e_ms"), "output_tok_s": _metric_val(c, "output_tok_s") or _metric_val(c, "throughput_tok_s"),
            "kv_usage_max_pct": (kv.get("usage_pct") or {}).get("max"),
            "prefix_cache_hit_rate": kv.get("prefix_cache_hit_rate"),
            "spec_mean_accept_len": sp.get("mean_acceptance_length"),
            "num_preemptions": kv.get("num_preemptions"),
            "ratios": sc_ratios, "truncations": req.get("truncations", 0), "errors": req.get("errors", 0),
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


def _judge_acc_objs(
    base_objs: dict[str, dict[str, Any]],
    cand_objs: dict[str, dict[str, Any]],
    aa_objs: dict[str, list[dict[str, Any]]],
    max_drop: float,
    hard_drop: float,
) -> tuple[dict[str, Any], list[str], bool, bool, bool]:
    benches, reasons, hard_fail, inconc, minor_debt = {}, [], False, False, False
    for name, b in base_objs.items():
        if name not in cand_objs:
            reasons.append(f"missing accuracy benchmark: {name}"); hard_fail = True; continue
        c = cand_objs[name]
        bs, _, _, _, _, b_list = _acc_fields(b)
        cs, n, c_trunc, c_unfin, c_errs, c_list = _acc_fields(c)
        delta = cs - bs
        aa_scores = [bs] + [_acc_fields(x)[0] for x in aa_objs.get(name, [])]
        aa_spread = round(max(aa_scores) - min(aa_scores), 5) if len(aa_scores) >= 2 else 0.0

        b_items = {str(x["id"]): bool(x["correct"]) for x in b_list}
        c_items = {str(x["id"]): bool(x["correct"]) for x in c_list}
        shared = set(b_items) & set(c_items)
        pl = sum(1 for i in shared if b_items[i] and not c_items[i]) if shared else None
        pg = sum(1 for i in shared if not b_items[i] and c_items[i]) if shared else None
        p_val = round(_mcnemar_p(pl, pg), 4) if pl is not None and pg is not None else None

        eff_hard = min(0.08, max(hard_drop, 2.0 / n)) if n > 0 else hard_drop
        if delta >= -max_drop - 1e-9:
            status = "pass"
        elif delta < -eff_hard - 1e-9 or (p_val is not None and p_val < 0.05):
            status = "fail"; hard_fail = True
            if delta >= -0.05 and c_errs == 0:
                minor_debt = True
            reasons.append(f"acc fail on {name}: delta={delta*100:+.2f}pp (p={p_val})")
        else:
            p_bar = max(0.01, min(0.99, (bs + cs) / 2))
            band = max(aa_spread, (1.96 * math.sqrt(2 * p_bar * (1 - p_bar) / max(1, n))) if n else 0.0)
            if p_val is not None or abs(delta) <= min(band, eff_hard) + 1e-9:
                status = "inconclusive"; inconc = True; minor_debt = True
                reasons.append(f"acc inconclusive on {name}: delta={delta*100:+.2f}pp (aa={aa_spread*100:.2f}pp, p={p_val})")
            else:
                status = "fail"; hard_fail = True
                reasons.append(f"acc fail on {name}: delta={delta*100:+.2f}pp")
        benches[name] = {
            "score": cs, "ref_score": bs, "delta_pp": round(delta * 100, 3), "n": n,
            "paired_loss": pl, "paired_gain": pg, "mcnemar_p": p_val, "aa_spread_pp": round(aa_spread * 100, 3),
            "truncated": c_trunc, "unfinished_thinking": c_unfin, "errors": c_errs, "status": status,
        }
    return benches, reasons, hard_fail, inconc, minor_debt


def _judge_stability(stab_obj: dict[str, Any] | None, max_drift: float = 1.25, max_drain_kv: float = 5.0) -> list[str]:
    if not stab_obj:
        return []
    st = stab_obj.get("stability") or stab_obj
    reasons: list[str] = []
    if (er := st.get("error_rate")) is not None and er > 0.01:
        reasons.append(f"stability error_rate {er:.4f} > 0.01")
    for k in ("ttft_p99_drift_ratio", "tpot_p99_drift_ratio"):
        if (dr := st.get(k)) is not None and dr > max_drift:
            reasons.append(f"stability {k} {dr:.4f} > {max_drift}")
    if (dk := st.get("kv_usage_end_after_drain_pct")) is not None and dk > max_drain_kv:
        reasons.append(f"stability post-drain KV usage {dk:.2f}% > {max_drain_kv}% (possible KV leak)")
    return reasons


def judge_results(
    *,
    candidate: str,
    tier: str = "l2",
    mode: str = "release",
    base_perf: dict[str, dict[str, Any]] | None = None,
    cand_perf: dict[str, dict[str, Any]] | None = None,
    base_acc: dict[str, dict[str, Any]] | None = None,
    cand_acc: dict[str, dict[str, Any]] | None = None,
    aa_acc: dict[str, list[dict[str, Any]]] | None = None,
    stability: dict[str, Any] | None = None,
    lp_comp: dict[str, Any] | None = None,
    primary_metrics: list[str] | None = None,
    max_drop: float = 0.005,
    hard_fail_drop: float = 0.03,
    min_worst_ratio: float = 0.98,
    kl_warn: float = 0.05,
) -> dict[str, Any]:
    metrics = primary_metrics or ["ttft_ms", "tpot_ms"]
    perf, perf_reasons = _judge_perf_objs(base_perf or {}, cand_perf or {}, metrics, min_worst_ratio)
    benches, acc_reasons, acc_fail, acc_inconc, minor_debt = _judge_acc_objs(
        base_acc or {}, cand_acc or {}, aa_acc or {}, max_drop, hard_fail_drop
    )
    stab_reasons = _judge_stability(stability)
    kl_reasons = [f"kl_max {lp_comp['kl_max']} > {kl_warn}"] if lp_comp and lp_comp.get("kl_max", 0.0) > kl_warn else []

    reasons = perf_reasons + acc_reasons + stab_reasons + kl_reasons
    if perf_reasons or stab_reasons:
        verdict = "FAIL"
    elif not acc_fail and not acc_inconc and not kl_reasons:
        verdict = "PASS"
    elif mode == "explore" and (acc_inconc or (acc_fail and minor_debt)):
        verdict = "PRECISION_DEBT"
    elif acc_fail or kl_reasons:
        verdict = "FAIL"
    else:
        verdict = "INCONCLUSIVE"

    return {
        "candidate": candidate, "tier": tier, "mode": mode, "verdict": verdict,
        "perf": perf, "accuracy": {"logprobs": lp_comp, "benchmarks": benches},
        "stability_ok": len(stab_reasons) == 0 if stability else None,
        "reasons": reasons,
    }


def _load_bundle(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description="Deterministic perf + paired accuracy + L3 stability adjudicator")
    ap.add_argument("--candidate", required=True); ap.add_argument("--tier", default="l2")
    ap.add_argument("--mode", default="release", choices=["explore", "release"])
    ap.add_argument("--base-result", help="Base s4.eval.v1 result.json")
    ap.add_argument("--cand-result", help="Candidate s4.eval.v1 result.json")
    ap.add_argument("--aa-result", action="append", help="Additional baseline A/A s4.eval.v1 result.json")
    ap.add_argument("--base-perf", action="append"); ap.add_argument("--cand-perf", action="append")
    ap.add_argument("--base-acc", action="append"); ap.add_argument("--cand-acc", action="append")
    ap.add_argument("--aa-acc", action="append"); ap.add_argument("--logprobs")
    ap.add_argument("--primary-metrics", default="ttft_ms,tpot_ms")
    ap.add_argument("--max-drop", type=float, default=0.005); ap.add_argument("--hard-fail-drop", type=float, default=0.03)
    ap.add_argument("--min-worst-ratio", type=float, default=0.98); ap.add_argument("--kl-warn", type=float, default=0.05)
    ap.add_argument("--out")
    args = ap.parse_args()

    base_perf_objs: dict[str, dict[str, Any]] = {}
    cand_perf_objs: dict[str, dict[str, Any]] = {}
    base_acc_objs: dict[str, dict[str, Any]] = {}
    cand_acc_objs: dict[str, dict[str, Any]] = {}
    aa_acc_objs: dict[str, list[dict[str, Any]]] = {}
    stability_obj: dict[str, Any] | None = None

    if args.base_result:
        b = _load_bundle(args.base_result)
        base_perf_objs.update(b.get("perf") or {})
        base_acc_objs.update(b.get("accuracy") or {})
    if args.cand_result:
        c = _load_bundle(args.cand_result)
        cand_perf_objs.update(c.get("perf") or {})
        cand_acc_objs.update(c.get("accuracy") or {})
        stability_obj = c.get("stability")
    for p in args.aa_result or []:
        aa = _load_bundle(p)
        for k, v in (aa.get("accuracy") or {}).items():
            aa_acc_objs.setdefault(k, []).append(v)

    for k, ps in _parse_kv(args.base_perf).items():
        base_perf_objs[k] = _load_bundle(ps[-1])
    for k, ps in _parse_kv(args.cand_perf).items():
        cand_perf_objs[k] = _load_bundle(ps[-1])
    for k, ps in _parse_kv(args.base_acc).items():
        base_acc_objs[k] = _load_bundle(ps[-1])
    for k, ps in _parse_kv(args.cand_acc).items():
        cand_acc_objs[k] = _load_bundle(ps[-1])
    for k, ps in _parse_kv(args.aa_acc).items():
        aa_acc_objs.setdefault(k, []).extend(_load_bundle(p) for p in ps)

    lp_comp = _load_bundle(args.logprobs).get("comparison") if args.logprobs else None
    metrics = [m.strip() for m in args.primary_metrics.split(",") if m.strip()]
    res = judge_results(
        candidate=args.candidate, tier=args.tier, mode=args.mode,
        base_perf=base_perf_objs, cand_perf=cand_perf_objs,
        base_acc=base_acc_objs, cand_acc=cand_acc_objs, aa_acc=aa_acc_objs,
        stability=stability_obj, lp_comp=lp_comp, primary_metrics=metrics,
        max_drop=args.max_drop, hard_fail_drop=args.hard_fail_drop,
        min_worst_ratio=args.min_worst_ratio, kl_warn=args.kl_warn,
    )
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", "utf-8")
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["verdict"] in ("PASS", "PRECISION_DEBT") else 1


if __name__ == "__main__":
    raise SystemExit(main())
