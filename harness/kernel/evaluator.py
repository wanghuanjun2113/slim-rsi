"""Isolated, time-boxed evaluation runner and accuracy/performance adjudicator."""
from __future__ import annotations

import hashlib, json, math, os, signal, subprocess, time
from pathlib import Path
from typing import Any
from .config import HIGHER_IS_BETTER, KernelConfig, TaskConfig, load_task_config
from .guard import check_guard
from .ledger import append_run, cand_id, confirm_attempts_used, get_anchors, load_runs, new_run_id, task_card_min
from .slots import SlotManager

VALID_ROLES = frozenset({"stock_ref", "stock_aa", "l1_ref", "tuned_baseline", "candidate", "confirm"})

def _sha(obj: Any) -> str: return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def _ratio(metric: str, cand: dict[str, Any], base: dict[str, Any]) -> float | None:
    cv, bv = cand.get(metric), base.get(metric)
    if not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (cv, bv)): return None
    return float(cv) / float(bv) if metric in HIGHER_IS_BETTER else float(bv) / float(cv)

def _mcnemar_p(losses: int, gains: int) -> float:
    k = losses + gains
    return 1.0 if k <= 0 else min(1.0, 2.0 * sum(math.comb(k, i) for i in range(max(losses, gains), k + 1)) / (2 ** k))

def _parse_json_tail(text: str) -> dict[str, Any] | None:
    for line in reversed(text.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                if isinstance(obj := json.loads(s), dict): return obj
            except json.JSONDecodeError: pass
    return None

def _run_timed(cmd: list[str], cwd: Path, env: dict[str, str], timeout_sec: float) -> tuple[int, str, str, bool]:
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout_sec)
        return proc.returncode, out, err, proc.returncode == 124
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try: os.killpg(proc.pid, sig)
            except OSError: pass
            try: return 124, *proc.communicate(timeout=5 if sig == signal.SIGTERM else None), True
            except subprocess.TimeoutExpired: pass
        return 124, "", "", True

def _extract_protocol(tier: str, payload: dict[str, Any], req_sc: dict[str, dict[str, Any]], excl: bool) -> dict[str, Any]:
    proto = payload.get("protocol") if isinstance(payload.get("protocol"), dict) else {}
    sc_in = proto.get("scenarios") if isinstance(proto.get("scenarios"), dict) else {}
    actual, missing = {}, []
    for name, spec in req_sc.items():
        s = sc_in.get(name)
        if not isinstance(s, dict) or any(type(s.get(k)) is not int or s[k] <= 0 for k in ("input_len", "output_len", "concurrency")):
            missing.append(f"protocol.scenarios.{name}"); continue
        if s["input_len"] != spec["input_len"] or s["concurrency"] != spec["concurrency"] or (tier != "l1" and s["output_len"] != spec["output_len"]):
            missing.append(f"scenario_dim_mismatch:{name}")
        actual[name] = {k: s[k] for k in ("input_len", "output_len", "concurrency")}
    acc_det = payload.get("accuracy_details") if isinstance(payload.get("accuracy_details"), dict) else {}
    ns = {b: d.get("n") for b, d in acc_det.items() if isinstance(d, dict)}
    base = [proto.get("model"), proto.get("image"), proto.get("sampling")]
    return {"missing": missing, "actual_scenarios": actual,
            "perf_protocol_sha256": _sha([*base, excl, actual]),
            "acc_protocol_sha256": _sha([*base, proto.get("dataset_version"), ns])}

def _eval_accuracy(cfg: KernelConfig, task_cfg: TaskConfig, tier: str, role: str, payload: dict[str, Any],
                   stock_ref: dict[str, Any] | None, aa_spreads: dict[str, float]) -> dict[str, Any]:
    acc, dets = payload.get("accuracy") or {}, payload.get("accuracy_details") or {}
    reasons, warnings, deltas, verdicts = [], [], {}, {}
    req_acc = tier in ("l2", "l3")
    if req_acc and (miss := [b for b in cfg.eval["public_accuracy_benchmarks"] if b not in acc]):
        reasons.append(f"Missing public accuracy benchmarks: {miss}")
    if not acc and not req_acc:
        return {"status": "not_measured", "regressed": False, "deltas": {}, "verdicts": {}, "reasons": reasons, "warnings": warnings, "accuracy": {}}
    if role == "confirm" and payload.get("reference_accuracy"): ref_acc = payload["reference_accuracy"]
    elif role != "stock_ref" and stock_ref: ref_acc = stock_ref.get("accuracy") or {}
    else: ref_acc = payload.get("paper_reference_accuracy") or {}
    max_drop, hard_base, z = task_cfg.accuracy_max_drop, float(cfg.eval["accuracy_hard_fail_drop"]), float(cfg.eval["accuracy_z_score"])
    any_fail, any_inc = bool(reasons), False
    for b, raw_s in acc.items():
        score, det = float(raw_s), dets.get(b) or {}
        n = int(det["n"]) if det.get("n") else None
        if n and det.get("truncated") is not None and int(det["truncated"]) / n > float(cfg.eval["max_truncation_rate"]):
            warnings.append(f"{b}: truncation {det['truncated']}/{n}")
        if b not in ref_acc: verdicts[b] = {"status": "pass", "score": score}; continue
        ref_s = float(ref_acc[b]); delta = score - ref_s; deltas[b] = round(delta, 5)
        pl, pg = det.get("paired_losses"), det.get("paired_gains")
        if pl is not None and pg is not None:
            pl, pg = int(pl), int(pg)
            if pl < 0 or pg < 0 or (n and pl + pg > n) or (n and abs((pg - pl) / n - delta) > max(1.0 / n + 1e-3, 0.005)):
                any_fail = True; verdicts[b] = {"status": "fail", "reason": "paired_mismatch"}
                reasons.append(f"Paired count mismatch on {b}"); continue
        if delta >= -max_drop - 1e-9: verdicts[b] = {"status": "pass", "delta": round(delta, 5)}; continue
        hard_cap = min(0.08, max(hard_base, 2.0 / n)) if n else hard_base
        if delta < -hard_cap - 1e-9:
            any_fail = True; verdicts[b] = {"status": "fail", "delta": round(delta, 5), "reason": "hard_fail_cap"}
            reasons.append(f"Accuracy hard regression on {b}: {delta:+.4f} < -{hard_cap:.4f}"); continue
        if pl is not None and pg is not None:
            p = _mcnemar_p(pl, pg)
            if p < 0.05: any_fail = True; verdicts[b] = {"status": "fail", "delta": round(delta, 5), "mcnemar_p": round(p, 4)}; reasons.append(f"McNemar fail on {b} (p={p:.4f})")
            else: any_inc = True; verdicts[b] = {"status": "inconclusive", "delta": round(delta, 5), "mcnemar_p": round(p, 4)}; reasons.append(f"Accuracy inconclusive on {b} (p={p:.3f})")
        else:
            band = float(aa_spreads.get(b, 0.0))
            if n: p_bar = max(0.01, min(0.99, (score + ref_s) / 2.0)); band = max(band, z * math.sqrt(2.0 * p_bar * (1.0 - p_bar) / n), 1.0 / n)
            capped = min(band, hard_cap)
            if capped > max_drop and abs(delta) <= capped + 1e-9:
                any_inc = True; verdicts[b] = {"status": "inconclusive", "delta": round(delta, 5), "noise_band": round(capped, 5)}
                reasons.append(f"Accuracy inconclusive on {b} (delta={delta:+.4f}, band=±{capped:.4f})")
            else:
                any_fail = True; verdicts[b] = {"status": "fail", "delta": round(delta, 5)}
                reasons.append(f"Accuracy regression on {b}: {delta:+.4f} < -{max_drop:.4f}")
    return {"status": "fail" if any_fail else ("inconclusive" if any_inc else "pass"), "regressed": any_fail,
            "deltas": deltas, "verdicts": verdicts, "reasons": reasons, "warnings": warnings, "accuracy": acc}

def evaluate(cfg: KernelConfig, tier: str, target_repo: Path, candidate: str, *, task: str | Path,
             role: str = "candidate", bundle_sha256: str | None = None, tp_size: int | None = None,
             slot_id: int | None = None, exclusive: bool | None = None, timeout_override_sec: int | None = None) -> dict[str, Any]:
    tier, role = tier.lower(), role.lower()
    if tier not in ("l1", "l2", "l3") or role not in VALID_ROLES: raise ValueError(f"Invalid tier={tier!r} or role={role!r}")
    tcfg = load_task_config(cfg, task)
    tp = int(tp_size or tcfg.default_tp)
    excl = bool(exclusive) if exclusive is not None else (tier in ("l2", "l3"))
    timeout_sec = min(cfg.timeout_sec(tier), int(timeout_override_sec or cfg.timeout_sec(tier)))
    run_id, started, guard = new_run_id(tier), time.time(), check_guard(cfg, target_repo)

    def save(passed: bool, verdict: str, reasons: list[str], **extra: Any) -> dict[str, Any]:
        base = {"run_id": run_id, "task_id": tcfg.task_id, "task_config_sha256": tcfg.config_sha256,
                "kernel_sha256": guard["kernel_sha256"], "tier": tier, "role": role, "candidate": candidate,
                "candidate_bundle_sha256": bundle_sha256, "exclusive": excl, "passed": passed, "verdict": verdict,
                "guard_failed": False, "infra_failed": False, "timed_out": False, "accuracy_status": "not_measured",
                "accuracy_regressed": False, "card_min": 0.0, "elapsed_sec": round(time.time() - started, 2),
                "failure_reasons": reasons}
        return append_run(cfg, {**base, **extra})

    if not guard["passed"]: return save(False, "rejected", guard["violations"], guard_failed=True)
    if role in ("stock_ref", "stock_aa", "tuned_baseline", "confirm") and tier == "l1": return save(False, "rejected", [f"Role '{role}' requires l2/l3"])
    if role == "l1_ref" and tier != "l1": return save(False, "rejected", ["Role 'l1_ref' requires l1"])
    runs = load_runs(cfg, tcfg.task_id)
    stock_ref, aa_spreads, _ = get_anchors(runs, tier, tcfg.config_sha256)
    if role != "stock_ref" and stock_ref is None: return save(False, "rejected", [f"Lock stock_ref on L2 before role '{role}'"])
    if role == "confirm":
        if not bundle_sha256: return save(False, "rejected", ["confirm requires --bundle-sha256"])
        if confirm_attempts_used(runs, bundle_sha256, stock_ref["run_id"]) >= int(cfg.eval["max_confirm_attempts"]):
            return save(False, "rejected", [f"confirm_limit_exceeded (max {cfg.eval['max_confirm_attempts']})"])
        if not any(r.get("role") == "candidate" and r.get("accuracy_status") == "inconclusive"
                   and cand_id(r) == bundle_sha256 and r.get("stock_ref_run_id") == stock_ref["run_id"] for r in runs):
            return save(False, "rejected", ["confirm requires a prior inconclusive L2 run for this bundle"])
    if tcfg.total_budget_card_min is not None and (spent := task_card_min(runs)) >= tcfg.total_budget_card_min:
        return save(False, "rejected", [f"budget_exceeded: spent {spent} >= cap {tcfg.total_budget_card_min}"])

    req_sc = cfg.scenarios_for_tier(tier)
    with SlotManager(cfg).lease(tp, slot_id, excl, owner=f"{tier}:{role}:{candidate}") as slot:
        t0 = time.time()
        env = {**os.environ, **slot.env_overrides(), "HARNESS_TASK_ID": tcfg.task_id, "HARNESS_ROLE": role,
               "HARNESS_BUNDLE_SHA256": bundle_sha256 or "", "HARNESS_TIMEOUT_SEC": str(timeout_sec),
               "HARNESS_HOST_JSON": json.dumps(tcfg.host_info), "HARNESS_REMOTE_ROOT": tcfg.remote_root,
               "HARNESS_SCENARIOS_JSON": json.dumps(req_sc), "HARNESS_BENCHMARKS_JSON": json.dumps(cfg.eval["public_accuracy_benchmarks"])}
        rc, out, err, timed_out = _run_timed([*tcfg.adapter_cmd, "--tier", tier, "--repo", str(target_repo.resolve()), "--candidate", candidate], cfg.root, env, timeout_sec)
        elapsed = round(time.time() - t0, 2)

    card_min = round((int(cfg.resources["total_gpus"]) if excl else tp) * elapsed / 60.0, 4)
    payload = _parse_json_tail(out) or {}
    timed_out = timed_out or bool(payload.get("timed_out"))
    common = {"stock_ref_run_id": stock_ref["run_id"] if stock_ref else None, "slot": slot.to_dict(), "elapsed_sec": elapsed,
              "card_min": card_min, "timed_out": timed_out, "cleanup_status": payload.get("cleanup_status", "unknown"),
              "candidate_bundle_sha256": bundle_sha256 or payload.get("candidate_bundle_sha256")}
    if timed_out: return save(False, "rejected", [f"Timed out after {elapsed}s (exit {rc})"], **common)
    if rc != 0 or not payload: return save(False, "rejected", [f"Adapter exit {rc}: {(err or out)[-240:].strip()}"], infra_failed=True, **common)

    proto = _extract_protocol(tier, payload, req_sc if role != "confirm" else {}, excl)
    _, _, perf_base = get_anchors(runs, tier, tcfg.config_sha256, proto["perf_protocol_sha256"])
    reasons = list(proto["missing"])
    corr_ok, stab_ok = payload.get("correctness_ok") is True, payload.get("stability_ok") is True
    if not corr_ok: reasons.append("correctness_ok is false")
    if not stab_ok: reasons.append("stability_ok is false")
    if payload.get("cleanup_status") != "released": reasons.append("cleanup_status != released")
    acc = _eval_accuracy(cfg, tcfg, tier, role, payload, stock_ref, aa_spreads)
    reasons.extend(acc["reasons"])
    incomp = bool(proto["missing"])
    if tier in ("l2", "l3") and role not in ("stock_ref", "confirm") and stock_ref and proto["acc_protocol_sha256"] != stock_ref.get("acc_protocol_sha256"):
        incomp = True; reasons.append("Accuracy protocol mismatch vs stock_ref")

    perf, m_sp, w_sp, worst_r, tradeoff = payload.get("performance") or {}, {}, None, None, False
    if role in ("stock_ref", "l1_ref"):
        w_sp = worst_r = 1.0
        for m in tcfg.primary_metrics:
            if any(_ratio(m, perf.get(s, {}), perf.get(s, {})) is None for s in req_sc): reasons.append(f"Baseline missing metric '{m}'")
    elif role != "confirm" and perf_base:
        if proto["perf_protocol_sha256"] != perf_base.get("perf_protocol_sha256"): incomp = True; reasons.append("Incomparable performance protocol vs baseline")
        else:
            bperf, p_w, p_worst = perf_base.get("performance") or {}, [], []
            for m in tcfg.primary_metrics:
                sc_r = {s: round(r, 4) for s in req_sc if (r := _ratio(m, perf.get(s, {}), bperf.get(s, {}))) is not None}
                if len(sc_r) != len(req_sc): reasons.append(f"Primary metric '{m}' missing on scenario"); continue
                mw = round(sum(sc_r[s] * sp["weight"] for s, sp in req_sc.items()) / sum(sp["weight"] for sp in req_sc.values()), 4)
                mwo = round(min(sc_r.values()), 4); m_sp[m] = {"weighted": mw, "worst": mwo, "scenarios": sc_r}; p_w.append(mw); p_worst.append(mwo)
                if mwo < float(cfg.eval["min_worst_scenario_ratio"]): reasons.append(f"Worst scenario regression on '{m}': {mwo}")
                if mw < tcfg.min_primary_metric_ratio: reasons.append(f"Metric '{m}' weighted regression: {mw}")
            if p_w:
                w_sp, worst_r = round(sum(p_w) / len(p_w), 4), round(min(p_worst), 4)
                tradeoff = any(v > 1.01 for v in p_w) and (any(v < tcfg.min_primary_metric_ratio for v in p_w) or worst_r < float(cfg.eval["min_worst_scenario_ratio"]))
                if role == "tuned_baseline" and max(p_w) < 1.0 + float(cfg.eval["min_meaningful_gain"]): reasons.append(f"tuned_baseline requires gain >= {1.0 + float(cfg.eval['min_meaningful_gain']):.3f}")

    if role == "stock_aa":
        passed = not any(k in r.lower() for r in reasons for k in ("missing", "protocol", "false", "cleanup"))
        verdict = "aa_calibrated" if passed else "rejected"
    else:
        passed = not reasons
        if not corr_ok or not stab_ok: verdict = "rejected"
        elif incomp: passed, verdict = False, "incomparable"
        elif not passed:
            verdict = "inconclusive" if (acc["status"] == "inconclusive" and not acc["regressed"] and not tradeoff) else ("tradeoff" if tradeoff and not acc["regressed"] else "rejected")
        elif role in ("stock_ref", "l1_ref", "tuned_baseline"): verdict = "baseline_locked"
        elif role == "confirm": verdict = "confirmed"
        else: verdict = "improved" if (m_sp and max(v["weighted"] for v in m_sp.values()) >= 1.0 + float(cfg.eval["min_meaningful_gain"])) else "neutral"

    return save(passed, verdict, reasons, **common, baseline_run_id=perf_base["run_id"] if perf_base else None,
                correctness_ok=corr_ok, stability_ok=stab_ok, perf_protocol_sha256=proto["perf_protocol_sha256"],
                acc_protocol_sha256=proto["acc_protocol_sha256"], performance=perf, metric_speedups=m_sp,
                weighted_speedup=w_sp, worst_scenario_ratio=worst_r, accuracy=acc["accuracy"],
                accuracy_status=acc["status"], accuracy_regressed=acc["regressed"], accuracy_deltas=acc["deltas"],
                accuracy_verdicts=acc["verdicts"], protocol_warnings=acc["warnings"])
